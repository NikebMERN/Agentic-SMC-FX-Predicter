# services/drift_monitor.py
"""Rolling performance + PSI drift monitor — pause pairs, alert, trigger retrain."""
from __future__ import annotations

import json
from datetime import datetime

from config.trade_profile import get_profile
from ml.psi import DEFAULT_PSI_THRESHOLD, max_feature_psi
from utils import settings
from utils.logger import get_logger

log = get_logger("services.drift_monitor")

PAUSED_PAIRS_KEY = "drift_paused_pairs_json"
RETRAIN_QUEUE_KEY = "drift_retrain_queue_json"
PSI_THRESHOLD_KEY = "drift_psi_threshold"
MIN_PAIR_BASELINE = 50  # records of one pair before its distribution means anything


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


def psi_threshold() -> float:
    raw = settings.get(PSI_THRESHOLD_KEY)
    if raw is None or raw == "":
        return DEFAULT_PSI_THRESHOLD
    try:
        return float(raw)
    except (TypeError, ValueError):
        return DEFAULT_PSI_THRESHOLD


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


def _notify_drift(symbol: str, interval: str, trading_style: str, reason: str, metrics: dict) -> None:
    msg = (
        f"Drift alert {symbol}/{interval}/{trading_style}: {reason}\n"
        f"metrics={json.dumps({k: metrics.get(k) for k in ('win_rate','expectancy','psi','max_psi_feature')}, default=str)}"
    )
    try:
        from services.notifier import notify_admin
        notify_admin(msg)
    except Exception:
        log.warning("Drift Telegram/admin notify failed for %s", symbol)
    try:
        from services.notification_service import notify_admins
        notify_admins(
            kind="drift_alert",
            title=f"Drift pause {symbol}",
            body=msg,
            meta={"symbol": symbol, "interval": interval, "trading_style": trading_style, **metrics},
        )
    except Exception:
        pass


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
    entry = {
        "symbol": symbol.upper(),
        "interval": interval,
        "trading_style": trading_style,
        "queued_at": datetime.utcnow().isoformat(),
    }
    if entry not in queue and not any(q.get("symbol") == entry["symbol"] for q in queue):
        queue.append(entry)
        _save_json_setting(RETRAIN_QUEUE_KEY, queue)
    log.warning("Drift pause %s: %s", key, reason)
    _notify_drift(symbol, interval, trading_style, reason, metrics or {})


def unpause_pair(symbol: str, interval: str, trading_style: str) -> None:
    """Clear pause after an explicit passing promotion / admin unpause."""
    paused = get_paused_pairs()
    key = f"{symbol.upper()}|{interval}|{trading_style}"
    if key in paused:
        del paused[key]
        _save_json_setting(PAUSED_PAIRS_KEY, paused)
        log.info("Unpaused drift kill-switch for %s", key)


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
            if so.r_multiple is not None:
                r_mult = float(so.r_multiple) if label == 1 else float(so.r_multiple if so.r_multiple < 0 else -1.0)
            else:
                r_mult = rr if label == 1 else -1.0
            out.append({"win": label == 1, "r": r_mult, "rr": rr, "review_id": pr.id})
        return out
    finally:
        db.close()


def _champion_feature_baseline(symbol: str, interval: str, trading_style: str) -> dict[str, list[float]]:
    """Load train-window feature baseline from champion meta.json if present."""
    try:
        from services.ml_service import resolve_active_model
        from ml.model_registry import load_bundle
        row = resolve_active_model(symbol, interval, trading_style)
        if not row:
            return {}
        bundle = load_bundle(row.id, symbol=row.symbol, interval=row.interval, model_path=row.path or None)
        if not bundle:
            return {}
        meta = bundle.get("meta") or {}
        if row.symbol != symbol.upper():
            # Pooled model: compare the pair with its own training records, never with the
            # mix of all pairs, which would look like drift for every single pair.
            own = (meta.get("feature_baseline_by_symbol") or {}).get(symbol.upper()) or {}
            return {k: list(v) for k, v in own.items() if len(v) >= MIN_PAIR_BASELINE}
        baseline = meta.get("feature_baseline") or meta.get("train_feature_baseline") or {}
        if isinstance(baseline, dict):
            return {k: list(v) for k, v in baseline.items() if isinstance(v, (list, tuple))}
    except Exception:
        log.debug("No champion feature baseline for %s/%s", symbol, interval)
    return {}


