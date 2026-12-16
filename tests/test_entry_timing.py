# tests/test_entry_timing.py
"""Accept warns when it is not a good time to enter; WAIT reviews carry their confirmation state."""
from datetime import datetime, timedelta

from tests.helpers import auth, register_and_login

TUESDAY = datetime(2026, 12, 15, 15, 0)  # 10:00 New York, market open


def _assess(**kw):
    from services.entry_timing import assess

    base = dict(action="BUY_BIAS", entry=1.1000, stop=1.0950, target=1.1100, symbol="EURUSD",
                predicted_at=TUESDAY - timedelta(minutes=5), style="intraday", price=1.1002, now=TUESDAY)
    return assess(**(base | kw))


def test_fresh_signal_near_entry_is_ok():
    r = _assess()
    assert r["level"] == "ok" and "Good time" in r["reasons"][0]


def test_stop_or_target_already_reached_is_late():
    assert _assess(price=1.0940)["level"] == "late"
    assert _assess(price=1.1105)["level"] == "late"
    assert _assess(action="SELL_BIAS", entry=1.1000, stop=1.1050, target=1.0900, price=1.1060)["level"] == "late"


def test_price_ran_toward_target_or_stop_warns():
    assert _assess(price=1.1060)["level"] == "warn"   # 60% of the way to target
    assert _assess(price=1.0970)["level"] == "warn"   # 60% of the way to stop


def test_old_signal_warns_then_expires():
    assert _assess(predicted_at=TUESDAY - timedelta(minutes=90))["level"] == "warn"
    assert _assess(predicted_at=TUESDAY - timedelta(hours=4))["level"] == "late"


def test_weekend_and_unconfirmed_wait_are_late():
    saturday = datetime(2026, 12, 19, 15, 0)
    assert _assess(now=saturday, predicted_at=saturday)["level"] == "late"
    r = _assess(action="WAIT_FOR_CONFIRMATION")
    assert r["level"] == "late" and "NOT confirmed" in r["reasons"][0]
    r = _assess(action="WAIT_FOR_CONFIRMATION", confirmation={"status": "confirmed", "confirmed_action": "BUY_BIAS"})
    assert "confirmed as BUY_BIAS" in r["reasons"][0]


def test_entry_check_route_and_confirmation_on_reviews(client, admin_token, monkeypatch):
    from db.models import ConfirmationWatch, PredictionReview
    from db.session import SessionLocal
    import services.entry_timing as et

    body = register_and_login(client, admin_token, username="timing", email="timing@test.local",
                              password="Passw0rd!xyz")
    uid, token = body["user_id"], body["token"]
    now = datetime.utcnow()
    db = SessionLocal()
    wait = PredictionReview(user_id=uid, symbol="EURUSD", interval="5min", horizon="intraday",
                            predicted_action="WAIT_FOR_CONFIRMATION", predicted_confidence=0.6,
                            entry_price=1.1, predicted_at=now, evaluate_at=now + timedelta(hours=2), status="pending")
    db.add(wait)
    db.commit()
    db.add(ConfirmationWatch(user_id=uid, source_review_id=wait.id, symbol="EURUSD", status="confirmed",
                             confirmed_action="SELL_BIAS", expires_at=now + timedelta(hours=24),
                             notified_at=now, created_at=now, updated_at=now))
    db.commit()
    wid = wait.id
    db.close()

    reviews = client.get("/my/reviews?limit=20", headers=auth(token)).get_json()["reviews"]
    row = next(r for r in reviews if r["id"] == wid)
    assert row["confirmation"]["status"] == "confirmed"
    assert row["confirmation"]["confirmed_action"] == "SELL_BIAS"
    assert row["confirmation"]["link"].startswith("/confirm/")

    monkeypatch.setattr(et, "_live_price", lambda symbol: None)
    res = client.get(f"/my/reviews/{wid}/entry-check", headers=auth(token))
    assert res.status_code == 200 and res.get_json()["level"] == "late"
    assert client.get("/my/reviews/999999/entry-check", headers=auth(token)).status_code == 404


def test_ideal_entry_order_follows_where_price_is():
    at = _assess(price=1.1002)["ideal_entry"]
    assert at["order"] == "BUY at market" and at["zone"] == [1.09875, 1.10125]
    chase = _assess(price=1.1060)["ideal_entry"]
    assert chase["order"] == "BUY LIMIT" and chase["price"] == 1.1 and chase["rr_ideal"] == 2.0
    assert chase["rr_now"] < chase["rr_ideal"]
    against = _assess(price=1.0975)["ideal_entry"]
    assert against["order"] == "BUY STOP" and against["price"] == 1.09875
    done = _assess(price=1.1105)
    assert done["ideal_entry"] is None and "finished" in done["ideal_note"]
    jpy = _assess(action="SELL_BIAS", entry=150.0, stop=150.5, target=149.0, symbol="USDJPY", price=149.6)
    assert jpy["ideal_entry"]["order"] == "SELL LIMIT" and jpy["ideal_entry"]["price"] == 150.0


def test_web_signal_telegram_text_handles_numeric_fields(monkeypatch):
    """Web results carry signal_v2.confidence etc. as numbers; the Telegram copy used to crash."""
    import engine.pipeline as pipeline
    from services.core_api_client import format_signal_message

    monkeypatch.setattr(pipeline, "format_result_text", lambda result, markdown=False: "EURUSD BUY_BIAS")
    result = {
        "symbol": "EURUSD",
        "decision": {"action": "BUY_BIAS", "strictness": 0.5},
        "signal_v2": {"confidence": 0.63, "news": 0.1, "plan": None, "setup": 3, "sentiment": 1},
        "prediction": {"confidenceBreakdown": 0.7, "news": "low"},
        "waiting_for": 0,
    }
    text = format_signal_message(result)
    assert text.startswith("EURUSD BUY_BIAS") and "Not financial advice" in text
