# tests/test_feedback_entered_only.py
"""Feedback is asked only for entered trades; WAIT setups are always watched."""
from datetime import datetime, timedelta


def _user(db, name):
    from db.models import User
    from utils.security import hash_password

    user = User(
        username=name, email=f"{name}@test.local", password_hash=hash_password("x" * 12),
        status="active", is_active=True, signals_remaining=5,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _review(db, user_id, action="BUY_BIAS", due_hours_ago=1):
    from db.models import PredictionReview

    now = datetime.utcnow()
    review = PredictionReview(
        user_id=user_id, symbol="EURUSD", predicted_action=action, entry_price=1.1,
        evaluate_at=now + timedelta(hours=2),
        feedback_due_at=now - timedelta(hours=due_hours_ago),
        feedback_reminder_sent=False,
    )
    db.add(review)
    db.commit()
    db.refresh(review)
    return review


def test_no_reminder_or_outcome_prompt_for_untraded_signal(initialized_db, monkeypatch):
    from db.models import PredictionReview, UserFeedback
    from db.session import SessionLocal
    from services import feedback_reminder
    from services.prediction_review import list_reviews

    sent = []
    monkeypatch.setattr(feedback_reminder, "notify_user", lambda uid, msg: sent.append((uid, msg)) or True)
    monkeypatch.setattr(
        "services.notification_service.notify_feedback_due", lambda *a, **k: None,
    )

    db = SessionLocal()
    try:
        user = _user(db, "fbuntraded")
        untraded = _review(db, user.id)
        stale = _review(db, user.id, due_hours_ago=30)
        entered = _review(db, user.id)
        db.add(UserFeedback(prediction_id=entered.id, user_id=user.id, trade_entry="ENTERED"))
        db.commit()
        ids = (untraded.id, stale.id, entered.id)
    finally:
        db.close()

    feedback_reminder.send_due_feedback_reminders()

    # Only the entered trade gets asked, and about its result.
    assert [uid for uid, _ in sent] == [user.id]
    assert "how did your" in sent[0][1].lower()

    db = SessionLocal()
    try:
        rows = {r.id: r for r in db.query(PredictionReview).filter(PredictionReview.id.in_(ids))}
        assert rows[ids[0]].feedback_reminder_sent is False  # may still be marked entered
        assert rows[ids[1]].feedback_reminder_sent is True   # older than a day: dropped
        assert rows[ids[2]].feedback_reminder_sent is True
    finally:
        db.close()

    listed = {r["id"]: r for r in list_reviews(user_id=user.id)}
    assert listed[ids[0]]["can_record_outcome"] is False
    assert listed[ids[0]]["can_record_trade_entry"] is True
    assert listed[ids[2]]["can_record_outcome"] is True


def test_vetoed_wait_signal_still_creates_confirmation_watch(initialized_db, monkeypatch):
    from db.session import SessionLocal
    from services import prediction_record

    created = []
    monkeypatch.setattr(
        "services.confirmation_monitor.maybe_create_watch",
        lambda **kw: created.append(kw) or None,
    )
    db = SessionLocal()
    try:
        user = _user(db, "fbwaiter")
    finally:
        db.close()

    result = {
        "symbol": "EURUSD",
        "interval": "5min",
        "trading_style": "intraday",
        "decision": {
            "action": "WAIT_FOR_CONFIRMATION",
            "direction": "bullish",
            "entry": 1.1,
            "stop_loss": 1.099,
            "take_profit": 1.102,
            "confidence": 0.6,
            "vetoes": ["VETO: outside kill zone"],
        },
    }
    review = prediction_record.record_prediction_from_result(user_id=user.id, result=result)
    assert review is not None and review.is_shadow is True
    assert len(created) == 1