def _live_feature_samples(symbol: str, interval: str, trading_style: str, limit: int = 200) -> dict[str, list[float]]:
    from db.models import PredictionReview
    from db.session import SessionLocal

    db = SessionLocal()
    try:
        rows = (
            db.query(PredictionReview)
            .filter(
                PredictionReview.symbol == symbol.upper(),
                PredictionReview.interval == interval,
                PredictionReview.trading_style == trading_style,
                PredictionReview.features_json.isnot(None),
            )
            .order_by(PredictionReview.predicted_at.desc())
            .limit(limit)
            .all()
        )
        buckets: dict[str, list[float]] = {}
        for row in rows:
            try:
                feats = json.loads(row.features_json or "{}")
            except json.JSONDecodeError:
                continue
            meta = feats.get("meta_features") or feats
            if not isinstance(meta, dict):
                continue
            for key, val in meta.items():
                if isinstance(val, (int, float)) and key not in ("schema_version",):
                    buckets.setdefault(key, []).append(float(val))
        return buckets
    finally:
        db.close()


def evaluate_psi_drift(
    symbol: str,
    interval: str = "5min",
    trading_style: str = "intraday",
) -> dict:
    baseline = _champion_feature_baseline(symbol, interval, trading_style)
    live = _live_feature_samples(symbol, interval, trading_style)
    threshold = psi_threshold()
    result = {
        "symbol": symbol.upper(),
        "interval": interval,
        "trading_style": trading_style,
        "psi": None,
        "max_psi_feature": None,
        "psi_threshold": threshold,
        "breach": False,
        "per_feature": {},
    }
    if not baseline or not live:
        return result
    summary = max_feature_psi(baseline, live)
    result["psi"] = summary["max_psi"]
    result["max_psi_feature"] = summary["max_feature"]
    result["per_feature"] = summary["per_feature"]
    if summary["max_psi"] >= threshold:
        result["breach"] = True
    return result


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
        "psi": None,
        "max_psi_feature": None,
        "drift": False,
        "paused": False,
    }
    psi_info = evaluate_psi_drift(symbol, interval, trading_style)
    result["psi"] = psi_info.get("psi")
    result["max_psi_feature"] = psi_info.get("max_psi_feature")
    result["psi_threshold"] = psi_info.get("psi_threshold")

    performance_breach = False
    if len(samples) >= max(20, window // 2):
        wins = sum(1 for s in samples if s["win"])
        win_rate = wins / len(samples)
        expectancy = sum(s["r"] for s in samples) / len(samples)
        result["win_rate"] = win_rate
        result["expectancy"] = expectancy
        if win_rate < profile.drift_min_win_rate or expectancy < profile.drift_min_expectancy:
            performance_breach = True

    psi_breach = bool(psi_info.get("breach"))
    if performance_breach or psi_breach:
        parts = []
        if performance_breach:
            parts.append(
                f"win_rate={result['win_rate']:.2f} expectancy={result['expectancy']:.3f}"
            )
        if psi_breach:
            parts.append(
                f"PSI={psi_info.get('psi'):.3f} on {psi_info.get('max_psi_feature')} "
                f"(threshold {psi_info.get('psi_threshold')})"
            )
        reason = f"Drift breach: {'; '.join(parts)}"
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
        _save_json_setting(RETRAIN_QUEUE_KEY, queue)
    return []
