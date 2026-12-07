"""Phase 1: named setup detectors + validity + no look-ahead."""
from __future__ import annotations

import numpy as np
import pandas as pd

from core.patterns.catalog import detect_all_setups
from core.patterns.smc_setups import bos_pullback_ob, ob_fvg_confluence
from core.patterns.validity import validate_setup
from core.types import SetupResult, Zone


def _analysis(**kwargs):
    base = {
        "last_close": 1.1000,
        "atr": 0.0010,
        "killzone": "London",
        "higher_timeframe_bias": "BULLISH",
        "structure": {"trend": 1, "events": []},
        "valid_order_blocks": [],
        "fvgs": [],
        "sweeps": [],
        "breakers": [],
        "pools": [],
        "premium_discount": {"zone": "discount", "position": 0.3},
        "dealing_range": {"low": 1.0900, "high": 1.1100, "direction": "bullish"},
        "last_time": "2026-01-15 03:30:00",
    }
    base.update(kwargs)
    return base


def test_bos_ob_detects_bullish():
    analysis = _analysis(
        structure={
            "trend": 1,
            "events": [{"kind": "BOS", "direction": "bullish", "pos": 50, "displacement": True}],
        },
        valid_order_blocks=[{"direction": "bullish", "low": 1.0980, "high": 1.1005, "status": "fresh"}],
        last_close=1.0995,
    )
    result = bos_pullback_ob(analysis)
    assert result.found
    assert result.direction == "bullish"
    assert result.zone is not None
    assert 0 < result.quality_score <= 1


def test_ob_fvg_requires_intersection():
    analysis = _analysis(
        valid_order_blocks=[{"direction": "bullish", "low": 1.0980, "high": 1.0990, "status": "fresh"}],
        fvgs=[{"direction": "bullish", "low": 1.1000, "high": 1.1010, "status": "open"}],
    )
    assert ob_fvg_confluence(analysis).found is False

    analysis["fvgs"] = [{"direction": "bullish", "low": 1.0985, "high": 1.0995, "status": "open"}]
    assert ob_fvg_confluence(analysis).found is True


def test_validity_rejects_long_from_premium():
    raw = SetupResult(
        True, "bullish", Zone(1.1, 1.2), 1.15, 1.09, 0.8, "smc.bos_ob", "test"
    )
    out = validate_setup(raw, analysis={"premium_discount": {"zone": "premium"}})
    assert out.found is False


def test_detect_all_sorted_by_quality():
    analysis = _analysis(
        structure={
            "trend": 1,
            "events": [{"kind": "MSS", "direction": "bullish", "pos": 40, "displacement": True}],
        },
        sweeps=[{"bias": "bullish", "side": "sellside", "level": 1.0970}],
        valid_order_blocks=[{"direction": "bullish", "low": 1.0980, "high": 1.1000, "status": "fresh"}],
        fvgs=[{"direction": "bullish", "low": 1.0985, "high": 1.0995, "status": "open", "displacement": True}],
        killzone="London",
    )
    found = detect_all_setups(analysis)
    assert found
    qualities = [f.quality_score for f in found]
    assert qualities == sorted(qualities, reverse=True)


def test_no_lookahead_uses_only_prefix():
    """Detectors must not require future bars — feed truncated analysis only."""
    n = 100
    idx = pd.date_range("2026-01-01", periods=n, freq="5min", tz="America/New_York")
    close = 1.1 + np.cumsum(np.random.default_rng(0).normal(0, 0.0002, n))
    df = pd.DataFrame(
        {"Open": close, "High": close + 0.0003, "Low": close - 0.0003, "Close": close, "Volume": 1},
        index=idx,
    )
    # Analyze only up to t=80
    t = 80
    prefix = df.iloc[: t + 1]
    analysis = _analysis(
        last_close=float(prefix["Close"].iloc[-1]),
        last_time=str(prefix.index[-1]),
        structure={"trend": 1, "events": [{"kind": "BOS", "direction": "bullish", "pos": 70}]},
        valid_order_blocks=[
            {"direction": "bullish", "low": float(prefix["Close"].iloc[-1]) - 0.001,
             "high": float(prefix["Close"].iloc[-1]) + 0.0002, "status": "fresh"}
        ],
    )
    # Should not raise / should not read beyond prefix (we only pass analysis)
    result = bos_pullback_ob(analysis)
    assert isinstance(result.found, bool)


def test_confluence_analyze_prefix_equals_and_no_future_indices():
    """At candle t, confluence.analyze(df.iloc[:t+1]) must not use bars after t.

    Confirmed structure events deep enough for the swing window must be stable
    when future bars are appended (no repaint of already-confirmed history).
    """
    from engine import confluence

    n = 220
    rng = np.random.default_rng(42)
    idx = pd.date_range("2026-01-01", periods=n, freq="5min", tz="America/New_York")
    close = 1.1 + np.cumsum(rng.normal(0, 0.00025, n))
    df = pd.DataFrame(
        {
            "Open": close,
            "High": close + 0.0004,
            "Low": close - 0.0004,
            "Close": close,
            "Volume": 1,
        },
        index=idx,
    )
    t = 150
    swing_w = 3
    prefix = df.iloc[: t + 1]
    a_prefix = confluence.analyze(prefix, "EURUSD", interval="5min", trading_style="intraday")
    a_prefix_again = confluence.analyze(
        df.iloc[: t + 1].copy(), "EURUSD", interval="5min", trading_style="intraday"
    )
    assert a_prefix["structure"]["trend"] == a_prefix_again["structure"]["trend"]
    assert len(a_prefix["structure"]["events"]) == len(a_prefix_again["structure"]["events"])
    for ev in a_prefix["structure"]["events"]:
        assert int(ev.get("pos", 0)) <= t

    a_full = confluence.analyze(df, "EURUSD", interval="5min", trading_style="intraday")
    stable_cut = t - swing_w
    early = [
        (e.get("kind"), e.get("direction"), int(e.get("pos", -1)))
        for e in a_prefix["structure"]["events"]
        if int(e.get("pos", -1)) <= stable_cut
    ]
    late = [
        (e.get("kind"), e.get("direction"), int(e.get("pos", -1)))
        for e in a_full["structure"]["events"]
        if int(e.get("pos", -1)) <= stable_cut
    ]
    assert early == late
