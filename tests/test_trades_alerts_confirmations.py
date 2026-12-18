"""My-trades performance, alert rules/scanner, and WAIT -> BUY/SELL Telegram notices."""
from datetime import datetime, timedelta
from unittest.mock import patch

from db.models import AlertEvent, AlertRule, ConfirmationWatch, WalletPosition
from db.session import SessionLocal
from tests.helpers import auth, register_and_login
from tests.test_paper_wallet import _review


def _user(client, admin_token, name):
    body = register_and_login(client, admin_token, username=name, email=f"{name}@test.local", password="Passw0rd!xyz")
    return body["user_id"], body["token"]


def _position(user_id, *, status, pnl, risk=10.0, before=None, after=None, minutes_ago=60, symbol="EURUSD", side="BUY"):
    rid = _review(user_id)
    at = datetime.utcnow() - timedelta(minutes=minutes_ago)
    db = SessionLocal()
    try:
        db.add(WalletPosition(
            user_id=user_id, prediction_id=rid, symbol=symbol, side=side, entry_price=1.1,
            stop_loss=1.095, take_profit=1.11, lot_size=0.02, risk_amount=risk, reward_amount=risk * 2,
            status=status, pnl=pnl, balance_before=before, balance_after=after,
            opened_at=at, closed_at=None if status == "open" else at + timedelta(minutes=30),
        ))
        db.commit()
    finally:
        db.close()


# ---------------- performance: my trades ----------------

def test_trade_performance_scores_closed_wallet_trades(client, admin_token):
    uid, token = _user(client, admin_token, "perftrades")
    _position(uid, status="won", pnl=20.0, before=1000, after=1020, minutes_ago=300, symbol="EURUSD")
    _position(uid, status="lost", pnl=-10.0, before=1020, after=1010, minutes_ago=200, symbol="XAUUSD", side="SELL")
    _position(uid, status="lost", pnl=-10.0, before=1010, after=1000, minutes_ago=100, symbol="EURUSD")
    _position(uid, status="open", pnl=None, minutes_ago=10)
    _position(uid, status="cancelled", pnl=0.0, minutes_ago=5)

    res = client.get("/my/performance/trades?days=30", headers=auth(token))
    assert res.status_code == 200, res.get_json()
    body = res.get_json()
    s = body["summary"]
    assert (s["trades"], s["closed"], s["open"], s["wins"], s["losses"]) == (5, 3, 1, 1, 2)
    assert s["net_pnl"] == 0.0 and s["net_r"] == 0.0
    assert s["win_rate"] == round(1 / 3, 3)
    assert s["profit_factor"] == 1.0
    assert s["max_drawdown"] == 20.0
    assert s["open_risk"] == 10.0
    assert [p["cum_pnl"] for p in body["equity"]] == [20.0, 10.0, 0.0]
    assert [p["r"] for p in body["equity"]] == [2.0, -1.0, -1.0]
    assert {r["key"]: r["pnl"] for r in body["by_pair"]} == {"EURUSD": 10.0, "XAUUSD": -10.0}
    assert len(body["open_trades"]) == 1 and len(body["recent_trades"]) == 3


def test_trade_performance_is_per_user_and_validates_days(client, admin_token):
    a, _ = _user(client, admin_token, "perfa")
    _, token_b = _user(client, admin_token, "perfb")
    _position(a, status="won", pnl=20.0)
    body = client.get("/my/performance/trades", headers=auth(token_b)).get_json()
    assert body["summary"]["trades"] == 0 and body["equity"] == []
    assert client.get("/my/performance/trades?days=abc", headers=auth(token_b)).status_code == 400
    assert client.get("/my/performance/trades").status_code == 401


# ---------------- alerts ----------------

