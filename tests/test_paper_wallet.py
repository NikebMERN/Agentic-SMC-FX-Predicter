# tests/test_paper_wallet.py
"""Paper wallet: ENTERED sizes the trade from the balance; stop/target moves the balance once."""
from datetime import datetime, timedelta

import pandas as pd

from tests.helpers import auth, register_and_login


def _user(client, admin_token, name="walletuser"):
    body = register_and_login(client, admin_token, username=name, email=f"{name}@test.local", password="Passw0rd!xyz")
    token = body["token"]
    res = client.put("/my/trading-profile", headers=auth(token), json={"balance": 1000, "risk_pct": 1})
    assert res.status_code == 200, res.get_json()
    return body["user_id"], token


def _review(user_id, action="BUY_BIAS", entry=1.1000, stop=1.0950, target=1.1100, at=None):
    from db.models import PredictionReview
    from db.session import SessionLocal

    at = at or datetime.utcnow() - timedelta(minutes=30)
    db = SessionLocal()
    row = PredictionReview(user_id=user_id, symbol="EURUSD", interval="5min", horizon="intraday",
                           predicted_action=action, predicted_confidence=0.7, entry_price=entry,
                           invalidation_price=stop, target_price=target, predicted_at=at,
                           evaluate_at=at + timedelta(hours=2), status="pending")
    db.add(row)
    db.commit()
    rid = row.id
    db.close()
    return rid


def _candles(lows_highs, start):
    idx = pd.date_range(start, periods=len(lows_highs), freq="5min")
    lows = [lo for lo, _ in lows_highs]
    highs = [hi for _, hi in lows_highs]
    mid = [(lo + hi) / 2 for lo, hi in lows_highs]
    return pd.DataFrame({"Open": mid, "High": highs, "Low": lows, "Close": mid}, index=idx)


def test_first_hit_prefers_stop_on_a_candle_that_touches_both():
    from services.paper_wallet import first_hit

    df = _candles([(1.0990, 1.1010), (1.0940, 1.1110)], "2026-01-05 09:00")
    assert first_hit(df, "BUY", 1.0950, 1.1100) == "stop"
    df = _candles([(1.0990, 1.1010), (1.1000, 1.1110)], "2026-01-05 09:00")
    assert first_hit(df, "BUY", 1.0950, 1.1100) == "target"
    df = _candles([(1.0990, 1.1010)], "2026-01-05 09:00")
    assert first_hit(df, "SELL", 1.1050, 1.0900) is None


def test_entered_trade_is_sized_then_target_moves_balance_once(client, admin_token, monkeypatch):
    import engine.data as data
    from services import paper_wallet

    uid, token = _user(client, admin_token, "wallettp")
    rid = _review(uid)
    res = client.post(f"/my/reviews/{rid}/feedback", headers=auth(token),
                      json={"feedback": "ENTERED", "kind": "trade_entry"})
    assert res.status_code in (200, 201), res.get_json()
    assert "lots" in (res.get_json().get("message") or "")

    w = client.get("/my/wallet", headers=auth(token)).get_json()
    assert len(w["open"]) == 1
    pos = w["open"][0]
    # 1% of $1000 = $10 risk over a 50-pip stop -> 0.02 lots; 100-pip target -> about $20.
    assert pos["lot_size"] == 0.02 and pos["risk_amount"] <= 10.0 and pos["reward_amount"] > pos["risk_amount"]

    start = data.utc_to_data_clock(datetime.utcnow()).floor("5min")
    hit = _candles([(1.0990, 1.1010), (1.1020, 1.1105)], start + pd.Timedelta(minutes=5))
    monkeypatch.setattr(data, "get_data", lambda *a, **k: (hit, "test"))
    monkeypatch.setattr(paper_wallet, "_notify", lambda pos: None)
    assert paper_wallet.check_open_positions() == 1
    assert paper_wallet.check_open_positions() == 0  # settled only once

    w = client.get("/my/wallet", headers=auth(token)).get_json()
    done = w["positions"][0]
    assert done["status"] == "won" and done["pnl"] == pos["reward_amount"]
    assert w["balance"] == round(1000 + pos["reward_amount"], 2)
    assert done["balance_before"] == 1000 and done["balance_after"] == w["balance"]


def test_user_report_settles_when_price_hit_neither(client, admin_token, monkeypatch):
    import engine.data as data
    from services import paper_wallet

    uid, token = _user(client, admin_token, "walletrep")
    rid = _review(uid, action="SELL_BIAS", entry=1.1000, stop=1.1050, target=1.0900)
    client.post(f"/my/reviews/{rid}/feedback", headers=auth(token), json={"feedback": "ENTERED", "kind": "trade_entry"})
    quiet = _candles([(1.0990, 1.1010)] * 3, data.utc_to_data_clock(datetime.utcnow()).floor("5min"))
    monkeypatch.setattr(data, "get_data", lambda *a, **k: (quiet, "test"))
    monkeypatch.setattr(paper_wallet, "_notify", lambda pos: None)

    risk = client.get("/my/wallet", headers=auth(token)).get_json()["open"][0]["risk_amount"]
    res = client.post(f"/my/reviews/{rid}/feedback", headers=auth(token), json={"feedback": "FAILED", "kind": "outcome"})
    assert res.status_code in (200, 201), res.get_json()
    w = client.get("/my/wallet", headers=auth(token)).get_json()
    assert w["positions"][0]["status"] == "lost"
    assert w["balance"] == round(1000 - risk, 2)


def test_no_balance_means_no_wallet_position(client, admin_token):
    from services.paper_wallet import open_position

    body = register_and_login(client, admin_token, username="walletnone", email="walletnone@test.local",
                              password="Passw0rd!xyz")
    uid = body["user_id"]
    pos, msg = open_position(uid, _review(uid))
    assert pos is None and "balance" in msg


def test_confirmation_alert_sizes_lot_from_user_balance(client, admin_token):
    from services.confirmation_monitor import _user_sizing
    from services.notification_queue import format_confirmation_message

    uid, _ = _user(client, admin_token, "walletconf")
    sizing = _user_sizing(uid, "EURUSD", {"entry": 1.1000, "stop_loss": 1.0950, "take_profit": 1.1100})
    assert sizing["lot_size"] == 0.02 and sizing["balance"] == 1000
    text = format_confirmation_message({"symbol": "EURUSD", "direction": "BUY", **sizing})
    assert "Lot size: 0.02" in text and "balance $1,000.00" in text
