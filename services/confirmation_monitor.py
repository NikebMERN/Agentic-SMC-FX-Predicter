# services/confirmation_monitor.py
"""Watch WAIT_FOR_CONFIRMATION setups and notify users when they confirm.

Predictions (quota): the re-checks are free (they follow an analysis the user already
paid for); the READY TO ENTER signal costs one prediction when it fires. Users with no
predictions left are not re-checked until they get more (the watch keeps its expiry).
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

from db.models import ConfirmationWatch
from db.session import SessionLocal
from engine.confluence import ACTION_WAIT, is_trade_action
from engine.pipeline import predict_symbol
from services.prediction_record import record_prediction_from_result
from services.prediction_review import list_reviews, parse_horizon
from utils.logger import get_logger

log = get_logger("services.confirmation_monitor")

SCAN_MINUTES = int(os.getenv("CONFIRMATION_SCAN_MINUTES", "5"))  # re-check each 5m candle
WATCH_TTL_HOURS = int(os.getenv("CONFIRMATION_WATCH_TTL_HOURS", "48"))


def extract_wait_reason(decision: dict) -> str:
    reasons = decision.get("reasoning") or []
    if isinstance(reasons, str):
        reasons = [reasons]
    for reason in reasons:
        text = str(reason)
        lower = text.lower()
        if any(k in lower for k in ("confirm", "mss", "choch", "await")):
            return text
    invalid = decision.get("invalid_reasons") or decision.get("no_trade_reasons") or []
    if invalid:
        return "; ".join(str(x) for x in invalid[:2])
    if reasons:
        return str(reasons[-1])
    return "Lower-timeframe confirmation (MSS/CHoCH) required before entry."


def extract_confirmation_reason(decision: dict) -> str:
    reasons = decision.get("reasoning") or []
    if isinstance(reasons, str):
        reasons = [reasons]
    for reason in reasons:
        text = str(reason)
        lower = text.lower()
        if any(k in lower for k in ("confirm", "mss", "choch")):
            return text
    if reasons:
        return str(reasons[0])
    action = decision.get("action", "active")
    return f"Setup confirmed — trade bias is now {action}."


def _predict_params(result: dict) -> dict:
    mtf_ctx = result.get("mtf_context") or {}
    options = result.get("request_options") or {}
    return {
        "interval": result.get("interval"),
        "mtf": bool(mtf_ctx.get("enabled") or result.get("mtf")),
        "strategy_mode": result.get("strategy", "both"),
        "trading_style": result.get("trading_style", "intraday"),
        "fetch": True,
        # The user's own rules: the setup must confirm under the settings they asked for.
        "min_confidence": options.get("min_confidence"),
        "timeframes": options.get("timeframes"),
    }


def _trim_snapshot(result: dict) -> dict:
    keep = (
        "symbol", "interval", "strategy", "trading_style", "decision", "prediction",
        "analysis_summary", "structured_signals", "feature_snapshot", "meta_feature_snapshot",
        "candle_snapshot", "mtf_context", "ml", "threshold_version_id",
    )
    return {k: result[k] for k in keep if k in result}


def maybe_create_watch(*, user_id: int | None, review, result: dict) -> ConfirmationWatch | None:
    if not user_id or not review:
        return None
    decision = result.get("decision") or {}
    if decision.get("action") != ACTION_WAIT:
        return None

    db = SessionLocal()
    try:
        existing = (
            db.query(ConfirmationWatch)
            .filter(
                ConfirmationWatch.source_review_id == review.id,
                ConfirmationWatch.status == "watching",
            )
            .first()
        )
        if existing:
            return existing

        _, horizon_hours = parse_horizon(result.get("trading_style") or review.horizon)
        now = datetime.utcnow()
        expires = now + timedelta(hours=max(WATCH_TTL_HOURS, horizon_hours * 2))
        symbol = str(result.get("symbol", review.symbol)).upper()
        interval = result.get("interval") or review.interval or "60min"
        style = result.get("trading_style") or review.trading_style or "intraday"
        strategy = result.get("strategy") or review.strategy_mode or "both"

        # Same pair/timeframe/style already watched for this user: refresh that watch
        # instead of adding another, so one confirmation sends one message.
        same = (
            db.query(ConfirmationWatch)
            .filter(
                ConfirmationWatch.user_id == user_id,
                ConfirmationWatch.status == "watching",
                ConfirmationWatch.symbol == symbol,
                ConfirmationWatch.interval == interval,
                ConfirmationWatch.trading_style == style,
                ConfirmationWatch.strategy_mode == strategy,
            )
            .order_by(ConfirmationWatch.id.desc())
            .first()
        )
        if same:
            same.source_review_id = review.id
            same.wait_reason = extract_wait_reason(decision)
            same.params_json = json.dumps(_predict_params(result))
            same.expires_at = max(same.expires_at or expires, expires)
            same.updated_at = now
            db.commit()
            db.refresh(same)
            log.info("Confirmation watch #%s refreshed by review #%s", same.id, review.id)
            return same
        row = ConfirmationWatch(
            user_id=user_id,
            source_review_id=review.id,
            symbol=symbol,
            interval=interval,
            horizon=review.horizon or "intraday",
            strategy_mode=strategy,
            trading_style=style,
            params_json=json.dumps(_predict_params(result)),
            status="watching",
            wait_reason=extract_wait_reason(decision),
            expires_at=expires,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        log.info(
            "Confirmation watch #%s for user %s %s (review #%s)",
            row.id, user_id, row.symbol, review.id,
        )
        return row
    except Exception:
        log.exception("Failed to create confirmation watch for review %s", getattr(review, "id", "?"))
        db.rollback()
        return None
    finally:
        db.close()


_RESULT_TEXT = {
    "won": "Target hit before the stop. The trade was successful.",
    "lost": "Stop hit before the target. The trade was not successful.",
    "no_hit": "Neither the stop nor the target was hit in time.",
    "running": "The trade is still running. The result is checked when its time is up.",
    "not_tracked": "This setup was not saved as a trade, so it has no result.",
}


def trade_result(db, review_id: int | None) -> dict:
    """Did the confirmed trade hit its target or its stop, and is it used for training?"""
    from db.models import PredictionReview, SignalOutcome, TrainingRecord
    if not review_id:
        return {"status": "not_tracked", "text": _RESULT_TEXT["not_tracked"]}
    review = db.query(PredictionReview).filter(PredictionReview.id == review_id).first()
    if not review:
        return {"status": "not_tracked", "text": _RESULT_TEXT["not_tracked"]}
    so = db.query(SignalOutcome).filter(SignalOutcome.prediction_id == review_id).first()
    outcome = (so.outcome if so else "") or ""
    status = (
        "won" if outcome.startswith("TP") else
        "lost" if outcome.startswith("SL") else
        "no_hit" if so else "running"
    )
    record = db.query(TrainingRecord).filter(TrainingRecord.prediction_id == review_id).first()
    training = (
        "used" if record and record.admin_status == "APPROVED" else
        "rejected" if record and record.admin_status == "REJECTED" else
        "waiting" if record else "saving" if so else "after_result"
    )
    return {
        "status": status,
        "text": _RESULT_TEXT[status],
        "outcome": so.outcome if so else None,
        "r_multiple": round(so.r_multiple, 2) if so and so.r_multiple is not None else None,
        "hold_hours": round(so.hold_hours, 1) if so and so.hold_hours is not None else None,
        "entry": review.entry_price,
        "stop_loss": review.invalidation_price,
        "take_profit": review.target_price,
        "checked_at": so.verified_at.isoformat() if so and so.verified_at else None,
        "result_due_at": review.evaluate_at.isoformat() if review.evaluate_at else None,
        "training": training,
    }


def _serialize_watch(
    row: ConfirmationWatch,
    *,
    review: dict | None = None,
    deliveries: list[dict] | None = None,
    result: dict | None = None,
) -> dict:
    snapshot = None
    if row.confirmed_snapshot_json:
        try:
            snapshot = json.loads(row.confirmed_snapshot_json)
        except json.JSONDecodeError:
            snapshot = None
    decision = (snapshot or {}).get("decision") or {}
    return {
        "id": row.id,
        "status": row.status,
        "symbol": row.symbol,
        "interval": row.interval,
        "horizon": row.horizon,
        "strategy_mode": row.strategy_mode,
        "trading_style": row.trading_style,
        "source_review_id": row.source_review_id,
        "confirmed_review_id": row.confirmed_review_id,
        "wait_reason": row.wait_reason,
        "confirmed_action": row.confirmed_action,
        "confirmation_reason": row.confirmation_reason,
        "notified_at": row.notified_at.isoformat() if row.notified_at else None,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "snapshot": snapshot,
        "decision": decision or None,
        "review": review,
        "notification_status": (
            "delivered" if row.notified_at else
            "pending" if row.status == "confirmed" else "not_applicable"
        ),
        "deliveries": deliveries or [],
        "trade_result": result,
    }


def get_watch(user_id: int, watch_id: int) -> dict | None:
    db = SessionLocal()
    try:
        row = (
            db.query(ConfirmationWatch)
            .filter(ConfirmationWatch.id == watch_id, ConfirmationWatch.user_id == user_id)
            .first()
        )
        if not row:
            return None
        from db.models import NotificationDelivery
        deliveries = [
            {
                "channel": delivery.channel,
                "status": delivery.status,
                "attempts": delivery.attempts,
                "last_error": delivery.last_error,
                "delivered_at": delivery.delivered_at.isoformat() if delivery.delivered_at else None,
            }
            for delivery in db.query(NotificationDelivery).filter(
                NotificationDelivery.event_key == f"confirmation:{row.id}"
            ).order_by(NotificationDelivery.id).all()
        ]
        review = None
        if row.confirmed_review_id:
            reviews = list_reviews(user_id=user_id, limit=5)
            review = next((r for r in reviews if r["id"] == row.confirmed_review_id), None)
            if not review:
                review = next(
                    (r for r in list_reviews(user_id=user_id, limit=200) if r["id"] == row.confirmed_review_id),
                    None,
                )
        result = trade_result(db, row.confirmed_review_id) if row.status == "confirmed" else None
        return _serialize_watch(row, review=review, deliveries=deliveries, result=result)
    finally:
        db.close()


def _load_params(row: ConfirmationWatch) -> dict:
    if not row.params_json:
        return {"fetch": True, "mtf": True, "strategy_mode": row.strategy_mode or "both"}
    try:
        params = json.loads(row.params_json)
    except json.JSONDecodeError:
        params = {}
    params.setdefault("fetch", True)
    params.setdefault("strategy_mode", row.strategy_mode or "both")
    params.setdefault("trading_style", row.trading_style or row.horizon or "intraday")
    return params


def _run_predict(row: ConfirmationWatch) -> dict:
    params = _load_params(row)
    interval = params.get("interval")
    mtf = params.get("mtf")
    if interval in ("", "mtf", "multi"):
        interval = None
    return predict_symbol(
        row.symbol,
        interval=interval,
        fetch=bool(params.get("fetch", True)),
        strategy_mode=params.get("strategy_mode", row.strategy_mode or "both"),
        mtf=bool(mtf) if mtf is not None else None,
        trading_style=params.get("trading_style", row.trading_style or "intraday"),
        user_id=row.user_id,
        timeframes=params.get("timeframes"),
        min_confidence=params.get("min_confidence"),
    )


def _confirmation_payload(row: ConfirmationWatch, result: dict) -> dict:
    decision = result.get("decision") or {}
    calculator = result.get("calculator") or {}
    summary = result.get("analysis_summary") or {}
    lot_size = calculator.get("lot_size")
    contract_size = calculator.get("contract_size")
    action = row.confirmed_action or decision.get("action")
    return {
        "watch_id": row.id,
        "symbol": row.symbol,
        "direction": "BUY" if action in ("BUY_BIAS", "BUY") else "SELL" if action in ("SELL_BIAS", "SELL") else action,
        "action": action,
        "entry": decision.get("entry"),
        "stop_loss": decision.get("stop_loss") or decision.get("invalidation_price"),
        "take_profit": decision.get("take_profit") or decision.get("target_liquidity"),
        "risk_reward": decision.get("risk_reward"),
        "confidence": decision.get("confidence"),
        "lot_size": lot_size,
        "position_size": calculator.get("position_size") or (
            round(lot_size * contract_size, 2) if lot_size and contract_size else None
        ),
        "strategy": result.get("strategy"),
        "timeframe": result.get("interval"),
        "session": decision.get("killzone") or summary.get("killzone") or "Outside kill zone",
        "trend": decision.get("market_trend") or summary.get("trend"),
        "confluence_score": decision.get("score") or decision.get("weighted_score"),
        "wait_reason": row.wait_reason,
        "confirmation_reason": row.confirmation_reason,
        "link": f"/confirm/{row.id}",
        **_user_sizing(row.user_id, row.symbol, decision),
    }


def _user_sizing(user_id: int, symbol: str, decision: dict) -> dict:
    """Lot size, $ risk and $ reward for this user's balance and risk %, when both are set."""
    try:
        from engine.risk_calc import pip_calculator
        from services.shared_profile import get_trading_profile
        profile = get_trading_profile(user_id)
        balance = profile.get("balance")
        entry = decision.get("entry")
        stop = decision.get("stop_loss") or decision.get("invalidation_price")
        target = decision.get("take_profit") or decision.get("target_liquidity")
        if not balance or not entry or not stop or not target:
            return {}
        calc = pip_calculator(symbol, entry, stop, target, balance=balance, risk_pct=profile["risk_pct"])
        return {
            "lot_size": calc["lot_size"], "position_size": calc["position_size"],
            "risk_amount": calc["risk_amount"], "reward_amount": calc["reward_amount"],
            "balance": round(float(balance), 2), "risk_pct": profile["risk_pct"],
        }
    except Exception as exc:
        log.warning("confirmation sizing failed for user %s: %s", user_id, exc)
        return {}


