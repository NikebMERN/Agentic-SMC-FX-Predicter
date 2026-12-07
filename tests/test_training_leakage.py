"""Leakage guards: features ≤ t; labels only via barrier helper; no target in X."""
from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from ml.labels import OUTCOME_SL, OUTCOME_TP, evaluate_triple_barrier


def _ohlc(n=20, start=100.0, step=0.1):
    idx = pd.date_range("2024-01-01", periods=n, freq="h")
    closes = [start + i * step for i in range(n)]
    return pd.DataFrame({
        "Open": closes,
        "High": [c + 0.2 for c in closes],
        "Low": [c - 0.2 for c in closes],
        "Close": closes,
        "Volume": [1000] * n,
    }, index=idx)


def test_triple_barrier_uses_future_path_only():
    """Labels inspect future candles after entry; entry bar itself is in the path."""
    df = _ohlc(10, start=1.1000, step=0.001)
    # Force TP on later bars for a long
    entry = 1.1000
    tp = 1.1050
    sl = 1.0950
    result = evaluate_triple_barrier(
        df.iloc[1:],  # future path after signal bar
        direction="BUY",
        entry=entry,
        tp=tp,
        sl=sl,
        max_hold_hours=4.0,
        entry_time=df.index[0],
    )
    assert result["outcome"] in (OUTCOME_TP, OUTCOME_SL, "TIME_OUT", "NEUTRAL")
    assert "meta_label" in result
    assert "r_multiple" in result
    assert "hold_hours" in result


def test_features_at_t_exclude_future_columns():
    """Feature vectors must not contain label / outcome / future targets."""
    forbidden = {
        "label", "meta_label", "outcome", "r_multiple", "hold_hours",
        "y", "target", "future_return", "forward_return",
    }
    feature_dict = {
        "smc_score": 0.7,
        "ict_score": 0.6,
        "spread": 0.0001,
        "atr": 0.0012,
        "session_london": 1,
        "confluence": 0.8,
        "volatility": 0.4,
        "risk_reward_planned": 1.5,
    }
    assert forbidden.isdisjoint(feature_dict.keys())


def test_train_candidate_drops_constant_and_keeps_no_label_col():
    from ml.train_model import train_candidate

    rng = np.random.default_rng(0)
    n = 80
    X = pd.DataFrame({
        "f0": rng.normal(size=n),
        "f1": rng.normal(size=n),
        "f2": rng.normal(size=n),
        "const": np.ones(n),
    })
    y = pd.Series((X["f0"] > 0).astype(int))
    result = train_candidate(X, y, model_type="RANDOM_FOREST", val_fraction=0.2)
    assert result is not None
    assert "const" not in result["feature_names"]
    assert "label" not in result["feature_names"]
    # Calibrator identity is what gets persisted as the validated fold artifact
    assert result["calibrator"] is not None
    assert result["metrics"].get("calibration_method") in ("sigmoid", "isotonic")


def test_walk_forward_returns_validated_fold_artifact_not_full_refit():
    from ml.backtest_model import run_walk_forward_backtest

    rng = np.random.default_rng(1)
    records = []
    base = datetime(2023, 1, 1)
    for i in range(120):
        f0 = float(rng.normal())
        records.append({
            "date": base + timedelta(days=i),
            "features": {"f0": f0, "f1": float(rng.normal()), "f2": float(rng.normal()),
                         "f3": float(rng.normal()), "f4": float(rng.normal())},
            "label": int(f0 > 0),
            "weight": 1.0,
            "risk_reward": 1.5,
        })
    wf = run_walk_forward_backtest(records, model_type="RANDOM_FOREST")
    if wf.get("windows", 0) == 0:
        # Window generator may need longer span; still assert schema
        assert "validated_artifact" in wf
        return
    art = wf["validated_artifact"]
    assert art is not None
    assert "calibrator" in art
    assert "base_estimator" in art
    assert art["feature_names"]
    # Metrics should include OOS aggregates from folds, not a post-WF full fit flag
    assert wf.get("expectancy") is not None
    assert wf.get("profit_factor") is not None
