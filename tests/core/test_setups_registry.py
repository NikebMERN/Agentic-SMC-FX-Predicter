"""Unit tests for named SMC/ICT setup library."""
from __future__ import annotations

import pandas as pd
import pytest

from core.config_loader import load_core_config, reload_core_config
from core.setups.registry import list_setups, run_all_setups, best_setup
from core.setups.base import bos_and_choch_same_leg, pd_ok_for_direction
from core.types import SetupResult, Zone, not_found


def _minimal_analysis(**overrides):
    idx = pd.date_range("2025-01-06 08:00", periods=40, freq="5min")
    # Build a mild uptrend with a discount-ish range
    closes = [1.1000 + i * 0.00005 for i in range(40)]
    df = pd.DataFrame(
        {
            "Open": closes,
            "High": [c + 0.0003 for c in closes],
            "Low": [c - 0.0003 for c in closes],
            "Close": closes,
            "Volume": 0.0,
        },
        index=idx,
    )
    base = {
        "symbol": "EURUSD",
        "interval": "5min",
        "bars": len(df),
        "last_time": df.index[-1],
        "price": float(closes[-1]),
        "atr": 0.0004,
        "df": df,
        "structure": {
            "events": [
                {
                    "pos": 20,
                    "kind": "BOS",
                    "direction": "bullish",
                    "level": 1.1010,
                    "displacement": True,
                    "origin_pos": 10,
                    "origin_price": 1.1000,
                }
            ],
            "trend": 1,
        },
        "order_blocks": [
            {
                "direction": "bullish",
                "low": 1.1002,
                "high": 1.1006,
                "status": "fresh",
                "pos": 18,
            }
        ],
        "valid_order_blocks": [
            {
                "direction": "bullish",
                "low": 1.1002,
                "high": 1.1006,
                "status": "fresh",
                "pos": 18,
            }
        ],
        "mitigation_blocks": [],
        "fvgs": [
            {
                "direction": "bullish",
                "low": 1.1003,
                "high": 1.1007,
                "status": "unfilled",
                "pos": 21,
                "displacement": True,
            }
        ],
        "pools": [],
        "sweeps": [],
        "breakers": [],
        "dealing_range": {"low": 1.1000, "high": 1.1020, "direction": "bullish"},
        "premium_discount": {"position": 0.30, "zone": "discount"},
        "ote": {"direction": "bullish", "low": 1.1004, "high": 1.1008},
        "killzone": "NewYork",
        "session": {"active": "NewYorkAM", "weight": 1.0, "silver_bullet": None},
        "htf_bias": {"direction": "bullish"},
        "higher_timeframe_bias": "BULLISH",
        "pdh_pdl": {"pdh": 1.1030, "pdl": 1.0990},
        "pwh_pwl": {},
        "market_maker_model": {"phase": "expansion"},
    }
    base.update(overrides)
    return base


def test_config_yaml_loads():
    reload_core_config()
    cfg = load_core_config()
    assert cfg.get("version")
    assert "setups" in cfg
    assert "confidence" in cfg


def test_registry_lists_all_named_setups():
    names = list_setups()
    # 9 SMC * 2 dirs naming variants + 10 ICT * 2 = at least 18+20
    assert len(names) >= 38
    assert any(n.startswith("smc_") for n in names)
    assert any(n.startswith("ict_") for n in names)


def test_run_all_setups_returns_setup_results():
    analysis = _minimal_analysis()
    # Price inside OB/FVG
    analysis["price"] = 1.1005
    results = run_all_setups(analysis)
    assert results
    assert all(isinstance(r, SetupResult) for r in results)
    found = [r for r in results if r.found]
    # At least OB+FVG confluence or bos_ob should fire in discount
    assert any("ob" in r.name or "fvg" in r.name for r in found)


def test_premium_rejects_long():
    analysis = _minimal_analysis(
        premium_discount={"position": 0.8, "zone": "premium"},
        price=1.1018,
    )
    assert not pd_ok_for_direction("bullish", analysis)
    results = run_all_setups(analysis, strategy_mode="smc")
    # Found bullish setups should be filtered out by validity
    bullish_found = [r for r in results if r.found and r.direction == "bullish"]
    assert bullish_found == []


def test_bos_choch_same_leg_filter():
    analysis = _minimal_analysis(
        structure={
            "events": [
                {"pos": 20, "kind": "BOS", "direction": "bullish", "origin_pos": 10},
                {"pos": 21, "kind": "CHoCH", "direction": "bullish", "origin_pos": 10},
            ],
            "trend": 1,
        }
    )
    assert bos_and_choch_same_leg(analysis, "bullish") is True


def test_not_found_helper():
    r = not_found("x", "nope")
    assert r.found is False
    assert r.quality_score == 0
    d = r.to_dict()
    assert d["name"] == "x"


def test_best_setup_picks_highest_quality():
    results = [
        SetupResult(name="a", found=True, direction="bullish", quality_score=0.4, shape_similarity=0.4),
        SetupResult(name="b", found=True, direction="bullish", quality_score=0.9, shape_similarity=0.8),
        SetupResult(name="c", found=False, quality_score=0.0),
    ]
    best = best_setup(results, min_quality=0.35)
    assert best is not None
    assert best.name == "b"
