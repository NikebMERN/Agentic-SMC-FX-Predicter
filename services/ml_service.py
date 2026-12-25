"""Champion meta-model lookup, prediction, promote, and rollback."""
from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import func, or_

from db.models import ModelVersion
from db.session import SessionLocal
from ml.model_registry import (
    CHAMPION_STATUSES,
    CHALLENGER_STATUSES,
    STATUS_CHALLENGER,
    STATUS_CHAMPION,
    STATUS_RETIRED,
    load_bundle,
    normalize_status,
    save_bundle,
)
from ml.predict_quality import predict_quality
from ml.scopes import (
    SCOPE_LABEL,
    default_model_name,
    model_label,
    scope_of_model,
    serving_symbols,
)
from schemas.meta_feature_schema import MetaFeatureSnapshot
from utils.logger import get_logger

log = get_logger("services.ml_service")


def get_active_model(
    symbol: str,
    interval: str,
    trading_style: str = "intraday",
) -> ModelVersion | None:
    """Champion stored under exactly this symbol (a pair, or FX / XAUUSD / ALL).
    For the model that scores a pair, use resolve_active_model."""
    db = SessionLocal()
    try:
        return (
            db.query(ModelVersion)
            .filter(
                ModelVersion.symbol == symbol.upper(),
                ModelVersion.interval == interval,
                ModelVersion.trading_style == trading_style,
                or_(
                    ModelVersion.status.in_(list(CHAMPION_STATUSES)),
                    ModelVersion.is_active.is_(True),
                ),
            )
            .order_by(
                func.coalesce(ModelVersion.promoted_at, datetime(1970, 1, 1)).desc(),
                ModelVersion.id.desc(),
            )
            .first()
        )
    finally:
        db.close()


def resolve_active_model(symbol: str, interval: str, trading_style: str = "intraday") -> ModelVersion | None:
    """The champion that scores this pair: its own, else its market's (currencies or
    gold), else the combined one."""
    for candidate in serving_symbols(symbol):
        row = get_active_model(candidate, interval, trading_style)
        if row:
            return row
    return None


def resolve_challenger_model(symbol: str, interval: str, trading_style: str = "intraday") -> ModelVersion | None:
    for candidate in serving_symbols(symbol):
        row = get_challenger_model(candidate, interval, trading_style)
        if row:
            return row
    return None


def get_challenger_model(
    symbol: str,
    interval: str,
    trading_style: str = "intraday",
) -> ModelVersion | None:
    db = SessionLocal()
    try:
        return (
            db.query(ModelVersion)
            .filter(
                ModelVersion.symbol == symbol.upper(),
                ModelVersion.interval == interval,
                ModelVersion.trading_style == trading_style,
                ModelVersion.status.in_(list(CHALLENGER_STATUSES)),
            )
            .order_by(ModelVersion.id.desc())
            .first()
        )
    finally:
        db.close()


def load_active_bundle(symbol: str, interval: str, trading_style: str = "intraday") -> dict | None:
    row = resolve_active_model(symbol, interval, trading_style)
    if not row:
        return None
    bundle = load_bundle(row.id, symbol=row.symbol, interval=row.interval, model_path=row.path or None)
    if bundle:
        bundle["version_id"] = row.id
        bundle["model_version"] = row
        bundle["status"] = normalize_status(row.status)
    return bundle


def predict_meta_quality(
    features: MetaFeatureSnapshot,
    symbol: str,
    interval: str,
    trading_style: str = "intraday",
) -> tuple[float | None, int | None]:
    try:
        bundle = load_active_bundle(symbol, interval, trading_style)
        if not bundle:
            return None, None
        prob = predict_quality(bundle, features)
        return prob, bundle.get("version_id")
    except Exception:
        log.exception("Meta quality lookup failed for %s/%s", symbol, interval)
        return None, None


def model_choice_for(user_id: int | None, symbol: str, interval: str, trading_style: str) -> tuple[str, int | None]:
    """("rules", None) | ("pinned", version_id) | ("latest", None) from the user's Settings."""
    if not user_id:
        return "latest", None
    try:
        from services.shared_profile import get_preferences
        prefs = get_preferences(user_id)
    except Exception:
        return "latest", None
    mode = prefs.get("model_mode") or "latest"
    if mode == "rules":
        return "rules", None
    if mode == "pinned":
        pins = prefs.get("model_pins") or {}
        for candidate in serving_symbols(symbol):
            vid = pins.get(f"{candidate}|{interval}|{trading_style}")
            if vid:
                return "pinned", int(vid)
    return "latest", None


