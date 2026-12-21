"""TP/SL outcome verification for meta-label training."""
from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd

from db.models import PredictionReview, SignalOutcome
from db.session import SessionLocal
from engine.confluence import ACTION_BUY, ACTION_SELL
from engine.data import get_data
from ml.labels import (
    OUTCOME_EXPIRED,
    OUTCOME_SL,
    OUTCOME_SL_BEFORE_TP,
    OUTCOME_TIME_OUT,
    OUTCOME_TP,
    OUTCOME_TP_BEFORE_SL,
    evaluate_triple_barrier,
    outcome_to_meta_label,
)
from services.prediction_review import parse_horizon
from utils.logger import get_logger

log = get_logger("services.signal_outcome")

TRADE_ACTIONS = frozenset({ACTION_BUY, ACTION_SELL, "BUY", "SELL", "BUY_BIAS", "SELL_BIAS"})


def _legacy_outcome_name(outcome: str) -> str:
    if outcome == OUTCOME_TP:
        return OUTCOME_TP_BEFORE_SL
    if outcome == OUTCOME_SL:
        return OUTCOME_SL_BEFORE_TP
    if outcome == OUTCOME_TIME_OUT:
        return OUTCOME_EXPIRED
    return outcome


def _direction_from_review(row: PredictionReview) -> str | None:
    action = (row.predicted_action or "").upper()
    if row.direction:
        return row.direction
    if action in ("BUY", "BUY_BIAS"):
        return "bullish"
    if action in ("SELL", "SELL_BIAS"):
        return "bearish"
    return None


def verify_prediction_outcome(review_id: int) -> SignalOutcome | None:
    db = SessionLocal()
    try:
        row = db.query(PredictionReview).filter(PredictionReview.id == review_id).first()
        if not row or row.predicted_action.upper() not in TRADE_ACTIONS:
            return None
        existing = db.query(SignalOutcome).filter(SignalOutcome.prediction_id == review_id).first()
        if existing:
            return existing
    finally:
        db.close()

    db = SessionLocal()
    try:
        row = db.query(PredictionReview).filter(PredictionReview.id == review_id).first()
        if not row:
            return None

        direction = _direction_from_review(row)
        if not direction:
            return None

        _, horizon_hours = parse_horizon(row.horizon or "intraday")
        predicted_at = row.predicted_at or datetime.utcnow()
        horizon_end = predicted_at + timedelta(hours=horizon_hours)

        df, _ = get_data(row.symbol, row.interval, fetch=True)
        if df.empty:
            return None

        # Candles are on the New York clock; predicted_at is UTC.
        from engine.data import utc_to_data_clock
        start = utc_to_data_clock(predicted_at)
        end = utc_to_data_clock(horizon_end)
        window = df[(df.index > start) & (df.index <= end)]
        if window.empty:
            window = df[df.index > start]

        entry = float(row.entry_price or 0)
        tp = row.target_price
        sl = row.invalidation_price
        try:
            from config.trade_profile import get_profile
            profile = get_profile(row.trading_style or row.horizon or "intraday")
            spread = profile.spread_pips_default * (
                0.01 if str(row.symbol).upper().endswith("JPY") else 0.0001
            )
            slip = profile.slippage_pips_default * (
                0.01 if str(row.symbol).upper().endswith("JPY") else 0.0001
            )
            max_hold = float(profile.time_stop_hours)
        except Exception:
            spread, slip, max_hold = 0.0, 0.0, float(horizon_hours)

        barrier = evaluate_triple_barrier(
            window,
            direction=direction,
            entry=entry,
            tp=float(tp) if tp else None,
            sl=float(sl) if sl else None,
            max_hold_hours=max_hold,
            spread=spread,
            slippage=slip,
            entry_time=start,
        )
        outcome = _legacy_outcome_name(barrier["outcome"])
        mfe = barrier["mfe"]
        mae = barrier["mae"]
        meta_label = barrier.get("meta_label")
        if meta_label is None:
            meta_label = outcome_to_meta_label(outcome)

        so = SignalOutcome(
            prediction_id=row.id,
            rule_direction=direction,
            tp_price=tp,
            sl_price=sl,
            entry_price=entry,
            outcome=outcome if outcome != OUTCOME_EXPIRED else "EXPIRED",
            max_favorable_excursion=mfe,
            max_adverse_excursion=mae,
            meta_label=meta_label,
            r_multiple=barrier.get("r_multiple"),
            hold_hours=barrier.get("hold_hours"),
            verified_at=datetime.utcnow(),
        )
        db.add(so)
        db.commit()
        db.refresh(so)
        log.info("SignalOutcome %s for review %s: %s", so.id, review_id, so.outcome)
        return so
    except Exception:
        log.exception("Signal outcome verification failed for review %s", review_id)
        db.rollback()
        return None
    finally:
        db.close()


def verify_due_outcomes(limit: int = 50) -> int:
    """Verify predictions past horizon that lack SignalOutcome."""
    now = datetime.utcnow()
    db = SessionLocal()
    try:
        rows = (
            db.query(PredictionReview)
            .outerjoin(SignalOutcome, SignalOutcome.prediction_id == PredictionReview.id)
            .filter(
                SignalOutcome.id.is_(None),
                PredictionReview.predicted_action.in_(list(TRADE_ACTIONS)),
                PredictionReview.evaluate_at <= now,
            )
            .limit(limit)
            .all()
        )
        ids = [r.id for r in rows]
    finally:
        db.close()

    count = 0
    for rid in ids:
        if verify_prediction_outcome(rid):
            count += 1
            _rescore_training_record(rid)
    return count


def _rescore_training_record(review_id: int) -> None:
    """The training record is first scored when the market check finishes, just before the
    SL/TP outcome exists. Score it again now, or it stays below the bar for training."""
    from db.models import TrainingRecord
    from services.training_service import reconcile_training_record

    db = SessionLocal()
    try:
        exists = db.query(TrainingRecord.id).filter(TrainingRecord.prediction_id == review_id).first()
    finally:
        db.close()
    if exists:
        reconcile_training_record(review_id)
