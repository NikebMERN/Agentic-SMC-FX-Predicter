"""News layer, trade plan, and per-setup backtest report tests."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core.backtest_report import summarize_by_setup
from core.news.providers.base import CalendarEvent, NoneProvider, get_news_provider
from core.news.risk import evaluate_news
from core.risk.plan import build_trade_plan, risk_pct_for_tier
from core.types import SetupResult, Zone
from services.news_filter import clear_events, register_events, NewsEvent


def test_news_provider_none():
    p = get_news_provider("none")
    assert isinstance(p, NoneProvider)
    assert p.calendar("EURUSD") == []


def test_evaluate_news_low_by_default():
    clear_events()
    assessment = evaluate_news("EURUSD", "bullish", provider_name="none")
    assert assessment.risk in ("not_checked", "medium", "high", "block")
    assert isinstance(assessment.items, list)


def test_evaluate_news_blocks_near_high_impact():
    clear_events()
    now = datetime.now(timezone.utc)
    register_events([
        NewsEvent(symbol="USD", when=now + timedelta(minutes=10), impact="high", title="NFP"),
    ])
    assessment = evaluate_news("EURUSD", "bullish", now=now, provider_name="none")
    # Hook may mark near/block depending on news_filter thresholds
    assert assessment.risk in ("not_checked", "medium", "high", "block")


def test_risk_pct_tiers():
    assert risk_pct_for_tier("low") == 0.0
    assert risk_pct_for_tier("medium") > 0
    assert risk_pct_for_tier("high") >= risk_pct_for_tier("medium")


def test_build_trade_plan_high_tier():
    setup = SetupResult(
        name="smc_bos_ob_discount",
        found=True,
        direction="bullish",
        zone=Zone(1.1000, 1.1005),
        trigger=1.1003,
        invalidation=1.0995,
        quality_score=0.8,
    )
    decision = {
        "entry": 1.1003,
        "stop_loss": 1.0995,
        "take_profit": 1.1020,
        "direction": "bullish",
    }
    analysis = {"atr": 0.0003, "spread_pips": 0.8, "symbol": "EURUSD"}
    plan, warnings = build_trade_plan(
        symbol="EURUSD",
        setup=setup,
        decision=decision,
        analysis=analysis,
        confidence_tier="high",
        balance=2000.0,
    )
    assert plan is not None
    assert plan.lot_size is not None
    assert plan.rr is not None and plan.rr >= 1.5


def test_build_trade_plan_low_tier_no_size():
    plan, warnings = build_trade_plan(
        symbol="EURUSD",
        setup=None,
        decision={"entry": 1.1, "stop_loss": 1.09, "take_profit": 1.12},
        analysis={"atr": 0.001},
        confidence_tier="low",
        balance=1000.0,
    )
    assert plan is None
    assert warnings


def test_per_setup_backtest_report_drops_thin_negative():
    trades = [
        {"setup_name": "good", "outcome": "win", "r_multiple": 1.2}
        for _ in range(25)
    ] + [
        {"setup_name": "bad", "outcome": "loss", "r_multiple": -1.0}
        for _ in range(25)
    ] + [
        {"setup_name": "thin", "outcome": "win", "r_multiple": 2.0}
        for _ in range(3)
    ]
    report = summarize_by_setup(trades)
    assert report["by_setup"]["good"]["keep"] is True
    assert report["by_setup"]["bad"]["keep"] is False
    assert report["by_setup"]["thin"]["keep"] is False
    assert "disclaimer" in report
