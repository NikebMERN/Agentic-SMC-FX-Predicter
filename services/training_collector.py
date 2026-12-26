# services/training_collector.py
"""Background collector of training data.

On a schedule it analyzes a group of pairs with the default rules and saves the setups it
finds. The outcome monitor then checks them against real prices like any other
prediction, and clean ones become training records.

Collected setups belong to no user: they cost no predictions, send no messages, and are
left out of accuracy pages, pair performance and comparable history. They are stored as
shadow predictions with one of these reasons:
  collector         a BUY/SELL signal the rules accepted (full training weight)
  collector_vetoed  a setup with entry, stop and target that a rule vetoed (reduced weight,
                    the same as users' own vetoed setups). Only with at least the minimum
                    risk/reward: the model must learn from trades the rules could take.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_

from db.models import PredictionReview, SignalOutcome, TrainingRecord
from db.session import SessionLocal
from utils import settings
from utils.logger import get_logger

log = get_logger("services.training_collector")

REASON_SIGNAL = "collector"
REASON_VETOED = "collector_vetoed"
REASONS = (REASON_SIGNAL, REASON_VETOED)

# Heavily traded pairs with usually low spreads, best first.
DEFAULT_PAIRS = (
    "EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "USDCAD", "USDCHF", "AUDUSD", "EURJPY", "GBPJPY", "NZDUSD",
    "EURGBP", "AUDJPY", "CADJPY", "EURAUD", "EURCAD", "CHFJPY", "NZDJPY", "EURCHF", "GBPCAD", "GBPAUD",
)
MAX_PAIRS = 20
# Analyzed per check; the next check goes on with the following pairs. Keeps the load on
# the server (which also serves the website) the same however many pairs are chosen.
PAIRS_PER_CHECK = 5
STYLE = "intraday"
SCAN_MINUTES = 15
# One setup per pair in this window: setups minutes apart are nearly the same trade, and
# counting them as separate evidence would fool the model.
SPACING_HOURS = 4

_KEY_ENABLED = "training_collector_enabled"
_KEY_PAIRS = "training_collector_pairs"
_KEY_LAST_RUN = "training_collector_last_run"
_KEY_NEXT = "training_collector_next_pair"
_run_lock = threading.Lock()


def not_collected():
    """SQLAlchemy filter: leave the collector's own setups out."""
    return or_(PredictionReview.shadow_reason.is_(None),
               PredictionReview.shadow_reason.notin_(REASONS))


def is_enabled() -> bool:
    return str(settings.get(_KEY_ENABLED, "true")).strip().lower() in {"1", "true", "yes", "on"}


def get_pairs() -> list[str]:
    raw = settings.get(_KEY_PAIRS)
    if not raw:
        return list(DEFAULT_PAIRS)
    return [p.strip().upper() for p in raw.split(",") if p.strip()][:MAX_PAIRS]


def configure(*, enabled: bool | None = None, pairs: list[str] | None = None) -> None:
    """Save the admin's choice. ValueError with a readable message when it is invalid."""
    clean = None
    if pairs is not None:
        from engine.data import normalize_symbol
        clean = list(dict.fromkeys(normalize_symbol(str(p)) for p in pairs))
        if not 1 <= len(clean) <= MAX_PAIRS:
            raise ValueError(f"Choose between 1 and {MAX_PAIRS} pairs.")
        supported = {p.upper() for p in settings.get_supported_pairs()}
        unknown = [p for p in clean if p not in supported]
        if unknown:
            raise ValueError(f"Unsupported pair: {', '.join(unknown)}")
    if enabled is not None:
        settings.set(_KEY_ENABLED, "true" if enabled else "false")
    if clean is not None:
        settings.set(_KEY_PAIRS, ",".join(clean))


def _pairs_in_turn() -> list[str]:
    """All pairs, starting with the one after the last pair of the previous check."""
    pairs = get_pairs()
    start = settings.get(_KEY_NEXT)
    i = pairs.index(start) if start in pairs else 0
    return pairs[i:] + pairs[:i]


def _pause_reason(now: datetime) -> str | None:
    """Why nothing can be collected right now, or None."""
    from services.feed_guard import blocked_reason
    from services.pair_ranking import market_closed

    if not is_enabled():
        return "turned off"
    if str(settings.get("predictions_enabled", "true")).strip().lower() in {"0", "false", "no", "off"}:
        return "predictions are switched off (kill switch)"
    aware = now.replace(tzinfo=timezone.utc)
    # A setup found just before the weekend has no candles left to be judged on.
    if market_closed(aware) or market_closed(aware + timedelta(hours=SPACING_HOURS)):
        return "the market is closed or about to close"
    if blocked_reason("oanda"):
        return "live prices are unavailable"
    return None


