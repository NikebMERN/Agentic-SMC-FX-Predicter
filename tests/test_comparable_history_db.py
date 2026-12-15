# tests/test_comparable_history_db.py
"""Comparable-history lookup reads resolved predictions from the database."""
import json
from datetime import datetime, timedelta


def _add_case(db, *, setup, action, outcome, r_multiple=1.0, symbol="CMPUSD", days_ago=1):
    from db.models import PredictionReview, SignalOutcome

    created = datetime.utcnow() - timedelta(days=days_ago)
    review = PredictionReview(
        symbol=symbol,
        predicted_action=action,
        entry_price=1.1,
        evaluate_at=created + timedelta(hours=4),
        features_json=json.dumps({"named_setup": setup, "session": "london"}),
        created_at=created,
    )
    db.add(review)
    db.flush()
    db.add(SignalOutcome(
        prediction_id=review.id,
        rule_direction="BUY" if action.startswith("BUY") else "SELL",
        entry_price=1.1,
        outcome=outcome,
        r_multiple=r_multiple,
    ))
    db.commit()


def test_load_db_cases_matches_setup_direction_and_outcome(initialized_db):
    from core.history.comparable import _load_db_cases
    from db.session import SessionLocal

    db = SessionLocal()
    try:
        _add_case(db, setup="silver_bullet", action="BUY", outcome="TP_BEFORE_SL")
        _add_case(db, setup="silver_bullet", action="BUY", outcome="SL_BEFORE_TP", r_multiple=-1)
        _add_case(db, setup="silver_bullet", action="BUY", outcome="EXPIRED", r_multiple=0.4)
        _add_case(db, setup="silver_bullet", action="SELL", outcome="TP_BEFORE_SL")   # other direction
        _add_case(db, setup="judas_swing", action="BUY", outcome="TP_BEFORE_SL")      # other setup
        _add_case(db, setup="silver_bullet", action="BUY", outcome="TP_BEFORE_SL", days_ago=200)  # too old
        _add_case(db, setup="silver_bullet", action="BUY", outcome="TP_BEFORE_SL", symbol="OTHUSD")
    finally:
        db.close()

    cases = _load_db_cases("silver_bullet", "bullish", "CMPUSD", lookback_days=90)
    assert len(cases) == 3
    assert sorted(c.won for c in cases) == [False, True, True]
    assert all(c.session == "london" for c in cases)
