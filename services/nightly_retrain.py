"""Meta-model retraining with Redis distributed lock."""
from __future__ import annotations

import json
import os
import threading
from collections import Counter
from datetime import datetime, timedelta


from db.models import BacktestRun, PredictionReview, TrainingRecord, TrainingRun
from db.session import SessionLocal
from ml.backtest_model import run_walk_forward_backtest
from ml.model_registry import load_bundle
from ml.promotion_gate import evaluate_promotion
from ml.recency import calculate_sample_weight
from ml.train_model import available_model_types
from ml.scopes import (
    BOTH,
    MIN_BOTH_SIDE_RECORDS,
    SCOPE_LABEL,
    SCOPE_SYMBOL,
    SCOPES,
    market_of,
    scope_of_model,
    scopes_for_pairs,
)
from services.ml_service import (
    get_active_model,
    promote_version,
    retire_version,
    save_candidate_version,
)
from services.pair_performance import aggregate_pair_performance
from utils import settings
from utils.logger import get_logger

log = get_logger("services.nightly_retrain")

LOCK_KEY = "smc:nightly_retrain"
# ml.train_model.MIN_SAMPLES and the walk-forward test-window minimum
from ml.train_model import MIN_SAMPLES as TRAIN_WINDOW_MIN_RECORDS  # noqa: E402
TEST_WINDOW_MIN_RECORDS = 3
LOCK_TTL = 3600
# Minimums a retrain needs (settings key -> default)
DEFAULT_REQUIREMENTS = {
    "ml_min_training_records": 100,
    "ml_min_training_markets": 2,
    "ml_min_training_styles": 1,
    "ml_min_group_records": TRAIN_WINDOW_MIN_RECORDS,
    "walk_forward_train_days": 45,
    "walk_forward_test_days": 7,
}


# One retrain at a time in this process (the single-service deploy has no Redis);
# with REDIS_URL set, the Redis lock also covers other processes.
_PROCESS_LOCK = threading.Lock()


def _redis_client():
    url = os.getenv("REDIS_URL", "").strip()
    if not url:
        return None
    try:
        import redis
        return redis.from_url(url, decode_responses=True)
    except Exception:
        return None


def acquire_lock() -> bool:
    if not _PROCESS_LOCK.acquire(blocking=False):
        return False
    client = _redis_client()
    if not client:
        return True
    try:
        if client.set(LOCK_KEY, "1", nx=True, ex=LOCK_TTL):
            return True
        _PROCESS_LOCK.release()  # another process is training
        return False
    except Exception as exc:
        log.warning("Redis lock unavailable, using the in-process lock only: %s", exc)
        return True


def release_lock():
    client = _redis_client()
    if client:
        try:
            client.delete(LOCK_KEY)
        except Exception:
            pass
    if _PROCESS_LOCK.locked():
        try:
            _PROCESS_LOCK.release()
        except RuntimeError:
            pass


def _int_setting(key: str, default: int) -> int:
    try:
        return max(1, int(float(settings.get(key, str(default)) or default)))
    except (TypeError, ValueError):
        return default


def training_requirements() -> dict:
    """What a retrain needs before it trains anything (admin-tunable settings)."""
    from ml.promotion_gate import get_promotion_gate
    from ml.walk_forward import MIN_HISTORY_DAYS, walk_forward_params

    train_days, test_days, _step, _embargo = walk_forward_params()
    gate = get_promotion_gate()
    return {
        # whole approved dataset
        "min_total_records": _int_setting("ml_min_training_records", DEFAULT_REQUIREMENTS["ml_min_training_records"]),
        "min_markets": _int_setting("ml_min_training_markets", DEFAULT_REQUIREMENTS["ml_min_training_markets"]),
        "min_styles": _int_setting("ml_min_training_styles", DEFAULT_REQUIREMENTS["ml_min_training_styles"]),
        # one model = one scope (currencies, gold, both) + timeframe + trading style
        "min_group_records": _int_setting("ml_min_group_records", DEFAULT_REQUIREMENTS["ml_min_group_records"]),
        # walk-forward: one training window must hold this many, the test window after it 3+
        "min_train_window_records": TRAIN_WINDOW_MIN_RECORDS,
        "min_test_window_records": TEST_WINDOW_MIN_RECORDS,
        "min_group_span_days": MIN_HISTORY_DAYS,
        "min_both_side_records": MIN_BOTH_SIDE_RECORDS,
        "walk_forward_train_days": train_days,
        "walk_forward_test_days": test_days,
        # auto-promotion to champion (gate)
        "min_promotion_samples": int(gate.get("min_samples", 50)),
        "min_validation_score": 0.75,
    }