def test_alert_rule_api_validates_and_round_trips(client, admin_token):
    _, token = _user(client, admin_token, "alertapi")
    h = auth(token)
    body = client.get("/api/alerts/rules", headers=h).get_json()
    assert body["rules"] == [] and body["telegram_linked"] is False and body["trading_style"] == "intraday"

    bad = client.post("/api/alerts/rules", headers=h, json={"pairs": [], "timeframes": ["60min"]})
    assert bad.status_code == 400 and "pair" in bad.get_json()["error"]
    bad = client.post("/api/alerts/rules", headers=h, json={"pairs": ["EURUSD"], "allowed_directions": ["HOLD"]})
    assert bad.status_code == 400

    res = client.post("/api/alerts/rules", headers=h, json={
        "pairs": ["eur/usd", "XAUUSD", "EURUSD"], "timeframes": ["15min", "60min"],
        "min_confidence": 0.65, "max_alerts_per_day": 5, "telegram_chat_id": "someone-else",
        "quiet_hours": {"start_hour": 22, "end_hour": 6},
    })
    assert res.status_code == 201, res.get_json()
    rid = res.get_json()["id"]
    rule = client.get("/api/alerts/rules", headers=h).get_json()["rules"][0]
    assert rule["pairs"] == ["EURUSD", "XAUUSD"] and rule["min_confidence"] == 0.65
    assert rule["quiet_hours"] == {"start_hour": 22, "end_hour": 6} and rule["sent_today"] == 0
    assert "telegram_chat_id" not in rule
    db = SessionLocal()
    try:
        assert db.query(AlertRule).get(rid).telegram_chat_id is None  # never someone else's chat
    finally:
        db.close()

    assert client.patch(f"/api/alerts/rules/{rid}", headers=h, json={"is_active": False}).status_code == 200
    assert client.patch(f"/api/alerts/rules/{rid}", headers=h, json={"min_confidence": 2}).status_code == 400
    assert client.get("/api/alerts/rules", headers=h).get_json()["rules"][0]["is_active"] is False

    _, other = _user(client, admin_token, "alertother")
    assert client.patch(f"/api/alerts/rules/{rid}", headers=auth(other), json={"is_active": True}).status_code == 404
    assert client.delete(f"/api/alerts/rules/{rid}", headers=auth(other)).status_code == 404
    assert client.delete(f"/api/alerts/rules/{rid}", headers=h).status_code == 200
    assert client.get("/api/alerts/rules", headers=h).get_json()["rules"] == []


def _signal(symbol="EURUSD", action="BUY_BIAS", conf=0.72, interval="60min"):
    return {"symbol": symbol, "interval": interval, "trading_style": "intraday",
            "decision": {"action": action, "confidence": conf, "entry": 1.1, "stop_loss": 1.095, "take_profit": 1.11}}


def test_alert_scan_uses_linked_chat_dedupes_and_respects_rules(client, admin_token):
    from services import alert_scanner

    uid, token = _user(client, admin_token, "alertscan")
    h = auth(token)
    client.post("/api/alerts/rules", headers=h, json={"pairs": ["EURUSD", "GBPUSD"], "timeframes": ["60min"], "min_confidence": 0.6})
    db = SessionLocal()
    try:  # pause any other users' rules from earlier tests
        db.query(AlertRule).filter(AlertRule.user_id != uid).update({"is_active": False})
        db.commit()
    finally:
        db.close()

    def fake_predict(pair, **_):
        return _signal(pair, "BUY_BIAS", 0.72) if pair == "EURUSD" else _signal(pair, "SELL_BIAS", 0.55)

    from services.user_access import remaining_quota
    before = remaining_quota(uid)
    sent = []
    with (
        patch.object(alert_scanner, "predict_symbol", side_effect=fake_predict),
        patch.object(alert_scanner, "send_message", side_effect=lambda chat, text: sent.append((chat, text)) or True),
        patch("services.telegram_link.get_chat_id", return_value="chat-42"),
    ):
        assert alert_scanner.run_alert_scan() == 1      # GBPUSD below min confidence
        assert alert_scanner.run_alert_scan() == 0      # same EURUSD signal: not repeated
    assert sent and sent[0][0] == "chat-42" and "EURUSD BUY" in sent[0][1]
    assert remaining_quota(uid) == before - 1  # one prediction per alert sent, none for no-signal pairs

    events = client.get("/api/alerts/events", headers=h).get_json()["events"]
    assert len(events) == 1 and events[0]["symbol"] == "EURUSD" and events[0]["status"] == "SENT"
    from services.notification_service import list_notifications
    assert any(n["kind"] == "signal_alert" for n in list_notifications(uid))
    assert client.get("/api/alerts/rules", headers=h).get_json()["rules"][0]["sent_today"] == 1


