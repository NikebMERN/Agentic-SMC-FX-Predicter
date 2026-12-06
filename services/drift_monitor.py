# services/drift_monitor.py
"""Rolling performance drift monitor — pause pairs and trigger retrain."""
from __future__ import annotations

import json
from datetime import datetime

from config.trade_profile import get_profile
from utils import settings
from utils.logger import get_logger

log = get_logger("services.drift_monitor")

PAUSED_PAIRS_KEY = "drift_paused_pairs_json"
RETRAIN_QUEUE_KEY = "drift_retrain_queue_json"


def _load_json_setting(key: str, default):
    raw = settings.get(key)
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def _save_json_setting(key: str, value) -> None:
    settings.set(key, json.dumps(value))


def get_paused_pairs() -> dict:
    """Map of 'SYMBOL|interval|style' -> {reason, paused_at, metrics}."""
    data = _load_json_setting(PAUSED_PAIRS_KEY, {})
    return data if isinstance(data, dict) else {}


def is_pair_paused(symbol: str, interval: str = "5min", trading_style: str = "intraday") -> dict:
    key = f"{symbol.upper()}|{interval}|{trading_style}"
    paused = get_paused_pairs()
    info = paused.get(key)
    if info:
        return {"paused": True, "reason": info.get("reason"), "key": key, **info}
    # Also honour pair_performance DISABLE recommendations
    try:
        from db.models import PairPerformance
        from db.session import SessionLocal
        db = SessionLocal()
        try:
            row = (
                db.query(PairPerformance)
                .filter(
                    PairPerformance.symbol == symbol.upper(),
                    PairPerformance.interval == interval,
                    PairPerformance.trading_style == trading_style,
                )
                .first()
            )
            if row and (row.status_recommendation or "").upper() == "DISABLE":
                return {
                    "paused": True,
                    "reason": "pair_performance status DISABLE",
                    "key": key,
                }
            # Session-level disable stored in avg_confidence field? use settings map
        finally:
            db.close()
    except Exception:
        pass
    session_key = f"session_disable:{symbol.upper()}"
    disabled_sessions = _load_json_setting("disabled_pair_sessions_json", {})
    if isinstance(disabled_sessions, dict):
        for sk, val in disabled_sessions.items():
            if sk.startswith(f"{symbol.upper()}|") and val.get("disabled"):
                return {"paused": True, "reason": val.get("reason", "session disabled"), "key": sk}
    return {"paused": False, "reason": None, "key": key}


def pause_pair(symbol: str, interval: str, trading_style: str, reason: str, metrics: dict | None = None) -> None:
    paused = get_paused_pairs()
    key = f"{symbol.upper()}|{interval}|{trading_style}"
    paused[key] = {
        "reason": reason,
        "paused_at": datetime.utcnow().isoformat(),
        "metrics": metrics or {},
    }
    _save_json_setting(PAUSED_PAIRS_KEY, paused)
    queue = _load_json_setting(RETRAIN_QUEUE_KEY, [])
    if not isinstance(queue, list):
        queue = []
    entry = {"symbol": symbol.upper(), "interval": interval, "trading_style": trading_style, "queued_at": datetime.utcnow().isoformat()}
    if entry not in queue and not any(q.get("symbol") == entry["symbol"] for q in queue):
        queue.append(entry)
        _save_json_setting(RETRAIN_QUEUE_KEY, queue)
    log.warning("Drift pause %s: %s", key, reason)


def unpause_pair(symbol: str, interval: str, trading_style: str) -> None:
    paused = get_paused_pairs()
    key = f"{symbol.upper()}|{interval}|{trading_style}"
    if key in paused:
        del paused[key]
        _save_json_setting(PAUSED_PAIRS_KEY, paused)


def rolling_outcomes(symbol: str, interval: str, trading_style: str, limit: int = 50) -> list[dict]:
    from db.models import PredictionReview, SignalOutcome
    from db.session import SessionLocal

    db = SessionLocal()
    try:
        rows = (
            db.query(PredictionReview, SignalOutcome)
            .join(SignalOutcome, SignalOutcome.prediction_id == PredictionReview.id)
            .filter(
                PredictionReview.symbol == symbol.upper(),
                PredictionReview.interval == interval,
                PredictionReview.trading_style == trading_style,
                SignalOutcome.meta_label.isnot(None),
            )
            .order_by(PredictionReview.predicted_at.desc())
            .limit(limit)
            .all()
        )
        out = []
        for pr, so in rows:
            rr = float(pr.risk_reward_planned or 1.5)
            label = int(so.meta_label)
            r_mult = rr if label == 1 else -1.0
            out.append({"win": label == 1, "r": r_mult, "rr": rr})
        return out
    finally:
        db.close()


def evaluate_drift(
    symbol: str,
    interval: str = "5min",
    trading_style: str = "intraday",
    *,
    profile=None,
) -> dict:
    profile = profile or get_profile(trading_style)
    window = int(profile.drift_window_trades)
    samples = rolling_outcomes(symbol, interval, trading_style, limit=window)
    result = {
        "symbol": symbol.upper(),
        "interval": interval,
        "trading_style": trading_style,
        "samples": len(samples),
        "win_rate": None,
        "expectancy": None,
        "drift": False,
        "paused": False,
    }
    if len(samples) < max(20, window // 2):
        return result

    wins = sum(1 for s in samples if s["win"])
    win_rate = wins / len(samples)
    expectancy = sum(s["r"] for s in samples) / len(samples)
    result["win_rate"] = win_rate
    result["expectancy"] = expectancy

    if win_rate < profile.drift_min_win_rate or expectancy < profile.drift_min_expectancy:
        reason = (
            f"Rolling {len(samples)}-trade drift: win_rate={win_rate:.2f} "
            f"expectancy={expectancy:.3f}"
        )
        pause_pair(symbol, interval, trading_style, reason, result)
        result["drift"] = True
        result["paused"] = True
        result["reason"] = reason
    return result


def evaluate_all_active_pairs(limit_pairs: int = 50) -> list[dict]:
    from db.models import PairPerformance
    from db.session import SessionLocal

    db = SessionLocal()
    try:
        rows = db.query(PairPerformance).order_by(PairPerformance.updated_at.desc()).limit(limit_pairs).all()
        results = []
        for row in rows:
            results.append(evaluate_drift(row.symbol, row.interval, row.trading_style or "intraday"))
        return results
    finally:
        db.close()


def drain_retrain_queue() -> list[dict]:
    """Pop queued pairs and run retrain for them."""
    queue = _load_json_setting(RETRAIN_QUEUE_KEY, [])
    if not queue:
        return []
    _save_json_setting(RETRAIN_QUEUE_KEY, [])
    try:
        from services.nightly_retrain import run_retrain
        pairs = sorted({q["symbol"] for q in queue if q.get("symbol")})
        if pairs:
            result = run_retrain(run_type="DRIFT", pairs=pairs)
            return [{"pairs": pairs, "result": result}]
    except Exception as exc:
        log.exception("Drift retrain failed: %s", exc)
        _save_json_setting(RETRAIN_QUEUE_KEY, queue)  # put back
    return []
