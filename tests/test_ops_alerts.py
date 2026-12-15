# tests/test_ops_alerts.py
"""Alerts for failing feeds and abnormal results, rate limited."""
from datetime import datetime


def test_feed_failure_alert_rate_limited(monkeypatch):
    from services import ops_alerts
    ops_alerts._last_sent.clear()
    sent = []
    monkeypatch.setattr("services.notification_service.notify_admins",
                        lambda **kw: sent.append(kw) or 1)
    monkeypatch.setattr("services.notifier.notify_admin", lambda text: True)
    ops_alerts.feed_failure("oanda", 1, "timeout")
    assert sent == []
    ops_alerts.feed_failure("oanda", 3, "timeout")
    ops_alerts.feed_failure("oanda", 4, "timeout")
    assert len(sent) == 1 and "oanda" in sent[0]["title"]


def test_losing_streak_alert(initialized_db, monkeypatch):
    from db.models import PredictionReview, SignalOutcome
    from db.session import SessionLocal
    from services import ops_alerts

    ops_alerts._last_sent.clear()
    sent = []
    monkeypatch.setattr(ops_alerts, "alert_admins", lambda key, title, body: sent.append(title) or True)
    db = SessionLocal()
    try:
        db.query(SignalOutcome).delete()
        db.commit()
        now = datetime.utcnow()
        for i in range(10):
            rev = PredictionReview(symbol="GBPUSD", predicted_action="BUY_BIAS", entry_price=1.25,
                                   evaluate_at=now, is_shadow=False)
            db.add(rev)
            db.flush()
            db.add(SignalOutcome(prediction_id=rev.id, rule_direction="BUY", entry_price=1.25,
                                 outcome="SL_BEFORE_TP" if i < 8 else "TP_BEFORE_SL",
                                 r_multiple=-1.0 if i < 8 else 2.0, verified_at=now))
        db.commit()
    finally:
        db.close()
    summary = ops_alerts.check_abnormal_results()
    assert summary["losses"] == 8 and sent == ["Abnormal results: losing streak"]
