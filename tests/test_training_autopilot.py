# tests/test_training_autopilot.py
"""Training mode, the automatic retrain trigger and the health of the background check."""
import json
from datetime import datetime, timedelta

import pytest

from db.models import Setting, TrainingRun
from db.session import SessionLocal
from services import training_autopilot as ap
from tests.helpers import auth
from utils import settings

NOW = datetime(2026, 12, 15, 12, 0)
KEYS = (ap._KEY_MODE, ap._KEY_EVERY, ap._KEY_MAX_DAYS, ap._KEY_CHECK, ap._KEY_BOOT, ap._KEY_BASELINE,
        ap._KEY_RESCORED)


@pytest.fixture(autouse=True)
def clean(initialized_db):
    def wipe():
        db = SessionLocal()
        db.query(Setting).filter(Setting.key.in_(KEYS)).delete(synchronize_session=False)
        db.query(TrainingRun).delete()
        db.commit()
        db.close()
        settings._cache.clear()
    wipe()
    yield
    wipe()


def _ready(records=120, can_train=True, recent=28, span=60.0, group_records=60):
    return {
        "eligible_records": records, "can_train": can_train, "running": False,
        "groups_ready": 1 if can_train else 0,
        "groups": [{"symbol": "XAUUSD", "records": group_records, "recent_records": recent, "span_days": span}],
        "requirements": {"min_total_records": 100, "min_group_records": 50, "min_train_window_records": 50,
                         "min_test_window_records": 3, "min_group_span_days": 53},
    }


def _run(at, status="COMPLETED", run_type="AUTO"):
    db = SessionLocal()
    db.add(TrainingRun(run_type=run_type, status=status, started_at=at))
    db.commit()
    db.close()


@pytest.fixture
def trained(monkeypatch):
    calls = []
    monkeypatch.setattr("services.nightly_retrain.run_retrain",
                        lambda **kw: calls.append(kw) or {"status": "COMPLETED", "run_id": 1})
    monkeypatch.setattr(ap, "_tell_admin", lambda result: None)
    return calls


def _check(monkeypatch, readiness, now=NOW):
    monkeypatch.setattr("services.nightly_retrain.training_readiness", lambda: readiness)
    return ap._train_if_due(now)


def test_first_training_starts_as_soon_as_there_is_enough(monkeypatch, trained):
    assert _check(monkeypatch, _ready(60, can_train=False)) == "not due" and not trained
    assert _check(monkeypatch, _ready()) == "COMPLETED"
    assert trained == [{"run_type": "AUTO"}]


def test_later_trainings_wait_for_new_records_or_the_timer(monkeypatch, trained):
    _run(NOW - timedelta(days=2))
    ap.mark_trained(120)
    assert _check(monkeypatch, _ready(169)) == "not due"      # 49 new
    assert _check(monkeypatch, _ready(170)) == "COMPLETED"    # 50 new
    later = NOW + timedelta(days=5)                            # 7 days after the last one
    assert _check(monkeypatch, _ready(120), later) == "not due"  # nothing new to learn
    assert _check(monkeypatch, _ready(121), later) == "COMPLETED"
    assert len(trained) == 2


@pytest.mark.parametrize("status", ["FAILED", "SKIPPED", "COMPLETED"])
def test_never_more_than_once_a_day(monkeypatch, trained, status):
    _run(NOW - timedelta(hours=3), status)
    assert _check(monkeypatch, _ready(500)) == "not due" and not trained
    assert _check(monkeypatch, _ready(500), NOW + timedelta(hours=22)) == "COMPLETED"


def test_modes(monkeypatch, trained):
    done = []
    monkeypatch.setattr("services.training_collector.collect", lambda: done.append("collect"))
    monkeypatch.setattr(ap, "_approve", lambda: done.append("approve"))
    monkeypatch.setattr("services.nightly_retrain.training_readiness", lambda: _ready())
    assert ap.get_config() == {"mode": "automatic", "retrain_every": 50, "max_days": 7}
    ap.configure({"mode": "manual"})
    ap.run_cycle()
    assert done == ["collect"] and not trained
    ap.configure({"mode": "automatic"})
    ap.run_cycle()
    assert done == ["collect", "collect", "approve"] and len(trained) == 1


def test_one_failing_step_does_not_stop_the_others(monkeypatch, trained):
    def boom():
        raise RuntimeError("feed broke")
    monkeypatch.setattr("services.training_collector.collect", boom)
    monkeypatch.setattr("services.nightly_retrain.training_readiness", lambda: _ready())
    ap.run_cycle()
    assert len(trained) == 1
    state = ap.check_state()
    assert state["state"] == "problem" and "feed broke" in state["message"]


