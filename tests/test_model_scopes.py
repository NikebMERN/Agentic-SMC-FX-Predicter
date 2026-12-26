"""Currency / gold / combined models: pooling, short history, serving and live win rate."""
import json
import random
import shutil
from datetime import datetime, timedelta

import pytest

import services.nightly_retrain as nr
from db.models import PredictionReview, SignalOutcome, TrainingRecord
from db.session import SessionLocal
from ml.feature_schema import numeric_features, training_features
from ml.scopes import serving_symbols
from ml.walk_forward import count_records, windows_for_dates
from schemas.meta_feature_schema import MetaFeatureSnapshot
from tests.helpers import auth
from tests.test_admin_ai_models import _cleanup_created_rows  # noqa: F401  (autouse cleanup)

INTERVAL = "15min"  # records other tests leave behind use other timeframes
FX = ("EURUSD", "GBPUSD", "USDJPY", "EURJPY", "USDCAD", "AUDUSD")


@pytest.fixture(autouse=True)
def _tmp_models(tmp_path, monkeypatch):
    monkeypatch.setattr("ml.model_registry.MODEL_ROOT", str(tmp_path))


def _snapshot(symbol, rng):
    """A real snapshot (text and empty fields included) and a label it can predict."""
    score = rng.random()
    snap = MetaFeatureSnapshot(
        symbol=symbol, interval=INTERVAL, rule_action="BUY_BIAS", rule_direction=rng.choice(["bullish", "bearish"]),
        rule_confidence=score, rule_score=rng.random(), regime_adx=rng.random() * 40, atr=3.0,
        sl_atr=rng.random(), hour_of_day=rng.randrange(24))
    return snap, int(score + 0.15 * rng.random() > 0.55)


def _save(symbol, at, rng, record=True):
    snap, label = _snapshot(symbol, rng)
    feats = json.dumps({"meta_features": snap.model_dump(), "trading_style": "intraday"})
    db = SessionLocal()
    try:
        review = PredictionReview(
            symbol=symbol, interval=INTERVAL, predicted_action="BUY_BIAS", entry_price=1.1, trading_style="intraday",
            evaluate_at=at, predicted_at=at, created_at=at, features_json=feats, risk_reward_planned=1.5,
            status="evaluated", is_shadow=True, shadow_reason="collector")
        db.add(review)
        db.flush()
        db.add(SignalOutcome(prediction_id=review.id, rule_direction="bullish", entry_price=1.1,
                             outcome="TP_BEFORE_SL" if label else "SL_BEFORE_TP", meta_label=label,
                             r_multiple=1.5 if label else -1.0))
        if record:
            db.add(TrainingRecord(prediction_id=review.id, features_json=feats, final_label="win" if label else "loss",
                                  admin_status="APPROVED", dataset_tier="APPROVED", validation_score=0.8,
                                  created_at=at))
        db.commit()
        return label
    finally:
        db.close()


def _one_week(rng, end):
    """The reported dataset: 212 approved records, 19 of them gold, over 7.3 days."""
    start = end - timedelta(days=7.3)
    for symbol, n in [(None, 193), ("XAUUSD", 19)]:
        for i in range(n):
            _save(symbol or FX[i % len(FX)], start + (end - start) * i / (n - 1), rng)


def test_short_history_windows_test_only_on_later_records():
    start = datetime(2026, 1, 1)
    dates = [start + timedelta(hours=i) for i in range(190)]
    windows, short = windows_for_dates(dates, min_train=50)
    assert short and len(windows) == 4
    for w in windows:
        train, test = count_records(w, dates)
        assert train >= 50 and test >= 3
        assert w.test_start - w.train_end >= timedelta(hours=8)
    assert sum(count_records(w, dates)[1] for w in windows) == 76  # every newer record tested once
    assert windows_for_dates(dates[:52], min_train=50) == ([], False)
    assert windows_for_dates([start + timedelta(minutes=i) for i in range(190)], min_train=50) == ([], False)
    long = [start + timedelta(hours=12 * i) for i in range(140)]
    assert windows_for_dates(long, min_train=50)[1] is False


