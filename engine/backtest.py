# engine/backtest.py
"""Walk-forward backtest of the confluence engine over historical CSV data.

Supports the intraday profile with spread, slippage, commission, lot sizing,
time stops, and management rules (BE / partial).
"""
from __future__ import annotations

import math

import pandas as pd

from config.trade_profile import get_profile
from engine import confluence
from schemas.threshold_schema import SmcIctThresholds
from services.threshold_service import resolve_thresholds_model
from utils.logger import get_logger

log = get_logger("engine.backtest")

STEP_BARS = 12
MIN_WARMUP = 100


def _pip(symbol: str) -> float:
    from engine.risk_calc import pip_size_for
    return pip_size_for(symbol)


def run_backtest(
    df: pd.DataFrame,
    symbol: str,
    max_bars: int = 800,
    use_ml: bool = False,
    *,
    thresholds: SmcIctThresholds | None = None,
    trading_style: str = "intraday",
    interval: str = "60min",
    profile_name: str | None = None,
    balance: float = 10_000.0,
    spread_pips: float | None = None,
    slippage_pips: float | None = None,
    commission_per_lot: float | None = None,
) -> dict:
    """Simulate rule-based decisions.

    When profile_name/trading_style is intraday, uses profile costs, 4h time
    stop, lot sizing, and richer metrics (expectancy R, PF, avg hold, trades/day).
    """
    profile = get_profile(profile_name or trading_style)
    is_intraday = (profile_name or trading_style) == "intraday"
    if is_intraday and interval in ("60min", "30min", None, ""):
        interval = profile.primary_entry_tf()

    df = df.tail(max_bars).copy()
    if len(df) < MIN_WARMUP + 50:
        return {"error": "Not enough bars for backtest", "trades": 0}

    if thresholds is None:
        thresholds = resolve_thresholds_model(symbol, interval, trading_style)

    spread_source = "given"
    if spread_pips is None:
        from services.market_pricing import recorded_spread_pips
        recorded = recorded_spread_pips(symbol)
        if recorded:
            spread_pips, spread_source = recorded["median"], f"recorded_live_median_{recorded['samples']}"
        else:
            spread_pips, spread_source = profile.spread_pips_default, "profile_default"
    slippage_pips = profile.slippage_pips_default if slippage_pips is None else slippage_pips
    commission_per_lot = (
        profile.commission_per_lot if commission_per_lot is None else commission_per_lot
    )
    pip = _pip(symbol)
    cost = (spread_pips + slippage_pips) * pip

    # Estimate bar minutes for time-stop / trades-day
    if len(df) >= 3:
        bar_minutes = float(df.index.to_series().diff().median().total_seconds() / 60)
    else:
        bar_minutes = 5.0 if is_intraday else 60.0
    max_hold_bars = max(1, int(math.ceil(profile.time_stop_hours * 60 / max(bar_minutes, 1))))
    step = 3 if is_intraday else STEP_BARS

    trades = []
    no_trade = 0
    wait = 0
    invalidation_hits = 0
    bias_total = 0
    bias_correct = 0
    equity = float(balance)
    peak = equity
    max_drawdown = 0.0
    day_trade_counts: dict[str, int] = {}

    for end in range(MIN_WARMUP, len(df) - max_hold_bars - 1, step):
        window = df.iloc[: end + 1]
        ts = window.index[-1]
        day_key = str(pd.Timestamp(ts).date())
        if is_intraday and day_trade_counts.get(day_key, 0) >= profile.max_trades_per_day:
            continue

        analysis = confluence.analyze(
            window, symbol, interval=interval, thresholds=thresholds, trading_style=trading_style,
        )
        analysis["trading_style"] = trading_style
        analysis["structure_atr"] = float(analysis.get("atr") or 0)
        analysis["spread_pips"] = spread_pips
        decision = confluence.decide(analysis, ml_signal=None, thresholds=thresholds)
        setup_name = None
        try:
            from core.pipeline import detect_setups
            from core.setups.registry import best_setup
            found = detect_setups(analysis, strategy_mode="both")
            best = best_setup(found)
            if best and best.found:
                setup_name = best.name
                decision = dict(decision)
                decision["named_setup"] = best.to_dict()
        except Exception:
            setup_name = None
        action = decision["action"]
        from engine.confluence import ACTION_NO_TRADE, ACTION_WAIT, is_trade_action, trade_side_from_action

        if action == ACTION_NO_TRADE:
            no_trade += 1
            continue
        if action == ACTION_WAIT:
            wait += 1
            continue
        if not is_trade_action(action):
            continue

        side = trade_side_from_action(action)
        entry = decision["entry"]
        sl = decision["stop_loss"]
        tp = decision["take_profit"]
        if not entry or not sl or not tp:
            continue

        # Apply spread/slippage to fill
        if side == "BUY":
            fill = entry + cost
        else:
            fill = entry - cost

        risk = abs(fill - sl)
        if risk <= 0:
            continue

        # Lot sizing via services.risk
        try:
            from services.risk import size_trade
            sized = size_trade(
                symbol=symbol,
                entry=fill,
                stop_loss=sl,
                take_profit=tp,
                balance=equity,
                risk_pct=profile.risk_pct,
            )
            if sized.get("action") == "NO_TRADE":
                no_trade += 1
                continue
            lots = float(sized.get("lots") or 0)
        except Exception:
            lots = 0.01

        if lots <= 0:
            no_trade += 1
            continue

        bias_total += 1
        outcome = None
        exit_price = fill
        hit_invalidation = False
        hold_bars = 0
        r_multiple = 0.0
        remaining_lots = lots
        realized_r = 0.0
        be_moved = False
        partial_taken = False
        current_sl = sl

        for j in range(end + 1, min(end + 1 + max_hold_bars, len(df))):
            bar = df.iloc[j]
            hi, lo, close = float(bar["High"]), float(bar["Low"]), float(bar["Close"])
            hold_bars += 1

            # Management: BE + partial at 1R
            if is_intraday and not be_moved:
                if side == "BUY" and hi >= fill + risk * profile.breakeven_at_r:
                    current_sl = fill
                    be_moved = True
                    if not partial_taken:
                        realized_r += profile.partial_fraction * profile.partial_at_r
                        remaining_lots *= (1.0 - profile.partial_fraction)
                        partial_taken = True
                elif side == "SELL" and lo <= fill - risk * profile.breakeven_at_r:
                    current_sl = fill
                    be_moved = True
                    if not partial_taken:
                        realized_r += profile.partial_fraction * profile.partial_at_r
                        remaining_lots *= (1.0 - profile.partial_fraction)
                        partial_taken = True

            if side == "BUY":
                if lo <= current_sl:
                    outcome = "loss" if current_sl < fill else ("win" if realized_r > 0 else "be")
                    exit_price = current_sl
                    hit_invalidation = current_sl <= sl
                    r_multiple = realized_r + ((exit_price - fill) / risk) * (remaining_lots / lots)
                    break
                if hi >= tp:
                    outcome = "win"
                    exit_price = tp
                    r_multiple = realized_r + ((exit_price - fill) / risk) * (remaining_lots / lots)
                    break
            else:
                if hi >= current_sl:
                    outcome = "loss" if current_sl > fill else ("win" if realized_r > 0 else "be")
                    exit_price = current_sl
                    hit_invalidation = current_sl >= sl
                    r_multiple = realized_r + ((fill - exit_price) / risk) * (remaining_lots / lots)
                    break
                if lo <= tp:
                    outcome = "win"
                    exit_price = tp
                    r_multiple = realized_r + ((fill - exit_price) / risk) * (remaining_lots / lots)
                    break

        if outcome is None:
            # Time stop
            last = df.iloc[min(end + max_hold_bars, len(df) - 1)]
            exit_price = float(last["Close"])
            if side == "BUY":
                r_multiple = realized_r + ((exit_price - fill) / risk) * (remaining_lots / lots)
            else:
                r_multiple = realized_r + ((fill - exit_price) / risk) * (remaining_lots / lots)
            outcome = "win" if r_multiple > 0 else ("loss" if r_multiple < 0 else "be")
            hold_bars = max_hold_bars

        if hit_invalidation:
            invalidation_hits += 1
        if outcome == "win":
            bias_correct += 1

        # PnL in account currency via pip value
        try:
            from services.risk import pip_value_per_lot_usd
            pip_val, _ = pip_value_per_lot_usd(symbol, fill)
        except Exception:
            pip_val = 10.0
        pnl = r_multiple * risk / pip * pip_val * lots
        pnl -= commission_per_lot * lots
        equity += pnl
        peak = max(peak, equity)
        dd = (peak - equity) / peak if peak > 0 else 0
        max_drawdown = max(max_drawdown, dd)
        day_trade_counts[day_key] = day_trade_counts.get(day_key, 0) + 1

        trades.append({
            "outcome": outcome,
            "rr": round(float(decision.get("risk_reward") or 0), 2),
            "r_multiple": round(r_multiple, 4),
            "action": action,
            "hold_bars": hold_bars,
            "hold_hours": round(hold_bars * bar_minutes / 60.0, 3),
            "lots": lots,
            "pnl": round(pnl, 2),
            "setup_name": setup_name or "unattributed",
            "confidence": round(float(decision.get("confidence") or 0), 4),
            "entry_bar": end,
            "side": side,
            "fill": fill,
            "sl_dist": abs(fill - sl),
            "tp_dist": abs(tp - fill),
            "time": str(ts),
        })

    wins = sum(1 for t in trades if t["outcome"] == "win")
    losses = sum(1 for t in trades if t["outcome"] == "loss")
    total = len(trades)
    steps = max(1, (len(df) - MIN_WARMUP - max_hold_bars) // step)
    avg_rr = round(sum(t["rr"] for t in trades) / total, 2) if total else 0.0
    r_list = [t["r_multiple"] for t in trades]
    expectancy = round(sum(r_list) / total, 4) if total else 0.0
    gross_win = sum(t["r_multiple"] for t in trades if t["r_multiple"] > 0)
    gross_loss = abs(sum(t["r_multiple"] for t in trades if t["r_multiple"] < 0))
    profit_factor = round(gross_win / gross_loss, 4) if gross_loss > 0 else (999.0 if gross_win > 0 else 0.0)
    avg_hold = round(sum(t["hold_hours"] for t in trades) / total, 3) if total else 0.0
    active_days = max(1, len(day_trade_counts))
    trades_per_day = round(total / active_days, 3)

    return {
        "symbol": symbol.upper(),
        "profile": profile.name,
        "interval": interval,
        "trading_style": trading_style,
        "trades": total,
        "wins": wins,
        "losses": losses,
        "win_rate": round(wins / total, 4) if total else 0,
        "avg_rr": avg_rr,
        "expectancy": expectancy,
        "expectancy_r": expectancy,
        "profit_factor": profit_factor,
        "avg_hold_time": avg_hold,
        "avg_hold_hours": avg_hold,
        "trades_per_day": trades_per_day,
        "accuracy": round(bias_correct / bias_total, 4) if bias_total else 0,
        "no_trade_rate": round(no_trade / steps, 4),
        "wait_rate": round(wait / steps, 4),
        "invalidation_hit_rate": round(invalidation_hits / bias_total, 4) if bias_total else 0,
        "max_drawdown": round(max_drawdown, 4),
        "max_drawdown_pct": round(max_drawdown * 100, 2),
        "final_equity": round(equity, 2),
        "starting_balance": balance,
        "costs": {
            "spread_pips": spread_pips,
            "spread_source": spread_source,
            "slippage_pips": slippage_pips,
            "commission_per_lot": commission_per_lot,
        },
        "trade_log": trades[:50],
        "evaluation": __import__("engine.evaluation", fromlist=["evaluate"]).evaluate(
            df, trades, cost=cost, max_hold_bars=max_hold_bars,
        ),
        "setup_report": __import__(
            "core.backtest_report", fromlist=["summarize_by_setup"]
        ).summarize_by_setup(trades),
        "config_snapshot": {
            "profile": profile.name,
            "spread_pips": spread_pips,
            "slippage_pips": slippage_pips,
            "commission_per_lot": commission_per_lot,
            "min_risk_reward": profile.min_risk_reward,
            "risk_pct": profile.risk_pct,
            "bars": len(df),
            "data_hash": __import__("hashlib").sha256(
                str(df.index[-1]).encode() + str(len(df)).encode() + symbol.upper().encode()
            ).hexdigest()[:16],
        },
        "disclaimer": (
            "Signals and backtests are probabilistic simulations — not financial advice."
        ),
    }
