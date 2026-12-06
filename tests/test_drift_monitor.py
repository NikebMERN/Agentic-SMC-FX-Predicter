# tests/test_drift_monitor.py
import json

from services import drift_monitor


def test_pause_and_is_pair_paused(initialized_db):
    drift_monitor.unpause_pair("EURUSD", "5min", "intraday")
    assert drift_monitor.is_pair_paused("EURUSD", "5min", "intraday")["paused"] is False
    drift_monitor.pause_pair(
        "EURUSD", "5min", "intraday",
        reason="test drift",
        metrics={"win_rate": 0.3},
    )
    paused = drift_monitor.is_pair_paused("EURUSD", "5min", "intraday")
    assert paused["paused"] is True
    assert "test drift" in paused["reason"]
    drift_monitor.unpause_pair("EURUSD", "5min", "intraday")
    assert drift_monitor.is_pair_paused("EURUSD", "5min", "intraday")["paused"] is False


def test_evaluate_drift_insufficient_samples(initialized_db):
    result = drift_monitor.evaluate_drift("NOSAMPLES", "5min", "intraday")
    assert result["drift"] is False
    assert result["samples"] == 0


def test_promotion_allow_auto_promote_bypasses_flag(monkeypatch):
    from ml import promotion_gate

    monkeypatch.setattr(promotion_gate, "promotion_enabled", lambda: False)
    metrics = {
        "walk_forward_score": 0.6,
        "precision": 0.6,
        "f1": 0.55,
        "brier_score": 0.2,
        "samples": 80,
        "profit_factor": 1.4,
        "expectancy": 0.2,
        "sharpe_ratio": 0.5,
        "max_drawdown": 8.0,
        "win_rate": 0.58,
        "total_signals": 80,
    }
    blocked = promotion_gate.evaluate_promotion(metrics, None, allow_auto_promote=False)
    assert blocked["passed"] is False
    allowed = promotion_gate.evaluate_promotion(metrics, None, allow_auto_promote=True)
    assert allowed["passed"] is True