def test_alert_scan_without_telegram_still_notifies_on_website(client, admin_token):
    from services import alert_scanner

    uid, token = _user(client, admin_token, "alertweb")
    client.post("/api/alerts/rules", headers=auth(token), json={"pairs": ["USDJPY"], "timeframes": ["15min"]})
    db = SessionLocal()
    try:
        db.query(AlertRule).filter(AlertRule.user_id != uid).update({"is_active": False})
        db.commit()
    finally:
        db.close()
    send = patch.object(alert_scanner, "send_message", return_value=True)
    with patch.object(alert_scanner, "predict_symbol", return_value=_signal("USDJPY", interval="15min")), send as s:
        assert alert_scanner.run_alert_scan() == 1
        s.assert_not_called()
    db = SessionLocal()
    try:
        ev = db.query(AlertEvent).join(AlertRule).filter(AlertRule.user_id == uid).one()
        assert ev.status == "SENT" and "not linked" in ev.error_message
    finally:
        db.close()


def test_alert_check_now_explains_each_pair(client, admin_token):
    from services import alert_scanner

    _, token = _user(client, admin_token, "alertcheck")
    h = auth(token)
    rid = client.post("/api/alerts/rules", headers=h, json={"pairs": ["EURUSD", "GBPUSD"], "timeframes": ["60min"]}).get_json()["id"]
    results = {"EURUSD": _signal("EURUSD"), "GBPUSD": _signal("GBPUSD", "WAIT_FOR_CONFIRMATION", 0.7)}
    with patch.object(alert_scanner, "predict_symbol", side_effect=lambda p, **_: results[p]):
        body = client.post(f"/api/alerts/rules/{rid}/check", headers=h).get_json()
    assert body["predictions_used"] == 2 and body["trading_style"] == "intraday"
    by = {r["symbol"]: r for r in body["results"]}
    assert by["EURUSD"]["would_alert"] is True
    assert by["GBPUSD"]["would_alert"] is False and "Not a BUY/SELL" in by["GBPUSD"]["reason"]


# ---------------- WAIT -> BUY/SELL Telegram ----------------

def _wait(symbol="EURUSD"):
    return {"symbol": symbol, "interval": "5min", "strategy": "both", "trading_style": "intraday",
            "decision": {"action": "WAIT_FOR_CONFIRMATION", "confidence": 0.55, "entry": 1.1,
                         "invalidation_price": 1.095, "target_liquidity": 1.11,
                         "reasoning": ["Awaiting MSS/CHoCH confirmation"]},
            "prediction": {"score": 60}, "candle_snapshot": []}


def _confirmed(symbol="EURUSD", action="SELL_BIAS"):
    out = _wait(symbol)
    out["decision"] = {"action": action, "confidence": 0.7, "entry": 1.1, "invalidation_price": 1.105,
                       "target_liquidity": 1.09, "reasoning": ["MSS bearish confirmed"]}
    return out


def _accept_disclosure(uid):
    from db.models import User
    db = SessionLocal()
    try:
        db.query(User).get(uid).risk_disclosure_accepted_at = datetime.utcnow()
        db.commit()
    finally:
        db.close()


def test_wait_turning_sell_sends_one_telegram_message(client, admin_token):
    from services.confirmation_monitor import scan_watches
    from services.prediction_record import record_prediction_from_result

    uid, token = _user(client, admin_token, "waitflip")
    _accept_disclosure(uid)
    first = record_prediction_from_result(user_id=uid, result=_wait("GBPUSD"), source="web")
    second = record_prediction_from_result(user_id=uid, result=_wait("GBPUSD"), source="web")
    assert first and second
    db = SessionLocal()
    try:
        watches = db.query(ConfirmationWatch).filter(ConfirmationWatch.user_id == uid, ConfirmationWatch.status == "watching").all()
        assert len(watches) == 1  # re-analysing the same pair refreshes the watch
        assert watches[0].source_review_id == second.id
        # other users' watches are not part of this test
        db.query(ConfirmationWatch).filter(ConfirmationWatch.user_id != uid, ConfirmationWatch.status == "watching").update({"status": "expired"})
        db.commit()
    finally:
        db.close()

    listed = client.get("/my/confirmations", headers=auth(token)).get_json()
    assert [w["status"] for w in listed["watches"]] == ["watching"]

    messages = []
    with (
        patch("services.confirmation_monitor._run_predict", return_value=_confirmed("GBPUSD")),
        patch("services.notification_queue.notify_user", side_effect=lambda u, text: messages.append((u, text)) or True),
    ):
        assert scan_watches(force=True) == 1
        assert scan_watches(force=True) == 0
    assert len(messages) == 1 and messages[0][0] == uid
    assert messages[0][1].startswith("✅ READY TO ENTER - GBPUSD SELL")
    assert "changed to SELL" in messages[0][1]
    w = client.get("/my/confirmations", headers=auth(token)).get_json()["watches"][0]
    assert w["status"] == "confirmed" and w["confirmed_action"] == "SELL_BIAS" and w["notified_at"]


