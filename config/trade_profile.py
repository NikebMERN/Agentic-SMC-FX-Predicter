# config/trade_profile.py
"""Intraday (and future) trade profiles: session rules, risk caps, sizing knobs."""
from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from datetime import time as dtime
from typing import Mapping


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_hhmm(value: str, fallback: dtime) -> dtime:
    try:
        hh, mm = value.strip().split(":")
        return dtime(int(hh), int(mm))
    except (ValueError, AttributeError):
        return fallback


@dataclass(frozen=True)
class KillZoneWindow:
    name: str
    start: dtime
    end: dtime


@dataclass(frozen=True)
class TradeProfile:
    """Executable rules for one trading style profile."""

    name: str
    # Top-down ladder (structure = bias TF, setup = entry detection, execution/refine)
    structure_tfs: tuple[str, ...] = ("15min",)
    setup_tfs: tuple[str, ...] = ("5min",)
    execution_tfs: tuple[str, ...] = ("5min", "1min")
    refine_tf: str | None = "1min"

    kill_zones: tuple[KillZoneWindow, ...] = (
        KillZoneWindow("London", dtime(2, 0), dtime(5, 0)),
        KillZoneWindow("NewYork", dtime(7, 0), dtime(10, 0)),
    )
    require_kill_zone: bool = True

    min_risk_reward: float = 1.5
    max_tp_atr_mult: float = 1.5  # reject TP farther than this * ATR(14) on structure TF
    max_sl_atr_mult: float = 1.5
    atr_period: int = 14

    time_stop_hours: float = 4.0
    breakeven_at_r: float = 1.0
    partial_at_r: float = 1.0
    partial_fraction: float = 0.5
    trail_behind_execution_structure: bool = True

    max_spread_pct_of_sl: float = 15.0  # spread > X% of SL distance → skip
    news_block_minutes: int = 15

    max_trades_per_day: int = 3
    max_open_per_pair: int = 1
    max_concurrent_trades: int = 2
    max_consecutive_losses: int = 2

    risk_pct: float = 0.75
    max_risk_pct: float = 1.0
    max_risk_multiple_of_requested: float = 2.0  # min lot overshoot → NO_TRADE
    daily_loss_limit_pct: float = 3.0
    max_drawdown_pct: float = 10.0
    min_lot: float = 0.01
    lot_step: float = 0.01
    max_lot: float = 100.0
    default_leverage: int = 100

    expectancy_margin: float = 0.05  # require P*RR - (1-P) > margin
    drift_window_trades: int = 50
    drift_min_win_rate: float = 0.40
    drift_min_expectancy: float = 0.0

    expected_hold_hours: float = 2.5  # midpoint of 1–4h typical
    spread_pips_default: float = 0.8
    slippage_pips_default: float = 0.2
    commission_per_lot: float = 0.0

    def primary_entry_tf(self) -> str:
        return self.setup_tfs[0] if self.setup_tfs else "5min"

    def primary_structure_tf(self) -> str:
        return self.structure_tfs[0] if self.structure_tfs else "15min"

    def primary_execution_tf(self) -> str:
        return self.execution_tfs[0] if self.execution_tfs else "5min"

    def kill_zone_dict(self) -> dict[str, tuple[dtime, dtime]]:
        return {kz.name: (kz.start, kz.end) for kz in self.kill_zones}

    def ladder(self) -> dict[str, list[str]]:
        exec_tfs = list(self.execution_tfs)
        if self.refine_tf and self.refine_tf not in exec_tfs:
            exec_tfs.append(self.refine_tf)
        return {
            "parent": list(self.structure_tfs),
            "structure": list(self.structure_tfs),
            "setup": list(self.setup_tfs),
            "execution": exec_tfs,
        }


def _intraday_from_env() -> TradeProfile:
    base = TradeProfile(name="intraday")
    structure = os.getenv("TF_STRUCTURE", "15min").strip() or "15min"
    setup = os.getenv("TF_SETUP", "5min").strip() or "5min"
    execution = os.getenv("TF_EXECUTION", "5min").strip() or "5min"
    refine_raw = os.getenv("TF_REFINE", "1min")
    refine = None if refine_raw is None else (refine_raw.strip() or None)

    london_start = _parse_hhmm(os.getenv("KZ_LONDON_START", "02:00"), dtime(2, 0))
    london_end = _parse_hhmm(os.getenv("KZ_LONDON_END", "05:00"), dtime(5, 0))
    ny_start = _parse_hhmm(os.getenv("KZ_NY_START", "07:00"), dtime(7, 0))
    ny_end = _parse_hhmm(os.getenv("KZ_NY_END", "10:00"), dtime(10, 0))

    return replace(
        base,
        structure_tfs=(structure,),
        setup_tfs=(setup,),
        execution_tfs=(execution,) if execution == refine or not refine else (execution, refine),
        refine_tf=refine,
        kill_zones=(
            KillZoneWindow("London", london_start, london_end),
            KillZoneWindow("NewYork", ny_start, ny_end),
        ),
        min_risk_reward=_env_float("INTRADAY_MIN_RR", base.min_risk_reward),
        max_tp_atr_mult=_env_float("INTRADAY_MAX_TP_ATR", base.max_tp_atr_mult),
        max_sl_atr_mult=_env_float("INTRADAY_MAX_SL_ATR", base.max_sl_atr_mult),
        time_stop_hours=_env_float("INTRADAY_TIME_STOP_HOURS", base.time_stop_hours),
        max_spread_pct_of_sl=_env_float("INTRADAY_MAX_SPREAD_PCT_SL", base.max_spread_pct_of_sl),
        news_block_minutes=_env_int("INTRADAY_NEWS_BLOCK_MINUTES", base.news_block_minutes),
        max_trades_per_day=_env_int("INTRADAY_MAX_TRADES_DAY", base.max_trades_per_day),
        risk_pct=_env_float("INTRADAY_RISK_PCT", base.risk_pct),
        daily_loss_limit_pct=_env_float("INTRADAY_DAILY_LOSS_PCT", base.daily_loss_limit_pct),
        max_drawdown_pct=_env_float("INTRADAY_MAX_DRAWDOWN_PCT", base.max_drawdown_pct),
        expectancy_margin=_env_float("INTRADAY_EXPECTANCY_MARGIN", base.expectancy_margin),
        require_kill_zone=_env_bool("INTRADAY_REQUIRE_KILLZONE", True),
    )


PROFILES: Mapping[str, TradeProfile] = {
    "intraday": _intraday_from_env(),
}

DEFAULT_PROFILE_NAME = os.getenv("TRADE_PROFILE", "intraday").strip().lower() or "intraday"


def get_profile(name: str | None = None) -> TradeProfile:
    key = (name or DEFAULT_PROFILE_NAME or "intraday").strip().lower()
    if key not in PROFILES:
        # Rebuild intraday from env if someone asks for unknown — fall back safely
        return PROFILES["intraday"]
    # Re-read env-backed profile so tests that monkeypatch env see updates
    if key == "intraday":
        return _intraday_from_env()
    return PROFILES[key]


def list_profiles() -> list[str]:
    return sorted(PROFILES.keys())
