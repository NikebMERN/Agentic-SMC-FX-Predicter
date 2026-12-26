"""Meta-labels: WILL_RULE_SIGNAL_WIN via triple-barrier (TP / SL / time-out)."""
from __future__ import annotations

from datetime import timedelta

OUTCOME_TP_BEFORE_SL = "TP_BEFORE_SL"
OUTCOME_SL_BEFORE_TP = "SL_BEFORE_TP"
OUTCOME_NEUTRAL = "NEUTRAL"
OUTCOME_EXPIRED = "EXPIRED"
OUTCOME_TIME_OUT = "TIME_OUT"
OUTCOME_TP = "TP"
OUTCOME_SL = "SL"

META_LABEL_WIN = 1
META_LABEL_LOSS = 0

EXCLUDED_ACTIONS = frozenset({"NO_TRADE", "WAIT_FOR_CONFIRMATION", "WAIT"})


def outcome_to_meta_label(outcome: str) -> int | None:
    if outcome in (OUTCOME_TP_BEFORE_SL, OUTCOME_TP):
        return META_LABEL_WIN
    if outcome in (OUTCOME_SL_BEFORE_TP, OUTCOME_SL):
        return META_LABEL_LOSS
    # Time-out / expired / neutral are not wins for the meta-model
    return None


def is_trainable_action(action: str) -> bool:
    return action.upper() not in EXCLUDED_ACTIONS


def _apply_costs(
    *,
    direction: str,
    entry: float,
    tp: float,
    sl: float,
    spread: float,
    slippage: float,
) -> tuple[float, float, float]:
    """Shift entry/TP/SL for spread+slippage so labels are net of costs."""
    cost = abs(spread) + abs(slippage)
    bullish = direction in ("bullish", "BUY", "BUY_BIAS", "BUY")
    if bullish:
        # Buy at ask (worse), TP harder, SL closer
        entry_adj = entry + cost
        tp_adj = tp
        sl_adj = sl
    else:
        entry_adj = entry - cost
        tp_adj = tp
        sl_adj = sl
    return entry_adj, tp_adj, sl_adj


def evaluate_tp_sl_path(
    candles,
    *,
    direction: str,
    entry: float,
    tp: float | None,
    sl: float | None,
) -> tuple[str, float, float]:
    """Walk forward candles; return outcome, MFE, MAE."""
    if tp is None or sl is None or entry <= 0:
        return OUTCOME_NEUTRAL, 0.0, 0.0

    mfe = 0.0
    mae = 0.0
    bullish = direction in ("bullish", "BUY", "BUY_BIAS", "BUY")

    for _, row in candles.iterrows():
        high = float(row["High"])
        low = float(row["Low"])
        if bullish:
            mfe = max(mfe, high - entry)
            mae = max(mae, entry - low)
            sl_hit = low <= sl
            tp_hit = high >= tp
        else:
            mfe = max(mfe, entry - low)
            mae = max(mae, high - entry)
            sl_hit = high >= sl
            tp_hit = low <= tp

        if sl_hit and tp_hit:
            return OUTCOME_NEUTRAL, mfe, mae
        if sl_hit:
            return OUTCOME_SL_BEFORE_TP, mfe, mae
        if tp_hit:
            return OUTCOME_TP_BEFORE_SL, mfe, mae

    return OUTCOME_EXPIRED, mfe, mae