def _mark_confirmed(row: ConfirmationWatch, result: dict) -> None:
    decision = result.get("decision") or {}
    row.status = "confirmed"
    row.confirmed_action = decision.get("action")
    row.confirmation_reason = extract_confirmation_reason(decision)
    row.confirmed_snapshot_json = json.dumps(_trim_snapshot(result), default=str)
    row.updated_at = datetime.utcnow()


def scan_watches(*, force: bool = False) -> int:
    """Re-check active watches; notify when a setup confirms. Returns notify count."""
    now = datetime.utcnow()
    min_gap = timedelta(minutes=SCAN_MINUTES)
    db = SessionLocal()
    try:
        rows = (
            db.query(ConfirmationWatch)
            .filter(
                ConfirmationWatch.status == "watching",
                ConfirmationWatch.expires_at > now,
            )
            .all()
        )
        watch_ids = [r.id for r in rows]
    finally:
        db.close()

    notified = 0
    analyses: dict[tuple, dict] = {}  # watches on the same chart share one analysis per scan

    def analyze(row: ConfirmationWatch) -> dict:
        from services.ml_service import model_choice_for
        params = _load_params(row)
        choice = model_choice_for(row.user_id, row.symbol, params.get("interval") or row.interval,
                                  params.get("trading_style") or row.trading_style or "intraday")
        key = (row.symbol, json.dumps(params, sort_keys=True), choice)
        if key not in analyses:
            analyses[key] = _run_predict(row)
        return analyses[key]

    for watch_id in watch_ids:
        db = SessionLocal()
        try:
            row = db.query(ConfirmationWatch).filter(ConfirmationWatch.id == watch_id).first()
            if not row or row.status != "watching":
                continue
            if row.expires_at <= now:
                row.status = "expired"
                row.updated_at = now
                db.commit()
                continue
            if not force and row.last_checked_at and (now - row.last_checked_at) < min_gap:
                continue
            from services.user_access import decrement_quota, remaining_quota
            if remaining_quota(row.user_id) <= 0:
                continue  # paused until the user has predictions again

            result = analyze(row)
            row.last_checked_at = now
            decision = result.get("decision") or {}
            action = decision.get("action")
            if is_trade_action(action):
                ok, _ = decrement_quota(row.user_id)  # the READY TO ENTER signal is a prediction
                if not ok:
                    row.updated_at = now
                    db.commit()
                    continue
                _mark_confirmed(row, result)
                from services.notification_queue import enqueue_event_in_session, process_pending
                enqueue_event_in_session(
                    db,
                    event_key=f"confirmation:{row.id}",
                    user_id=row.user_id,
                    payload=_confirmation_payload(row, result),
                )
                db.commit()
                _record_confirmed_review(row.id)  # the trade: its result feeds training
                process_pending()
                notified += 1
                log.info("Confirmation watch #%s confirmed as %s", row.id, action)
            else:
                row.updated_at = now
                db.commit()
        except Exception:
            log.exception("Confirmation scan failed for watch %s", watch_id)
            db.rollback()
        finally:
            db.close()
    return notified


