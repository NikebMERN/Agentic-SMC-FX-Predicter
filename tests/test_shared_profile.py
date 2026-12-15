# tests/test_shared_profile.py
"""Web app and Telegram bot share one wallet, stats and history."""
from datetime import datetime, timedelta


def _user(name):
    from db.models import User
    from db.session import SessionLocal
    from utils.security import hash_password

    db = SessionLocal()
    try:
        u = User(username=name, email=f"{name}@test.local", password_hash=hash_password("x" * 12),
                 status="active", is_active=True, signals_remaining=5)
        db.add(u)
        db.commit()
        db.refresh(u)
        return u.id
    finally:
        db.close()


def test_balance_and_risk_round_trip(initialized_db):
    from services.shared_profile import get_trading_profile, set_balance, set_risk_pct

    uid = _user("sharedwallet")
    assert get_trading_profile(uid)["has_account"] is False
    set_balance(uid, 2500)
    prof = set_risk_pct(uid, 0.75)
    assert prof["balance"] == 2500 and prof["risk_pct"] == 0.75 and prof["has_account"]


def test_stats_and_history_from_outcomes(initialized_db):
    from db.models import PredictionReview, SignalOutcome
    from db.session import SessionLocal
    from services.shared_profile import user_history, user_stats

    uid = _user("sharedstats")
    db = SessionLocal()
    try:
        now = datetime.utcnow()
        for action, outcome, r in (("BUY_BIAS", "TP_BEFORE_SL", 1.5), ("SELL_BIAS", "SL_BEFORE_TP", -1.0),
                                   ("BUY_BIAS", "EXPIRED", 0.3), ("NO_TRADE", None, None)):
            rev = PredictionReview(user_id=uid, symbol="EURUSD", predicted_action=action,
                                   entry_price=1.1, evaluate_at=now, created_at=now - timedelta(hours=1))
            db.add(rev)
            db.flush()
            if outcome:
                db.add(SignalOutcome(prediction_id=rev.id, rule_direction="BUY", entry_price=1.1,
                                     outcome=outcome, r_multiple=r))
        db.commit()
    finally:
        db.close()

    stats = user_stats(uid)
    assert stats["analyses"] == 4 and stats["trade_signals"] == 3
    assert (stats["wins"], stats["losses"]) == (2, 1)
    assert stats["win_rate"] == 66.7
    assert len(user_history(uid)) == 4


def test_web_signal_copied_to_telegram(monkeypatch):
    import app as app_module

    sent = []
    monkeypatch.setattr("services.notifier.notify_user", lambda uid, text: sent.append((uid, text)) or True)
    monkeypatch.setattr("services.core_api_client.format_signal_message", lambda r: "EURUSD BUY")

    class InlineThread:
        def __init__(self, target, **kw):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(app_module.threading, "Thread", InlineThread)
    app_module._send_web_signal_to_telegram(7, {"decision": {"action": "BUY_BIAS"}})
    app_module._send_web_signal_to_telegram(7, {"decision": {"action": "NO_TRADE"}})
    assert len(sent) == 1 and sent[0][0] == 7 and "From your web analysis" in sent[0][1]
