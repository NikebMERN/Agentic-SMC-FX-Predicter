# tests/test_trade_profile.py
from datetime import time as dtime

from config.trade_profile import get_profile, list_profiles
from engine.trading_style import (
    all_timeframes,
    ladder_for,
    normalize_trading_style,
    primary_entry_tf,
    primary_execution_tf,
    primary_structure_tf,
)


def test_list_profiles_includes_intraday():
    assert "intraday" in list_profiles()


def test_intraday_profile_defaults():
    p = get_profile("intraday")
    assert p.name == "intraday"
    assert p.primary_structure_tf() == "15min"
    assert p.primary_entry_tf() == "5min"
    assert "1min" in p.execution_tfs or p.refine_tf == "1min"
    assert p.min_risk_reward == 1.5
    assert p.time_stop_hours == 4.0
    assert p.max_trades_per_day == 3
    assert p.require_kill_zone is True
    names = {kz.name for kz in p.kill_zones}
    assert names == {"London", "NewYork"}
    london = next(kz for kz in p.kill_zones if kz.name == "London")
    assert london.start == dtime(2, 0)
    assert london.end == dtime(5, 0)


def test_intraday_ladder_is_m15_m5_m1():
    assert normalize_trading_style("day") == "intraday"
    tfs = all_timeframes("intraday")
    assert "15min" in tfs
    assert "5min" in tfs
    assert "1min" in tfs
    assert "240min" not in tfs
    assert primary_structure_tf("intraday") == "15min"
    assert primary_entry_tf("intraday") == "5min"
    assert primary_execution_tf("intraday") == "5min"
    lad = ladder_for("intraday")
    assert lad["structure"] == ["15min"]
    assert lad["setup"] == ["5min"]


def test_env_overrides_timeframes(monkeypatch):
    monkeypatch.setenv("TF_STRUCTURE", "15min")
    monkeypatch.setenv("TF_SETUP", "5min")
    monkeypatch.setenv("TF_EXECUTION", "5min")
    monkeypatch.setenv("TF_REFINE", "")
    p = get_profile("intraday")
    assert p.refine_tf is None
    assert p.execution_tfs == ("5min",)


def test_swing_ladder_unchanged():
    assert "daily" in all_timeframes("swing")
    assert primary_entry_tf("swing") == "60min"
