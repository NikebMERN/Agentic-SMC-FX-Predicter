"""Assemble the shared SignalPayload from analysis + core modules."""
from __future__ import annotations

from typing import Any, Iterable

from core.confidence.engine import compute_confidence
from core.fuzzy.similarity import shape_similarity
from core.history.similar import PastOutcome, history_score_for_setup
from core.mtf.alignment import extract_biases_from_mtf_context, mtf_alignment_score
from core.news.provider import evaluate_news, news_alignment_score
from core.patterns.catalog import best_setup, detect_all_setups
from core.risk.plan import DayRiskState, apply_day_limits, build_risk_plan
from core.types import SignalPayload, Zone


def build_signal_payload(
    *,
    symbol: str,
    analysis: dict[str, Any],
    mtf_context: dict[str, Any] | None = None,
    balance: float = 1000.0,
    leverage: int = 100,
    spread_pips: float = 0.8,
    past_outcomes: Iterable[PastOutcome] | None = None,
    day_state: DayRiskState | None = None,
    news_provider=None,
) -> SignalPayload:
    """Core entrypoint used by pipeline /analyze enrichment."""
    symbol = symbol.upper().replace("/", "")
    day_state = apply_day_limits(day_state or DayRiskState())
    warnings: list[str] = []
    reasons: list[str] = []

    if day_state.paused:
        return _no_trade(
            symbol,
            reasons=[day_state.reason or "Day risk limits"],
            warnings=warnings,
        )

    # Ensure last_close for detectors
    if "last_close" not in analysis and analysis.get("close") is None:
        # try candles
        pass

    setup = best_setup(analysis)
    if setup is None:
        return _no_trade(symbol, reasons=["No valid named SMC/ICT setup"], warnings=warnings)

    # Fuzzy similarity
    sim = shape_similarity(analysis, setup.setup_id)
    setup.shape_similarity = sim

    direction = "BUY" if setup.direction == "bullish" else "SELL"
    biases = extract_biases_from_mtf_context(mtf_context, analysis)
    mtf = mtf_alignment_score(direction=setup.direction, biases=biases)

    hist = history_score_for_setup(
        past_outcomes,
        setup_id=setup.setup_id,
        direction=setup.direction,
        pair=symbol,
        session=analysis.get("killzone"),
        htf_bias=analysis.get("higher_timeframe_bias"),
    )
    if hist.note:
        warnings.append(hist.note)

    news = evaluate_news(symbol, direction=direction, provider=news_provider)
    if news.unavailable:
        warnings.append(
            f"news unavailable: {news.unavailable_reason or 'calendar feed down — confidence reduced'}"
        )
    if news.block:
        return _no_trade(
            symbol,
            setup_id=setup.setup_id,
            setup_name=setup.setup_name,
            reasons=reasons + ["Blocked by high-impact news"],
            warnings=warnings + [i.get("title", "news") for i in news.items[:3]],
            news=news.to_dict(),
            history=hist.to_dict(),
        )

    news_align = news_alignment_score(news)
    if news.bias == "conflict":
        warnings.append("News conflicts with technical direction")
    elif news.bias == "aligned":
        reasons.append("News aligned with technical direction")

    session_q = 1.0 if analysis.get("killzone") else 0.4
    atr = float(analysis.get("atr") or 0.0)
    if setup.trigger is not None:
        price = float(setup.trigger)
    elif setup.zone is not None:
        price = float(setup.zone.mid())
    else:
        price = float(analysis.get("last_close") or 0)
    vol_fit = 0.7
    if atr and price:
        atr_pct = atr / price * 100
        vol_fit = 0.9 if 0.02 <= atr_pct <= 0.25 else 0.5
    spread_cost = max(0.0, min(1.0, 1.0 - (spread_pips / 5.0)))

    conf, breakdown, tier = compute_confidence(
        shape_similarity=sim,
        setup_quality=setup.quality_score,
        mtf_alignment=mtf,
        history_score=hist.history_score,
        news_alignment=news_align,
        session_quality=session_q,
        volatility_fit=vol_fit,
        spread_cost=spread_cost,
        thin_history=bool(hist.note),
    )

    risk = build_risk_plan(
        symbol=symbol,
        direction=direction,
        entry=float(setup.trigger or price),
        invalidation=setup.invalidation,
        zone=setup.zone,
        atr=atr or abs((setup.invalidation or price) - price) or price * 0.001,
        balance=balance,
        tier=tier,
        spread_pips=spread_pips,
        liquidity_target=_liquidity_target(analysis, setup.direction),
        leverage=leverage,
    )
    if risk.rejected:
        return _no_trade(
            symbol,
            setup_id=setup.setup_id,
            setup_name=setup.setup_name,
            reasons=reasons + [risk.reject_reason or "Risk rejected"],
            warnings=warnings,
            news=news.to_dict(),
            history=hist.to_dict(),
            confidence=conf,
            tier=tier,
            breakdown=breakdown.to_dict(),
        )

    reasons = list(setup.reasons) + reasons
    warnings = list(setup.warnings) + warnings

    return SignalPayload(
        pair=symbol,
        direction=direction,
        setup_id=setup.setup_id,
        setup_name=setup.setup_name,
        found=True,
        zone={"low": setup.zone.low, "high": setup.zone.high} if setup.zone else None,
        entry=risk.entry,
        trigger=setup.trigger,
        invalidation=setup.invalidation,
        sl=risk.sl,
        tp1=risk.tp1,
        tp2=risk.tp2,
        sl_pips=risk.sl_pips,
        tp1_pips=risk.tp1_pips,
        tp2_pips=risk.tp2_pips,
        rr=risk.rr,
        lot_size=risk.lot_size,
        risk_pct=risk.risk_pct,
        risk_money=risk.risk_money,
        expected_hold_hours=risk.expected_hold_hours,
        confidence=conf,
        tier=tier,
        confidence_breakdown=breakdown.to_dict(),
        history=hist.to_dict(),
        news=news.to_dict(),
        reasons=reasons,
        warnings=warnings,
        sample_size=hist.n,
        mtf_alignment=mtf,
        shape_similarity=sim,
    )


