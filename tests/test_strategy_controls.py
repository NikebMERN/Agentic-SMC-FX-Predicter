# tests/test_strategy_controls.py
"""Confidence strictness, user preferences, admin risk controls, performance curve,
timeframe breakdowns, chart overlays and the opportunity scanner."""
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from tests.helpers import auth, register_and_login

DATA = Path(__file__).resolve().parents[1] / "data" / "EURUSD_15min.csv"


# --- strictness ---------------------------------------------------------------

def test_confidence_maps_to_levels(initialized_db):
    from engine.strictness import for_confidence

    assert for_confidence(None) is None
    assert for_confidence(40).level == "very_aggressive"
    assert for_confidence(50).level == "aggressive"
    assert for_confidence(60).level == "standard"
    strict = for_confidence(80)
    assert strict.level == "strict" and strict.min_rr == 2.0 and strict.require_execution
    assert for_confidence(0.6).min_confidence == pytest.approx(0.6)
    # Below the admin floor is clamped up, never down to zero rules.
    assert for_confidence(5).min_confidence >= 0.35


def test_safety_vetoes_are_never_soft():
    from engine.strictness import split_vetoes

    vetoes = [
        "VETO: spread exceeds threshold",
        "VETO: candle data invalid",
        "VETO: higher timeframe conflict",
        "VETO: structural invalidation exceeds maximum stop distance",
        "VETO: confidence 40% below 55%",
        "VETO: risk/reward 1.0 below 1.5",          # under the 1.2 absolute floor
        "VETO: longs only valid in discount; price is in premium",
        "VETO: Outside intraday kill zones",
        "VETO: risk/reward 1.3 below 1.5",
    ]
    hard, soft = split_vetoes(vetoes, rr=1.3)
    assert "VETO: longs only valid in discount; price is in premium" in soft
    assert "VETO: Outside intraday kill zones" in soft
    for v in vetoes[:5]:
        assert v in hard
    hard_low_rr, _ = split_vetoes(["VETO: risk/reward 1.0 below 1.5"], rr=1.0)
    assert hard_low_rr


@pytest.mark.skipif(not DATA.exists(), reason="cached candles not present")
def test_lower_confidence_never_gives_fewer_trades(initialized_db):
    from engine import confluence
    from engine.backtest import MIN_WARMUP
    from engine.strictness import for_confidence
    from services.threshold_service import resolve_thresholds_model

    df = pd.read_csv(DATA, index_col=0, parse_dates=True)
    th = resolve_thresholds_model("EURUSD", "15min", "intraday")
    counts = {c: 0 for c in (35, 60, 85)}
    for end in range(MIN_WARMUP, min(len(df) - 1, MIN_WARMUP + 400), 50):
        a = confluence.analyze(df.iloc[: end + 1], "EURUSD", interval="15min", thresholds=th, trading_style="intraday")
        a["trading_style"] = "intraday"
        a["structure_atr"] = float(a.get("atr") or 0)
        a["spread_pips"] = 0.8
        for c in counts:
            d = confluence.decide(a, None, thresholds=th, strictness=for_confidence(c))
            counts[c] += d["action"] in ("BUY_BIAS", "SELL_BIAS")
            if d["relaxed_rules"]:
                assert c < 55, "only aggressive levels may relax rules"
                assert not any("spread" in r.lower() or "candle" in r.lower() for r in d["relaxed_rules"])
            assert d["strictness"]["level"] == for_confidence(c).level
    assert counts[35] >= counts[60] >= counts[85]


# --- timeframe breakdown --------------------------------------------------------

def test_custom_breakdown_normalizes_and_validates():
    from engine.trading_style import analysis_options, normalize_breakdown

    assert normalize_breakdown({"bias": "4h", "structure": "1h", "entry": "15m", "execution": "5m"}) == {
        "bias": "240min", "structure": "60min", "entry": "15min", "execution": "5min",
    }
    with pytest.raises(ValueError):
        normalize_breakdown({"bias": "5m", "structure": "1h", "entry": "15m", "execution": "5m"})
    with pytest.raises(ValueError):
        normalize_breakdown({"bias": "15m", "structure": "15m", "entry": "15m", "execution": "5m"})
    opts = analysis_options()
    assert {s["value"] for s in opts["styles"]} == {"scalping", "intraday", "swing"}
    assert {s["value"] for s in opts["strategies"]} == {"both", "smc", "ict"}


# --- preferences API ----------------------------------------------------------------