def test_watch_can_be_cancelled(client, admin_token):
    from services.prediction_record import record_prediction_from_result

    uid, token = _user(client, admin_token, "waitstop")
    _accept_disclosure(uid)
    record_prediction_from_result(user_id=uid, result=_wait("AUDUSD"), source="web")
    wid = client.get("/my/confirmations", headers=auth(token)).get_json()["watches"][0]["id"]
    _, other = _user(client, admin_token, "waitother")
    assert client.post(f"/my/confirmations/{wid}/cancel", headers=auth(other)).status_code == 404
    assert client.post(f"/my/confirmations/{wid}/cancel", headers=auth(token)).status_code == 200
    assert client.get("/my/confirmations", headers=auth(token)).get_json()["watches"][0]["status"] == "cancelled"
    assert client.post(f"/my/confirmations/{wid}/cancel", headers=auth(token)).status_code == 404


def test_alerts_follow_settings_style_and_need_predictions(client, admin_token):
    from services import alert_scanner
    from services.user_access import remaining_quota

    uid, token = _user(client, admin_token, "alertstyle")
    h = auth(token)
    client.put("/my/preferences", headers=h, json={"trading_style": "swing"})
    rid = client.post("/api/alerts/rules", headers=h, json={"pairs": ["EURUSD", "GBPUSD", "AUDUSD"]}).get_json()["id"]
    assert client.get("/api/alerts/rules", headers=h).get_json()["rules"][0]["trading_style"] == "swing"

    calls = []

    def fake(pair, **kw):
        calls.append(kw.get("trading_style"))
        if pair == "AUDUSD":
            raise RuntimeError("no data")
        return _signal(pair)

    db = SessionLocal()
    try:
        from db.models import User
        db.query(User).filter(User.id == uid).update({"signals_remaining": 3})
        db.commit()
    finally:
        db.close()
    with patch.object(alert_scanner, "predict_symbol", side_effect=fake):
        body = client.post(f"/api/alerts/rules/{rid}/check", headers=h).get_json()
    assert set(calls) == {"swing"} and body["predictions_used"] == 2  # the failed pair was refunded
    assert remaining_quota(uid) == 1
    assert "Analysis failed" in next(r for r in body["results"] if r["symbol"] == "AUDUSD")["error"]

    with patch.object(alert_scanner, "predict_symbol", side_effect=fake):
        short = client.post(f"/api/alerts/rules/{rid}/check", headers=h)
    assert short.status_code == 429 and "3" in short.get_json()["error"] and remaining_quota(uid) == 1

    # background scan skips users with no predictions left, without analyzing
    db = SessionLocal()
    try:
        from db.models import User
        db.query(User).filter(User.id == uid).update({"signals_remaining": 0})
        db.query(AlertRule).filter(AlertRule.user_id != uid).update({"is_active": False})
        db.commit()
    finally:
        db.close()
    calls.clear()
    with patch.object(alert_scanner, "predict_symbol", side_effect=fake):
        assert alert_scanner.run_alert_scan() == 0
    assert calls == []


def test_ready_to_enter_costs_one_prediction_and_pauses_at_zero(client, admin_token):
    from services.confirmation_monitor import scan_watches
    from services.prediction_record import record_prediction_from_result
    from services.user_access import remaining_quota
    from db.models import User

    uid, token = _user(client, admin_token, "waitquota")
    _accept_disclosure(uid)
    record_prediction_from_result(user_id=uid, result=_wait("NZDUSD"), source="web")
    db = SessionLocal()
    try:
        db.query(ConfirmationWatch).filter(ConfirmationWatch.user_id != uid, ConfirmationWatch.status == "watching").update({"status": "expired"})
        db.query(User).filter(User.id == uid).update({"signals_remaining": 0})
        db.commit()
    finally:
        db.close()
    checks = []
    with (
        patch("services.confirmation_monitor._run_predict", side_effect=lambda row: checks.append(1) or _confirmed("NZDUSD")),
        patch("services.notification_queue.notify_user", return_value=True),
    ):
        assert scan_watches(force=True) == 0 and checks == []  # paused: no predictions left
        db = SessionLocal()
        try:
            db.query(User).filter(User.id == uid).update({"signals_remaining": 2})
            db.commit()
        finally:
            db.close()
        assert scan_watches(force=True) == 1
    assert remaining_quota(uid) == 1
