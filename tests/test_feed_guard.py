# tests/test_feed_guard.py
"""A rejected OANDA key: no request flood, one alert, saved candles on the chart."""
import time

import pytest
import requests

import engine.data as market_data
from services import feed_guard, live_candles, market_pricing, ops_alerts
from tests.helpers import auth, register_and_login


class Resp:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body or {}
        self.ok = status < 400
        self.text = str(self._body)

    def json(self):
        return self._body

    def raise_for_status(self):
        if not self.ok:
            raise requests.HTTPError(f"{self.status_code} error", response=self)


@pytest.fixture
def feed(monkeypatch):
    """OANDA configured but answering 401; returns the request log and the alerts sent."""
    calls, alerts = [], []
    state = {"handler": lambda url: Resp(401, {"errorMessage": "Insufficient authorization"})}

    def get(url, **kw):
        calls.append(url)
        return state["handler"](url)

    feed_guard._blocks.clear()
    ops_alerts._last_sent.clear()
    live_candles._cache.clear()
    market_data._provider_health.clear()
    for name, value in {"_account_id": None, "_instruments": None, "_prices": {},
                        "_candles_ok": {}, "_consecutive_failures": 0}.items():
        monkeypatch.setattr(market_pricing, name, value)
    monkeypatch.delenv("OANDA_ACCOUNT_ID", raising=False)
    monkeypatch.setattr("utils.config.OANDA_API_KEY", "token")
    monkeypatch.setattr(market_data, "OANDA_API_KEY", "token")
    monkeypatch.setattr(market_data, "ALPHA_VANTAGE_API_KEY", None)
    monkeypatch.setattr(market_data, "DATA_PROVIDER", "auto")
    monkeypatch.setattr(market_data.requests, "get", get)
    monkeypatch.setattr(market_pricing._session, "get", get)
    monkeypatch.setattr(ops_alerts, "_in_background", lambda fn: fn())
    monkeypatch.setattr(ops_alerts, "_stored_last_sent", lambda key: 0.0)
    monkeypatch.setattr("services.notification_service.notify_admins",
                        lambda **kw: alerts.append(kw["title"]) or 1)
    monkeypatch.setattr("services.notifier.notify_admin", lambda text: True)
    yield type("Feed", (), {"calls": calls, "alerts": alerts, "state": state})
    feed_guard._blocks.clear()
    ops_alerts._last_sent.clear()
    live_candles._cache.clear()
    market_data._provider_health.clear()


def test_rejected_key_is_not_retried_and_alerts_once(feed, synthetic_csv):
    for _ in range(5):
        market_data.get_data("TSTUSD", fetch=True)  # still served, from cache
        assert market_pricing.get_live_prices(["EURUSD"]) == {}
        with pytest.raises(live_candles.LiveCandlesUnavailable):
            live_candles.latest("ZZZUSD", "5min")
    assert len(feed.calls) == 1
    assert feed.alerts == ["OANDA API key rejected"]


def test_probe_after_the_pause_recovers_and_tells_admins(feed):
    with pytest.raises(feed_guard.ProviderBlocked):
        market_pricing._get("/v3/accounts")
    feed_guard._blocks["oanda"] = (time.time() - 1, "x")  # pause is over
    feed.state["handler"] = lambda url: Resp(200, {"accounts": [{"id": "A1"}]})
    assert market_pricing._account() == "A1"
    assert feed_guard.last_block_reason("oanda") is None
    assert feed.alerts[-1] == "Data feed working again: oanda"
    # A later outage is announced again.
    feed.state["handler"] = lambda url: Resp(401)
    with pytest.raises(feed_guard.ProviderBlocked):
        market_pricing._get("/v3/accounts")
    assert feed.alerts[-1] == "OANDA API key rejected"


def test_wrong_account_id_is_replaced_and_does_not_block_the_key(feed, monkeypatch):
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "WRONG")

    def handler(url):
        if url.endswith("/v3/accounts"):
            return Resp(200, {"accounts": [{"id": "RIGHT"}]})
        if "WRONG" in url:
            return Resp(401)
        if url.endswith("/instruments"):
            return Resp(200, {"instruments": [{"name": "EUR_USD"}]})
        return Resp(200, {"prices": [{"instrument": "EUR_USD", "bids": [{"price": "1.1"}],
                                      "asks": [{"price": "1.1001"}]}]})

    feed.state["handler"] = handler
    assert market_pricing.get_live_prices(["EURUSD"])["EURUSD"]["spread_pips"] == 1.0
    assert feed_guard.last_block_reason("oanda") is None and feed.alerts == []


