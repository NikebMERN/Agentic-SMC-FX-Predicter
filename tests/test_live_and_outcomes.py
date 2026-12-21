# tests/test_live_and_outcomes.py
"""2-hour average verdicts, the UTC/New York candle clock, live candles, local restart."""
from datetime import datetime, timedelta

import pandas as pd

from tests.helpers import auth, register_and_login


def _frame(closes, start="2026-01-05 09:00", freq="5min", spread=0.0002):
    idx = pd.date_range(start, periods=len(closes), freq=freq)
    return pd.DataFrame({
        "Open": closes, "High": [c + spread for c in closes],
        "Low": [c - spread for c in closes], "Close": closes,
    }, index=idx)


def test_buy_judged_on_two_hour_average_not_last_candle():
    from services.prediction_review import verify_candles, parse_horizon

    assert parse_horizon("intraday")[1] == 2
    # Price rises for most of the window, then one spike down at the very end.
    closes = [1.1000 + 0.0003 * i for i in range(23)] + [1.0985]
    r = verify_candles(_frame(closes), entry=1.1000, invalidation=1.0950, target=1.1200,
                       predicted_action="BUY_BIAS", atr=0.0010)
    assert r["end_price"] < 1.1000  # the last close alone would say "wrong"
    assert r["average_price"] > 1.1000
    assert r["actual_direction"] == "UP" and r["was_correct"] is True


def test_sell_against_average_is_wrong_and_stop_first_is_wrong():
    from services.prediction_review import verify_candles

    up = [1.1000 + 0.0002 * i for i in range(24)]
    r = verify_candles(_frame(up), entry=1.1000, invalidation=1.1200, target=1.0900,
                       predicted_action="SELL_BIAS", atr=0.0010)
    assert r["actual_direction"] == "UP" and r["was_correct"] is False
    stop = verify_candles(_frame(up), entry=1.1000, invalidation=1.1010, target=1.0900,
                          predicted_action="SELL_BIAS", atr=0.0010)
    assert stop["invalidation_hit"] and stop["was_correct"] is False


def test_target_hit_counts_as_correct_even_if_price_returns():
    from services.prediction_review import verify_candles

    closes = [1.1000, 1.1030, 1.1060, 1.0990, 1.0980, 1.0975]
    r = verify_candles(_frame(closes), entry=1.1000, invalidation=1.0900, target=1.1050,
                       predicted_action="BUY_BIAS", atr=0.0010)
    assert r["target_hit"] and r["was_correct"] is True


def test_utc_signal_time_maps_to_new_york_candle_clock():
    from engine.data import utc_to_data_clock

    # 15 Dec (winter, UTC-5) and 15 Jul (summer, UTC-4)
    assert str(utc_to_data_clock(datetime(2026, 12, 15, 18, 0))) == "2026-12-15 13:00:00"
    assert str(utc_to_data_clock(datetime(2026, 7, 15, 18, 0))) == "2026-07-15 14:00:00"


def test_review_waits_for_window_and_uses_candles_after_signal(client, monkeypatch):
    from db.models import PredictionReview
    from db.session import SessionLocal
    import services.prediction_review as pr

    predicted = datetime(2026, 1, 5, 14, 0)  # 09:00 New York
    db = SessionLocal()
    row = PredictionReview(symbol="EURUSD", interval="5min", horizon="intraday", predicted_action="BUY_BIAS",
                           predicted_confidence=0.7, entry_price=1.1000, invalidation_price=1.0950,
                           target_price=1.1300, predicted_at=predicted, evaluate_at=predicted + timedelta(hours=2),
                           status="pending")
    db.add(row)
    db.commit()
    rid = row.id
    db.close()

    # Before the signal (New York clock) price was far lower; after it, it rises.
    before = _frame([1.0500] * 24, start="2026-01-05 07:00")
    after = _frame([1.1000 + 0.0002 * i for i in range(30)], start="2026-01-05 09:05")
    monkeypatch.setattr(pr, "get_data", lambda *a, **k: (pd.concat([before, after]), "test"))
    monkeypatch.setattr(pr, "reconcile_training_record", lambda *a, **k: None)

    class Clock(datetime):
        now_value = predicted + timedelta(minutes=30)

        @classmethod
        def utcnow(cls):
            return cls.now_value

    monkeypatch.setattr(pr, "datetime", Clock)
    assert pr.verify_single_review(rid) is False  # 30 minutes in: no verdict yet
    Clock.now_value = predicted + timedelta(hours=2, minutes=5)
    assert pr.verify_single_review(rid) is True

    db = SessionLocal()
    row = db.query(PredictionReview).get(rid)
    assert row.was_correct is True and row.actual_direction == "UP"
    assert 1.1000 < row.actual_price < 1.1060  # average of the 2 hours after, not earlier candles
    assert row.market_verification.method == "avg_close_2h"
    db.close()


