"""ATR/fractal adaptive swing detection wrapping engine.smc.find_swings."""
from __future__ import annotations

import pandas as pd

from engine import smc


def adaptive_window(df: pd.DataFrame, atr_series: pd.Series | None = None, base: int = 3) -> int:
    """Widen swing window in high-volatility regimes."""
    if df is None or len(df) < 20:
        return base
    atr_series = atr_series if atr_series is not None else smc.atr(df)
    atr_last = float(atr_series.iloc[-1]) if len(atr_series) else 0.0
    closes = df["Close"]
    median_range = float((df["High"] - df["Low"]).tail(50).median() or 0.0)
    if atr_last <= 0 or median_range <= 0:
        return base
    ratio = atr_last / median_range
    if ratio > 1.4:
        return min(7, base + 2)
    if ratio < 0.7:
        return max(2, base - 1)
    return base


def adaptive_swings(df: pd.DataFrame, base_window: int = 3) -> pd.DataFrame:
    atr_series = smc.atr(df)
    window = adaptive_window(df, atr_series, base=base_window)
    return smc.find_swings(df, window=window)