def test_check_health(monkeypatch):
    def put(started=None, finished=None, boot=None):
        iso = lambda t: t.isoformat() if t else None  # noqa: E731
        ap._save(ap._KEY_CHECK, {"started": iso(started), "finished": iso(finished), "errors": []})
        ap._save(ap._KEY_BOOT, iso(boot))
        return ap.check_state(NOW)

    m = lambda n: NOW - timedelta(minutes=n)  # noqa: E731
    assert "SINGLE_SERVICE" in ap.check_state(NOW)["message"]          # nothing ever started
    assert put(boot=m(1))["state"] == "starting"
    assert put(boot=m(200))["state"] == "problem"
    assert put(m(16), m(14), m(200))["state"] == "ok"
    assert put(m(90), m(89), m(200))["state"] == "problem"             # stopped checking
    assert put(m(2), None, m(200))["state"] == "running"
    assert "before it finished" in put(m(6), None, m(3))["message"]    # killed, server restarted


def test_retrain_resets_the_count(monkeypatch):
    import services.nightly_retrain as nr
    from tests.test_admin_ai_models import _records
    records = _records("EURUSD", 140, days=70) + _records("GBPUSD", 60, days=70)
    monkeypatch.setattr(nr, "_load_training_records", lambda: records)
    monkeypatch.setattr(nr, "_train_pair_group", lambda *a, **k: {"skipped": "test"})
    nr.run_retrain(run_type="AUTO", pairs=["EURUSD"])
    assert ap._load(ap._KEY_BASELINE) is None  # one pair only: the rest is still untrained
    nr.run_retrain(run_type="AUTO")
    assert ap._load(ap._KEY_BASELINE) == 200
    assert ap.status(nr.training_readiness())["new_records"] == 0


def test_next_step_text(monkeypatch):
    text = lambda r: ap.status(r, NOW)["next_step"]  # noqa: E731
    assert "19 of 100" in text(_ready(19, can_train=False, span=1.0, group_records=6))
    # 47 more at 2 a day = 24 days, but the pair must also cover 52 more days
    s = ap.status(_ready(50, can_train=False, span=1.0, group_records=6), NOW)
    assert s["eta_days"] == 52
    assert ap.status(_ready(19, can_train=False, recent=0), NOW)["eta_days"] is None
    assert "next check" in text(_ready())
    _run(NOW - timedelta(days=2))
    ap.mark_trained(100)
    assert "after 30 more" in text(_ready(120))
    ap.configure({"mode": "manual"})
    assert "Retrain now" in text(_ready(120))


def test_note_says_why_no_data_arrives():
    from services import training_collector as tc
    note = lambda: ap.status(_ready(), NOW)["note"]  # noqa: E731
    try:
        for run, expected in (({"paused": "live prices are unavailable"}, "live prices"),
                              ({"paused": None, "failed": 4, "checked": 0}, "failed for every pair"),
                              ({"paused": None, "failed": 0, "checked": 4}, None)):
            ap._save(tc._KEY_LAST_RUN, run)
            assert expected in note() if expected else note() is None
        tc.configure(enabled=False)
        assert "turned off" in note()
    finally:
        tc.configure(enabled=True)


def test_set_to_default(client, admin_token):
    from services import training_collector as tc
    from services.nightly_retrain import training_requirements
    h = auth(admin_token)
    ap.configure({"mode": "manual", "retrain_every": 80, "max_days": 30})
    tc.configure(enabled=False, pairs=["EURUSD"])
    settings.set("ml_min_training_records", "40")
    settings.set("walk_forward_train_days", "20")
    assert client.post("/admin/api/ml/training-defaults").status_code == 401
    assert client.post("/admin/api/ml/training-defaults", headers=h).status_code == 200
    assert ap.get_config() == {"mode": "automatic", "retrain_every": 50, "max_days": 7}
    assert tc.is_enabled() and tc.get_pairs() == list(tc.DEFAULT_PAIRS)
    assert set(tc.DEFAULT_PAIRS) <= set(settings.get_supported_pairs())
    req = training_requirements()
    assert (req["min_total_records"], req["walk_forward_train_days"]) == (100, 45)


def test_admin_api(client, admin_token, monkeypatch):
    h = auth(admin_token)
    url = "/admin/api/ml/training-autopilot"
    ok = client.put(url, json={"mode": "manual", "retrain_every": 80, "max_days": 14}, headers=h)
    assert ok.status_code == 200
    got = client.get("/admin/api/ml/training-readiness", headers=h).get_json()["autopilot"]
    assert (got["mode"], got["retrain_every"], got["max_days"]) == ("manual", 80, 14)
    for bad in ({}, [], {"mode": "x"}, {"retrain_every": 5}, {"max_days": 0}, {"max_days": "7"},
                {"max_days": 7.5}, {"retrain_every": True}):
        assert client.put(url, json=bad, headers=h).status_code == 400, bad
    assert client.put(url, json={"mode": "manual"}).status_code == 401
    started = []
    monkeypatch.setattr(ap, "run_cycle", lambda: started.append(1))
    assert client.post("/admin/api/ml/training-check", headers=h).status_code == 202
    ap._cycle_lock.acquire()
    try:
        assert client.post("/admin/api/ml/training-check", headers=h).status_code == 409
    finally:
        ap._cycle_lock.release()
    assert json.dumps(got)
