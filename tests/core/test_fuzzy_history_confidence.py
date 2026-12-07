"""Fuzzy similarity, history Wilson score, confidence formula tests."""
from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

from core.confidence.formula import compute_confidence, tier_for_score
from core.fuzzy.similarity import compute_shape_similarity
from core.fuzzy.swings import adaptive_window
from core.history.comparable import (
    ComparableCase,
    clear_memory,
    register_cases,
    score_comparable_history,
    wilson_lower_bound,
)
from core.mtf.alignment import compute_mtf_alignment
from core.pipeline import build_signal_bundle, detect_setups
from engine import smc


def _analysis():
    idx = pd.date_range("2025-03-03 10:00", periods=60, freq="5min")
    closes = [1.08 + i * 0.00002 for i in range(60)]
    df = pd.DataFrame(
        {
            "Open": closes,
            "High": [c + 0.0004 for c in closes],
            "Low": [c - 0.0004 for c in closes],
            "Close": closes,
            "Volume": 0.0,
        },
        index=idx,
    )
    return {
        "symbol": "EURUSD",
        "price": closes[-1],
        "atr": 0.0005,
        "df": df,
        "structure": {
            "events": [
                {
                    "pos": 40,
                    "kind": "MSS",
                    "direction": "bullish",
                    "displacement": True,
                    "origin_pos": 20,
                    "origin_price": 1.0800,
                }
            ],
            "trend": 1,
        },
        "fvgs": [{"direction": "bullish", "low": 1.0805, "high": 1.0810, "status": "unfilled", "pos": 41}],
        "sweeps": [{"bias": "bullish", "level": 1.0795, "bars_ago": 3, "side": "sellside", "pos": 35}],
        "valid_order_blocks": [
            {"direction": "bullish", "low": 1.0804, "high": 1.0809, "status": "fresh", "pos": 38}
        ],
        "order_blocks": [],
        "mitigation_blocks": [],
        "breakers": [],
        "pools": [],
        "dealing_range": {"low": 1.0790, "high": 1.0830, "direction": "bullish"},
        "premium_discount": {"position": 0.35, "zone": "discount"},
        "ote": {"direction": "bullish", "low": 1.0805, "high": 1.0812},
        "killzone": "NewYork",
        "session": {"active": "NewYorkAM", "weight": 1.0, "silver_bullet": "NewYorkAMSB"},
        "htf_bias": {"direction": "bullish"},
        "pdh_pdl": {},
        "pwh_pwl": {},
        "last_time": df.index[-1],
        "bars": len(df),
    }


def test_wilson_lower_bound_shrinks_small_samples():
    # 2/2 wins should not be near 1.0
    assert wilson_lower_bound(2, 2) < 0.85
    assert wilson_lower_bound(70, 100) > 0.6


def test_history_low_sample_never_blocks():
    clear_memory()
    hist = score_comparable_history("smc_bos_ob_discount", "bullish", "EURUSD")
    assert hist.sample_size == 0
    assert hist.note is not None
    assert "comparable" in hist.note.lower() or "No recent" in hist.note


def test_history_with_cases():
    clear_memory()
    now = datetime.now(timezone.utc)
    register_cases([
        ComparableCase(
            setup_name="smc_bos_ob_discount",
            direction="bullish",
            pair="EURUSD",
            session="London",
            won=True,
            r_multiple=1.5,
            when=now,
        )
        for _ in range(10)
    ])
    hist = score_comparable_history("smc_bos_ob_discount", "bullish", "EURUSD")
    assert hist.sample_size == 10
    assert hist.history_score > 0.5


def test_shape_similarity_range():
    sim = compute_shape_similarity("ict_displacement_mss_ote_bullish", _analysis(), "bullish")
    assert 0.0 <= sim <= 1.0


def test_adaptive_swings_window():
    analysis = _analysis()
    df = analysis["df"]
    atr = smc.atr(df)
    w = adaptive_window(df, atr, base=3)
    assert 2 <= w <= 7


def test_confidence_tiers():
    assert tier_for_score(40) == "low"
    assert tier_for_score(60) == "medium"
    assert tier_for_score(80) == "high"
    bd = compute_confidence(
        shape_similarity=0.8,
        setup_quality=0.8,
        mtf_alignment=0.8,
        history_score=0.6,
        news_alignment=0.0,
        session_quality=0.9,
        volatility_fit=0.7,
        spread_cost=0.8,
        sample_size=12,
    )
    assert 0 <= bd.score <= 100
    assert bd.breakdown["setup_quality"] == 0.8


def test_mtf_alignment_counter_bias_penalty():
    analysis = _analysis()
    analysis["htf_bias"] = {"direction": "bearish"}
    score = compute_mtf_alignment(analysis, None, "bullish")
    aligned = compute_mtf_alignment(
        {**analysis, "htf_bias": {"direction": "bullish"}}, None, "bullish"
    )
    assert aligned >= score


def test_detect_setups_and_bundle():
    analysis = _analysis()
    analysis["price"] = 1.0807
    setups = detect_setups(analysis)
    assert isinstance(setups, list)
    decision = {
        "symbol": "EURUSD",
        "action": "BUY_BIAS",
        "direction": "bullish",
        "entry": 1.0807,
        "stop_loss": 1.0795,
        "take_profit": 1.0830,
        "risk_reward": 2.0,
    }
    bundle = build_signal_bundle(analysis, decision, setups=setups)
    d = bundle.to_dict()
    assert "confidence" in d
    assert "news" in d
    assert d["confidence"]["tier"] in ("low", "medium", "high")
