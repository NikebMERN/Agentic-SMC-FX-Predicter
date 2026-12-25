# services/training_autopilot.py
"""Runs model training without the admin having to do anything.

A check runs every few minutes (run.py: job "training_cycle"). Each check
  1. collects new setups (services/training_collector.py), and in automatic mode also
  2. approves clean, market-verified records, and
  3. retrains once enough new records arrived or the maximum wait is over.
In manual mode the admin approves records and chooses what to train.

The minimums a retrain needs and the promotion gate apply in both modes.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta

from db.models import PredictionReview, SignalOutcome, TrainingRecord, TrainingRun
from db.session import SessionLocal
from services.training_collector import SCAN_MINUTES as CHECK_MINUTES
from utils import settings
from utils.logger import get_logger

log = get_logger("services.training_autopilot")

AUTOMATIC, MANUAL = "automatic", "manual"
MODES = (AUTOMATIC, MANUAL)
DEFAULT_RETRAIN_EVERY = 50   # new approved records
DEFAULT_MAX_DAYS = 7         # ... or this long after the last training
RETRAIN_EVERY_RANGE = (10, 5000)
MAX_DAYS_RANGE = (1, 90)
RETRY_HOURS = 24             # never train more often than this
FIRST_CHECK_MINUTES = 2      # after the server starts
RUN_TYPE = "AUTO"

_KEY_MODE = "training_mode"
_KEY_EVERY = "training_retrain_every"
_KEY_MAX_DAYS = "training_max_days"
_KEY_CHECK = "training_last_check"
_KEY_BOOT = "training_scheduler_started"
_KEY_BASELINE = "training_last_trained_records"
_KEY_RESCORED = "training_records_rescored"
_cycle_lock = threading.Lock()


def get_config() -> dict:
    def number(key, default, bounds):
        return min(max(int(settings.get_float(key, default)), bounds[0]), bounds[1])

    mode = settings.get(_KEY_MODE, AUTOMATIC)
    return {
        "mode": mode if mode in MODES else AUTOMATIC,
        "retrain_every": number(_KEY_EVERY, DEFAULT_RETRAIN_EVERY, RETRAIN_EVERY_RANGE),
        "max_days": number(_KEY_MAX_DAYS, DEFAULT_MAX_DAYS, MAX_DAYS_RANGE),
    }


def configure(data: dict) -> dict:
    """Save mode / retrain_every / max_days. ValueError with a readable message when invalid."""
    changes = {}
    if "mode" in data:
        if data["mode"] not in MODES:
            raise ValueError("mode must be automatic or manual")
        changes[_KEY_MODE] = data["mode"]
    for field, key, (low, high), label in (
        ("retrain_every", _KEY_EVERY, RETRAIN_EVERY_RANGE, "New records before retraining"),
        ("max_days", _KEY_MAX_DAYS, MAX_DAYS_RANGE, "Longest wait in days"),
    ):
        if field not in data:
            continue
        value = data[field]
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f"{label} must be a whole number from {low} to {high}.")
        changes[key] = str(value)
    if not changes:
        raise ValueError("Nothing to update")
    for key, value in changes.items():
        settings.set(key, value)
    return get_config()


def reset_to_defaults() -> None:
    """The recommended training setup: mode, timing, collected pairs and minimums."""
    from services import training_collector
    from services.nightly_retrain import DEFAULT_REQUIREMENTS
    configure({"mode": AUTOMATIC, "retrain_every": DEFAULT_RETRAIN_EVERY, "max_days": DEFAULT_MAX_DAYS})
    training_collector.configure(enabled=True, pairs=list(training_collector.DEFAULT_PAIRS))
    for key, value in DEFAULT_REQUIREMENTS.items():
        settings.set(key, str(value))


# ---------------------------------------------------------------- the check

def run_cycle() -> dict | None:
    """One check. None when another check is still running."""
    if not _cycle_lock.acquire(blocking=False):
        return None
    started = datetime.utcnow().isoformat()
    errors: list[str] = []
    out: dict = {}
    try:
        # Saved before the work too, so a check killed half way (out of memory) is visible.
        _save(_KEY_CHECK, {"started": started, "finished": None, "errors": []})
        from services.training_collector import collect
        steps = [("collect", collect), ("rescore", _rescore_once)]
        if get_config()["mode"] == AUTOMATIC:
            steps += [("approve", _approve), ("train", _train_if_due)]
        for name, step in steps:
            try:
                out[name] = step()
            except Exception as exc:
                log.exception("Training check: step %s failed", name)
                errors.append(f"{name}: {exc}"[:300])
        return out
    finally:
        _save(_KEY_CHECK, {"started": started, "finished": datetime.utcnow().isoformat(), "errors": errors})
        _cycle_lock.release()


def start_cycle() -> bool:
    """Run a check now, in the background. False when one is already running."""
    if _cycle_lock.locked():
        return False
    threading.Thread(target=run_cycle, daemon=True, name="training-check").start()
    return True


def _save(key: str, value) -> None:
    try:
        settings.set(key, json.dumps(value))
    except Exception as exc:
        log.warning("Could not save %s: %s", key, exc)


def _load(key: str):
    try:
        return json.loads(settings.get(key) or "null")
    except ValueError:
        return None


def _rescore_once() -> int:
    """Older records were scored before their SL/TP outcome existed; score them again once."""
    if settings.get(_KEY_RESCORED):
        return 0
    from services.training_service import reconcile_training_record
    db = SessionLocal()
    try:
        ids = [pid for (pid,) in db.query(TrainingRecord.prediction_id)
               .join(PredictionReview, PredictionReview.id == TrainingRecord.prediction_id)
               .join(SignalOutcome, SignalOutcome.prediction_id == PredictionReview.id)
               .filter(TrainingRecord.admin_locked.is_(False), TrainingRecord.validation_score < 0.75,
                       SignalOutcome.meta_label.isnot(None))]
    finally:
        db.close()
    for pid in ids:
        reconcile_training_record(pid)
    settings.set(_KEY_RESCORED, "true")
    return len(ids)


def _approve() -> int:
    from services.training_service import approve_clean_records
    # Not locked: a user report that contradicts the market still takes a record out again.
    return approve_clean_records(lock=False, note="Approved automatically: clean, market-verified record")["approved"]


def mark_trained(record_count: int) -> None:
    """Called after every finished retrain (automatic or manual): counting starts again."""
    _save(_KEY_BASELINE, record_count)


def _last_run(*filters) -> datetime | None:
    db = SessionLocal()
    try:
        row = (db.query(TrainingRun.started_at).filter(TrainingRun.started_at.isnot(None), *filters)
               .order_by(TrainingRun.started_at.desc()).first())
        return row[0] if row else None
    finally:
        db.close()


def _schedule(readiness: dict, cfg: dict, now: datetime) -> dict:
    """What is still missing before the next automatic training."""
    trained_at = _last_run(TrainingRun.status.like("COMPLETED%"))
    baseline = _load(_KEY_BASELINE)
    first = trained_at is None or baseline is None
    new = readiness["eligible_records"] - (0 if first else int(baseline))
    new = max(0, new)
    by_date = None if first else trained_at + timedelta(days=cfg["max_days"])
    due = readiness["can_train"] and (
        first or new >= cfg["retrain_every"] or (new > 0 and now >= by_date))
    tried_at = _last_run((TrainingRun.status != "SKIPPED") | (TrainingRun.run_type == RUN_TYPE))
    not_before = tried_at + timedelta(hours=RETRY_HOURS) if tried_at else None
    return {
        "first": first, "new_records": new, "last_trained": trained_at, "by_date": by_date,
        "due": due, "not_before": not_before if due and not_before and not_before > now else None,
    }


def _train_if_due(now: datetime | None = None) -> str:
    from services.nightly_retrain import expire_stale_runs, run_retrain, training_readiness

    now = now or datetime.utcnow()
    expire_stale_runs()
    plan = _schedule(training_readiness(), get_config(), now)
    if not plan["due"] or plan["not_before"]:
        return "not due"
    result = run_retrain(run_type=RUN_TYPE)
    log.info("Automatic retrain: %s", result.get("status"))
    if result.get("run_id"):
        _tell_admin(result)
    return str(result.get("status"))


def _tell_admin(result: dict) -> None:
    created, promoted = result.get("models_created") or 0, result.get("models_promoted") or 0
    if result.get("status") == "SKIPPED":
        return
    if promoted:
        text = f"{promoted} new model(s) passed the quality check and are now in use."
    elif created:
        text = "The new model did not pass the quality check, so nothing changed for users."
    else:
        text = "No new model was made. See ML operations, Training tab, for the reason."
    try:
        from services.notifier import notify_admin
        notify_admin(f"Automatic model training #{result['run_id']} finished. {text}")
    except Exception as exc:
        log.warning("Could not report the automatic retrain: %s", exc)


# ---------------------------------------------------------------- admin panel

def mark_scheduler_started() -> None:
    _save(_KEY_BOOT, datetime.utcnow().isoformat())


def _time(value) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def check_state(now: datetime | None = None) -> dict:
    """Is the background check alive? {state, last, message}; message only when it needs one."""
    now = now or datetime.utcnow()
    check = _load(_KEY_CHECK) or {}
    started, finished, boot = _time(check.get("started")), _time(check.get("finished")), _time(_load(_KEY_BOOT))
    if _cycle_lock.locked():
        return {"state": "running", "last": finished, "message": "Checking now…"}
    late = timedelta(minutes=3 * CHECK_MINUTES)
    just_started = boot and now - boot < timedelta(minutes=2 * FIRST_CHECK_MINUTES + 1)
    if started and not finished:
        # Another process may be running it (separate scheduler service).
        if now - started < late and not (boot and boot > started):
            return {"state": "running", "last": None, "message": "Checking now…"}
        return {"state": "problem", "last": started,
                "message": "The last check stopped before it finished. The server probably restarted, "
                           "often because it ran out of memory. The next check tries again."}
    if just_started and (not finished or finished < boot):
        return {"state": "starting", "last": finished,
                "message": f"The server just started. The first check runs after about {FIRST_CHECK_MINUTES} minutes."}
    if not boot and not finished:
        return {"state": "problem", "last": None,
                "message": "The background scheduler has not started on this server. "
                           "On Render, set SINGLE_SERVICE to true and redeploy."}
    if not finished or now - finished > late:
        return {"state": "problem", "last": finished,
                "message": "The automatic checks have stopped. Restart the platform from Operations. If this "
                           "keeps happening, the server is going to sleep: use a paid Render plan."}
    if check.get("errors"):
        return {"state": "problem", "last": finished, "message": "Last check: " + "; ".join(check["errors"])}
    return {"state": "ok", "last": finished, "message": None}


def _eta_days(readiness: dict) -> int | None:
    """Rough days until the first training at the pace of the last two weeks."""
    groups, req = readiness["groups"], readiness["requirements"]
    pace = sum(g["recent_records"] for g in groups) / 14
    if readiness["can_train"] or not pace:
        return None
    waits = [(req["min_total_records"] - readiness["eligible_records"]) / pace]
    if not readiness["groups_ready"]:
        need = max(req["min_group_records"], req["min_train_window_records"] + req["min_test_window_records"])
        waits.append(min(
            max((need - g["records"]) / (g["recent_records"] / 14), req["min_group_span_days"] - g["span_days"])
            for g in groups if g["recent_records"]))
    return max(1, round(max(waits)))


def _next_step(readiness: dict, cfg: dict, plan: dict, eta: int | None) -> str:
    if readiness["running"]:
        return "A model is being trained now."
    have, need = readiness["eligible_records"], readiness["requirements"]["min_total_records"]
    if not readiness["can_train"]:
        text = f"Collecting data: {have} of {need} approved records."
        if have >= need:
            text = (f"There are {have} approved records, but no model (currencies, gold or both) has "
                    "enough of them over enough days yet.")
        if cfg["mode"] == MANUAL:
            return text + " A retrain would be skipped for now."
        text += " Training starts by itself when there is enough."
        return text + (f" At the current pace that takes at least {eta} more day(s)." if eta else "")
    if cfg["mode"] == MANUAL:
        return "There is enough data. Choose what to train and press Train now when you want a new model."
    if plan["not_before"]:
        return f"Training is due and starts after {plan['not_before']:%d %b %H:%M} UTC (at most once a day)."
    if plan["due"]:
        return "There is enough data. Training starts at the next check."
    left = cfg["retrain_every"] - plan["new_records"]
    return (f"The next training starts after {left} more approved record(s), or around "
            f"{plan['by_date']:%d %b} if any new ones have arrived.")


def _collection_note() -> str | None:
    """Why no new data is coming in, when that is the case."""
    from services import training_collector
    if not training_collector.is_enabled():
        return "Data collection is turned off (see Advanced), so only your users' own signals count."
    run = _load(training_collector._KEY_LAST_RUN) or {}
    if run.get("paused"):
        return f"Not collecting right now: {run['paused']}."
    if run.get("failed") and not run.get("checked"):
        return "The last collection failed for every pair it checked. Check the price feed under Operations."
    return None


def status(readiness: dict, now: datetime | None = None) -> dict:
    now = now or datetime.utcnow()
    cfg = get_config()
    plan = _schedule(readiness, cfg, now)
    eta = _eta_days(readiness)
    check = check_state(now)

    def iso(value):
        return value.isoformat() if value else None

    return {
        **cfg,
        "limits": {"retrain_every": RETRAIN_EVERY_RANGE, "max_days": MAX_DAYS_RANGE},
        "check_minutes": CHECK_MINUTES,
        "check": {**check, "last": iso(check["last"])},
        "new_records": plan["new_records"],
        "first_training": plan["first"],
        "last_trained": iso(plan["last_trained"]),
        "eta_days": eta,
        "note": _collection_note(),
        "next_step": _next_step(readiness, cfg, plan, eta),
    }