def _load_training_records() -> list[dict]:
    db = SessionLocal()
    try:
        from sqlalchemy.orm import joinedload
        from ml.feature_schema import training_features
        from services.training_collector import REASON_SIGNAL
        from services.training_service import training_eligible_filters
        rows = (
            db.query(TrainingRecord)
            # one query: a query per record is very slow on a remote database
            .options(joinedload(TrainingRecord.prediction).joinedload(PredictionReview.signal_outcome))
            .filter(*training_eligible_filters())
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
            # Shadow setups train at reduced weight, except the collector's accepted
            # signals: those passed every rule, they were just not made for a user.
            is_shadow = bool(getattr(review, "is_shadow", False))
            meta = feats.get("meta_features") or feats
            if isinstance(meta, dict) and len(meta) >= 8:
                feature_dict = training_features(meta)
            else:
                feature_dict = training_features(feats)
            if len(feature_dict) < 5:
                continue
            base_weight = calculate_sample_weight(row.created_at or datetime.utcnow())
            if is_shadow and review.shadow_reason != REASON_SIGNAL:
                base_weight *= 0.35
            rr = float(review.risk_reward_planned or feats.get("risk_reward_planned") or 1.5)
            planned_rr = rr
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
                "planned_rr": planned_rr,
                "is_shadow": is_shadow,
            })
        return records
    finally:
        db.close()


def _group_records(records: list[dict]) -> dict[tuple, list[dict]]:
    """One group per model. Every record counts for its own market and for "both"."""
    groups: dict[tuple, list] = {}
    for rec in records:
        for scope in (market_of(rec["symbol"]), BOTH):
            key = (SCOPE_SYMBOL[scope], rec["interval"], rec["trading_style"])
            groups.setdefault(key, []).append(rec)
    # "both" with one side only would be a copy of that side's model
    return {k: g for k, g in groups.items()
            if k[0] != SCOPE_SYMBOL[BOTH] or len({market_of(r["symbol"]) for r in g}) == 2}


def _group_name(symbol: str, interval: str, style: str) -> str:
    return f"{SCOPE_LABEL[scope_of_model(symbol)]} {interval} {style}"


def _best_window(dates: list) -> tuple[int, int, bool]:
    """The walk-forward window with the most records: (train, test, short history).
    (0, 0, False) when no window has enough."""
    from ml.walk_forward import count_records, windows_for_dates

    windows, short = windows_for_dates(
        dates, min_train=TRAIN_WINDOW_MIN_RECORDS, min_test=TEST_WINDOW_MIN_RECORDS)
    train, test = max((count_records(w, dates) for w in windows), default=(0, 0))
    return train, test, short