def evaluate_triple_barrier(
    candles,
    *,
    direction: str,
    entry: float,
    tp: float | None,
    sl: float | None,
    max_hold_hours: float = 4.0,
    spread: float = 0.0,
    slippage: float = 0.0,
    entry_time=None,
) -> dict:
    """Triple-barrier label using strategy SL/TP and a vertical time barrier.

    Returns outcome in {TP, SL, TIME_OUT, NEUTRAL}, MFE/MAE, R-multiple, hold hours.
    Costs (spread+slippage) are applied to the entry fill.
    """
    if tp is None or sl is None or entry <= 0:
        return {
            "outcome": OUTCOME_NEUTRAL,
            "meta_label": None,
            "mfe": 0.0,
            "mae": 0.0,
            "r_multiple": 0.0,
            "hold_hours": 0.0,
        }

    entry_adj, tp_adj, sl_adj = _apply_costs(
        direction=direction, entry=entry, tp=tp, sl=sl, spread=spread, slippage=slippage,
    )
    risk = abs(entry_adj - sl_adj)
    if risk <= 0:
        return {
            "outcome": OUTCOME_NEUTRAL,
            "meta_label": None,
            "mfe": 0.0,
            "mae": 0.0,
            "r_multiple": 0.0,
            "hold_hours": 0.0,
        }

    mfe = 0.0
    mae = 0.0
    bullish = direction in ("bullish", "BUY", "BUY_BIAS", "BUY")
    deadline = None
    if entry_time is not None:
        try:
            import pandas as pd
            et = pd.Timestamp(entry_time)
            deadline = et + timedelta(hours=float(max_hold_hours))
        except Exception:
            deadline = None

    last_ts = None
    for ts, row in candles.iterrows():
        last_ts = ts
        if deadline is not None:
            try:
                import pandas as pd
                if pd.Timestamp(ts) > deadline:
                    hold = float(max_hold_hours)
                    # Mark-to-market at close for R
                    close = float(row["Close"])
                    pnl = (close - entry_adj) if bullish else (entry_adj - close)
                    return {
                        "outcome": OUTCOME_TIME_OUT,
                        "meta_label": None,
                        "mfe": mfe,
                        "mae": mae,
                        "r_multiple": round(pnl / risk, 4),
                        "hold_hours": hold,
                    }
            except Exception:
                pass

        high = float(row["High"])
        low = float(row["Low"])
        if bullish:
            mfe = max(mfe, high - entry_adj)
            mae = max(mae, entry_adj - low)
            sl_hit = low <= sl_adj
            tp_hit = high >= tp_adj
        else:
            mfe = max(mfe, entry_adj - low)
            mae = max(mae, high - entry_adj)
            sl_hit = high >= sl_adj
            tp_hit = low <= tp_adj

        if sl_hit and tp_hit:
            return {
                "outcome": OUTCOME_NEUTRAL,
                "meta_label": None,
                "mfe": mfe,
                "mae": mae,
                "r_multiple": 0.0,
                "hold_hours": _hold_hours(entry_time, ts, max_hold_hours),
            }
        if sl_hit:
            return {
                "outcome": OUTCOME_SL,
                "meta_label": META_LABEL_LOSS,
                "mfe": mfe,
                "mae": mae,
                "r_multiple": -1.0,
                "hold_hours": _hold_hours(entry_time, ts, max_hold_hours),
                # Compat alias
                "legacy_outcome": OUTCOME_SL_BEFORE_TP,
            }
        if tp_hit:
            reward = abs(tp_adj - entry_adj)
            return {
                "outcome": OUTCOME_TP,
                "meta_label": META_LABEL_WIN,
                "mfe": mfe,
                "mae": mae,
                "r_multiple": round(reward / risk, 4),
                "hold_hours": _hold_hours(entry_time, ts, max_hold_hours),
                "legacy_outcome": OUTCOME_TP_BEFORE_SL,
            }

    # Exhausted candle window without hits → time-out
    hold = float(max_hold_hours)
    if entry_time is not None and last_ts is not None:
        hold = _hold_hours(entry_time, last_ts, max_hold_hours)
    return {
        "outcome": OUTCOME_TIME_OUT,
        "meta_label": None,
        "mfe": mfe,
        "mae": mae,
        "r_multiple": 0.0,
        "hold_hours": hold,
        "legacy_outcome": OUTCOME_EXPIRED,
    }


def _hold_hours(entry_time, exit_ts, fallback: float) -> float:
    if entry_time is None or exit_ts is None:
        return float(fallback)
    try:
        import pandas as pd
        delta = pd.Timestamp(exit_ts) - pd.Timestamp(entry_time)
        return max(0.0, float(delta.total_seconds()) / 3600.0)
    except Exception:
        return float(fallback)


def meets_min_payoff(risk_reward: float | None, style: str = "intraday") -> bool:
    """The rules never trade a setup whose target pays less than the profile minimum."""
    from config.trade_profile import get_profile
    return risk_reward is not None and round(float(risk_reward), 2) >= get_profile(style).min_risk_reward


def model_would_trade(p_win: float, planned_rr: float | None, style: str = "intraday") -> bool:
    """Would the live system take this setup with this P(win)? The payoff rule plus the
    expectancy gate (engine/ml_gate.py). Uses only what is known before the trade."""
    from config.trade_profile import get_profile
    return meets_min_payoff(planned_rr, style) and positive_expectancy(
        p_win, planned_rr, get_profile(style).expectancy_margin)


def positive_expectancy(p_win: float, risk_reward: float, margin: float = 0.05) -> bool:
    """True when P*RR - (1-P) clears the required margin."""
    p = float(p_win)
    rr = float(risk_reward)
    return (p * rr) - (1.0 - p) > float(margin)
