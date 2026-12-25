"""Admin "AI & models": record scoring, admin decisions, readiness and background retrains."""
import time
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from db.models import (
    MarketVerification,
    PredictionReview,
    SignalOutcome,
    TrainingRecord,
    TrainingRun,
    User,
    UserFeedback,
)
from db.session import SessionLocal
from tests.helpers import auth

@pytest.fixture(autouse=True)
def _cleanup_created_rows(initialized_db):
    """Delete every row these tests add: other modules count approved records in the shared DB."""
    from sqlalchemy import func
    from db import models as m

    tables = [  # children first
        m.DatasetVersionRecord, m.ShadowEvaluation, m.BacktestRun, m.PairPerformance, m.ModelVersion,
        m.DatasetVersion, m.TrainingRecord, m.SignalOutcome, m.MarketVerification, m.UserFeedback,
        m.PredictionReview, m.TrainingRun, m.User,
    ]
    db = SessionLocal()
    try:
        before = {t: db.query(func.max(t.id)).scalar() or 0 for t in tables}
    finally:
        db.close()
    yield
    db = SessionLocal()
    try:
        for t in tables:
            db.query(t).filter(t.id > before[t]).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()


META = '{"meta_features": {"a": 1, "b": 2, "c": 3, "d": 4, "e": 5, "f": 6, "g": 7, "h": 8}, "trading_style": "intraday"}'


def _user(db):
    u = User(username=f"ai_{uuid.uuid4().hex[:8]}", email=f"ai_{uuid.uuid4().hex[:8]}@t.local",
             password_hash="x", role="user")
    db.add(u)
    db.flush()
    return u


def _review(db, symbol="EURUSD", user_id=None):
    review = PredictionReview(
        symbol=symbol, interval="5min", horizon="intraday", predicted_action="BUY",
        predicted_confidence=0.7, entry_price=1.1, invalidation_price=1.09, target_price=1.12,
        trading_style="intraday", evaluate_at=datetime.utcnow(), features_json=META,
        risk_reward_planned=1.5, status="evaluated", user_id=user_id,
    )
    db.add(review)
    db.flush()
    return review


def _verified(db, review, *, meta_label=1, r_multiple=1.5):
    mv = MarketVerification(prediction_id=review.id, start_price=1.1, actual_direction="UP", outcome="TP",
                            verified_at=datetime.utcnow())
    so = SignalOutcome(prediction_id=review.id, rule_direction="bullish", entry_price=1.1,
                       tp_price=1.12, sl_price=1.09, outcome="TP_BEFORE_SL",
                       meta_label=meta_label, r_multiple=r_multiple, hold_hours=1.0)
    db.add_all([mv, so])
    db.flush()
    return mv, so


# ---------------------------------------------------------------- scoring


def test_same_feedback_on_two_signals_is_not_a_duplicate(initialized_db):
    from services.feedback_validation import validate_feedback

    db = SessionLocal()
    try:
        user = _user(db)
        r1, r2 = _review(db, user_id=user.id), _review(db, user_id=user.id)
        f1 = UserFeedback(prediction_id=r1.id, user_id=user.id, feedback="FAILED")
        f2 = UserFeedback(prediction_id=r2.id, user_id=user.id, feedback="FAILED")
        db.add_all([f1, f2])
        db.flush()
        from services.feedback_validation import feedback_hash
        f1.payload_hash = feedback_hash(f1)
        db.commit()
        rec = SimpleNamespace(conflict=False, institutional_example=False)
        result = validate_feedback(rec, r2, f2, None, None)
        assert result["duplicate_feedback_id"] is None
        assert not any("duplicate" in reason for reason in result["reasons"])
    finally:
        db.close()


def test_market_verified_outcome_with_realized_r_is_approved_tier(initialized_db):
    from services.feedback_validation import validate_feedback

    db = SessionLocal()
    try:
        review = _review(db)
        mv, so = _verified(db, review)
        db.commit()
        rec = SimpleNamespace(conflict=False, institutional_example=False)
        result = validate_feedback(rec, review, None, mv, so)
        # review 0.15 + replay 0.30 + SL/TP path 0.25 + realized R 0.10
        assert result["score"] == pytest.approx(0.80)
        assert result["tier"] == "APPROVED"
    finally:
        db.close()


def test_feedback_row_without_outcome_is_not_evidence(initialized_db):
    from services.feedback_validation import validate_feedback

    db = SessionLocal()
    try:
        user = _user(db)
        review = _review(db, user_id=user.id)
        fb = UserFeedback(prediction_id=review.id, user_id=user.id, feedback=None)
        db.add(fb)
        db.commit()
        rec = SimpleNamespace(conflict=False, institutional_example=False)
        result = validate_feedback(rec, review, fb, None, None)
        assert "user feedback absent" in result["reasons"]
        assert result["duplicate_feedback_id"] is None
    finally:
        db.close()


