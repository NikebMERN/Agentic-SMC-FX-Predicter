"""Shadow setups: rule-approved but ML/risk vetoed → training at lower weight."""
from __future__ import annotations

from datetime import datetime, timedelta

from db.models import PredictionReview, SignalOutcome, TrainingRecord
from db.session import SessionLocal
from services.prediction_record import _shadow_context, record_prediction_from_result


def test_shadow_context_detects_ml_veto():
    decision = {
        "action": "NO_TRADE",
        "ml_gate_original_action": "BUY",
        "no_trade_reasons": ["Meta P(win)=0.40 with RR=1.50 expectancy -0.100 ≤ margin 0.05"],
        "vetoes": ["VETO: Meta P(win)=0.40"],
        "entry": 1.1,
        "stop_loss": 1.09,
    }
    is_shadow, reason, rule = _shadow_context({}, decision)
    assert is_shadow is True
    assert reason == "ml_gate"
    assert rule == "BUY"


def test_shadow_row_persisted_on_no_trade_after_rules(initialized_db):
    result = {
        "symbol": "EURUSD",
        "interval": "5min",
        "trading_style": "intraday",
        "strategy": "both",
        "decision": {
            "action": "NO_TRADE",
            "ml_gate_original_action": "SELL",
            "direction": "bearish",
            "confidence": 0.45,
            "confidence_before_ml": 0.72,
            "meta_ml_probability": 0.35,
            "entry": 1.0850,
            "stop_loss": 1.0870,
            "invalidation_price": 1.0870,
            "take_profit": 1.0800,
            "target_liquidity": 1.0800,
            "risk_reward": 2.0,
            "no_trade_reasons": ["Meta P(win)=0.35 with RR=2.00 expectancy -0.050 ≤ margin 0.05"],
            "vetoes": ["VETO: expectancy"],
        },
        "meta_feature_snapshot": {
            "schema_version": "v1",
            "smc_score": 0.6,
            "ict_score": 0.5,
            "confluence": 0.7,
            "spread": 0.0001,
            "atr": 0.001,
            "session_london": 1.0,
            "volatility": 0.3,
            "risk_reward_planned": 2.0,
        },
        "feature_snapshot": {"atr": 0.001},
        "ml": {"model_version_id": None, "rule_engine_version": "v1", "feature_schema_version": "v1"},
    }
    review = record_prediction_from_result(user_id=None, result=result, source="test")
    assert review is not None
    assert review.is_shadow is True
    assert review.shadow_reason == "ml_gate"
    assert review.predicted_action == "SELL"

    db = SessionLocal()
    try:
        row = db.query(PredictionReview).filter_by(id=review.id).one()
        assert row.is_shadow is True
        assert row.predicted_action == "SELL"
    finally:
        db.close()


def test_shadow_included_in_training_loader_with_weight(initialized_db):
    from services.nightly_retrain import _load_training_records

    db = SessionLocal()
    try:
        review = PredictionReview(
            symbol="GBPUSD",
            interval="5min",
            horizon="intraday",
            predicted_action="BUY",
            predicted_confidence=0.7,
            entry_price=1.25,
            invalidation_price=1.24,
            target_price=1.27,
            trading_style="intraday",
            evaluate_at=datetime.utcnow() + timedelta(hours=4),
            features_json='{"meta_features": {"a": 1, "b": 2, "c": 3, "d": 4, "e": 5, "f": 6, "g": 7, "h": 8}}',
            is_shadow=True,
            shadow_reason="ml_gate",
            risk_reward_planned=1.5,
            status="pending",
        )
        db.add(review)
        db.flush()
        db.add(SignalOutcome(
            prediction_id=review.id,
            rule_direction="bullish",
            entry_price=1.25,
            tp_price=1.27,
            sl_price=1.24,
            outcome="TP_BEFORE_SL",
            meta_label=1,
            r_multiple=1.5,
            hold_hours=1.0,
        ))
        db.add(TrainingRecord(
            prediction_id=review.id,
            final_label="win",
            features_json='{"meta_features": {"a": 1, "b": 2, "c": 3, "d": 4, "e": 5, "f": 6, "g": 7, "h": 8}}',
            admin_status="APPROVED",
            dataset_tier="APPROVED",
            suspicious=False,
            validation_score=0.9,
            created_at=datetime.utcnow(),
        ))
        db.commit()
    finally:
        db.close()

    records = _load_training_records()
    shadow = [r for r in records if r.get("is_shadow")]
    assert shadow, "expected shadow sample in training extract"
    assert shadow[0]["weight"] < 1.0