def _group_progress(groups: dict[tuple, list[dict]], req: dict) -> list[dict]:
    out = []
    recent = datetime.utcnow() - timedelta(days=14)
    need = max(req["min_group_records"], req["min_train_window_records"] + req["min_test_window_records"])
    for (symbol, interval, style), recs in groups.items():
        dates = [r["date"] for r in recs]
        span = (max(dates) - min(dates)).total_seconds() / 86400 if dates else 0.0
        best_train, best_test, short = _best_window(dates)
        scope = scope_of_model(symbol)
        pairs = Counter(r["symbol"] for r in recs)
        wins = sum(1 for r in recs if r["label"] == 1)
        missing = []
        if len(recs) < need:
            missing.append(f"{len(recs)} of {need} approved records")
        if span < req["min_group_span_days"]:
            missing.append(f"{span:.1f} of {req['min_group_span_days']} days of data")
        if scope == BOTH:
            sides = Counter(market_of(r["symbol"]) for r in recs)
            for side, count in sides.items():
                if count < req["min_both_side_records"]:
                    missing.append(f"{count} of {req['min_both_side_records']} records from {SCOPE_LABEL[side]}")
        if len(recs) >= need and wins in (0, len(recs)):
            missing.append("both winning and losing records")
        if not missing and not best_train:
            missing.append("enough records close enough together in time")
        out.append({
            "symbol": symbol, "interval": interval, "trading_style": style,
            "scope": scope, "scope_label": SCOPE_LABEL[scope],
            "pairs": dict(pairs.most_common()),
            "records": len(recs),
            "recent_records": sum(1 for d in dates if d >= recent),
            "span_days": round(span, 1),
            "first": min(dates).isoformat() if dates else None,
            "last": max(dates).isoformat() if dates else None,
            "wins": wins,
            "best_train_window_records": best_train,
            "best_test_window_records": best_test,
            "short_history": short,
            "missing": missing,
            # exactly what walk-forward needs, so "ready" means a retrain will train it
            "ready": not missing,
            "promotable": len(recs) >= req["min_promotion_samples"],
        })
    out.sort(key=lambda g: (-g["records"], g["symbol"]))
    return out


def _dataset_blockers(records: list[dict], groups: list[dict], req: dict) -> list[str]:
    markets = {r["symbol"] for r in records}
    styles = {r["trading_style"] for r in records}
    blockers = []
    if len(records) < req["min_total_records"]:
        blockers.append(f"{len(records)} of {req['min_total_records']} approved records")
    if len(markets) < req["min_markets"]:
        blockers.append(f"{len(markets)} of {req['min_markets']} markets")
    if len(styles) < req["min_styles"]:
        blockers.append(f"{len(styles)} of {req['min_styles']} trading styles")
    if not any(g["ready"] for g in groups):
        if groups:
            best = groups[0]
            blockers.append(
                f"no model has enough data yet (closest: "
                f"{_group_name(best['symbol'], best['interval'], best['trading_style'])}, "
                f"which has {', '.join(best['missing'])})")
        else:
            blockers.append("no approved records with usable features yet")
    return blockers


def _training_policy() -> dict:
    """The Thresholds -> training switches that decide whether records need an admin."""
    try:
        from services.threshold_service import resolve_thresholds_model
        cfg = resolve_thresholds_model("EURUSD", "5min", "intraday").training
        return {
            "auto_approve_clean_records": bool(cfg.auto_approve_clean_records),
            "admin_approval_required_for_training": bool(cfg.admin_approval_required_for_training),
        }
    except Exception:
        return {"auto_approve_clean_records": False, "admin_approval_required_for_training": True}