def test_one_pricing_glitch_does_not_alert(feed):
    feed.state["handler"] = lambda url: Resp(503)
    market_pricing.get_live_prices(["EURUSD"])
    market_pricing.get_live_prices(["EURUSD"])
    assert feed.alerts == []
    market_pricing.get_live_prices(["EURUSD"])
    assert len(feed.alerts) == 1


def test_chart_gets_saved_candles_while_the_feed_is_down(feed, synthetic_csv):
    out = live_candles.latest("TSTUSD", "60min", count=300)
    assert out["stale"] is True and out["closes_at"] is None and len(out["candles"]) == 300
    times = [c["time"] for c in out["candles"]]
    assert times == sorted(set(times))
    with pytest.raises(live_candles.LiveCandlesUnavailable):
        live_candles.latest("TSTUSD", "60min", since=times[-1])


def test_alert_cooldown_survives_a_restart(initialized_db, monkeypatch):
    monkeypatch.setattr("services.notifier.notify_admin", lambda text: True)
    ops_alerts._last_sent.clear()
    assert ops_alerts.alert_admins("feed:restarttest", "T", "B", cooldown=86400) is True
    ops_alerts._last_sent.clear()  # what a redeploy does
    assert ops_alerts.alert_admins("feed:restarttest", "T", "B", cooldown=86400) is False


def test_alpha_vantage_plan_answer_pauses_it_and_hides_the_key(feed, monkeypatch):
    monkeypatch.setattr(market_data, "ALPHA_VANTAGE_API_KEY", "SECRETKEY")
    err = market_data._alpha_vantage_error({"Information": "key SECRETKEY: this is a premium endpoint"})
    assert isinstance(err, feed_guard.ProviderBlocked) and "SECRETKEY" not in str(err)
    assert feed_guard.blocked_reason("alphavantage")


def test_health_alert_does_not_repeat_when_some_pairs_are_cached(monkeypatch):
    from services import health_monitor as hm
    sent = []
    feed_guard._blocks.clear()
    monkeypatch.setattr(hm, "_send_alert", lambda kind, detail: sent.append(kind))
    monkeypatch.setattr(hm, "_counters", {"fetch": 0, "bot": 0})
    monkeypatch.setattr(hm, "_alerted", set())
    monkeypatch.setattr(hm, "_last_alert", {})
    for _ in range(4):
        for _ in range(3):
            hm.record_failure("fetch", "x")
        hm.record_success("fetch")
    assert sent == ["fetch"]


def test_routes_explain_missing_market_data(client, admin_token, monkeypatch):
    import app as app_module

    def down(*a, **k):
        raise market_data.DataUnavailableError("Live market data for EURUSD is unavailable right now.")

    user = register_and_login(client, admin_token, username="nodata", email="nodata@test.local",
                              password="pw-nodata-12345")
    h = auth(user["token"])
    client.post("/me/accept-disclosure", headers=h)
    before = client.get("/me", headers=h).get_json()["signals_remaining"]
    monkeypatch.setattr(app_module, "predict_symbol", down)
    res = client.post("/analyze", json={"symbol": "EURUSD"}, headers=h)
    assert res.status_code == 503 and "unavailable right now" in res.get_json()["error"]
    assert client.get("/me", headers=h).get_json()["signals_remaining"] == before


def test_no_pending_order_is_offered_on_stale_candles():
    from engine.chart_overlays import build_waiting_for
    analysis = {
        "price": 1.0700, "atr": 0.0004, "spread_pips": 0.8, "pools": [],
        "fvgs": [{"direction": "bearish", "bottom": 1.0710, "top": 1.0714, "time": None}],
        "valid_order_blocks": [], "breakers": [],
    }
    decision = {"action": "WAIT_FOR_CONFIRMATION", "direction": "bearish", "take_profit": 1.0650}
    zone = {"kind": "FVG", "low": 1.0710, "high": 1.0714, "time": None}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("engine.chart_overlays._aligned_zones", lambda *a: [zone])
        assert build_waiting_for(analysis, decision, "EURUSD")["limit_plan"]["acceptable"] is True
        assert build_waiting_for(analysis, decision, "EURUSD", data_valid=False)["limit_plan"] is None
