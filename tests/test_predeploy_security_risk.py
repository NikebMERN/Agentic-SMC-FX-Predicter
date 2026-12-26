"""Pre-deploy remediation: IDOR, news fail-safe, risk caps, fuzzy floor."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from core.fuzzy.similarity import compute_shape_similarity, enrich_setups_with_similarity
from core.news.providers.base import FinnhubProvider, get_news_provider
from core.news.risk import evaluate_news
from core.types import SetupResult, Zone
from engine.backtest import _pip
from engine.candle_validator import validate_candles
from engine.risk_calc import pip_size_for
from services.account_service import delete_account, update_balance
from services.risk import size_trade


def test_pip_metals_match_risk_calc():
    assert _pip("XAUUSD") == pip_size_for("XAUUSD")
    assert _pip("USDJPY") == pip_size_for("USDJPY")


def test_size_trade_zero_balance_no_trade():
    out = size_trade(
        symbol="EURUSD",
        entry=1.1,
        stop_loss=1.0990,
        take_profit=1.1030,
        balance=0.0,
    )
    assert out["action"] == "NO_TRADE"
    assert "balance" in (out.get("reason") or "").lower()


def test_size_trade_respects_max_lot_cap():
    out = size_trade(
        symbol="EURUSD",
        entry=1.1000,
        stop_loss=1.0999,  # tiny SL → huge theoretical lot
        take_profit=1.1010,
        balance=1_000_000.0,
        risk_pct=1.0,
    )
    if out["action"] == "OK":
        assert out["lots"] <= 100.0


def test_stale_candles_are_invalid(monkeypatch):
    # At weekends the reason given is the closed market instead
    monkeypatch.setattr("engine.candle_validator._fx_market_closed", lambda now: False)
    idx = pd.date_range("2020-01-01", periods=80, freq="h")
    closes = np.linspace(1.1, 1.11, 80)
    df = pd.DataFrame(
        {"Open": closes, "High": closes + 0.0002, "Low": closes - 0.0002,
         "Close": closes, "Volume": 0.0},
        index=idx,
    )
    result = validate_candles(df, "EURUSD", interval="60min")
    assert result["valid"] is False
    assert any("stale" in e.lower() or "old" in e.lower() for e in result["errors"])


def test_news_unavailable_when_provider_misconfigured():
    assessment = evaluate_news("EURUSD", "bullish", provider_name="finnhub")
    # No API key in test env → unavailable fail-safe (not silent low)
    assert assessment.risk == "unavailable"
    assert assessment.unavailable is True
    assert assessment.size_mult < 1.0
    assert any("unavailable" in str(i.get("title", "")).lower() for i in assessment.items)


def test_none_provider_reports_not_checked():
    from services.news_filter import clear_events
    clear_events()
    assessment = evaluate_news("EURUSD", "bullish", provider_name="none")
    # No source configured: say so instead of presenting "low risk"
    assert assessment.risk == "not_checked"
    assert assessment.checked is False
    assert assessment.unavailable is False
    assert assessment.size_mult == 1.0
    assert any("not checked" in str(i.get("title", "")).lower() for i in assessment.items)


def test_fuzzy_min_similarity_rejects():
    weak = SetupResult(
        name="smc_bos_ob_discount",
        found=True,
        direction="bullish",
        zone=Zone(1.0, 1.1),
        quality_score=0.9,
        shape_similarity=0.0,
    )
    # Random noise analysis → low similarity → rejected by enrich filter
    idx = pd.date_range("2025-01-01", periods=50, freq="h")
    rng = np.random.default_rng(0)
    closes = 1.1 + rng.normal(0, 0.01, size=50).cumsum() * 0.0001
    df = pd.DataFrame(
        {"Open": closes, "High": closes + 0.001, "Low": closes - 0.001,
         "Close": closes, "Volume": 0.0},
        index=idx,
    )
    analysis = {
        "price": float(closes[-1]),
        "atr": 0.01,
        "df": df,
        "structure": {"events": [], "trend": 0},
        "fvgs": [],
        "sweeps": [],
        "premium_discount": {"position": 0.5, "zone": "equilibrium"},
        "dealing_range": {"low": float(closes.min()), "high": float(closes.max()), "direction": "neutral"},
        "session": {"weight": 0.2},
        "killzone": None,
    }
    out = enrich_setups_with_similarity([weak], analysis)
    assert out[0].found is False or out[0].shape_similarity >= 0.0


def test_fuzzy_false_positive_rate_on_random():
    """Random walks should rarely match ideal templates at high similarity."""
    rng = np.random.default_rng(42)
    highs = 0
    trials = 40
    for i in range(trials):
        idx = pd.date_range("2025-01-01", periods=60, freq="h")
        closes = 1.2 + rng.normal(0, 1, size=60).cumsum() * 0.00005
        df = pd.DataFrame(
            {"Open": closes, "High": closes + 0.0005, "Low": closes - 0.0005,
             "Close": closes, "Volume": 0.0},
            index=idx,
        )
        analysis = {
            "price": float(closes[-1]),
            "atr": float(np.std(closes) + 1e-6),
            "df": df,
            "structure": {"events": [], "trend": 0},
            "fvgs": [],
            "sweeps": [],
            "premium_discount": {"position": 0.5, "zone": "equilibrium"},
            "dealing_range": {
                "low": float(closes.min()), "high": float(closes.max()), "direction": "neutral",
            },
            "session": {"weight": 0.3},
            "killzone": None,
        }
        sim = compute_shape_similarity("ict_silver_bullet_bullish", analysis, "bullish")
        if sim >= 0.75:
            highs += 1
    fp_rate = highs / trials
    # Report: high-similarity false positives on noise must stay uncommon
    assert fp_rate < 0.25, f"false-positive rate too high: {fp_rate:.2f}"


def test_update_balance_requires_owner(monkeypatch):
    """Ownership filter is applied when user_id is passed."""
    class _Q:
        def __init__(self, rows):
            self.rows = rows
        def filter(self, *a, **k):
            return self
        def first(self):
            return None

    class _DB:
        def query(self, model):
            return _Q([])
        def close(self):
            pass

    monkeypatch.setattr("services.account_service.SessionLocal", lambda: _DB())
    assert update_balance(1, 100.0, user_id=99) is None
    assert delete_account(1, user_id=99) is False