def test_backtest_pays_wins_with_the_trades_own_risk_reward():
    """The "risk_reward" feature (0 when unknown) used to overwrite the trade's payoff."""
    from ml.backtest_model import run_walk_forward_backtest
    rng = random.Random(5)
    records = []
    for i in range(150):
        x = rng.random()
        records.append({"date": datetime(2026, 1, 1) + timedelta(hours=i), "label": int(x > 0.5), "weight": 1.0,
                        "risk_reward": 2.0, "features": {"x": x, "noise": rng.random(), "risk_reward": 0.0}})
    result = run_walk_forward_backtest(records)
    assert result["accepted_signals"] > 10 and result["accepted_win_rate"] > 0.9
    assert result["expectancy"] > 1.5


def test_model_is_judged_only_on_trades_the_system_would_take():
    """Setups with a 0.8R target counted as trades, though the rules never take them."""
    from ml.backtest_model import run_walk_forward_backtest
    from ml.labels import model_would_trade
    from ml.promotion_gate import evaluate_promotion
    assert not model_would_trade(0.95, 0.8) and not model_would_trade(0.95, None)
    assert model_would_trade(0.5, 1.5) and not model_would_trade(0.41, 1.5)

    rng = random.Random(5)
    records = []
    for i in range(150):
        x = rng.random()
        records.append({"date": datetime(2026, 1, 1) + timedelta(hours=i), "label": int(x > 0.5), "weight": 1.0,
                        "risk_reward": 0.7, "planned_rr": 0.8, "features": {"x": x, "noise": rng.random()}})
    result = run_walk_forward_backtest(records)
    assert result["accepted_signals"] == 0 and result["total_signals"] > 30
    reasons = evaluate_promotion(result, None, allow_auto_promote=True)["reasons"]
    assert any(r.startswith("0 of 30 test trades") for r in reasons), reasons


def test_text_features_become_numbers():
    snap = _snapshot("EURUSD", random.Random(1))[0].model_dump()
    assert snap["htf_bias"] == "NEUTRAL" and snap["risk_reward"] is None
    feats = numeric_features({**snap, "rule_direction": "bearish"})
    assert feats["rule_direction"] == -1.0 and feats["risk_reward"] == 0.0 and "htf_bias" not in feats
    assert all(isinstance(v, float) for v in feats.values())
    assert "atr" not in training_features(snap)


def test_which_models_score_a_pair():
    assert serving_symbols("eurusd") == ["EURUSD", "FX", "ALL"]
    assert serving_symbols("XAUUSD") == ["XAUUSD", "ALL"]


