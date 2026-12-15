# tests/test_data_hardening.py
"""Data hardening: weekend gaps, market-closed block, live spread recording and use."""
from datetime import datetime, timezone

import numpy as np
import pandas as pd


def _frame(index):
    n = len(index)
    close = 1.10 + np.cumsum(np.random.default_rng(1).normal(0, 0.0002, n))
    return pd.DataFrame({"Open": close, "High": close + 0.0003, "Low": close - 0.0003,
                         "Close": close, "Volume": 100.0}, index=index)


def test_weekend_gap_is_not_a_data_gap():
    from engine.candle_validator import validate_candles
    fri = pd.date_range("2026-12-11 12:00", "2026-12-11 16:45", freq="15min")
    sun = pd.date_range("2026-12-13 17:00", "2026-12-14 12:00", freq="15min")
    res = validate_candles(_frame(fri.append(sun)), "EURUSD", "15min")
    assert res["quality"]["gap_count"] == 0

    tue = pd.date_range("2026-12-15 00:00", "2026-12-15 06:00", freq="15min")
    holed = tue.delete(range(5, 12))
    assert validate_candles(_frame(holed), "EURUSD", "15min")["quality"]["gap_count"] == 1


def test_market_closed_blocks_signals(monkeypatch):
    from engine import candle_validator
    monkeypatch.setattr(candle_validator, "_fx_market_closed", lambda now: True)
    idx = pd.date_range(end=pd.Timestamp.now().floor("15min"), periods=300, freq="15min")
    res = candle_validator.validate_candles(_frame(idx), "EURUSD", "15min")
    assert not res["valid"]
    assert any("market is closed" in e for e in res["errors"])
    assert res["last_candle_utc"].endswith("+00:00")


def test_spread_recording_feeds_backtest_costs(tmp_path, monkeypatch):
    from services import market_pricing
    monkeypatch.setattr(market_pricing, "SPREAD_LOG_DIR", str(tmp_path))
    assert market_pricing.recorded_spread_pips("EURUSD") is None
    with open(tmp_path / "EURUSD.csv", "w", encoding="utf-8") as fh:
        for i in range(30):
            fh.write(f"2026-12-15T10:{i:02d}:00Z,{1.0 + (i % 5) * 0.1:.1f}\n")
    rec = market_pricing.recorded_spread_pips("EURUSD")
    assert rec["samples"] == 30 and 1.0 <= rec["median"] <= 1.4

    market_pricing._last_logged.clear()
    market_pricing._record_spreads({"GBPUSD": {"tradeable": True, "spread_pips": 1.6, "time": "t"},
                                    "USDTRY": {"tradeable": False, "spread_pips": 90}})
    assert (tmp_path / "GBPUSD.csv").read_text().strip() == "t,1.6"
    assert not (tmp_path / "USDTRY.csv").exists()

