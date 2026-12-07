"""TP1/TP2, structure SL + ATR buffer, confidence-tiered lot sizing, day goals."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from core.config_loader import get_section
from core.types import ConfidenceTier, RiskPlan, Zone


def pip_size(symbol: str) -> float:
    sym = symbol.upper().replace("/", "")
    if sym in {"XAUUSD", "GOLD"}:
        return 0.01
    return 0.01 if sym.endswith("JPY") else 0.0001


def pip_value_per_lot(symbol: str, entry: float) -> float:
    sym = symbol.upper().replace("/", "")
    pip = pip_size(sym)
    contract = 100.0 if sym in {"XAUUSD", "GOLD"} else 100_000.0
    quote_val = pip * contract
    if sym.endswith("USD") and not sym.startswith("USD"):
        return quote_val
    if sym.startswith("USD") and entry > 0:
        return quote_val / entry
    if entry > 0:
        return quote_val / entry
    return quote_val


def floor_lot(lot: float, step: float) -> float:
    if step <= 0:
        return lot
    return math.floor(lot / step + 1e-12) * step


@dataclass
class DayRiskState:
    day_pnl_pct: float = 0.0
    day_pnl_r: float = 0.0
    trades_today: int = 0
    consecutive_losses: int = 0
    paused: bool = False
    reason: str | None = None


def apply_day_limits(state: DayRiskState) -> DayRiskState:
    cfg = get_section("risk")
    loss_cap = float(cfg.get("daily_loss_limit_pct", 3.0))
    profit_target = float(cfg.get("daily_profit_target_pct", 2.0))
    max_trades = int(cfg.get("max_trades_per_day", 3))
    max_losses = int(cfg.get("max_consecutive_losses", 2))

    if state.day_pnl_pct <= -abs(loss_cap):
        state.paused = True
        state.reason = f"Daily loss limit {loss_cap}% reached"
    elif state.day_pnl_pct >= abs(profit_target) and profit_target > 0:
        state.paused = True
        state.reason = f"Daily profit target {profit_target}% met — stop trading"
    elif state.trades_today >= max_trades:
        state.paused = True
        state.reason = f"Max trades/day ({max_trades}) reached"
    elif state.consecutive_losses >= max_losses:
        state.paused = True
        state.reason = f"{max_losses} consecutive losses — stop for today"
    return state


def build_risk_plan(
    *,
    symbol: str,
    direction: Literal["BUY", "SELL"],
    entry: float,
    invalidation: float | None,
    zone: Zone | None,
    atr: float,
    balance: float,
    tier: ConfidenceTier,
    spread_pips: float = 0.8,
    quote_to_usd: float | None = None,
    liquidity_target: float | None = None,
    leverage: int | None = None,
) -> RiskPlan:
    cfg = get_section("risk")
    hold = cfg.get("expected_hold_hours") or {"min": 1.0, "max": 4.0}
    plan = RiskPlan(entry=entry, expected_hold_hours=dict(hold))

    tier_cfg = (cfg.get("tiers") or {}).get(tier) or {}
    if not tier_cfg.get("trade", tier != "low"):
        plan.rejected = True
        plan.reject_reason = "Low confidence — watch only (0% risk)"
        return plan

    risk_pct = float(tier_cfg.get("risk_pct", 0.35))
    risk_pct = min(risk_pct, float(cfg.get("max_risk_pct", 1.0)))
    plan.risk_pct = risk_pct

    # Structure SL beyond invalidation + ATR buffer
    buffer = float(cfg.get("atr_sl_buffer_mult", 0.25)) * max(atr, 0.0)
    if invalidation is None and zone is not None:
        invalidation = zone.low if direction == "BUY" else zone.high
    if invalidation is None:
        plan.rejected = True
        plan.reject_reason = "Missing invalidation for SL"
        return plan

    if direction == "BUY":
        sl = float(invalidation) - buffer
        if sl >= entry:
            sl = entry - max(buffer, atr * 0.5)
    else:
        sl = float(invalidation) + buffer
        if sl <= entry:
            sl = entry + max(buffer, atr * 0.5)
    plan.sl = sl

    pip = pip_size(symbol)
    sl_pips = abs(entry - sl) / pip
    plan.sl_pips = round(sl_pips, 1)

    max_sl = float(cfg.get("max_sl_pips", 40))
    if sl_pips > max_sl:
        plan.rejected = True
        plan.reject_reason = f"SL {sl_pips:.1f} pips exceeds max_sl_pips {max_sl}"
        return plan

    min_vs_spread = float(cfg.get("min_sl_vs_spread_mult", 3.0))
    if sl_pips < min_vs_spread * spread_pips:
        plan.rejected = True
        plan.reject_reason = "SL too tight vs spread"
        return plan

    # TP1 at ~1R, TP2 toward liquidity / capped
    r_dist = abs(entry - sl)
    tp1_r = float(cfg.get("tp1_r", 1.0))
    if direction == "BUY":
        tp1 = entry + tp1_r * r_dist
        tp2_default = entry + float(cfg.get("tp2_r_cap", 3.0)) * r_dist
    else:
        tp1 = entry - tp1_r * r_dist
        tp2_default = entry - float(cfg.get("tp2_r_cap", 3.0)) * r_dist

    if liquidity_target is not None:
        # Cap TP2 by liquidity if it improves RR but stays within cap
        if direction == "BUY":
            tp2 = min(tp2_default, float(liquidity_target)) if liquidity_target > entry else tp2_default
        else:
            tp2 = max(tp2_default, float(liquidity_target)) if liquidity_target < entry else tp2_default
    else:
        tp2 = tp2_default

    plan.tp1 = tp1
    plan.tp2 = tp2
    plan.tp1_pips = round(abs(tp1 - entry) / pip, 1)
    plan.tp2_pips = round(abs(tp2 - entry) / pip, 1)
    plan.rr = round(abs(tp2 - entry) / r_dist, 2) if r_dist else 0.0

    min_rr = float(cfg.get("min_rr", 1.5))
    if plan.rr < min_rr:
        plan.rejected = True
        plan.reject_reason = f"RR {plan.rr} below minimum {min_rr}"
        return plan

    # Lot sizing
    min_lot = float(cfg.get("min_lot", 0.01))
    lot_step = float(cfg.get("lot_step", 0.01))
    lev = int(leverage or cfg.get("default_leverage", 100))
    pv = pip_value_per_lot(symbol, entry)
    if quote_to_usd:
        # approximate adjustment already in pv for majors
        pass
    requested = balance * risk_pct / 100.0
    exact = requested / (sl_pips * pv) if sl_pips * pv > 0 else 0.0
    lot = floor_lot(exact, lot_step)
    if lot < min_lot:
        min_risk = min_lot * sl_pips * pv
        if min_risk > requested * 2:
            plan.rejected = True
            plan.reject_reason = "account too small for this setup"
            return plan
        lot = min_lot
    plan.lot_size = round(lot, 4)
    plan.risk_money = round(lot * sl_pips * pv, 2)
    plan.reward_money_tp1 = round(lot * (plan.tp1_pips or 0) * pv, 2)
    plan.reward_money_tp2 = round(lot * (plan.tp2_pips or 0) * pv, 2)
    notional = lot * (100_000 if not symbol.upper().endswith("JPY") else 100_000)
    plan.margin = round(notional / max(lev, 1), 2)
    return plan