def test_one_week_of_real_shaped_records_trains_fx_and_mix(client, admin_token, monkeypatch):
    monkeypatch.setattr(nr, "available_model_types", lambda: ["RANDOM_FOREST"])  # one type is enough here
    from services import model_live
    from services.ml_service import (
        list_model_versions, predict_meta_quality, predict_with_version, promote_version, resolve_active_model,
    )
    from services.drift_monitor import evaluate_psi_drift

    rng = random.Random(3)
    end = datetime.utcnow() - timedelta(days=2)
    _one_week(rng, end)

    ready = {g["scope"]: g for g in nr.training_readiness()["groups"] if g["interval"] == INTERVAL}
    assert ready["currency"]["ready"] and ready["both"]["ready"] and not ready["gold"]["ready"]
    assert ready["gold"]["missing"] == ["19 of 53 approved records"]

    gold = nr.run_retrain(run_type="MANUAL", scopes=["gold"])
    assert gold["status"] == "SKIPPED" and "19 of 53" in gold["reason"]

    result = nr.run_retrain(run_type="MANUAL")
    assert result["status"] == "COMPLETED" and result["models_created"] == 2, result
    assert any("Gold" in n and "19 of 53" in n for n in result["notes"])
    models = {v["scope"]: v for v in list_model_versions(limit=2)}
    assert models["currency"]["metrics"]["expectancy"] > 0.5  # wins pay their risk/reward
    assert models["currency"]["name"].startswith("FX-Model")
    assert models["both"]["name"].startswith("MIX-Model")
    assert "XAUUSD" not in models["currency"]["metrics"]["trained_on_pairs"]
    assert models["both"]["metrics"]["trained_on_pairs"]["XAUUSD"] == 19
    fx, mix = models["currency"]["id"], models["both"]["id"]

    # Currencies use FX, gold falls back to MIX; an FX model never scores gold.
    promote_version(fx)
    promote_version(mix)
    snap = _snapshot("XAUUSD", rng)[0]
    prob, used = predict_meta_quality(snap, "XAUUSD", INTERVAL)
    assert used == mix and 0 <= prob <= 1
    assert resolve_active_model("EURUSD", INTERVAL).id == fx
    assert predict_with_version(fx, snap, "XAUUSD", INTERVAL) == (None, None)
    assert predict_with_version(fx, snap, "GBPJPY", INTERVAL)[1] == fx
    # About 32 records per pair: too few for a drift baseline, and never the pooled one.
    assert evaluate_psi_drift("EURUSD", INTERVAL)["psi"] is None

    # Live win rate: only setups after training, by market, and it updates with new results.
    url, h = "/admin/api/ml/live-win-rate", auth(admin_token)
    rows = {m["id"]: m for m in client.get(url, headers=h).get_json()["models"]}
    assert rows[fx]["finished_setups"] == 0 and rows[fx]["win_rate"] is None
    labels = [_save("EURUSD", end + timedelta(hours=1 + i / 2), rng, record=False) for i in range(60)]
    gold_label = _save("XAUUSD", end + timedelta(hours=40), rng, record=False)
    rows = {m["id"]: m for m in client.get(url, headers=h).get_json()["models"]}
    live = rows[fx]
    assert live["finished_setups"] == 60 and rows[mix]["finished_setups"] == 61
    assert live["baseline_win_rate"] == pytest.approx(sum(labels) / 60)
    assert rows[mix]["baseline_win_rate"] == pytest.approx((sum(labels) + gold_label) / 61)
    assert live["wins"] + live["losses"] == live["accepted"] > 0
    assert live["win_rate"] > live["baseline_win_rate"]  # the label is learnable
    assert len(model_live._scores[fx]) == 60
    assert client.get(url).status_code == 401

    # A deploy wipes the disk: the champion comes back from the database with the same answer.
    import ml.model_registry as reg
    from db.models import ModelFilePart
    shutil.rmtree(reg.MODEL_ROOT)
    assert predict_meta_quality(snap, "XAUUSD", INTERVAL) == (prob, mix)

    # A champion that exists only as a row must not block a new model.
    compared = {}
    real_gate = nr.evaluate_promotion
    monkeypatch.setattr(nr, "evaluate_promotion", lambda metrics, active, **kw: (
        compared.update({len(metrics["trained_on_pairs"]): active}), real_gate(metrics, active, **kw))[1])
    db = SessionLocal()
    try:
        db.query(ModelFilePart).filter(ModelFilePart.name.like(f"FX_{INTERVAL}/{fx}.%")).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()
    shutil.rmtree(reg.MODEL_ROOT)
    nr.run_retrain(run_type="MANUAL")
    assert compared[len(FX)] is None and compared[len(FX) + 1]  # FX lost its files, MIX did not


def test_retrain_scope_is_validated(client, admin_token, monkeypatch):
    seen = {}
    monkeypatch.setattr(nr, "start_retrain", lambda **kw: seen.update(kw) or {"run_id": 1, "status": "RUNNING"})
    h = auth(admin_token)
    assert client.post("/admin/api/models/retrain", headers=h, json={"scope": "silver"}).status_code == 400
    assert client.post("/admin/api/models/retrain", headers=h, json={"scope": "gold"}).status_code == 202
    assert seen["scopes"] == ["gold"]