def test_live_candles_route(client, admin_token, monkeypatch):
    import services.live_candles as lc

    lc._cache.clear()
    monkeypatch.setattr(lc, "_fetch", lambda sym, iv, since, count=None: [
        {"time": 1797360000, "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.15, "complete": True},
        {"time": 1797360300, "open": 1.15, "high": 1.16, "low": 1.14, "close": 1.155, "complete": False},
    ])
    user = register_and_login(client, admin_token, username="liveuser", email="live@test.local", password="pw-live-12345")
    res = client.get("/api/market/candles/EURUSD?interval=5min&since=1797360000", headers=auth(user["token"]))
    assert res.status_code == 200, res.get_json()
    body = res.get_json()
    assert body["closes_at"] == 1797360600 and len(body["candles"]) == 2
    assert client.get("/api/market/candles/EURUSD?interval=7min", headers=auth(user["token"])).status_code == 400
    assert client.get("/api/market/candles/EURUSD?interval=5min").status_code == 401


def test_restart_local_runner_and_clear_message(client, admin_token, monkeypatch):
    import services.runtime_monitor as rm

    h = auth(admin_token)
    monkeypatch.delenv("SYSTEM_RESTART_WEBHOOK", raising=False)
    monkeypatch.setattr(rm, "_local_restart_handler", None)
    cap = client.get("/admin/api/system/restart", headers=h).get_json()
    monkeypatch.delenv("RENDER_API_KEY", raising=False)
    monkeypatch.setattr(rm, "_gunicorn_worker", False)
    cap = client.get("/admin/api/system/restart", headers=h).get_json()
    assert cap["available"] is False and "SINGLE_SERVICE" in cap["detail"]

    calls = []
    rm.register_local_restart(lambda: calls.append(1))
    monkeypatch.setattr("threading.Timer", lambda delay, fn: type("T", (), {"start": lambda self: fn()})())
    assert client.get("/admin/api/system/restart", headers=h).get_json()["mode"] == "local"
    res = client.post("/admin/api/system/restart", headers=h, json={"service": "all", "confirmation": "RESTART all"})
    assert res.status_code == 202 and calls == [1]
    rm.register_local_restart(None)


def test_cut_off_pair_list_is_ignored_and_gold_stays_default(client, admin_token):
    from utils import settings
    from utils.settings import get_supported_pairs

    settings.set("supported_pairs", "EURUSD,GBPUSD,X")  # what the old 512-char column left behind
    pairs = get_supported_pairs()
    assert "X" not in pairs and "XAUUSD" in pairs and "EURUSD" in pairs
    full = ",".join(get_supported_pairs())
    assert len(full) > 512
    res = client.post("/admin/api/settings", headers=auth(admin_token), json={"supported_pairs": full})
    assert res.status_code == 200
    assert settings.get("supported_pairs").endswith("XAUUSD")


def test_alembic_head_is_settings_text_migration():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    assert ScriptDirectory.from_config(Config("alembic.ini")).get_current_head() == "016_training_run_status"
