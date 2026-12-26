# tests/test_training_collector.py
"""Background training-data collector: what it saves, what it leaves alone."""
from datetime import datetime, timedelta

import pandas as pd
import pytest

from db.models import ConfirmationWatch, Notification, PredictionReview, SignalOutcome, TrainingRecord
from db.session import SessionLocal
from services import feed_guard, training_collector as tc
from tests.helpers import auth
from utils import settings

OPEN = datetime(2026, 12, 15, 12, 0)  # a Tuesday, market open


def _result(symbol="EURUSD", action="BUY_BIAS", valid=True, **decision):
    vetoed = action not in ("BUY_BIAS", "SELL_BIAS")
    return {
        "symbol": symbol, "interval": "5min", "trading_style": "intraday", "strategy": "both",
        "validation": {"valid": valid},
        "decision": {
            "action": action, "direction": "bullish", "confidence": 0.7, "entry": 1.1,
            "stop_loss": 1.099, "invalidation_price": 1.099, "take_profit": 1.102,
            "target_liquidity": 1.102, "risk_reward": 2.0,
            "vetoes": ["VETO: Outside intraday kill zones"] if vetoed else [], **decision,
        },
        "meta_feature_snapshot": {f"f{i}": i / 10 for i in range(10)},
        "feature_snapshot": {"atr": 0.001},
        "chart": {"candles": [{"time": 1}]},
    }


@pytest.fixture
def collector(initialized_db, monkeypatch):
    """Collector on EURUSD only; .results decides what the analysis returns."""
    state = {"result": _result(), "calls": 0}

    def predict(symbol, **kw):
        state["calls"] += 1
        assert kw.get("user_id") is None
        if isinstance(state["result"], Exception):
            raise state["result"]
        return state["result"]

    def wipe():
        db = SessionLocal()
        try:
            for row in db.query(PredictionReview).filter(PredictionReview.shadow_reason.in_(tc.REASONS)):
                db.delete(row)
            db.commit()
        finally:
            db.close()

    feed_guard._blocks.clear()
    wipe()
    monkeypatch.setattr("engine.pipeline.predict_symbol", predict)
    tc.configure(enabled=True, pairs=["EURUSD"])
    yield state
    wipe()
    tc.configure(enabled=True, pairs=list(tc.DEFAULT_PAIRS))


def _rows():
    db = SessionLocal()
    try:
        rows = db.query(PredictionReview).filter(PredictionReview.shadow_reason.in_(tc.REASONS)).all()
        db.expunge_all()
        return rows
    finally:
        db.close()


def _age(hours):
    db = SessionLocal()
    try:
        for r in db.query(PredictionReview).filter(PredictionReview.shadow_reason.in_(tc.REASONS)):
            r.predicted_at = OPEN - timedelta(hours=hours)
        db.commit()
    finally:
        db.close()


def test_saves_a_signal_without_touching_users(collector):
    db = SessionLocal()
    before = db.query(Notification).count(), db.query(ConfirmationWatch).count()
    db.close()
    assert tc.collect(OPEN)["recorded"] == 1
    row = _rows()[0]
    assert row.user_id is None and row.is_shadow and row.shadow_reason == tc.REASON_SIGNAL
    assert row.predicted_action == "BUY_BIAS" and row.feedback_due_at is None
    db = SessionLocal()
    assert (db.query(Notification).count(), db.query(ConfirmationWatch).count()) == before
    db.close()


def test_one_setup_per_pair_but_a_signal_beats_a_vetoed_one(collector):
    collector["result"] = _result(action="WAIT_FOR_CONFIRMATION")
    assert tc.collect(OPEN)["recorded"] == 1
    _age(1)
    assert tc.collect(OPEN)["recorded"] == 0  # another vetoed one, too soon
    collector["result"] = _result()
    assert tc.collect(OPEN)["recorded"] == 1
    assert {r.shadow_reason for r in _rows()} == set(tc.REASONS)
    _age(1)
    calls = collector["calls"]
    tc.collect(OPEN)
    assert collector["calls"] == calls  # nothing to gain: not even analyzed
    _age(tc.SPACING_HOURS + 1)
    assert tc.collect(OPEN)["recorded"] == 1


def test_pairs_are_checked_in_groups_in_turn(collector, monkeypatch):
    seen = []

    def predict(symbol, **kw):
        seen.append(symbol)
        if symbol == "USDJPY":
            raise RuntimeError("no data")  # a failing pair uses its turn, it must not block the rest
        return _result(symbol, valid=False)

    monkeypatch.setattr("engine.pipeline.predict_symbol", predict)
    tc.configure(pairs=list(tc.DEFAULT_PAIRS))
    assert len(tc.get_pairs()) == tc.MAX_PAIRS == 20
    for _ in range(4):
        out = tc.collect(OPEN)
        assert out["checked"] + out["failed"] == tc.PAIRS_PER_CHECK
    assert seen == list(tc.DEFAULT_PAIRS)  # every pair once, best first
    tc.collect(OPEN)
    assert seen[20:] == list(tc.DEFAULT_PAIRS[:5])
    tc.configure(pairs=["EURUSD", "XAUUSD"])  # the remembered pair is gone, or fewer than a group
    seen.clear()
    tc.collect(OPEN)
    assert sorted(seen) == ["EURUSD", "XAUUSD"]