def _recent_reasons(symbol: str, now: datetime) -> set[str]:
    db = SessionLocal()
    try:
        return {r for (r,) in db.query(PredictionReview.shadow_reason).filter(
            PredictionReview.symbol == symbol,
            PredictionReview.shadow_reason.in_(REASONS),
            PredictionReview.predicted_at >= now - timedelta(hours=SPACING_HOURS),
        )}
    finally:
        db.close()


def _classify(result: dict) -> str | None:
    """The reason to store this result under, or None when it is not usable evidence."""
    from engine.confluence import is_trade_action
    from services.prediction_record import _shadow_context

    decision = result.get("decision") or {}
    if not (result.get("validation") or {}).get("valid"):
        return None  # stale or broken candles
    if not result.get("meta_feature_snapshot"):
        return None
    if not (decision.get("entry")
            and (decision.get("invalidation_price") or decision.get("stop_loss"))
            and (decision.get("target_liquidity") or decision.get("take_profit"))):
        return None  # without a stop and a target it can never be judged
    if is_trade_action(decision.get("action")):
        return REASON_SIGNAL
    # The rules never trade a target this close, so its result says nothing about real trades.
    from ml.labels import meets_min_payoff
    if not meets_min_payoff(decision.get("risk_reward"), STYLE):
        return None
    return REASON_VETOED if _shadow_context(result, decision)[0] else None


def collect(now: datetime | None = None) -> dict:
    """Check the next group of pairs. Returns {recorded, checked, paused}."""
    if not _run_lock.acquire(blocking=False):
        return {"recorded": 0, "checked": 0, "paused": "already running"}
    try:
        return _collect(now or datetime.utcnow())
    finally:
        _run_lock.release()


def _collect(now: datetime) -> dict:
    from engine.pipeline import predict_symbol
    from services.prediction_record import record_prediction_from_result

    out = {"recorded": 0, "checked": 0, "failed": 0, "paused": _pause_reason(now)}
    if not out["paused"]:
        disabled = {p.strip().upper() for p in (settings.get("disabled_pairs") or "").split(",") if p.strip()}
        for symbol in _pairs_in_turn():
            if out["checked"] + out["failed"] >= PAIRS_PER_CHECK:
                settings.set(_KEY_NEXT, symbol)
                break
            if symbol in disabled:
                continue
            recent = _recent_reasons(symbol, now)
            if REASON_SIGNAL in recent:
                continue
            try:
                result = predict_symbol(symbol, fetch=True, trading_style=STYLE)
                out["checked"] += 1
                reason = _classify(result)
                # A vetoed setup never uses up the slot of a real signal, only of another
                # vetoed one.
                if not reason or (recent and reason == REASON_VETOED):
                    continue
                if record_prediction_from_result(user_id=None, result=result, horizon=STYLE,
                                                 source="collector", collected_as=reason):
                    out["recorded"] += 1
            except Exception as exc:
                out["failed"] += 1
                log.warning("collector: %s failed: %s", symbol, exc)
    try:
        settings.set(_KEY_LAST_RUN, json.dumps({"at": now.isoformat(), **out}))
    except Exception as exc:
        log.debug("collector status not saved: %s", exc)
    if out["recorded"]:
        log.info("Training collector saved %d setup(s)", out["recorded"])
    return out


def status() -> dict:
    """What the admin panel shows."""
    db = SessionLocal()
    try:
        def count(*filters) -> int:
            return (db.query(func.count(PredictionReview.id))
                    .outerjoin(SignalOutcome, SignalOutcome.prediction_id == PredictionReview.id)
                    .outerjoin(TrainingRecord, TrainingRecord.prediction_id == PredictionReview.id)
                    .filter(PredictionReview.shadow_reason.in_(REASONS), *filters).scalar() or 0)

        counts = {
            "collected": count(),
            "collected_7d": count(PredictionReview.predicted_at >= datetime.utcnow() - timedelta(days=7)),
            "signals": count(PredictionReview.shadow_reason == REASON_SIGNAL),
            "resolved": count(SignalOutcome.meta_label.isnot(None)),
            "approved": count(TrainingRecord.admin_status == "APPROVED"),
        }
    finally:
        db.close()
    try:
        last_run = json.loads(settings.get(_KEY_LAST_RUN) or "null")
    except ValueError:
        last_run = None
    return {"enabled": is_enabled(), "pairs": get_pairs(), "max_pairs": MAX_PAIRS,
            "pairs_per_check": PAIRS_PER_CHECK, "style": STYLE,
            "scan_minutes": SCAN_MINUTES, "spacing_hours": SPACING_HOURS, "last_run": last_run, **counts}