# ---------------------------------------------------------- admin decisions


def test_admin_approval_counts_for_training_and_survives_recheck(initialized_db):
    from services.training_service import (
        is_training_eligible,
        reconcile_training_record,
        review_training_record,
        training_eligible_filters,
    )

    db = SessionLocal()
    try:
        review = _review(db, symbol="NZDUSD")
        db.add(TrainingRecord(prediction_id=review.id, features_json=META, final_label="win",
                              admin_status="NEEDS_MORE_DATA", dataset_tier="REJECTED",
                              suspicious=True, validation_score=0.15))
        db.commit()
        record_id = db.query(TrainingRecord).filter_by(prediction_id=review.id).one().id
        pid = review.id
    finally:
        db.close()

    row = review_training_record(record_id, admin_status="APPROVED")
    assert row.admin_locked and row.dataset_tier == "APPROVED" and not row.suspicious
    assert is_training_eligible(row)

    # The automatic re-check (no market data -> low score) keeps the admin's decision.
    reconcile_training_record(pid)
    db = SessionLocal()
    try:
        row = db.query(TrainingRecord).filter_by(id=record_id).one()
        assert row.admin_status == "APPROVED" and row.dataset_tier == "APPROVED"
        assert row.suspicious is False and row.admin_locked is True
        assert row.validation_score < 0.75
        ids = [r.id for r in db.query(TrainingRecord).filter(*training_eligible_filters()).all()]
        assert record_id in ids
    finally:
        db.close()

    # Undo: back to automatic handling, recomputed at once.
    row = review_training_record(record_id, admin_status="PENDING_REVIEW")
    assert row.admin_locked is False
    assert not is_training_eligible(row)


def test_governance_change_is_locked(client, admin_token):
    db = SessionLocal()
    try:
        review = _review(db, symbol="CADJPY")
        db.add(TrainingRecord(prediction_id=review.id, features_json=META, final_label="win",
                              admin_status="APPROVED", dataset_tier="PENDING_REVIEW", validation_score=0.6))
        db.commit()
        rid = db.query(TrainingRecord).filter_by(prediction_id=review.id).one().id
    finally:
        db.close()
    res = client.patch(f"/admin/api/training-records/{rid}/governance", headers=auth(admin_token),
                       json={"dataset_tier": "APPROVED"})
    assert res.status_code == 200, res.get_json()
    db = SessionLocal()
    try:
        assert db.query(TrainingRecord).filter_by(id=rid).one().admin_locked is True
    finally:
        db.close()


# ------------------------------------------------------- readiness + retrain


def _records(symbol, n, *, days, style="intraday", interval="5min"):
    start = datetime(2026, 1, 1)
    step = timedelta(days=days / max(n - 1, 1))
    return [
        {"symbol": symbol, "interval": interval, "trading_style": style, "date": start + step * i,
         "features": {"x": i}, "label": i % 2, "weight": 1.0, "risk_reward": 1.5, "is_shadow": False}
        for i in range(n)
    ]


def test_readiness_reports_blockers_and_groups(initialized_db, monkeypatch):
    import services.nightly_retrain as nr

    monkeypatch.setattr(nr, "_load_training_records", lambda: _records("EURUSD", 12, days=10))
    data = nr.training_readiness()
    assert data["can_train"] is False
    assert data["eligible_records"] == 12
    assert any("of 100 approved records" in b for b in data["blockers"])
    assert any("of 2 markets" in b for b in data["blockers"])
    group = data["groups"][0]
    assert (group["symbol"], group["records"], group["ready"]) == ("FX", 12, False)

    # Currencies are pooled into one model; gold has its own; "both" learns from everything.
    big = _records("EURUSD", 70, days=60) + _records("GBPUSD", 40, days=60) + _records("XAUUSD", 19, days=7)
    monkeypatch.setattr(nr, "_load_training_records", lambda: big)
    data = nr.training_readiness()
    assert data["can_train"] is True and not data["blockers"]
    ready = {g["scope"]: (g["records"], g["ready"]) for g in data["groups"]}
    assert ready == {"both": (129, True), "currency": (110, True), "gold": (19, False)}


def _wait_for_run(run_id, timeout=20):
    from services.nightly_retrain import get_training_run
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = get_training_run(run_id)
        if run and run["status"] != "RUNNING":
            return run
        time.sleep(0.1)
    raise AssertionError(f"run {run_id} still RUNNING")


