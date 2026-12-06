# tests/test_backtest.py
import numpy as np
import pandas as pd

from engine.backtest import run_backtest


def test_backtest_runs_on_synthetic_data():
    n = 200
    idx = pd.date_range("2025-01-01", periods=n, freq="h")
    close = np.linspace(1.10, 1.15, n) + np.random.default_rng(42).normal(0, 0.0002, n)
    df = pd.DataFrame(
        {"Open": close, "High": close + 0.001, "Low": close - 0.001,
         "Close": close, "Volume": 0.0},
        index=idx,
    )
    result = run_backtest(df, "TSTUSD", max_bars=200)
    assert "trades" in result
    assert result["symbol"] == "TSTUSD"


def test_intraday_backtest_reports_profile_metrics():
    n = 400
    idx = pd.date_range("2025-01-06 00:00", periods=n, freq="5min")
    rng = np.random.default_rng(7)
    close = 1.10 + np.cumsum(rng.normal(0, 0.00015, n))
    df = pd.DataFrame(
        {
            "Open": close,
            "High": close + 0.0004,
            "Low": close - 0.0004,
            "Close": close,
            "Volume": 0.0,
        },
        index=idx,
    )
    result = run_backtest(
        df, "EURUSD", max_bars=400,
        trading_style="intraday", interval="5min", profile_name="intraday",
    )
    assert "error" not in result or result.get("trades") == 0
    for key in (
        "win_rate", "expectancy", "profit_factor", "max_drawdown_pct",
        "avg_hold_hours", "trades_per_day", "profile",
    ):
        assert key in result
    assert result["profile"] == "intraday"
    assert "costs" in result
