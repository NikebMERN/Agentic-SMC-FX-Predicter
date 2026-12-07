"""TP/SL and position sizing aligned to confidence tiers."""
from __future__ import annotations

from typing import Any

from core.config_loader import section
from core.types import SetupResult, TradePlan


def risk_pct_for_tier(tier: str) -> float:
    cfg = section("risk")
    mapping = cfg.get("risk_pct_by_tier") or {}
    pct = float(mapping.get(tier, 0.0))
    return min(pct, float(cfg.get("max_risk_pct", 1.0)))


def build_trade_plan(
    *,
    symbol: str,
    setup: SetupResult | None,
    decision: dict,
    analysis: dict,
    confidence_tier: str,
    balance: float = 1000.0,
    spread_pips: float | None = None,
    realized_pnl_today: float = 0.0,
    daily_profit_pct: float = 0.0,
) -> tuple[TradePlan | None, list[str]]:
    """Build plan from structure levels + tiered risk. Returns (plan, warnings)."""
    warnings: list[str] = []
    cfg = section("risk")
    risk_pct = risk_pct_for_tier(confidence_tier)
    if risk_pct <= 0:
        warnings.append("Low confidence tier — no trade size")
        return None, warnings

    # Daily profit target stop
    if cfg.get("stop_when_target_met") and daily_profit_pct >= float(cfg.get("daily_profit_target_pct", 2.0)):
        warnings.append("Daily profit target already met — trading paused")
        return None, warnings

    entry = decision.get("entry")
    sl = decision.get("stop_loss") or decision.get("invalidation_price")
    tp = decision.get("take_profit") or decision.get("target_liquidity")
    if setup and setup.invalidation and sl is None:
        sl = setup.invalidation
    if setup and setup.trigger and entry is None:
        entry = setup.trigger
    if entry is None or sl is None:
        warnings.append("Missing entry/SL for plan")
        return None, warnings

    # ATR buffer on SL
    atr = float(analysis.get("atr") or 0)
    buf_mult = float(cfg.get("atr_sl_buffer_mult", 0.25))
    direction = (setup.direction if setup else decision.get("direction")) or "bullish"
    if atr > 0:
        if direction == "bullish":
            sl = min(float(sl), float(entry) - atr * buf_mult) if float(sl) < float(entry) else float(entry) - atr * buf_mult
        else:
            sl = max(float(sl), float(entry) + atr * buf_mult) if float(sl) > float(entry) else float(entry) + atr * buf_mult

    from engine.risk_calc import pip_size_for, pip_calculator
    pip = pip_size_for(symbol)
    sl_pips = abs(float(entry) - float(sl)) / pip
    max_sl = float(cfg.get("max_sl_pips", 40))
    if sl_pips > max_sl:
        warnings.append(f"SL {sl_pips:.1f} pips exceeds max_sl_pips={max_sl}")
        return None, warnings

    spread = float(spread_pips if spread_pips is not None else analysis.get("spread_pips") or 0)
    min_mult = float(cfg.get("min_sl_spread_mult", 3.0))
    if spread > 0 and sl_pips < min_mult * spread:
        warnings.append(f"SL too tight vs spread ({sl_pips:.1f} < {min_mult}x {spread})")
        return None, warnings

    # TP1 / TP2
    risk = abs(float(entry) - float(sl))
    tp1_r = float(cfg.get("tp1_r", 1.0))
    tp2_cap = float(cfg.get("tp2_r_cap", 2.5))
    if direction == "bullish":
        tp1 = float(entry) + risk * tp1_r
        tp2 = float(tp) if tp is not None else float(entry) + risk * tp2_cap
        if tp is not None:
            tp2 = min(float(tp), float(entry) + risk * tp2_cap)
    else:
        tp1 = float(entry) - risk * tp1_r
        tp2 = float(tp) if tp is not None else float(entry) - risk * tp2_cap
        if tp is not None:
            tp2 = max(float(tp), float(entry) - risk * tp2_cap)

    tp1_pips = abs(float(entry) - tp1) / pip
    tp2_pips = abs(float(entry) - tp2) / pip
    rr = tp2_pips / sl_pips if sl_pips > 0 else 0.0
    min_rr = float(cfg.get("min_rr", 1.5))
    if rr < min_rr:
        warnings.append(f"RR {rr:.2f} below minimum {min_rr}")
        return None, warnings

    # News adjustment handled by caller via risk_pct cut; size here
    try:
        from services.risk import size_trade
        sizing = size_trade(
            symbol=symbol,
            entry=float(entry),
            stop_loss=float(sl),
            take_profit=float(tp2),
            balance=float(balance),
            risk_pct=risk_pct,
            realized_pnl_today=realized_pnl_today,
        )
        if sizing.get("action") == "NO_TRADE":
            warnings.append(str(sizing.get("reason") or "sizing blocked"))
            return None, warnings
        lot = float(sizing.get("lot_size") or sizing.get("lots") or 0)
        risk_money = float(sizing.get("risk_amount") or sizing.get("risk_money") or (balance * risk_pct / 100))
    except Exception:
        calc = pip_calculator(symbol, float(entry), float(sl), float(tp2), balance=balance, risk_pct=risk_pct)
        lot = float(calc.get("lot_size") or 0)
        risk_money = float(calc.get("risk_amount") or balance * risk_pct / 100)

    hold = cfg.get("expected_hold_hours") or [1.0, 4.0]
    expected = (float(hold[0]) + float(hold[1])) / 2.0

    plan = TradePlan(
        entry=float(entry),
        sl=float(sl),
        tp1=float(tp1),
        tp2=float(tp2),
        sl_pips=round(sl_pips, 1),
        tp1_pips=round(tp1_pips, 1),
        tp2_pips=round(tp2_pips, 1),
        rr=round(rr, 2),
        lot_size=lot,
        risk_pct=risk_pct,
        risk_money=round(risk_money, 2),
        expected_hold_hours=expected,
    )
    return plan, warnings
