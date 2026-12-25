"""Live win rate of the trained models, measured on trades they never saw.

Every setup made after a model's training data ended and whose SL/TP result is known is
scored by that model. The win rate counts the setups it would have accepted, next to the
win rate of all those setups: a useful model is clearly above that baseline. This also
measures models that are not in use yet.
"""
from __future__ import annotations

import json
import threading

from db.models import ModelVersion, PredictionReview, SignalOutcome
from db.session import SessionLocal
from ml.backtest_model import ACCEPT_THRESHOLD
from ml.feature_schema import numeric_features
from ml.model_registry import CHAMPION_STATUSES, load_bundle, normalize_status
from ml.predict_quality import predict_quality_many
from ml.scopes import BOTH, GOLD, SCOPE_LABEL, SCOPE_SYMBOL, default_model_name, scope_of_model
from utils.logger import get_logger

log = get_logger("services.model_live")

MAX_MODELS = 12
MAX_SETUPS = 1000   # newest per model
RECENT = 20
MIN_RELIABLE = 30   # fewer accepted trades than this is mostly luck

# model id -> {prediction id: P(win)}. Results are read fresh every time; only setups that
# were not scored yet need the model file, so polling stays cheap.
_scores: dict[int, dict[int, float]] = {}
_lock = threading.Lock()


def _models(db) -> list[ModelVersion]:
    """Every champion plus the newest model of each scope/timeframe/style."""
    rows = db.query(ModelVersion).order_by(ModelVersion.id.desc()).all()
    champions, newest, seen = [], [], set()
    for row in rows:
        key = (row.symbol, row.interval, row.trading_style)
        if row.is_active or row.status in CHAMPION_STATUSES:
            champions.append(row)
        elif key not in seen:
            newest.append(row)
        seen.add(key)
    return (champions + newest)[:MAX_MODELS]


def _setups(db, model: ModelVersion) -> list[tuple]:
    """(prediction id, won, R) of finished setups made after the training data, oldest first."""
    since = model.training_data_end or model.trained_at or model.created_at
    q = (
        db.query(PredictionReview.id, SignalOutcome.meta_label, SignalOutcome.r_multiple,
                 PredictionReview.risk_reward_planned)
        .join(SignalOutcome, SignalOutcome.prediction_id == PredictionReview.id)
        .filter(PredictionReview.interval == model.interval,
                PredictionReview.trading_style == model.trading_style,
                PredictionReview.predicted_at > since,
                SignalOutcome.meta_label.isnot(None))
    )
    scope = scope_of_model(model.symbol)
    if model.symbol == SCOPE_SYMBOL[scope] and scope != BOTH:
        gold = PredictionReview.symbol.like("XAU%")
        q = q.filter(gold if scope == GOLD else ~gold)
    elif scope != BOTH:
        q = q.filter(PredictionReview.symbol == model.symbol)
    rows = q.order_by(PredictionReview.predicted_at.desc(), PredictionReview.id.desc()).limit(MAX_SETUPS).all()
    out = []
    for pid, label, r_multiple, planned in reversed(rows):
        won = int(label) == 1
        r = float(r_multiple) if r_multiple is not None else (float(planned or 1.5) if won else -1.0)
        out.append((pid, won, r))
    return out


def _score_new(db, model: ModelVersion, ids: list[int]) -> bool:
    """Score setups this model has not scored yet. False when its file is unavailable."""
    known = _scores.setdefault(model.id, {})
    missing = [i for i in ids if i not in known]
    if not missing:
        return True
    bundle = load_bundle(model.id, symbol=model.symbol, interval=model.interval, model_path=model.path or None)
    if not bundle:
        return False
    features, scored = [], []
    for start in range(0, len(missing), 500):
        rows = db.query(PredictionReview.id, PredictionReview.features_json).filter(
            PredictionReview.id.in_(missing[start:start + 500])).all()
        for pid, raw in rows:
            try:
                data = json.loads(raw or "{}")
            except ValueError:
                continue
            meta = data.get("meta_features") if isinstance(data, dict) else None
            if isinstance(meta, dict) and len(numeric_features(meta)) >= 5:
                scored.append(pid)
                features.append(meta)
    known.update(zip(scored, predict_quality_many(bundle, features)))
    return True


def _win_rate(setups: list[tuple]) -> float | None:
    return sum(won for _, won, _ in setups) / len(setups) if setups else None


def _measure(db, model: ModelVersion) -> dict:
    setups = _setups(db, model)
    try:
        available = _score_new(db, model, [s[0] for s in setups])
    except Exception:
        log.exception("Could not score live setups with model %s", model.id)
        available = False
    known = _scores.get(model.id, {})
    setups = [s for s in setups if s[0] in known] if available else []
    accepted = [s for s in setups if known[s[0]] >= ACCEPT_THRESHOLD]
    try:
        metrics = json.loads(model.metrics_json or "{}")
    except ValueError:
        metrics = {}
    scope = scope_of_model(model.symbol)
    since = model.training_data_end or model.trained_at or model.created_at
    return {
        "id": model.id,
        "name": model.display_name or default_model_name(model.id, model.symbol),
        "scope": scope,
        "scope_label": SCOPE_LABEL[scope],
        "symbol": model.symbol,
        "interval": model.interval,
        "trading_style": model.trading_style,
        "is_champion": bool(model.is_active) or normalize_status(model.status) == "champion",
        "available": available,
        "since": since.isoformat() if since else None,
        "finished_setups": len(setups),
        "baseline_win_rate": _win_rate(setups),
        "accepted": len(accepted),
        "wins": sum(1 for s in accepted if s[1]),
        "losses": sum(1 for s in accepted if not s[1]),
        "win_rate": _win_rate(accepted),
        "recent_win_rate": _win_rate(accepted[-RECENT:]),
        "average_r": sum(s[2] for s in accepted) / len(accepted) if accepted else None,
        "reliable": len(accepted) >= MIN_RELIABLE,
        "test_win_rate": metrics.get("accepted_win_rate"),
        "test_accepted": metrics.get("accepted_signals"),
    }


def live_win_rates() -> dict:
    with _lock:
        db = SessionLocal()
        try:
            models = _models(db)
            for gone in set(_scores) - {m.id for m in models}:
                del _scores[gone]
            return {
                "models": [_measure(db, m) for m in models],
                "accept_threshold": ACCEPT_THRESHOLD,
                "recent": RECENT,
                "min_reliable": MIN_RELIABLE,
            }
        finally:
            db.close()