def predict_with_version(
    version_id: int,
    features: MetaFeatureSnapshot,
    symbol: str,
    interval: str,
    trading_style: str = "intraday",
) -> tuple[float | None, int | None]:
    """Score with one specific model version (a user's pinned choice). (None, None) when it
    cannot score this pair/timeframe/style or its files are gone."""
    db = SessionLocal()
    try:
        row = db.query(ModelVersion).filter(ModelVersion.id == version_id).first()
    finally:
        db.close()
    if (not row or row.symbol not in serving_symbols(symbol)
            or (row.interval, row.trading_style) != (interval, trading_style)):
        return None, None
    try:
        bundle = load_bundle(row.id, symbol=row.symbol, interval=row.interval, model_path=row.path or None)
        if not bundle:
            return None, None
        prob = predict_quality(bundle, features)
        return (prob, row.id) if prob is not None else (None, None)
    except Exception:
        log.exception("Pinned model %s failed for %s/%s", version_id, symbol, interval)
        return None, None


def list_models_for_users() -> list[dict]:
    """Every trained model, grouped by pair/timeframe/style, newest first, for Settings."""
    db = SessionLocal()
    try:
        rows = db.query(ModelVersion).order_by(ModelVersion.id.desc()).all()
    finally:
        db.close()
    groups: dict[str, dict] = {}
    for r in rows:
        key = f"{r.symbol}|{r.interval}|{r.trading_style}"
        g = groups.setdefault(key, {"key": key, "symbol": r.symbol, "label": model_label(r.symbol), "interval": r.interval,
                                    "trading_style": r.trading_style, "versions": []})
        status = normalize_status(r.status)
        g["versions"].append({
            "id": r.id,
            "name": r.display_name or default_model_name(r.id, r.symbol),
            "model_type": r.model_type,
            "status": status,
            "is_champion": status in CHAMPION_STATUSES or bool(r.is_active),
            "trained_at": r.created_at.isoformat() if getattr(r, "created_at", None) else None,
            "training_records": r.training_record_count,
            "win_rate": r.win_rate,
            "walk_forward_score": r.walk_forward_score,
            "precision": r.precision,
        })
    return sorted(groups.values(), key=lambda g: g["key"])