def test_background_retrain_skips_with_reason_and_blocks_double_start(initialized_db, monkeypatch):
    import threading
    import services.nightly_retrain as nr

    gate = threading.Event()

    def slow_loader():
        gate.wait(5)
        return []

    monkeypatch.setattr(nr, "_load_training_records", slow_loader)
    finished = []
    started = nr.start_retrain(run_type="MANUAL", on_complete=finished.append)
    assert started["status"] == "RUNNING"
    second = nr.start_retrain(run_type="MANUAL")
    assert second["status"] == "BUSY"
    gate.set()
    run = _wait_for_run(started["run_id"])
    assert run["status"] == "SKIPPED"
    assert "Not enough training data" in run["error_message"]
    for _ in range(50):
        if finished:
            break
        time.sleep(0.05)
    assert finished and finished[0]["status"] == "SKIPPED"
    # lock released: a new run can start
    again = nr.start_retrain(run_type="MANUAL")
    assert again["status"] == "RUNNING"
    _wait_for_run(again["run_id"])


def test_reviews_marked_done_only_when_a_model_was_trained(initialized_db):
    from services.prediction_review import mark_reviews_after_retrain

    db = SessionLocal()
    try:
        review = _review(db, symbol="CHFJPY")
        db.commit()
        rid = review.id
    finally:
        db.close()
    assert mark_reviews_after_retrain([rid], {"status": "SKIPPED"}) == 0
    assert mark_reviews_after_retrain([rid], {"status": "COMPLETED", "models_created": 0}) == 0
    assert mark_reviews_after_retrain([rid], {"status": "COMPLETED", "models_created": 1}) == 1


def test_stale_running_run_is_expired(initialized_db):
    from services.nightly_retrain import LOCK_TTL, expire_stale_runs, get_training_run

    db = SessionLocal()
    try:
        run = TrainingRun(run_type="MANUAL", status="RUNNING",
                          started_at=datetime.utcnow() - timedelta(seconds=LOCK_TTL * 3))
        db.add(run)
        db.commit()
        run_id = run.id
    finally:
        db.close()
    assert expire_stale_runs() >= 1
    assert get_training_run(run_id)["status"] == "FAILED"


# ------------------------------------------------------------------ endpoints


def test_retrain_endpoints_return_202_and_run_can_be_polled(client, admin_token, monkeypatch):
    import services.nightly_retrain as nr
    monkeypatch.setattr(nr, "_load_training_records", lambda: [])

    res = client.post("/admin/api/ml/retrain-now", headers=auth(admin_token), json={})
    assert res.status_code == 202, res.get_json()
    run_id = res.get_json()["run_id"]
    run = _wait_for_run(run_id)
    got = client.get(f"/admin/api/ml/training-runs/{run_id}", headers=auth(admin_token))
    assert got.status_code == 200 and got.get_json()["run"]["status"] == run["status"] == "SKIPPED"

    res = client.post("/admin/api/models/retrain", headers=auth(admin_token), json={"symbol": "EURUSD"})
    assert res.status_code == 202
    _wait_for_run(res.get_json()["run_id"])

    assert client.post("/admin/api/ml/retrain-now", headers=auth(admin_token),
                       json={"pairs": "EURUSD"}).status_code == 400
    assert client.get("/admin/api/ml/training-runs/999999", headers=auth(admin_token)).status_code == 404


def test_review_retrain_endpoint_keeps_review_status_when_skipped(client, admin_token, monkeypatch):
    import services.nightly_retrain as nr
    monkeypatch.setattr(nr, "_load_training_records", lambda: [])
    db = SessionLocal()
    try:
        review = _review(db, symbol="NZDJPY")
        db.commit()
        rid = review.id
    finally:
        db.close()
    res = client.post(f"/admin/api/reviews/{rid}/retrain", headers=auth(admin_token), json={})
    assert res.status_code == 202, res.get_json()
    _wait_for_run(res.get_json()["run_id"])
    time.sleep(0.2)  # completion callback runs right after the run row is finalized
    db = SessionLocal()
    try:
        assert db.query(PredictionReview).filter_by(id=rid).one().status == "evaluated"
    finally:
        db.close()

    res = client.post("/admin/api/reviews/bulk-retrain", headers=auth(admin_token),
                      json={"review_ids": [rid]})
    assert res.status_code == 202, res.get_json()
    assert res.get_json()["symbols"] == ["NZDJPY"]
    _wait_for_run(res.get_json()["run_id"])