def training_readiness() -> dict:
    """How far the approved dataset is from a retrain that can train a model."""
    from sqlalchemy import func

    req = training_requirements()
    records = _load_training_records()
    groups = _group_progress(_group_records(records), req)
    blockers = _dataset_blockers(records, groups, req)

    db = SessionLocal()
    try:
        total = db.query(func.count(TrainingRecord.id)).scalar() or 0
        by_status = dict(
            db.query(TrainingRecord.admin_status, func.count(TrainingRecord.id))
            .group_by(TrainingRecord.admin_status).all()
        )
        by_tier = dict(
            db.query(TrainingRecord.dataset_tier, func.count(TrainingRecord.id))
            .group_by(TrainingRecord.dataset_tier).all()
        )
        suspicious = db.query(func.count(TrainingRecord.id)).filter(TrainingRecord.suspicious.is_(True)).scalar() or 0
        approvable = db.query(func.count(TrainingRecord.id)).filter(
            TrainingRecord.admin_status.in_(("PENDING_REVIEW", "NEEDS_MORE_DATA")),
            TrainingRecord.dataset_tier.in_(("APPROVED", "GOLD")),
            TrainingRecord.suspicious.is_(False),
            TrainingRecord.conflict.is_(False),
            TrainingRecord.admin_locked.is_(False),
            TrainingRecord.validation_score >= req["min_validation_score"],
        ).scalar() or 0
        low_score = db.query(func.count(TrainingRecord.id)).filter(
            TrainingRecord.admin_locked.is_(False),
            (TrainingRecord.validation_score < req["min_validation_score"]) | TrainingRecord.validation_score.is_(None),
        ).scalar() or 0
    finally:
        db.close()

    return {
        "requirements": req,
        "eligible_records": len(records),
        "markets": sorted({r["symbol"] for r in records}),
        "trading_styles": sorted({r["trading_style"] for r in records}),
        "groups": groups,
        "groups_ready": sum(1 for g in groups if g["ready"]),
        "can_train": not blockers,
        "blockers": blockers,
        "funnel": {
            "total_records": total,
            "by_admin_status": by_status,
            "by_dataset_tier": by_tier,
            "suspicious": suspicious,
            "below_validation_score": low_score,
            "clean_awaiting_approval": approvable,
        },
        "policy": _training_policy(),
        "running": _PROCESS_LOCK.locked(),
    }


def _create_run(run_type: str) -> int:
    db = SessionLocal()
    try:
        run = TrainingRun(run_type=run_type, status="RUNNING", started_at=datetime.utcnow())
        db.add(run)
        db.commit()
        db.refresh(run)
        return run.id
    finally:
        db.close()


def expire_stale_runs() -> int:
    """A RUNNING row from a process that restarted mid-run would stay RUNNING forever."""
    cutoff = datetime.utcnow() - timedelta(seconds=LOCK_TTL * 2)
    db = SessionLocal()
    try:
        rows = db.query(TrainingRun).filter(
            TrainingRun.status == "RUNNING", TrainingRun.started_at < cutoff,
        ).all()
        for row in rows:
            row.status = "FAILED"
            row.completed_at = datetime.utcnow()
            row.error_message = "Interrupted (the server restarted during the run)"
        db.commit()
        return len(rows)
    except Exception:
        db.rollback()
        return 0
    finally:
        db.close()


def run_retrain(*, run_type: str = "NIGHTLY", pairs: list[str] | None = None,
                scopes: list[str] | None = None) -> dict:
    """Run a retrain now, in this thread (training autopilot, drift monitor)."""
    if not acquire_lock():
        return {"status": "SKIPPED", "reason": "Another retrain is already running"}
    try:
        run_id = _create_run(run_type)
        return _execute_run(run_id, run_type=run_type, pairs=pairs, scopes=scopes)
    finally:
        release_lock()


def start_retrain(
    *,
    run_type: str = "MANUAL",
    pairs: list[str] | None = None,
    scopes: list[str] | None = None,
    on_complete=None,
) -> dict:
    """Start a retrain in a background thread and return at once (admin buttons).

    A retrain can take minutes; running it inside the request would hit the
    gunicorn timeout. Poll list_training_runs()/get_training_run(run_id).
    scopes limits it to currency, gold and/or both; pairs to the scopes that learn from them.
    on_complete(result) runs in the worker thread after the run.
    """
    expire_stale_runs()
    if not acquire_lock():
        return {"status": "BUSY", "reason": "Another retrain is already running"}
    try:
        run_id = _create_run(run_type)
    except Exception:
        release_lock()
        raise

    def worker():
        result = {"run_id": run_id, "status": "FAILED"}
        try:
            result = _execute_run(run_id, run_type=run_type, pairs=pairs, scopes=scopes)
        except Exception as exc:  # _execute_run already records failures
            log.exception("Background retrain %s crashed", run_id)
            result = {"run_id": run_id, "status": "FAILED", "error": str(exc)}
        finally:
            release_lock()
        if on_complete:
            try:
                on_complete(result)
            except Exception:
                log.exception("Retrain completion callback failed for run %s", run_id)

    threading.Thread(target=worker, daemon=True, name=f"retrain-{run_id}").start()
    return {"run_id": run_id, "status": "RUNNING"}


