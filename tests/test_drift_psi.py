"""PSI drift breach pauses pair and surfaces alert fields."""
from __future__ import annotations

import json

import numpy as np


def test_population_stability_index_identical_is_low():
    from ml.psi import population_stability_index

    rng = np.random.default_rng(0)
    base = rng.normal(size=500)
    assert population_stability_index(base, base) < 0.05


def test_population_stability_index_shifted_is_high():
    from ml.psi import DEFAULT_PSI_THRESHOLD, population_stability_index

    rng = np.random.default_rng(1)
    base = rng.normal(loc=0.0, size=500)
    live = rng.normal(loc=2.0, size=500)
    psi = population_stability_index(base, live)
    assert psi >= DEFAULT_PSI_THRESHOLD


def test_psi_breach_pauses_and_alert_payload(initialized_db, monkeypatch, tmp_path):
    from ml.model_registry import save_bundle
    from ml.psi import DEFAULT_PSI_THRESHOLD
    from services import drift_monitor as dm
    from services.ml_service import promote_version, save_candidate_version
    from sklearn.dummy import DummyClassifier
    from sklearn.isotonic import IsotonicRegression

    alerts = []

    def fake_notify(symbol, interval, trading_style, reason, metrics):
        alerts.append({
            "symbol": symbol,
            "interval": interval,
            "trading_style": trading_style,
            "reason": reason,
            "metrics": metrics,
        })

    monkeypatch.setattr(dm, "_notify_drift", fake_notify)
    monkeypatch.setattr(dm, "psi_threshold", lambda: DEFAULT_PSI_THRESHOLD)

    # Champion with shifted baseline
    model = DummyClassifier(strategy="most_frequent").fit([[0], [1]], [0, 1])
    cal = IsotonicRegression(out_of_bounds="clip").fit([0.1, 0.9], [0, 1])
    baseline = {"smc_score": list(np.random.default_rng(2).normal(0, 1, 200))}
    version = save_candidate_version(
        symbol="EURUSD",
        interval="5min",
        trading_style="intraday",
        model_type="META_RF",
        train_result={
            "base_estimator": model,
            "calibrator": cal,
            "feature_names": ["smc_score"],
        },
        metrics={"f1": 0.5, "samples": 50},
        feature_baseline=baseline,
    )
    assert version is not None
    assert promote_version(version.id)

    # Live features heavily shifted
    live = {"smc_score": list(np.random.default_rng(3).normal(3.0, 1, 200))}
    monkeypatch.setattr(dm, "_champion_feature_baseline", lambda *a, **k: baseline)
    monkeypatch.setattr(dm, "_live_feature_samples", lambda *a, **k: live)
    monkeypatch.setattr(dm, "rolling_outcomes", lambda *a, **k: [])

    result = dm.evaluate_drift("EURUSD", "5min", "intraday")
    assert result["drift"] is True
    assert result["paused"] is True
    assert result["psi"] is not None and result["psi"] >= DEFAULT_PSI_THRESHOLD
    assert alerts, "expected drift alert"
    assert "psi" in alerts[0]["metrics"] or "PSI" in alerts[0]["reason"]
    paused = dm.is_pair_paused("EURUSD", "5min", "intraday")
    assert paused["paused"] is True

    # Unpause only via explicit API (also called after promote)
    dm.unpause_pair("EURUSD", "5min", "intraday")
    assert dm.is_pair_paused("EURUSD", "5min", "intraday")["paused"] is False