def _liquidity_target(analysis: dict, direction: str) -> float | None:
    pools = analysis.get("pools") or []
    if direction == "bullish":
        above = [float(p["level"]) for p in pools if p.get("side") == "buyside"]
        return min(above) if above else None
    below = [float(p["level"]) for p in pools if p.get("side") == "sellside"]
    return max(below) if below else None


def _no_trade(
    symbol: str,
    *,
    setup_id: str = "none",
    setup_name: str = "NO_TRADE",
    reasons: list[str] | None = None,
    warnings: list[str] | None = None,
    news: dict | None = None,
    history: dict | None = None,
    confidence: float = 0.0,
    tier: str = "low",
    breakdown: dict | None = None,
) -> SignalPayload:
    return SignalPayload(
        pair=symbol,
        direction="NO_TRADE",
        setup_id=setup_id,
        setup_name=setup_name,
        found=False,
        zone=None,
        entry=None,
        trigger=None,
        invalidation=None,
        sl=None,
        tp1=None,
        tp2=None,
        sl_pips=None,
        tp1_pips=None,
        tp2_pips=None,
        rr=None,
        lot_size=0.0,
        risk_pct=0.0,
        risk_money=0.0,
        expected_hold_hours={"min": 1.0, "max": 4.0},
        confidence=confidence,
        tier=tier,  # type: ignore[arg-type]
        confidence_breakdown=breakdown or {},
        history=history or {"n": 0, "history_score": 0.45, "note": None},
        news=news or {"risk": 0.0, "bias": "neutral", "items": []},
        reasons=reasons or [],
        warnings=warnings or [],
        sample_size=(history or {}).get("n", 0) if isinstance(history, dict) else 0,
    )