def _execute_run(run_id: int, *, run_type: str, pairs: list[str] | None,
                 scopes: list[str] | None = None) -> dict:
    models_created = 0
    models_promoted = 0
    pairs_processed = 0
    errors: list[str] = []
    notes: list[str] = []

    try:
        req = training_requirements()
        records = _load_training_records()
        groups = _group_records(records)
        progress = _group_progress(groups, req)
        blockers = _dataset_blockers(records, progress, req)
        if blockers:
            reason = "Not enough training data: " + "; ".join(blockers)
            _finalize_run(run_id, "SKIPPED", 0, 0, 0, [reason])
            return {"run_id": run_id, "status": "SKIPPED", "reason": reason, "blockers": blockers}
        wanted = set(scopes) if scopes else scopes_for_pairs(pairs) if pairs else set(SCOPES)
        chosen = [g for g in progress if g["scope"] in wanted]
        waiting = [f"{_group_name(g['symbol'], g['interval'], g['trading_style'])}: not trained yet, has "
                   + ", ".join(g["missing"]) for g in chosen if not g["ready"]]
        ready_keys = [(g["symbol"], g["interval"], g["trading_style"]) for g in chosen if g["ready"]]
        if not ready_keys:
            reason = "Not enough training data for " + (
                "this choice: " + "; ".join(waiting) if waiting
                else " or ".join(SCOPE_LABEL[x] for x in SCOPES if x in wanted) + ": no approved records")
            _finalize_run(run_id, "SKIPPED", 0, 0, 0, [reason])
            return {"run_id": run_id, "status": "SKIPPED", "reason": reason}
        notes.extend(waiting)
        from services.dataset_service import create_dataset_version
        dataset_version = create_dataset_version("APPROVED")
        for key in ready_keys:
            group = groups[key]
            name = _group_name(*key)
            pairs_processed += 1
            try:
                result = _train_pair_group(
                    key, group,
                    dataset_version_id=dataset_version.id,
                    run_type=run_type,
                )
                if result and result.get("model_type_errors"):
                    notes.append(f"{name}: " + "; ".join(result["model_type_errors"]))
                if result and result.get("version_id"):
                    models_created += 1
                    if result.get("promoted"):
                        models_promoted += 1
                    else:
                        notes.append(
                            f"{name}: model #{result['version_id']} was trained but is not used, because it did not pass the test ("
                            + "; ".join((result.get("promotion") or {}).get("reasons") or ["gate failed"])
                            + ")"
                        )
                elif result and result.get("skipped"):
                    notes.append(f"{name}: {result['skipped']}")
            except Exception as exc:
                log.exception("Retrain failed for %s", key)
                errors.append(f"{name}: {exc}")

        # Drift scan after training
        try:
            from services.drift_monitor import evaluate_all_active_pairs
            evaluate_all_active_pairs()
        except Exception as exc:
            log.warning("Drift monitor pass failed: %s", exc)

        status = "COMPLETED" if not errors else "COMPLETED_WITH_ERRORS"
        _finalize_run(run_id, status, pairs_processed, models_created, models_promoted, errors, notes)
        if not pairs and not scopes:  # a partial retrain leaves the other new records untrained
            from services.training_autopilot import mark_trained
            mark_trained(len(records))
        return {
            "run_id": run_id,
            "status": status,
            "pairs_processed": pairs_processed,
            "models_created": models_created,
            "models_promoted": models_promoted,
            "errors": errors,
            "notes": notes,
        }
    except Exception as exc:
        log.exception("Retrain run %s failed", run_id)
        _finalize_run(run_id, "FAILED", pairs_processed, models_created, models_promoted, [str(exc)], notes)
        return {"run_id": run_id, "status": "FAILED", "error": str(exc)}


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
    type_errors: list[str] = []
    for model_type in available_model_types():
        try:
            wf = run_walk_forward_backtest(group, model_type=model_type)
        except Exception as exc:
            # One broken model type (e.g. an xgboost/scikit-learn version mismatch)
            # must not throw away the other types' results for this group.
            log.warning("Walk-forward with %s failed for %s: %s", model_type, key, exc)
            type_errors.append(f"{model_type} unavailable: {str(exc)[:120]}")
            continue
        if not wf.get("validated_artifact"):
            continue
        if best_wf is None or float(wf.get("f1") or 0) > float(best_wf.get("f1") or 0):
            best_wf = wf
            best_type = model_type

    if not best_wf or not best_wf.get("validated_artifact"):
        reason = "walk-forward produced no validated model (too few records per window)"
        if type_errors:
            reason += "; " + "; ".join(type_errors)
        return {"skipped": reason}

    best_result = best_wf["validated_artifact"]
    metrics = {
        **best_result.get("metrics", {}),
        **{k: v for k, v in best_wf.items() if k not in ("window_metrics", "validated_artifact")},
        "artifact_source": "oos_validated_fold",
        "model_type": best_type,
        "trained_on_pairs": dict(Counter(r["symbol"] for r in group).most_common()),
    }
    # Feature baseline for PSI drift vs live meta features
    feature_baseline: dict[str, list[float]] = {}
    by_symbol: dict[str, dict[str, list[float]]] = {}
    for rec in group:
        own = by_symbol.setdefault(rec["symbol"].upper(), {})
        for name, val in (rec.get("features") or {}).items():
            if isinstance(val, (int, float)):
                feature_baseline.setdefault(name, []).append(float(val))
                own.setdefault(name, []).append(float(val))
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
        feature_baseline_by_symbol=by_symbol,
    )
    if not version:
        return {"skipped": "could not save the candidate model"}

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
    # A champion whose files are gone cannot score anything, so it must not block a new one.
    if active and active.metrics_json and load_bundle(
            active.id, symbol=symbol, interval=interval, model_path=active.path or None):
        try:
            active_metrics = json.loads(active.metrics_json)
        except json.JSONDecodeError:
            pass

    # Intraday / full runs may auto-promote when OOS expectancy/PF/DD beat champion
    allow_auto = style == "intraday" or run_type in ("AUTO", "DRIFT", "MANUAL")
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

    for pair in by_symbol:
        aggregate_pair_performance(pair, interval, style, version.id if promoted else None)
    return {"version_id": version.id, "promoted": promoted, "promotion": promo,
            "model_type_errors": type_errors}