def _record_confirmed_review(watch_id: int) -> int | None:
    """Save the confirmed setup as the user's trade, so its stop/target result is checked
    and it becomes training data. Returns the review id; safe to call twice.

    The review is written in its own transaction and linked in a new session afterwards:
    a session that read the watch before the review existed may not see it (TiDB checks
    the foreign key against that older view), which made the link fail."""
    db = SessionLocal()
    try:
        row = db.query(ConfirmationWatch).filter(ConfirmationWatch.id == watch_id).first()
        if not row or row.status != "confirmed" or not row.confirmed_snapshot_json:
            return None
        if row.confirmed_review_id:
            return row.confirmed_review_id
        user_id, horizon = row.user_id, row.horizon or "intraday"
        result = json.loads(row.confirmed_snapshot_json)
    finally:
        db.close()

    review = record_prediction_from_result(
        user_id=user_id, result=result, horizon=horizon, source="confirmation",
    )
    if not review:
        return None

    db = SessionLocal()
    try:
        row = db.query(ConfirmationWatch).filter(ConfirmationWatch.id == watch_id).first()
        if not row:
            return None
        if row.confirmed_review_id:  # another request linked one first
            return row.confirmed_review_id
        row.confirmed_review_id = review.id
        row.updated_at = datetime.utcnow()
        db.commit()
        return review.id
    except Exception:
        log.exception("Could not link review %s to confirmation watch %s", review.id, watch_id)
        db.rollback()
        return None
    finally:
        db.close()