@pytest.mark.parametrize("bad", [
    _result(valid=False),
    _result(action="NO_TRADE", entry=None),
    _result(take_profit=None, target_liquidity=None),
    _result(action="NO_TRADE", risk_reward=0.8),  # target too close: the rules never trade it
    RuntimeError("no data"),
])
def test_unusable_results_are_not_saved(collector, bad):
    collector["result"] = bad
    assert tc.collect(OPEN)["recorded"] == 0 and _rows() == []


def test_pauses(collector):
    assert "market" in tc.collect(datetime(2026, 12, 19, 12, 0))["paused"]  # Saturday
    assert "market" in tc.collect(datetime(2026, 12, 18, 19, 0))["paused"]  # Friday, closes in 3 h
    feed_guard.block("oanda", "x", 60)
    assert "prices" in tc.collect(OPEN)["paused"]
    feed_guard._blocks.clear()
    settings.set("predictions_enabled", "false")
    try:
        assert "kill switch" in tc.collect(OPEN)["paused"]
    finally:
        settings.set("predictions_enabled", "true")
    tc.configure(enabled=False)
    assert tc.collect(OPEN)["paused"] == "turned off"
    assert collector["calls"] == 0


def test_collected_setup_becomes_a_training_record(collector, monkeypatch):
    """Market check, then SL/TP outcome, then approval: the whole way to a retrain."""
    from services.nightly_retrain import _load_training_records
    from services.pair_performance import aggregate_pair_performance
    from services.prediction_review import evaluate_due_reviews, list_reviews
    from services.signal_outcome import verify_due_outcomes
    from services.training_service import approve_clean_records
    from engine.data import utc_to_data_clock

    collector["result"] = _result("USDCHF")
    tc.configure(pairs=["USDCHF"])
    tc.collect(OPEN)
    start = datetime.utcnow() - timedelta(hours=3)
    db = SessionLocal()
    row = db.query(PredictionReview).filter(PredictionReview.symbol == "USDCHF",
                                            PredictionReview.shadow_reason == tc.REASON_SIGNAL).one()
    rid = row.id
    row.predicted_at, row.evaluate_at = start, start + timedelta(hours=2)
    db.commit()
    db.close()

    idx = pd.date_range(utc_to_data_clock(start).floor("5min"), periods=36, freq="5min")
    close = [1.1 + 0.0001 * i for i in range(36)]
    df = pd.DataFrame({"Open": close, "High": [c + 0.0001 for c in close],
                       "Low": [c - 0.0001 for c in close], "Close": close, "Volume": 1.0}, index=idx)
    monkeypatch.setattr("services.prediction_review.get_data", lambda *a, **k: (df, "test"))
    monkeypatch.setattr("services.signal_outcome.get_data", lambda *a, **k: (df, "test"))
    evaluate_due_reviews()
    verify_due_outcomes()

    db = SessionLocal()
    rec = db.query(TrainingRecord).filter(TrainingRecord.prediction_id == rid).one()
    assert db.query(SignalOutcome).filter(SignalOutcome.prediction_id == rid).one().meta_label == 1
    # Re-scored after the outcome; the first score alone would stay below 0.75.
    assert rec.validation_score >= 0.75 and rec.dataset_tier == "APPROVED"
    db.close()
    approve_clean_records()
    mine = [r for r in _load_training_records() if r["symbol"] == "USDCHF"]
    assert len(mine) == 1 and mine[0]["label"] == 1
    assert mine[0]["weight"] > 0.35  # an accepted signal keeps its full weight
    # It never shows up as a prediction or in pair accuracy.
    assert rid not in [r["id"] for r in list_reviews(limit=500)]
    assert aggregate_pair_performance("USDCHF", "5min") is None
    assert tc.status()["resolved"] >= 1


def test_admin_controls(client, admin_token, collector):
    h = auth(admin_token)
    url = "/admin/api/ml/training-collector"
    assert client.put(url, json={"enabled": False, "pairs": ["eur/usd", "XAUUSD"]}, headers=h).status_code == 200
    got = client.get("/admin/api/ml/training-readiness", headers=h).get_json()["collector"]
    assert got["enabled"] is False and got["pairs"] == ["EURUSD", "XAUUSD"]
    for bad in ({}, {"pairs": []}, {"pairs": ["ABCXYZ"]}, {"pairs": ["bad"]}, {"enabled": "yes"}):
        assert client.put(url, json=bad, headers=h).status_code == 400
    assert client.put(url, json={"enabled": True}).status_code == 401


def test_collector_is_scheduled():
    import run
    sched = run.start_scheduler()
    try:
        assert sched.get_job("training_cycle") is not None
    finally:
        sched.shutdown(wait=False)