def _finalize_run(run_id, status, pairs_processed, models_created, models_promoted, errors, notes=None):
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
            run.metadata_json = json.dumps({"errors": errors, "notes": notes or []})
            db.commit()
    finally:
        db.close()


def _run_notes(row) -> list[str]:
    try:
        return list((json.loads(row.metadata_json or "{}") or {}).get("notes") or [])
    except (json.JSONDecodeError, TypeError, AttributeError):
        return []


def get_training_run(run_id: int) -> dict | None:
    db = SessionLocal()
    try:
        row = db.query(TrainingRun).filter(TrainingRun.id == run_id).first()
        return _serialize_run(row) if row else None
    finally:
        db.close()


def _serialize_run(r) -> dict:
    return {
        "id": r.id,
        "run_type": r.run_type,
        "status": r.status,
        "started_at": r.started_at.isoformat() if r.started_at else None,
        "completed_at": r.completed_at.isoformat() if r.completed_at else None,
        "pairs_processed": r.pairs_processed,
        "models_created": r.models_created,
        "models_promoted": r.models_promoted,
        "error_message": r.error_message,
        "notes": _run_notes(r),
    }


def list_training_runs(limit: int = 30) -> list[dict]:
    expire_stale_runs()
    db = SessionLocal()
    try:
        rows = db.query(TrainingRun).order_by(TrainingRun.id.desc()).limit(limit).all()
        return [_serialize_run(r) for r in rows]
    finally:
        db.close()

