"""Tests for promotion gate."""
from ml.promotion_gate import DEFAULT_GATE, evaluate_promotion, get_promotion_gate


def test_promotion_gate_defaults():
    gate = get_promotion_gate()
    assert gate["min_f1"] == DEFAULT_GATE["min_f1"]
    assert gate["min_trades"] == DEFAULT_GATE["min_trades"]


def _strong_candidate(**overrides):
    base = {
        "walk_forward_score": 0.55,
        "precision": 0.6,
        "f1": 0.5,
        "brier_score": 0.2,
        "samples": 100,
        "accepted_signals": 40,
        "total_signals": 100,
        "profit_factor": 1.4,
        "expectancy": 0.15,
        "sharpe_ratio": 0.5,
        "max_drawdown": 5.0,
        "win_rate": 0.58,
    }
    base.update(overrides)
    return base


def test_promotion_passes_strong_candidate_with_auto():
    candidate = _strong_candidate()
    result = evaluate_promotion(
        candidate, None, gate={**DEFAULT_GATE, "min_samples": 50}, allow_auto_promote=True,
    )
    assert result["passed"] is True
    assert result["discard"] is False


def test_promotion_feature_flag_blocks_without_auto():
    candidate = _strong_candidate()
    result = evaluate_promotion(candidate, None, gate={**DEFAULT_GATE, "min_samples": 50})
    assert result["passed"] is False  # feature flag off by default
    assert result["discard"] is True


def test_promotion_rejects_weak_candidate():
    candidate = {
        "walk_forward_score": 0.2,
        "precision": 0.3,
        "f1": 0.2,
        "brier_score": 0.4,
        "samples": 10,
        "accepted_signals": 5,
    }
    result = evaluate_promotion(candidate, None, allow_auto_promote=True)
    assert result["passed"] is False
    assert result["reasons"]
    assert result["discard"] is True


def test_promotion_requires_beat_champion_expectancy_pf_dd():
    candidate = _strong_candidate(expectancy=0.10, profit_factor=1.2, max_drawdown=8.0, win_rate=0.55)
    champion = {
        "expectancy": 0.20,
        "profit_factor": 1.5,
        "max_drawdown": 4.0,
        "f1": 0.48,
        "precision": 0.58,
        "win_rate": 0.54,
        "total_signals": 80,
        "samples": 80,
    }
    result = evaluate_promotion(candidate, champion, allow_auto_promote=True)
    assert result["passed"] is False
    joined = " ".join(result["reasons"])
    assert "expectancy" in joined or "profit_factor" in joined or "max_drawdown" in joined


def test_fail_and_discard_flag():
    result = evaluate_promotion({"f1": 0.1, "samples": 1}, None, allow_auto_promote=True)
    assert result["discard"] is True
    assert result["passed"] is False