def materialize_review(user_id: int, watch_id: int) -> tuple[bool, str, dict | None]:
    """Make sure the confirmed setup has its trade record (older watches may not)."""
    db = SessionLocal()
    try:
        row = (
            db.query(ConfirmationWatch)
            .filter(ConfirmationWatch.id == watch_id, ConfirmationWatch.user_id == user_id)
            .first()
        )
        if not row:
            return False, "Confirmation watch not found", None
        if row.status != "confirmed":
            return False, "Setup has not confirmed yet", None
        if not row.confirmed_snapshot_json:
            return False, "Confirmed snapshot missing", None
    finally:
        db.close()
    if not _record_confirmed_review(watch_id):
        return False, "Could not create review", None
    return True, "Review ready", get_watch(user_id, watch_id)


def list_watches(user_id: int, limit: int = 30) -> list[dict]:
    """The user's waiting setups (newest first) with their current state; no snapshots."""
    db = SessionLocal()
    try:
        rows = (
            db.query(ConfirmationWatch)
            .filter(ConfirmationWatch.user_id == user_id)
            .order_by(ConfirmationWatch.id.desc())
            .limit(limit)
            .all()
        )
        now = datetime.utcnow()
        out = []
        for row in rows:
            status = row.status
            if status == "watching" and row.expires_at and row.expires_at <= now:
                status = "expired"
            out.append({
                "id": row.id, "status": status, "symbol": row.symbol, "interval": row.interval,
                "trading_style": row.trading_style, "wait_reason": row.wait_reason,
                "confirmed_action": row.confirmed_action, "confirmation_reason": row.confirmation_reason,
                "notified_at": row.notified_at.isoformat() if row.notified_at else None,
                "last_checked_at": row.last_checked_at.isoformat() if row.last_checked_at else None,
                "expires_at": row.expires_at.isoformat() if row.expires_at else None,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            })
        return out
    finally:
        db.close()


def cancel_watch(user_id: int, watch_id: int) -> bool:
    db = SessionLocal()
    try:
        row = (
            db.query(ConfirmationWatch)
            .filter(ConfirmationWatch.id == watch_id, ConfirmationWatch.user_id == user_id)
            .first()
        )
        if not row or row.status != "watching":
            return False
        row.status = "cancelled"
        row.updated_at = datetime.utcnow()
        db.commit()
        return True
    finally:
        db.close()
