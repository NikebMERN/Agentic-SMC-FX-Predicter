"""Positive / negative / edge coverage for SMC+ICT setup families."""
from __future__ import annotations

import pandas as pd
import pytest

from core.setups.base import apply_validity_filters, make_setup, bos_and_choch_same_leg
from core.setups.ict_setups import detect_ict_setups
from core.setups.smc_setups import detect_smc_setups
from core.types import Zone


def _base(**over):
    idx = pd.date_range("2025-06-02 10:00", periods=40, freq="5min")  # NY summer
    closes = [1.0800 + i * 0.00003 for i in range(40)]
    df = pd.DataFrame(
        {"Open": closes, "High": [c + 0.0003 for c in closes],
         "Low": [c - 0.0003 for c in closes], "Close": closes, "Volume": 0.0},
        index=idx,
    )
    a = {
        "symbol": "EURUSD",
        "price": 1.0806,
        "atr": 0.0004,
        "df": df,
        "last_time": df.index[-1],
        "bars": len(df),
        "structure": {
            "events": [{
                "pos": 25, "kind": "BOS", "direction": "bullish",
                "displacement": True, "origin_pos": 10, "origin_price": 1.0800,
            }],
            "trend": 1,
        },
        "valid_order_blocks": [{
            "direction": "bullish", "low": 1.0803, "high": 1.0808,
            "status": "fresh", "pos": 24,
        }],
        "order_blocks": [],
        "mitigation_blocks": [],
        "fvgs": [{
            "direction": "bullish", "low": 1.0804, "high": 1.0807,
            "status": "unfilled", "pos": 26, "displacement": True,
        }],
        "sweeps": [{
            "bias": "bullish", "level": 1.0798, "bars_ago": 2,
            "side": "sellside", "pos": 22, "source": "swing",
        }],
        "breakers": [],
        "pools": [],
        "dealing_range": {"low": 1.0795, "high": 1.0820, "direction": "bullish"},
        "premium_discount": {"position": 0.3, "zone": "discount"},
        "ote": {"direction": "bullish", "low": 1.0804, "high": 1.0809},
        "killzone": "NewYork",
        "session": {"active": "NewYorkAM", "weight": 1.0, "silver_bullet": "NewYorkAMSB"},
        "htf_bias": {"direction": "bullish"},
        "pdh_pdl": {"pdh": 1.0830, "pdl": 1.0790},
        "pwh_pwl": {},
        "market_maker_model": {"phase": "expansion"},
    }
    a.update(over)
    return a


@pytest.mark.parametrize("direction", ["bullish", "bearish"])
def test_smc_family_runs_both_directions(direction):
    analysis = _base()
    if direction == "bearish":
        analysis["premium_discount"] = {"position": 0.75, "zone": "premium"}
        analysis["structure"]["events"][0]["direction"] = "bearish"
        analysis["valid_order_blocks"][0]["direction"] = "bearish"
        analysis["fvgs"][0]["direction"] = "bearish"
        analysis["sweeps"][0]["bias"] = "bearish"
        analysis["htf_bias"] = {"direction": "bearish"}
        analysis["ote"] = {"direction": "bearish", "low": 1.0804, "high": 1.0809}
    results = detect_smc_setups(analysis)
    assert results
    assert any(r.direction == direction or not r.found for r in results)


@pytest.mark.parametrize("direction", ["bullish", "bearish"])
def test_ict_family_runs_both_directions(direction):
    analysis = _base()
    if direction == "bearish":
        analysis["premium_discount"] = {"position": 0.8, "zone": "premium"}
        analysis["structure"]["events"][0]["direction"] = "bearish"
        analysis["structure"]["events"][0]["kind"] = "MSS"
        analysis["htf_bias"] = {"direction": "bearish"}
        analysis["valid_order_blocks"][0]["direction"] = "bearish"
        analysis["fvgs"][0]["direction"] = "bearish"
        analysis["sweeps"][0]["bias"] = "bearish"
        analysis["ote"]["direction"] = "bearish"
    results = detect_ict_setups(analysis)
    assert len(results) == 20  # 10 setups × 2 dirs always returned


def test_validity_mixed_direction_rejected():
    analysis = _base(
        structure={
            "events": [
                {"pos": 20, "kind": "BOS", "direction": "bullish", "origin_pos": 5},
                {"pos": 30, "kind": "CHoCH", "direction": "bearish", "origin_pos": 25},
            ],
            "trend": -1,
        }
    )
    result = make_setup(
        "smc_bos_ob_discount", "bullish", Zone(1.0803, 1.0808), quality=0.8,
    )
    out = apply_validity_filters(result, analysis, require_pd=True)
    assert out.found is False
    assert "mixed" in out.reasons[0].lower() or "mixed" in " ".join(out.reasons).lower()


def test_validity_killzone_reject_for_ict():
    analysis = _base(killzone=None)
    result = make_setup("ict_judas_london_bullish", "bullish", Zone(1.08, 1.081), quality=0.8)
    out = apply_validity_filters(
        result, analysis, require_pd=True, require_killzone=True, allowed_killzones=("london",),
    )
    assert out.found is False


def test_validity_wrong_pd_zone():
    analysis = _base(premium_discount={"position": 0.9, "zone": "premium"})
    result = make_setup("smc_bos_ob_discount", "bullish", Zone(1.08, 1.081), quality=0.9)
    out = apply_validity_filters(result, analysis, require_pd=True)
    assert out.found is False


def test_bos_choch_same_leg_negative_edge():
    analysis = _base(
        structure={
            "events": [
                {"pos": 20, "kind": "BOS", "direction": "bullish", "origin_pos": 8},
                {"pos": 21, "kind": "CHoCH", "direction": "bullish", "origin_pos": 8},
            ],
            "trend": 1,
        }
    )
    assert bos_and_choch_same_leg(analysis, "bullish") is True


def test_smc_positive_ob_pullback_found():
    analysis = _base(price=1.0805)
    found = [r for r in detect_smc_setups(analysis) if r.found]
    assert any("ob" in r.name or "fvg" in r.name for r in found)


def test_smc_negative_no_bos():
    analysis = _base(structure={"events": [], "trend": 0})
    found_bos = [
        r for r in detect_smc_setups(analysis)
        if r.found and r.name.startswith("smc_bos_")
    ]
    assert found_bos == []