def test_preferences_round_trip_and_validation(client, admin_token):
    user = register_and_login(client, admin_token, username="prefs", email="prefs@test.local", password="pw-prefs-12345")
    h = auth(user["token"])

    res = client.get("/my/preferences", headers=h)
    assert res.status_code == 200
    body = res.get_json()
    assert body["preferences"]["strategy"] == "both"
    assert body["limits"]["max_risk_pct"] > 0

    res = client.put("/my/preferences", headers=h, json={
        "strategy": "ict", "trading_style": "daily", "timeframe_mode": "custom",
        "timeframes": {"bias": "D1", "structure": "4h", "entry": "1h", "execution": "15m"},
        "min_confidence": 70,
    })
    assert res.status_code == 200, res.get_json()
    p = res.get_json()["preferences"]
    assert p["trading_style"] == "swing" and p["timeframes"]["bias"] == "daily"
    assert res.get_json()["strictness"]["level"] == "strict"

    bad = client.put("/my/preferences", headers=h, json={"timeframes": {"bias": "5m", "structure": "1h", "entry": "1h", "execution": "1m"}})
    assert bad.status_code == 400 and "higher to lower" in bad.get_json()["error"]
    assert client.put("/my/preferences", headers=h, json={"min_confidence": 99}).status_code == 400
    assert client.put("/my/preferences", headers=h, json={"strategy": "magic"}).status_code == 400

    s = client.get("/my/strictness?confidence=40", headers=h).get_json()
    assert s["strictness"]["level"] == "very_aggressive"


def test_invalid_breakdown_does_not_cost_quota(client, admin_token):
    user = register_and_login(client, admin_token, username="tfq", email="tfq@test.local", password="pw-tfq-123456", quota=3)
    h = auth(user["token"])
    before = client.get("/me", headers=h).get_json()["signals_remaining"]
    res = client.post("/analyze", headers=h, json={
        "symbol": "EURUSD", "fetch": False,
        "timeframes": {"bias": "1m", "structure": "1h", "entry": "15m", "execution": "5m"},
    })
    assert res.status_code == 400
    assert client.get("/me", headers=h).get_json()["signals_remaining"] == before


# --- admin risk controls ----------------------------------------------------------

def test_admin_risk_controls_bounds_and_enforcement(client, admin_token):
    from services.shared_profile import set_risk_pct

    h = auth(admin_token)
    res = client.get("/admin/api/risk-controls", headers=h)
    assert res.status_code == 200
    keys = {c["key"] for c in res.get_json()["controls"]}
    assert {"max_risk_pct", "daily_loss_limit_pct", "max_trades_per_day", "min_final_confidence"} <= keys

    unsafe = client.put("/admin/api/risk-controls", headers=h, json={"max_risk_pct": 20})
    assert unsafe.status_code == 400 and "Max risk per trade" in unsafe.get_json()["error"]

    ok = client.put("/admin/api/risk-controls", headers=h, json={"max_risk_pct": 0.5, "disabled_pairs": ["usdtry"]})
    assert ok.status_code == 200
    data = ok.get_json()
    assert next(c for c in data["controls"] if c["key"] == "max_risk_pct")["value"] == 0.5
    assert data["kill_switch"]["disabled_pairs"] == ["USDTRY"]

    user = register_and_login(client, admin_token, username="capped", email="capped@test.local", password="pw-capped-1234")
    bad = client.put("/my/trading-profile", headers=auth(user["token"]), json={"risk_pct": 1.0})
    assert bad.status_code == 400
    with pytest.raises(ValueError):
        set_risk_pct(client.get("/me", headers=auth(user["token"])).get_json()["user_id"], 0.9)

    # Kill switch blocks the scanner before any quota is spent.
    client.put("/admin/api/risk-controls", headers=h, json={"predictions_enabled": False})
    try:
        before = client.get("/me", headers=auth(user["token"])).get_json()["signals_remaining"]
        res = client.post("/opportunities", headers=auth(user["token"]), json={})
        assert res.status_code == 503
        assert client.get("/me", headers=auth(user["token"])).get_json()["signals_remaining"] == before
    finally:
        client.put("/admin/api/risk-controls", headers=h, json={
            "predictions_enabled": True, "max_risk_pct": 1.0, "disabled_pairs": [],
        })


# --- performance curve --------------------------------------------------------------

def test_performance_curve_from_verified_outcomes(client, admin_token):
    from db.models import PredictionReview, SignalOutcome
    from db.session import SessionLocal

    user = register_and_login(client, admin_token, username="perf", email="perf@test.local", password="pw-perf-123456")
    h = auth(user["token"])
    uid = client.get("/me", headers=h).get_json()["user_id"]
    client.put("/my/trading-profile", headers=h, json={"balance": 1000, "risk_pct": 1})
    db = SessionLocal()
    try:
        now = datetime.utcnow()
        for i, (outcome, r) in enumerate((("TP_BEFORE_SL", 2.0), ("SL_BEFORE_TP", -1.0), ("TP", 1.5), (None, None))):
            rev = PredictionReview(user_id=uid, symbol="EURUSD", predicted_action="BUY_BIAS", entry_price=1.1,
                                   risk_reward_planned=2.0, evaluate_at=now, created_at=now - timedelta(hours=10 - i))
            db.add(rev)
            db.flush()
            if outcome:
                db.add(SignalOutcome(prediction_id=rev.id, rule_direction="BUY", entry_price=1.1, outcome=outcome, r_multiple=r))
        db.commit()
    finally:
        db.close()

    body = client.get("/my/performance?days=30", headers=h).get_json()
    s = body["summary"]
    assert (s["wins"], s["losses"], s["pending"]) == (2, 1, 1)
    assert s["total_r"] == 2.5 and s["total_usd"] == 25.0
    assert [p["cum_r"] for p in body["equity"]] == [2.0, 1.0, 2.5]
    assert s["max_drawdown_r"] == 1.0 and s["profit_factor"] == 3.5

    admin = client.get("/admin/api/performance/curve?days=30", headers=auth(admin_token))
    assert admin.status_code == 200 and admin.get_json()["summary"]["verified"] >= 3


