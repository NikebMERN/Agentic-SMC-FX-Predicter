"""Tests for TP/SL meta labels."""
import pandas as pd

from ml.labels import (
    OUTCOME_SL,
    OUTCOME_SL_BEFORE_TP,
    OUTCOME_TIME_OUT,
    OUTCOME_TP,
    OUTCOME_TP_BEFORE_SL,
    evaluate_tp_sl_path,
    evaluate_triple_barrier,
    outcome_to_meta_label,
    positive_expectancy,
)


def test_outcome_to_meta_label():
    assert outcome_to_meta_label(OUTCOME_TP_BEFORE_SL) == 1
    assert outcome_to_meta_label(OUTCOME_SL_BEFORE_TP) == 0
    assert outcome_to_meta_label(OUTCOME_TP) == 1
    assert outcome_to_meta_label(OUTCOME_SL) == 0
    assert outcome_to_meta_label(OUTCOME_TIME_OUT) is None
    assert outcome_to_meta_label("NEUTRAL") is None


def test_bullish_tp_before_sl():
    df = pd.DataFrame({
        "Open": [1.0, 1.01, 1.02],
        "High": [1.01, 1.03, 1.05],
        "Low": [0.99, 1.0, 1.01],
        "Close": [1.0, 1.02, 1.04],
    })
    outcome, mfe, mae = evaluate_tp_sl_path(
        df, direction="bullish", entry=1.0, tp=1.03, sl=0.98,
    )
    assert outcome == OUTCOME_TP_BEFORE_SL
    assert mfe > 0


def test_triple_barrier_tp_and_timeout():
    idx = pd.date_range("2025-01-06 08:00", periods=3, freq="5min")
    df = pd.DataFrame({
        "Open": [1.0, 1.01, 1.02],
        "High": [1.01, 1.03, 1.05],
        "Low": [0.99, 1.0, 1.01],
        "Close": [1.0, 1.02, 1.04],
    }, index=idx)
    hit = evaluate_triple_barrier(
        df, direction="bullish", entry=1.0, tp=1.03, sl=0.98,
        max_hold_hours=4, entry_time=idx[0],
    )
    assert hit["outcome"] == OUTCOME_TP
    assert hit["meta_label"] == 1

    flat = pd.DataFrame({
        "Open": [1.0, 1.0, 1.0],
        "High": [1.001, 1.001, 1.001],
        "Low": [0.999, 0.999, 0.999],
        "Close": [1.0, 1.0, 1.0],
    }, index=idx)
    timed = evaluate_triple_barrier(
        flat, direction="bullish", entry=1.0, tp=1.05, sl=0.95,
        max_hold_hours=0.01, entry_time=idx[0],
    )
    assert timed["outcome"] == OUTCOME_TIME_OUT
    assert timed["meta_label"] is None


def test_positive_expectancy():
    assert positive_expectancy(0.6, 2.0, 0.05) is True
    assert positive_expectancy(0.4, 1.5, 0.05) is False
