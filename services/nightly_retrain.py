"""Nightly meta-model retraining with Redis distributed lock."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime

import pandas as pd

from db.models import BacktestRun, TrainingRecord, TrainingRun
from db.session import SessionLocal
from ml.backtest_model import run_walk_forward_backtest
from ml.promotion_gate import evaluate_promotion
from ml.recency import calculate_sample_weight
from ml.train_model import available_model_types
from services.ml_service import (
    get_active_model,
    promote_version,
    retire_version,
    save_candidate_version,
)
from services.pair_performance import aggregate_pair_performance
from utils import settings
from utils.config import SUPPORTED_PAIRS
from utils.logger import get_logger

log = get_logger("services.nightly_retrain")

LOCK_KEY = "smc:nightly_retrain"
LOCK_TTL = 3600


def _redis_client():
    try:
        import redis
        url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
        return redis.from_url(url, decode_responses=True)
    except Exception:
        return None


def acquire_lock() -> bool:
    client = _redis_client()
    if not client:
        return True  # no redis — single-process fallback
    try:
        return bool(client.set(LOCK_KEY, "1", nx=True, ex=LOCK_TTL))
    except Exception as exc:
        log.warning("Redis lock unavailable: %s", exc)
        return True


def release_lock():
    client = _redis_client()
    if client:
        try:
            client.delete(LOCK_KEY)
        except Exception:
            pass


def _load_training_records() -> list[dict]:
    db = SessionLocal()
    try:
        rows = (
            db.query(TrainingRecord)
            .filter(
                TrainingRecord.admin_status == "APPROVED",
                TrainingRecord.dataset_tier.in_(("APPROVED", "GOLD")),
                TrainingRecord.suspicious.is_(False),
                TrainingRecord.validation_score >= 0.75,
            )
            .order_by(TrainingRecord.created_at.asc())
            .all()
        )
        records = []
        for row in rows:
            review = row.prediction
            if not review:
                continue
            try:
                feats = json.loads(row.features_json or "{}")
            except json.JSONDecodeError:
                continue
            # Prefer triple-barrier meta_label from SignalOutcome when present
            outcome = getattr(review, "signal_outcome", None)
            label = None
            if outcome is not None and outcome.meta_label is not None:
                label = int(outcome.meta_label)
            else:
                label_raw = row.final_label
                action = (review.predicted_action or "").upper()
                if label_raw in ("win", "correct", "1", 1):
                    label = 1
                elif label_raw in ("loss", "wrong", "0", 0):
                    label = 0
                elif label_raw == "up" and action in ("BUY", "BUY_BIAS"):
                    label = 1
                elif label_raw == "down" and action in ("SELL", "SELL_BIAS"):
                    label = 1
                elif label_raw in ("up", "down"):
                    label = 0
            if label is None:
                continue
            # Shadow setups train at reduced weight
            is_shadow = bool(getattr(review, "is_shadow", False))
            meta = feats.get("meta_features") or feats
            if isinstance(meta, dict) and len(meta) >= 8:
                feature_dict = {k: v for k, v in meta.items() if k not in ("schema_version", "symbol")}
            else:
                feature_dict = {k: v for k, v in feats.items() if isinstance(v, (int, float, bool))}
            if len(feature_dict) < 5:
                continue
            base_weight = calculate_sample_weight(row.created_at or datetime.utcnow())
            if is_shadow:
                base_weight *= 0.35
            rr = float(review.risk_reward_planned or feats.get("risk_reward_planned") or 1.5)
            if outcome is not None and outcome.r_multiple is not None:
                # Use realized |R| as RR proxy for expectancy when available
                if outcome.meta_label == 1 and outcome.r_multiple > 0:
                    rr = float(outcome.r_multiple)
            records.append({
                "symbol": review.symbol,
                "interval": review.interval or "60min",
                "trading_style": feats.get("trading_style", "intraday"),
                "date": row.created_at or datetime.utcnow(),
                "features": feature_dict,
                "label": label,
                "weight": base_weight,
                "risk_reward": rr,
                "is_shadow": is_shadow,
            })
        return records
    finally:
        db.close()


def _group_records(records: list[dict]) -> dict[tuple, list[dict]]:
    groups: dict[tuple, list] = {}
    for rec in records:
        key = (rec["symbol"], rec["interval"], rec["trading_style"])
        groups.setdefault(key, []).append(rec)
    return groups


def run_retrain(*, run_type: str = "NIGHTLY", pairs: list[str] | None = None) -> dict:
    if not acquire_lock():
        return {"status": "SKIPPED", "reason": "lock_held"}

    db = SessionLocal()
    run = TrainingRun(run_type=run_type, status="RUNNING", started_at=datetime.utcnow())
    db.add(run)
    db.commit()
    db.refresh(run)
    run_id = run.id
    db.close()

    models_created = 0
    models_promoted = 0
    pairs_processed = 0
    errors: list[str] = []

    try:
        records = _load_training_records()
        markets = {record["symbol"] for record in records}
        strategies = {record["trading_style"] for record in records}
        if len(records) < 100 or len(markets) < 2 or len(strategies) < 2:
            reason = (
                f"training diversity insufficient: samples={len(records)}, "
                f"markets={len(markets)}, strategies={len(strategies)}"
            )
            _finalize_run(run_id, "SKIPPED", 0, 0, 0, [reason])
            return {"run_id": run_id, "status": "SKIPPED", "reason": reason}
        from services.dataset_service import create_dataset_version
        dataset_version = create_dataset_version("APPROVED")
        groups = _group_records(records)
        target_pairs = pairs or list(settings.get_supported_pairs() or SUPPORTED_PAIRS)

        try:
            from config.trade_profile import get_profile
            entry_tf = get_profile("intraday").primary_entry_tf()
        except Exception:
            entry_tf = "5min"
        intervals = ("60min", "30min", "15min", "5min")
        if entry_tf not in intervals:
            intervals = intervals + (entry_tf,)

        for symbol in target_pairs:
            for interval in intervals:
                for style in ("intraday", "scalping", "swing"):
                    key = (symbol.upper(), interval, style)
                    group = groups.get(key, [])
                    if len(group) < 30:
                        continue

                    pairs_processed += 1
                    try:
                        result = _train_pair_group(
                            key, group,
                            dataset_version_id=dataset_version.id,
                            run_type=run_type,
                        )
                        if result:
                            models_created += 1
                            if result.get("promoted"):
                                models_promoted += 1
                    except Exception as exc:
                        log.exception("Retrain failed for %s", key)
                        errors.append(f"{key}: {exc}")

        # Drift scan after training
        try:
            from services.drift_monitor import evaluate_all_active_pairs
            evaluate_all_active_pairs()
        except Exception as exc:
            log.warning("Drift monitor pass failed: %s", exc)

        status = "COMPLETED" if not errors else "COMPLETED_WITH_ERRORS"
        _finalize_run(run_id, status, pairs_processed, models_created, models_promoted, errors)
        return {
            "run_id": run_id,
            "status": status,
            "pairs_processed": pairs_processed,
            "models_created": models_created,
            "models_promoted": models_promoted,
            "errors": errors,
        }
    except Exception as exc:
        log.exception("Nightly retrain failed")
        _finalize_run(run_id, "FAILED", pairs_processed, models_created, models_promoted, [str(exc)])
        return {"run_id": run_id, "status": "FAILED", "error": str(exc)}
    finally:
        release_lock()


def _train_pair_group(
    key: tuple,
    group: list[dict],
    *,
    dataset_version_id: int | None = None,
    run_type: str = "NIGHTLY",
) -> dict | None:
    symbol, interval, style = key

    # Run purged/embargoed walk-forward per model type; ship the OOS-validated
    # fold artifact only — never a second full-dataset refit after WF.
    best_type = "RANDOM_FOREST"
    best_wf: dict | None = None
    for model_type in available_model_types():
        wf = run_walk_forward_backtest(group, model_type=model_type)
        if not wf.get("validated_artifact"):
            continue
        if best_wf is None or float(wf.get("f1") or 0) > float(best_wf.get("f1") or 0):
            best_wf = wf
            best_type = model_type

    if not best_wf or not best_wf.get("validated_artifact"):
        return None

    best_result = best_wf["validated_artifact"]
    metrics = {
        **best_result.get("metrics", {}),
        **{k: v for k, v in best_wf.items() if k not in ("window_metrics", "validated_artifact")},
        "artifact_source": "oos_validated_fold",
        "model_type": best_type,
    }
    # Feature baseline for PSI drift vs live meta features
    feature_baseline: dict[str, list[float]] = {}
    for rec in group:
        for key, val in (rec.get("features") or {}).items():
            if isinstance(val, (int, float)):
                feature_baseline.setdefault(key, []).append(float(val))
    version = save_candidate_version(
        symbol=symbol,
        interval=interval,
        trading_style=style,
        model_type=best_type,
        train_result=best_result,
        metrics=metrics,
        training_record_count=len(group),
        training_data_start=group[0]["date"],
        training_data_end=group[-1]["date"],
        feature_baseline=feature_baseline,
    )
    if not version:
        return None

    db = SessionLocal()
    try:
        db.add(BacktestRun(
            model_version_id=version.id,
            symbol=symbol,
            interval=interval,
            trading_style=style,
            walk_forward_windows=best_wf.get("windows", 0),
            total_signals=best_wf.get("total_signals", 0),
            accepted_signals=best_wf.get("accepted_signals", 0),
            rejected_signals=best_wf.get("rejected_signals", 0),
            win_rate=best_wf.get("win_rate"),
            precision=best_wf.get("precision"),
            recall=best_wf.get("recall"),
            f1=best_wf.get("f1"),
            brier_score=best_wf.get("brier_score"),
            passed_promotion_gate=False,
        ))
        db.commit()
    finally:
        db.close()

    active = get_active_model(symbol, interval, style)
    active_metrics = None
    if active and active.metrics_json:
        try:
            active_metrics = json.loads(active.metrics_json)
        except json.JSONDecodeError:
            pass

    # Intraday / weekly full runs may auto-promote when OOS expectancy/PF/DD beat champion
    allow_auto = style == "intraday" or run_type in ("WEEKLY", "DRIFT", "MANUAL")
    promo = evaluate_promotion(metrics, active_metrics, allow_auto_promote=allow_auto)
    from db.models import ShadowEvaluation
    db = SessionLocal()
    try:
        db.add(ShadowEvaluation(
            active_model_version_id=active.id if active else None,
            candidate_model_version_id=version.id,
            dataset_version_id=dataset_version_id,
            active_metrics_json=json.dumps(active_metrics or {}),
            candidate_metrics_json=json.dumps(metrics),
            statistically_better=bool(promo["passed"]),
            reasons_json=json.dumps(promo["reasons"]),
        ))
        db.commit()
    finally:
        db.close()
    promoted = False
    if promo["passed"]:
        promoted = promote_version(version.id)
        db = SessionLocal()
        try:
            bt = db.query(BacktestRun).filter(BacktestRun.model_version_id == version.id).first()
            if bt:
                bt.passed_promotion_gate = True
                db.commit()
        finally:
            db.close()
    else:
        # Failed gate → retire/discard challenger and keep reasons on ShadowEvaluation
        retire_version(version.id, reason="; ".join(promo.get("reasons") or ["gate_failed"]))

    aggregate_pair_performance(symbol, interval, style, version.id if promoted else None)
    return {"version_id": version.id, "promoted": promoted, "promotion": promo}


def _finalize_run(run_id, status, pairs_processed, models_created, models_promoted, errors):
    # Recalibrate confidence formula when outcome log is rich enough
    try:
        from core.confidence.retrain import recalibrate_confidence
        cal = recalibrate_confidence()
        log.info("Confidence recalibration: %s", cal)
    except Exception as exc:
        log.debug("confidence recalibration skipped: %s", exc)

    db = SessionLocal()
    try:
        run = db.query(TrainingRun).filter(TrainingRun.id == run_id).first()
        if run:
            run.status = status
            run.completed_at = datetime.utcnow()
            run.pairs_processed = pairs_processed
            run.models_created = models_created
            run.models_promoted = models_promoted
            run.error_message = "\n".join(errors[:20]) if errors else None
            run.metadata_json = json.dumps({"errors": errors})
            db.commit()
    finally:
        db.close()


def list_training_runs(limit: int = 30) -> list[dict]:
    db = SessionLocal()
    try:
        rows = db.query(TrainingRun).order_by(TrainingRun.created_at.desc()).limit(limit).all()
        return [
            {
                "id": r.id,
                "run_type": r.run_type,
                "status": r.status,
                "started_at": r.started_at.isoformat() if r.started_at else None,
                "completed_at": r.completed_at.isoformat() if r.completed_at else None,
                "pairs_processed": r.pairs_processed,
                "models_created": r.models_created,
                "models_promoted": r.models_promoted,
                "error_message": r.error_message,
            }
            for r in rows
        ]
    finally:
        db.close()
