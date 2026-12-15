# engine/evaluation.py
"""Backtest evaluation: a no-skill baseline and confidence calibration.

Baseline ("reverse direction"): every strategy trade is replayed in the
opposite direction with the same entry bar, stop/target distances, costs and
time stop, without trade management. A strategy with real directional skill
should beat its own reverse by more than costs; if both lose about the same,
the edge is noise.

Calibration: trades are bucketed by the confidence the engine reported at
entry; each bucket's realized win rate is compared with the stated
confidence (reliability table + Brier score). Confidence is an estimate and
this is how far it can be trusted.
"""
from __future__ import annotations

import pandas as pd

BUCKETS = ((0.0, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 1.01))


def _simulate(df: pd.DataFrame, start: int, side: str, fill: float, sl_dist: float,
              tp_dist: float, max_hold_bars: int) -> float:
    """R multiple of a plain SL/TP/time-stop trade (no management)."""
    if sl_dist <= 0:
        return 0.0
    sl = fill - sl_dist if side == "BUY" else fill + sl_dist
    tp = fill + tp_dist if side == "BUY" else fill - tp_dist
    for j in range(start + 1, min(start + 1 + max_hold_bars, len(df))):
        hi, lo = float(df["High"].iloc[j]), float(df["Low"].iloc[j])
        if side == "BUY":
            if lo <= sl:
                return -1.0
            if hi >= tp:
                return tp_dist / sl_dist
        else:
            if hi >= sl:
                return -1.0
            if lo <= tp:
                return tp_dist / sl_dist
    last = float(df["Close"].iloc[min(start + max_hold_bars, len(df) - 1)])
    move = (last - fill) if side == "BUY" else (fill - last)
    return move / sl_dist


def reverse_baseline(df: pd.DataFrame, trades: list[dict], *, cost: float, max_hold_bars: int) -> dict:
    rs = []
    for t in trades:
        if "entry_bar" not in t:
            continue
        side = "SELL" if t["side"] == "BUY" else "BUY"
        mid_entry = t["fill"] - cost if t["side"] == "BUY" else t["fill"] + cost
        fill = mid_entry + cost if side == "BUY" else mid_entry - cost
        rs.append(_simulate(df, t["entry_bar"], side, fill, t["sl_dist"], t["tp_dist"], max_hold_bars))
    n = len(rs)
    return {
        "name": "reverse_direction_same_exits",
        "trades": n,
        "expectancy_r": round(sum(rs) / n, 4) if n else None,
        "win_rate": round(sum(1 for r in rs if r > 0) / n, 4) if n else None,
    }


def calibration(trades: list[dict]) -> dict:
    rows = []
    brier_terms = []
    for lo, hi in BUCKETS:
        bucket = [t for t in trades if lo <= float(t.get("confidence") or 0) < hi]
        if not bucket:
            continue
        stated = sum(float(t["confidence"]) for t in bucket) / len(bucket)
        realized = sum(1 for t in bucket if t["outcome"] == "win") / len(bucket)
        rows.append({
            "bucket": f"{lo:.1f}-{min(hi, 1.0):.1f}",
            "trades": len(bucket),
            "stated_confidence": round(stated, 3),
            "realized_win_rate": round(realized, 3),
            "gap": round(realized - stated, 3),
        })
    for t in trades:
        p = float(t.get("confidence") or 0)
        brier_terms.append((p - (1.0 if t["outcome"] == "win" else 0.0)) ** 2)
    return {
        "reliability": rows,
        "brier_score": round(sum(brier_terms) / len(brier_terms), 4) if brier_terms else None,
        "note": "Brier 0 = perfect, 0.25 = coin flip at 50%. Small buckets (<30 trades) are noisy.",
    }


def evaluate(df: pd.DataFrame, trades: list[dict], *, cost: float, max_hold_bars: int) -> dict:
    n = len(trades)
    strategy_exp = round(sum(t["r_multiple"] for t in trades) / n, 4) if n else None
    base = reverse_baseline(df, trades, cost=cost, max_hold_bars=max_hold_bars)
    edge = None
    if strategy_exp is not None and base["expectancy_r"] is not None:
        edge = round(strategy_exp - base["expectancy_r"], 4)
    verdict = "insufficient sample (<30 trades)" if n < 30 else (
        "beats no-skill baseline" if edge is not None and edge > 0.05 and strategy_exp > 0
        else "no demonstrated edge over baseline"
    )
    return {
        "strategy_expectancy_r": strategy_exp,
        "baseline": base,
        "edge_vs_baseline_r": edge,
        "verdict": verdict,
        "calibration": calibration(trades),
        "fundamentals_baseline": (
            "not run: no historical economic-calendar data source is configured, so "
            "'with fundamentals' cannot be backtested without look-ahead"
        ),
    }
