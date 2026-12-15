# tests/test_intraday_gates.py
from datetime import datetime, timezone

import pandas as pd

from config.trade_profile import get_profile
from engine.intraday_gates import (
    active_profile_killzone,
    check_killzone_gate,
    check_spread_vs_sl,
    apply_level_profile_caps,
    collect_intraday_vetoes,
)
from services.news_filter import NewsEvent, clear_events, is_high_impact_near, register_events


def test_killzone_hard_gate_inside_london():
    ts = pd.Timestamp("2025-01-06 03:00")  # NY clock
    assert active_profile_killzone(ts) == "London"
    analysis = {"last_time": ts, "killzone": "London", "trading_style": "intraday"}
    assert check_killzone_gate(analysis)["ok"] is True


def test_killzone_hard_gate_outside():
    ts = pd.Timestamp("2025-01-06 12:00")
    assert active_profile_killzone(ts) is None
    analysis = {"last_time": ts, "killzone": None, "trading_style": "intraday"}
    gate = check_killzone_gate(analysis)
    assert gate["ok"] is False
    assert "kill zones" in gate["reason"]


def test_spread_vs_sl_gate():
    profile = get_profile("intraday")
    ok = check_spread_vs_sl(1.0, 20.0, profile)
    assert ok["ok"] is True
    bad = check_spread_vs_sl(5.0, 10.0, profile)  # 50% of SL
    assert bad["ok"] is False


def test_unknown_spread_uses_profile_default():
    profile = get_profile("intraday")
    tight = check_spread_vs_sl(None, 3.0, profile)  # 0.8 typical spread on a 3-pip SL
    assert tight["ok"] is False and tight["assumed"] is True
    assert "typical spread" in tight["reason"]
    wide = check_spread_vs_sl(None, 20.0, profile)
    assert wide["ok"] is True and wide["assumed"] is True


def test_tp_beyond_atr_rejected():
    analysis = {
        "symbol": "EURUSD",
        "price": 1.1000,
        "atr": 0.0010,
        "structure_atr": 0.0010,
        "trading_style": "intraday",
    }
    levels = {
        "entry": 1.1000,
        "stop_loss": 1.0990,  # 10 pips / 1 ATR
        "take_profit": 1.1030,  # 30 pips / 3 ATR > 1.5
        "sl_pips": 10,
        "tp_pips": 30,
        "risk_reward": 3.0,
    }
    out = apply_level_profile_caps(levels, analysis, "bullish")
    assert out.get("profile_reject") is True
    assert any("TP distance" in r for r in out["profile_reject_reasons"])


def test_news_filter_hook_blocks_near_event():
    clear_events()
    when = datetime(2025, 1, 6, 15, 0, tzinfo=timezone.utc)
    register_events([NewsEvent(symbol="USD", when=when, impact="high", title="NFP")])
    near = is_high_impact_near("EURUSD", when, minutes=15)
    assert near["blocked"] is True
    far = is_high_impact_near(
        "EURUSD",
        datetime(2025, 1, 6, 12, 0, tzinfo=timezone.utc),
        minutes=15,
    )
    assert far["blocked"] is False
    clear_events()


def test_collect_vetoes_outside_killzone():
    analysis = {
        "symbol": "EURUSD",
        "last_time": pd.Timestamp("2025-01-06 12:00"),
        "killzone": None,
        "trading_style": "intraday",
        "direction": "bullish",
        "price": 1.1,
        "atr": 0.001,
        "structure_atr": 0.001,
        "spread_pips": 0.5,
    }
    levels = {
        "entry": 1.1,
        "stop_loss": 1.099,
        "take_profit": 1.1015,
        "sl_pips": 10,
        "tp_pips": 15,
        "risk_reward": 1.5,
    }
    vetoes = collect_intraday_vetoes(analysis, levels)
    assert any("kill zones" in v for v in vetoes)
