"""Tests for ML quality gate."""
from engine.confluence import ACTION_BUY, ACTION_NO_TRADE
from engine.ml_gate import apply_ml_gate


def test_ml_gate_no_model_caps_confidence():
    decision = {"action": ACTION_BUY, "rule_confidence": 0.9, "confidence": 0.9, "reasoning": [], "vetoes": []}
    out = apply_ml_gate(decision, ml_probability=None, has_active_model=False)
    assert out["confidence"] <= 0.70


def test_ml_gate_cannot_downgrade_rule_action_to_wait():
    # High RR so expectancy gate does not force NO_TRADE at P=0.55
    decision = {
        "action": ACTION_BUY, "rule_confidence": 0.75, "confidence": 0.75,
        "reasoning": [], "vetoes": [], "risk_reward": 3.0, "trading_style": "swing",
    }
    out = apply_ml_gate(decision, ml_probability=0.55, has_active_model=True)
    assert out["action"] == ACTION_BUY
    assert out["confidence"] <= 0.60


def test_ml_gate_cannot_override_rule_action_with_no_trade():
    decision = {
        "action": ACTION_BUY, "rule_confidence": 0.75, "confidence": 0.75,
        "reasoning": [], "vetoes": [], "risk_reward": 3.0, "trading_style": "swing",
    }
    out = apply_ml_gate(decision, ml_probability=0.45, has_active_model=True)
    assert out["action"] == ACTION_BUY
    assert out["confidence"] <= 0.50


def test_ml_gate_intraday_expectancy_blocks_weak_edge():
    decision = {
        "action": ACTION_BUY,
        "rule_confidence": 0.8,
        "confidence": 0.8,
        "reasoning": [],
        "vetoes": [],
        "risk_reward": 1.5,
        "trading_style": "intraday",
    }
    # P=0.4 → 0.4*1.5 - 0.6 = 0.0 which is not > 0.05
    out = apply_ml_gate(decision, ml_probability=0.40, has_active_model=True)
    assert out["action"] == ACTION_NO_TRADE
    assert any("expectancy" in v.lower() for v in out["vetoes"])