def save_candidate_version(
    *,
    symbol: str,
    interval: str,
    trading_style: str,
    model_type: str,
    train_result: dict,
    metrics: dict,
    threshold_version_id: int | None = None,
    training_record_count: int = 0,
    training_data_start: datetime | None = None,
    training_data_end: datetime | None = None,
    status: str = STATUS_CHALLENGER,
    feature_baseline: dict | None = None,
    feature_baseline_by_symbol: dict | None = None,
) -> ModelVersion | None:
    status = normalize_status(status)
    if status == STATUS_CHAMPION:
        # New saves are always challengers unless explicitly promoted later
        status = STATUS_CHALLENGER
    db = SessionLocal()
    try:
        row = ModelVersion(
            symbol=symbol.upper(),
            interval=interval,
            trading_style=trading_style,
            model_type=model_type,
            path="",
            status=status,
            threshold_version_id=threshold_version_id,
            training_record_count=training_record_count,
            training_data_start=training_data_start,
            training_data_end=training_data_end,
            walk_forward_score=metrics.get("walk_forward_score"),
            precision=metrics.get("precision"),
            recall=metrics.get("recall"),
            f1=metrics.get("f1"),
            brier_score=metrics.get("brier_score"),
            log_loss=metrics.get("log_loss"),
            win_rate=metrics.get("win_rate"),
            val_accuracy=metrics.get("val_accuracy", 0),
            samples=metrics.get("samples", training_record_count),
            metrics_json=json.dumps(metrics),
            trained_at=datetime.utcnow(),
            is_active=False,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        row.display_name = default_model_name(row.id, row.symbol)

        paths = save_bundle(
            row.id,
            model=train_result["base_estimator"],
            calibrator=train_result["calibrator"],
            feature_names=train_result["feature_names"],
            metrics=metrics,
            symbol=symbol,
            interval=interval,
            train_window={
                "start": training_data_start.isoformat() if training_data_start else None,
                "end": training_data_end.isoformat() if training_data_end else None,
                "record_count": training_record_count,
            },
            extra_meta={
                "trading_style": trading_style,
                "model_type": model_type,
                "feature_schema_version": row.feature_schema_version,
                "rule_engine_version": row.rule_engine_version,
                "status": status,
                "feature_baseline": feature_baseline or {},
                "feature_baseline_by_symbol": feature_baseline_by_symbol or {},
            },
        )
        row.path = paths["model_path"]
        row.calibrator_path = paths.get("calibrator_path")
        # Persist git hash into metrics_json for admin/monitoring
        try:
            meta_path = paths.get("meta_path")
            if meta_path:
                with open(meta_path, encoding="utf-8") as fh:
                    meta = json.load(fh)
                metrics = {**metrics, "git_hash": meta.get("git_hash")}
                row.metrics_json = json.dumps(metrics)
        except Exception:
            pass
        db.commit()
        db.refresh(row)
        return row
    except Exception:
        log.exception("Failed to save candidate model")
        db.rollback()
        return None
    finally:
        db.close()


def promote_version(version_id: int) -> bool:
    """Atomic champion swap: previous champion → retired, candidate → champion."""
    db = SessionLocal()
    try:
        candidate = db.query(ModelVersion).filter(ModelVersion.id == version_id).first()
        if not candidate:
            return False
        active_rows = (
            db.query(ModelVersion)
            .filter(
                ModelVersion.symbol == candidate.symbol,
                ModelVersion.interval == candidate.interval,
                ModelVersion.trading_style == candidate.trading_style,
                or_(
                    ModelVersion.status.in_(list(CHAMPION_STATUSES)),
                    ModelVersion.is_active.is_(True),
                ),
            )
            .all()
        )
        previous_id = None
        for row in active_rows:
            if row.id == candidate.id:
                continue
            row.status = STATUS_RETIRED
            row.is_active = False
            previous_id = row.id
        candidate.status = STATUS_CHAMPION
        candidate.is_active = True
        candidate.promoted_at = datetime.utcnow()
        if previous_id:
            candidate.promoted_from_version_id = previous_id
        symbol = candidate.symbol
        interval = candidate.interval
        style = candidate.trading_style
        db.commit()
        log.info(
            "Promoted version %s to champion for %s/%s/%s (from %s)",
            version_id, symbol, interval, style, previous_id,
        )
        # Re-enable trading only after a passing promotion
        try:
            from services.drift_monitor import get_paused_pairs, unpause_pair
            unpause_pair(symbol, interval, style)
            for key in list(get_paused_pairs()):  # pairs a pooled model now scores
                pair, _, rest = key.partition("|")
                if rest == f"{interval}|{style}":
                    serving = resolve_active_model(pair, interval, style)
                    if serving and serving.id == version_id:
                        unpause_pair(pair, interval, style)
        except Exception:
            log.debug("Unpause after promote skipped", exc_info=True)
        return True
    except Exception:
        log.exception("Promote failed for version %s", version_id)
        db.rollback()
        return False
    finally:
        db.close()


def rollback_to_version(version_id: int) -> bool:
    """Restore a retired/prior version as champion."""
    db = SessionLocal()
    try:
        target = db.query(ModelVersion).filter(ModelVersion.id == version_id).first()
        if not target:
            return False
    finally:
        db.close()
    return promote_version(version_id)


def retire_version(version_id: int, reason: str | None = None) -> bool:
    db = SessionLocal()
    try:
        row = db.query(ModelVersion).filter(ModelVersion.id == version_id).first()
        if not row:
            return False
        row.status = STATUS_RETIRED
        row.is_active = False
        if reason:
            try:
                metrics = json.loads(row.metrics_json or "{}")
            except json.JSONDecodeError:
                metrics = {}
            metrics["retire_reason"] = reason
            row.metrics_json = json.dumps(metrics)
        db.commit()
        return True
    except Exception:
        db.rollback()
        return False
    finally:
        db.close()


def list_model_versions(
    symbol: str | None = None,
    interval: str | None = None,
    limit: int = 50,
) -> list[dict]:
    db = SessionLocal()
    try:
        q = db.query(ModelVersion).order_by(ModelVersion.created_at.desc())
        if symbol:
            q = q.filter(ModelVersion.symbol == symbol.upper())
        if interval:
            q = q.filter(ModelVersion.interval == interval)
        rows = q.limit(limit).all()
        return [_serialize_version(r) for r in rows]
    finally:
        db.close()


def _serialize_version(row: ModelVersion) -> dict:
    try:
        metrics = json.loads(row.metrics_json) if row.metrics_json else {}
    except (json.JSONDecodeError, TypeError):
        metrics = {}
    status = normalize_status(row.status)
    return {
        "id": row.id,
        "name": row.display_name or default_model_name(row.id, row.symbol),
        "symbol": row.symbol,
        "scope": scope_of_model(row.symbol),
        "scope_label": SCOPE_LABEL[scope_of_model(row.symbol)],
        "market_label": model_label(row.symbol),
        "interval": row.interval,
        "trading_style": row.trading_style,
        "model_type": row.model_type,
        "status": status,
        "status_raw": row.status,
        "is_active": row.is_active or status == STATUS_CHAMPION,
        "is_champion": status == STATUS_CHAMPION,
        "walk_forward_score": row.walk_forward_score,
        "precision": row.precision,
        "recall": row.recall,
        "f1": row.f1,
        "brier_score": row.brier_score,
        "win_rate": row.win_rate,
        "samples": row.samples,
        "val_accuracy": row.val_accuracy,
        "promoted_from_version_id": row.promoted_from_version_id,
        "promoted_at": row.promoted_at.isoformat() if row.promoted_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "path": row.path,
        "metrics": metrics,
        "git_hash": metrics.get("git_hash"),
    }