def test_readiness_and_requirements_endpoints(client, admin_token):
    res = client.get("/admin/api/ml/training-readiness", headers=auth(admin_token))
    assert res.status_code == 200
    body = res.get_json()
    assert {"requirements", "blockers", "groups", "funnel", "can_train"} <= set(body)

    bad = client.put("/admin/api/ml/training-requirements", headers=auth(admin_token),
                     json={"min_group_records": 20})
    assert bad.status_code == 400
    ok = client.put("/admin/api/ml/training-requirements", headers=auth(admin_token),
                    json={"min_group_records": 60})
    assert ok.status_code == 200
    assert ok.get_json()["requirements"]["min_group_records"] == 60
    client.put("/admin/api/ml/training-requirements", headers=auth(admin_token),
               json={"min_group_records": 50})


def test_training_records_list_exposes_eligibility(client, admin_token):
    res = client.get("/admin/api/training-records?status=APPROVED", headers=auth(admin_token))
    assert res.status_code == 200
    for rec in res.get_json()["records"]:
        assert "training_eligible" in rec and "admin_locked" in rec


def test_new_conflict_recheck_saves_and_notifies_safely(initialized_db, monkeypatch):
    """A first-time user/market conflict used to crash (notify_admin was not imported)."""
    from services.training_service import reconcile_training_record

    sent = []
    monkeypatch.setattr("services.notifier.notify_admin", lambda text: sent.append(text) or True)
    db = SessionLocal()
    try:
        user = _user(db)
        review = _review(db, symbol="AUDNZD", user_id=user.id)
        db.add(MarketVerification(prediction_id=review.id, start_price=1.1, actual_direction="UP",
                                  outcome="TP", verified_at=datetime.utcnow()))
        db.add(UserFeedback(prediction_id=review.id, user_id=user.id, feedback="FAILED"))
        db.add(TrainingRecord(prediction_id=review.id, features_json=META))
        db.commit()
        pid = review.id
    finally:
        db.close()
    row = reconcile_training_record(pid)
    assert row is not None and row.conflict is True
    assert sent and "conflict" in sent[0].lower()


def test_outcome_labelled_record_is_auto_approved(initialized_db):
    """A win/loss label from the SL/TP outcome is a verified label (was NEEDS_MORE_DATA)."""
    from services.training_service import is_training_eligible, reconcile_training_record

    db = SessionLocal()
    try:
        review = _review(db, symbol="EURCHF")
        _verified(db, review)
        db.add(TrainingRecord(prediction_id=review.id, features_json=META))
        db.commit()
        pid = review.id
    finally:
        db.close()
    row = reconcile_training_record(pid)
    assert row.final_label in ("win", "loss")
    # Default policy: admin approval required -> waits for the admin, not "needs more data".
    assert row.admin_status == "PENDING_REVIEW"
    assert row.dataset_tier == "APPROVED"

    from services.training_service import approve_clean_records
    assert approve_clean_records()["approved"] >= 1
    db = SessionLocal()
    try:
        row = db.query(TrainingRecord).filter_by(prediction_id=pid).one()
        assert row.admin_status == "APPROVED" and row.admin_locked is True
        assert is_training_eligible(row)
    finally:
        db.close()


def test_retrain_with_enough_records_trains_a_candidate(initialized_db, monkeypatch):
    """End to end: 2 markets x 140 records over 70 days -> walk-forward -> saved candidate."""
    import random
    import services.nightly_retrain as nr

    rng = random.Random(11)
    start = datetime(2026, 1, 1)
    records = []
    for symbol in ("EURUSD", "GBPUSD"):
        for i in range(140):  # 2 per day for 70 days: ~90 in a 45-day train window
            f = {f"f{k}": rng.random() for k in range(10)}
            label = int(f["f0"] + 0.2 * rng.random() > 0.55)  # learnable signal
            records.append({"symbol": symbol, "interval": "5min", "trading_style": "intraday",
                            "date": start + timedelta(hours=12 * i), "features": f, "label": label,
                            "weight": 1.0, "risk_reward": 1.5, "is_shadow": False})
    monkeypatch.setattr(nr, "_load_training_records", lambda: records)
    monkeypatch.setattr("utils.settings.get_supported_pairs", lambda: ["EURUSD", "GBPUSD"])

    result = nr.run_retrain(run_type="MANUAL")
    assert result["status"] in ("COMPLETED", "COMPLETED_WITH_ERRORS"), result
    assert result["pairs_processed"] == 1  # one pooled currency model
    assert result["models_created"] >= 1, result
    run = nr.get_training_run(result["run_id"])
    assert run["models_created"] == result["models_created"]
    # A candidate that is not promoted explains why
    if result["models_promoted"] < result["models_created"]:
        assert run["notes"], run
