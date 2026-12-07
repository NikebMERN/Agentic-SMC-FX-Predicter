"""Phases 3-6: fuzzy, history Wilson, confidence, risk TP1/TP2."""
from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

from core.backtest.report import TradeResult, setup_performance_report
from core.confidence.engine import compute_confidence, tier_for
from core.fuzzy.similarity import adaptive_swings, shape_similarity
from core.history.similar import PastOutcome, history_score_for_setup, wilson_lower_bound
from core.mtf.alignment import mtf_alignment_score
from core.news.provider import MemoryProvider, evaluate_news
from core.risk.plan import DayRiskState, apply_day_limits, build_risk_plan
from core.signal_builder import build_signal_payload


def test_wilson_lower_bound_shrinks_small_samples():
    assert wilson_lower_bound(9, 10) < 0.9
    assert wilson_lower_bound(0, 0) == 0.0


def test_history_thin_samples_do_not_block():
    past = [
        PastOutcome("smc.bos_ob", "bullish", "EURUSD", "London", "bullish", True, 1.0,
                    when=datetime(2026, 1, 10, tzinfo=timezone.utc)),
        PastOutcome("smc.bos_ob", "bullish", "EURUSD", "London", "bullish", False, -1.0,
                    when=datetime(2026, 1, 11, tzinfo=timezone.utc)),
    ]
    stats = history_score_for_setup(
        past, setup_id="smc.bos_ob", direction="bullish", pair="EURUSD",
        now=datetime(2026, 1, 15, tzinfo=timezone.utc),
    )
    assert stats.n == 2
    assert stats.note == "No recent comparable pattern"
    assert stats.history_score > 0


def test_confidence_tiers_and_breakdown():
    score, br, tier = compute_confidence(
        shape_similarity=0.8, setup_quality=0.8, mtf_alignment=0.9,
        history_score=0.6, news_alignment=0.7, session_quality=1.0,
        volatility_fit=0.8, spread_cost=0.9,
    )
    assert 0 <= score <= 100
    assert tier in {"low", "medium", "high"}
    assert "shape_similarity" in br.to_dict()
    assert tier_for(40) == "low"
    assert tier_for(60) == "medium"
    assert tier_for(80) == "high"


def test_risk_plan_tp1_tp2_and_small_account():
    plan = build_risk_plan(
        symbol="EURUSD", direction="BUY", entry=1.1000, invalidation=1.0980,
        zone=None, atr=0.0010, balance=10_000, tier="high", spread_pips=0.8,
    )
    assert not plan.rejected
    assert plan.tp1 is not None and plan.tp2 is not None
    assert plan.sl_pips is not None and plan.lot_size > 0
    assert plan.rr >= 1.5

    small = build_risk_plan(
        symbol="EURUSD", direction="BUY", entry=1.1000, invalidation=1.0970,
        zone=None, atr=0.0010, balance=100, tier="high", spread_pips=0.8,
    )
    assert small.rejected
    assert "account too small" in (small.reject_reason or "")


def test_day_limits_profit_and_loss():
    s = apply_day_limits(DayRiskState(day_pnl_pct=-3.0))
    assert s.paused and "loss" in (s.reason or "").lower()
    s2 = apply_day_limits(DayRiskState(day_pnl_pct=2.0))
    assert s2.paused and "profit" in (s2.reason or "").lower()


def test_fuzzy_and_mtf():
    idx = pd.date_range("2026-01-01", periods=80, freq="5min")
    close = pd.Series(range(80), dtype=float) * 0.0001 + 1.1
    df = pd.DataFrame({
        "Open": close, "High": close + 0.0005, "Low": close - 0.0005,
        "Close": close, "Volume": 1,
    }, index=idx)
    swings = adaptive_swings(df)
    assert isinstance(swings, pd.DataFrame)
    sim = shape_similarity(
        {"atr": 0.001, "premium_discount": {"position": 0.3}, "structure": {"events": [{"displacement": True}]},
         "fvgs": [{"high": 1.101, "low": 1.100}], "killzone": "London", "direction": "bullish"},
        "ict.displacement_mss_ote",
    )
    assert 0 <= sim <= 1
    mtf = mtf_alignment_score(
        direction="bullish",
        biases={"weekly": "bullish", "daily": "bullish", "240min": "neutral", "15min": "bullish"},
    )
    assert 0 < mtf <= 1


def test_news_block_and_backtest_report():
    provider = MemoryProvider([{
        "title": "NFP", "impact": "high", "currency": "USD",
        "time": datetime.now(timezone.utc).isoformat(),
    }])
    ctx = evaluate_news("EURUSD", direction="BUY", provider=provider)
    assert ctx.block is True
    reports = setup_performance_report([
        TradeResult("smc.bos_ob", 1.0, True),
        TradeResult("smc.bos_ob", -1.0, False),
        TradeResult("smc.bos_ob", 1.5, True),
    ])
    assert reports[0].count == 3
    assert reports[0].dropped is True  # below min samples


def test_news_unavailable_lowers_alignment():
    from core.news.provider import FinnhubProvider, news_alignment_score

    ctx = evaluate_news("EURUSD", direction="BUY", provider=FinnhubProvider(api_key=""))
    assert ctx.unavailable is True
    assert ctx.block is False
    assert news_alignment_score(ctx) == 0.25


def test_stale_candles_hard_block():
    from engine.candle_validator import validate_candles

    idx = pd.date_range("2020-01-01", periods=80, freq="5min", tz="UTC")
    close = pd.Series(range(80), dtype=float) * 0.0001 + 1.1
    df = pd.DataFrame(
        {"Open": close, "High": close + 0.0003, "Low": close - 0.0003, "Close": close},
        index=idx,
    )
    result = validate_candles(df, "EURUSD", "5min")
    assert result["valid"] is False
    assert any("stale" in e.lower() for e in result["errors"])


def test_signal_builder_no_trade_without_setup():
    payload = build_signal_payload(
        symbol="EURUSD",
        analysis={
            "last_close": 1.1, "atr": 0.001, "structure": {"trend": 0, "events": []},
            "valid_order_blocks": [], "fvgs": [], "sweeps": [], "breakers": [], "pools": [],
            "premium_discount": {"zone": "equilibrium", "position": 0.5},
            "killzone": None, "higher_timeframe_bias": "NEUTRAL",
        },
    )
    assert payload.direction == "NO_TRADE"


def test_confidence_drift_psi():
    from services.calibration_log import confidence_drift_psi

    assert confidence_drift_psi([0.2, 0.3, 0.5], [0.2, 0.3, 0.5]) == 0.0
    assert confidence_drift_psi([0.5, 0.5], [0.1, 0.9]) > 0