# --- chart overlays ------------------------------------------------------------------

@pytest.mark.skipif(not DATA.exists(), reason="cached candles not present")
def test_chart_and_waiting_for_shapes(initialized_db):
    from engine import confluence
    from engine.chart_overlays import build_chart, build_waiting_for

    df = pd.read_csv(DATA, index_col=0, parse_dates=True).iloc[-600:]
    a = confluence.analyze(df, "EURUSD", interval="15min", trading_style="intraday")
    assert build_waiting_for(a, {"action": "BUY_BIAS"}, "EURUSD") is None
    wait = build_waiting_for(a, {"action": "WAIT_FOR_CONFIRMATION", "direction": "bullish",
                                 "vetoes": ["VETO: Missing recent displaced MSS/CHoCH after sweep"]}, "EURUSD")
    assert wait["direction"] in ("BUY", "SELL") and isinstance(wait["conditions"], list)
    if wait.get("limit_plan"):
        plan = wait["limit_plan"]
        assert plan["order"] in ("BUY LIMIT", "SELL LIMIT") and plan["sl_pips"] >= 5
    chart = build_chart(a, {"action": "WAIT_FOR_CONFIRMATION"}, "EURUSD", "15min", waiting_for=wait)
    assert 0 < len(chart["candles"]) <= 160
    times = [c["time"] for c in chart["candles"]]
    assert times == sorted(times) and isinstance(times[0], int)
    assert chart["timezone"] == "UTC"


# --- scanner classification ----------------------------------------------------------

def test_opportunity_buckets():
    from services.opportunities import _classify

    buy = _classify({"symbol": "EURUSD", "decision": {"action": "BUY_BIAS", "confidence": 0.7}})
    pend = _classify({"symbol": "GBPUSD", "decision": {"action": "WAIT_FOR_CONFIRMATION", "confidence": 0.6},
                      "waiting_for": {"limit_plan": {"acceptable": True, "order": "BUY LIMIT", "risk_reward": 2}}})
    watch = _classify({"symbol": "USDJPY", "decision": {"action": "WAIT_FOR_CONFIRMATION", "confidence": 0.6},
                       "waiting_for": {"summary": "sweep"}})
    skip = _classify({"symbol": "AUDUSD", "decision": {"action": "NO_TRADE"}})
    assert [r["bucket"] for r in (buy, pend, watch, skip)] == ["enter_now", "pending", "watch", "skip"]
    assert pend["how"] == "Place a BUY LIMIT now"


def test_scan_runs_in_background_and_charges_once(client, admin_token, monkeypatch):
    import time as _time

    import services.opportunities as opp

    calls = []

    def fake_scan(style, strategy, *, balance=None, risk_pct=None, min_confidence=None, progress=None, **kw):
        calls.append(style)
        if progress:
            progress(1, 2)
        _time.sleep(0.3)
        return {"best": {"symbol": "EURUSD"}, "opportunities": [], "message": "Best now: EURUSD"}

    monkeypatch.setattr(opp, "scan", fake_scan)
    user = register_and_login(client, admin_token, username="scanjob", email="scanjob@test.local", password="pw-scanjob-123")
    h = auth(user["token"])
    client.put("/my/preferences", headers=h, json={"min_confidence": 61})
    before = client.get("/me", headers=h).get_json()["signals_remaining"]

    started = client.post("/opportunities", headers=h, json={})
    assert started.status_code == 202 and started.get_json()["status"] == "running"
    # A second click while running neither starts another scan nor costs quota.
    again = client.post("/opportunities", headers=h, json={})
    assert again.get_json()["status"] == "running"
    for _ in range(50):
        res = client.post("/opportunities", headers=h, json={"poll": True}).get_json()
        if res["status"] == "done":
            break
        _time.sleep(0.1)
    assert res["status"] == "done" and res["result"]["best"]["symbol"] == "EURUSD"
    assert len(calls) == 1
    assert client.get("/me", headers=h).get_json()["signals_remaining"] == before - 1
