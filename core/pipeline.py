"""Core orchestration: detect setups → fuzzy → mtf → history → news → confidence → plan."""
from __future__ import annotations

from typing import Any

from core.config_loader import load_core_config, section, setups_enabled
from core.confidence.calibrate import apply_calibration
from core.confidence.formula import compute_confidence
from core.fuzzy.similarity import enrich_setups_with_similarity
from core.history.comparable import score_comparable_history
from core.mtf.alignment import compute_mtf_alignment
from core.news.risk import evaluate_news
from core.risk.plan import build_trade_plan
from core.setups.registry import best_setup, run_all_setups
from core.types import SetupResult, SignalBundle


def detect_setups(
    analysis: dict,
    mtf_ctx: dict | None = None,
    *,
    strategy_mode: str = "both",
    cfg: dict | None = None,
) -> list[SetupResult]:
    cfg = cfg or load_core_config()
    if not setups_enabled(cfg):
        return []
    results = run_all_setups(analysis, mtf_ctx, strategy_mode=strategy_mode)
    fuzzy_cfg = section("fuzzy", cfg)
    if fuzzy_cfg.get("enabled", True):
        results = enrich_setups_with_similarity(results, analysis)
    return results


def build_signal_bundle(
    analysis: dict,
    decision: dict,
    *,
    mtf_ctx: dict | None = None,
    strategy_mode: str = "both",
    balance: float = 1000.0,
    setups: list[SetupResult] | None = None,
) -> SignalBundle:
    """Full signal enrichment for API clients."""
    cfg = load_core_config()
    warnings: list[str] = []
    symbol = analysis.get("symbol") or decision.get("symbol") or ""

    if setups is None:
        setups = detect_setups(analysis, mtf_ctx, strategy_mode=strategy_mode, cfg=cfg)

    min_q = float((cfg.get("setups") or {}).get("min_quality", 0.35))
    setup = best_setup(setups, min_quality=min_q)
    direction = (setup.direction if setup else None) or decision.get("direction")

    mtf_alignment = compute_mtf_alignment(analysis, mtf_ctx, direction)

    hist = score_comparable_history(
        setup.name if setup else "unknown",
        direction or "neutral",
        symbol,
        session=(analysis.get("session") or {}).get("active") or analysis.get("killzone"),
        htf_bias=(analysis.get("htf_bias") or {}).get("direction"),
    )
    if hist.note:
        warnings.append(hist.note)

    news = evaluate_news(symbol, direction)
    if news.block:
        warnings.append("High-impact news window — entries blocked or size cut")
    if not news.checked:
        warnings.append("Fundamentals unavailable: no news source configured (technical-only signal)")
    elif news.unavailable:
        warnings.append("Fundamentals unavailable: economic calendar could not be checked")
    elif news.items:
        warnings.append(f"{len(news.items)} news item(s) influencing assessment")

    session_q = float((analysis.get("session") or {}).get("weight") or 0.5)
    # Volatility fit: ATR vs median range
    atr = float(analysis.get("atr") or 0)
    df = analysis.get("df")
    vol_fit = 0.6
    if df is not None and atr > 0 and len(df) > 20:
        med = float((df["High"] - df["Low"]).tail(50).median() or atr)
        ratio = atr / max(med, 1e-9)
        vol_fit = max(0.0, min(1.0, 1.0 - abs(ratio - 1.0)))

    spread_pips = analysis.get("spread_pips")
    spread_cost = 0.7
    if spread_pips is not None:
        spread_cost = max(0.0, min(1.0, 1.0 - float(spread_pips) / 20.0))

    conf = compute_confidence(
        shape_similarity=setup.shape_similarity if setup else 0.0,
        setup_quality=setup.quality_score if setup else 0.0,
        mtf_alignment=mtf_alignment,
        history_score=hist.history_score,
        news_alignment=news.alignment,
        session_quality=session_q,
        volatility_fit=vol_fit,
        spread_cost=spread_cost,
        sample_size=hist.sample_size,
        history_note=hist.note,
    )
    conf = apply_calibration(conf)

    plan = None
    if conf.tier != "low" and not news.block:
        plan, plan_warnings = build_trade_plan(
            symbol=symbol,
            setup=setup,
            decision=decision,
            analysis=analysis,
            confidence_tier=conf.tier,
            balance=balance,
            spread_pips=float(spread_pips) if spread_pips is not None else None,
        )
        warnings.extend(plan_warnings)
        if plan and news.size_mult < 1.0 and plan.lot_size:
            plan.lot_size = max(0.01, round(plan.lot_size * news.size_mult, 2))
            plan.risk_pct = (plan.risk_pct or 0) * news.size_mult
            warnings.append(f"News size multiplier applied: {news.size_mult}")

    news_dict = news.to_dict()
    news_dict["fundamentals_status"] = (
        "available" if news.checked and not news.unavailable else "fundamentals unavailable"
    )
    try:
        from services.oanda_sentiment import get_sentiment
        sentiment = get_sentiment(symbol)  # context only: never feeds confidence
    except Exception as exc:
        sentiment = {"available": False, "note": f"Sentiment unavailable: {exc}"}

    return SignalBundle(
        setup=setup,
        confidence=conf,
        plan=plan,
        sentiment=sentiment,
        news=news_dict,
        mtf_alignment=mtf_alignment,
        warnings=warnings,
    )


def prefer_named_setup_direction(
    analysis: dict,
    decision: dict,
    setups: list[SetupResult],
) -> dict:
    """Optionally bias decision toward best named setup without flipping hard vetoes."""
    cfg = load_core_config()
    if not (cfg.get("setups") or {}).get("prefer_named_setups", True):
        return decision
    setup = best_setup(setups, min_quality=float((cfg.get("setups") or {}).get("min_quality", 0.35)))
    if not setup or not setup.found:
        return decision
    out = dict(decision)
    out["named_setup"] = setup.to_dict()
    # Only suggest direction when decision is WAIT / weak — never override NO_TRADE vetoes blindly
    if out.get("action") in ("NO_TRADE",) and out.get("vetoes"):
        return out
    if out.get("direction") is None and setup.direction:
        out["direction"] = setup.direction
    if setup.invalidation and not out.get("stop_loss"):
        out["stop_loss"] = setup.invalidation
        out["invalidation_price"] = setup.invalidation
    reasons = list(out.get("reasoning") or [])
    reasons.insert(0, f"Named setup: {setup.name} ({setup.direction}, q={setup.quality_score:.2f})")
    out["reasoning"] = reasons
    return out
