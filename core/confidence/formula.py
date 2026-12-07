"""Transparent weighted confidence 0-100 with breakdown."""
from __future__ import annotations

from typing import Any

from core.config_loader import section
from core.types import ConfidenceBreakdown


def tier_for_score(score: float, cfg: dict | None = None) -> str:
    cfg = cfg or section("confidence")
    tiers = cfg.get("tiers") or {}
    low_below = float(tiers.get("low_below", 50))
    med_below = float(tiers.get("medium_below", 70))
    if score < low_below:
        return "low"
    if score < med_below:
        return "medium"
    return "high"


def compute_confidence(
    *,
    shape_similarity: float = 0.0,
    setup_quality: float = 0.0,
    mtf_alignment: float = 0.0,
    history_score: float = 0.45,
    news_alignment: float = 0.0,
    session_quality: float = 0.5,
    volatility_fit: float = 0.5,
    spread_cost: float = 0.5,
    sample_size: int = 0,
    history_note: str | None = None,
    low_sample_penalty: float | None = None,
    weights: dict[str, float] | None = None,
) -> ConfidenceBreakdown:
    cfg = section("confidence")
    hist_cfg = section("history")
    w = dict(weights or cfg.get("weights") or {})
    defaults = {
        "shape_similarity": 0.15,
        "setup_quality": 0.20,
        "mtf_alignment": 0.15,
        "history_score": 0.15,
        "news_alignment": 0.10,
        "session_quality": 0.10,
        "volatility_fit": 0.08,
        "spread_cost": 0.07,
    }
    for k, v in defaults.items():
        w.setdefault(k, v)

    # news_alignment is mapped from [-1,1] or [0,1] into [0,1] contribution
    news_comp = max(0.0, min(1.0, 0.5 + 0.5 * float(news_alignment)))

    components = {
        "shape_similarity": max(0.0, min(1.0, float(shape_similarity))),
        "setup_quality": max(0.0, min(1.0, float(setup_quality))),
        "mtf_alignment": max(0.0, min(1.0, float(mtf_alignment))),
        "history_score": max(0.0, min(1.0, float(history_score))),
        "news_alignment": news_comp,
        "session_quality": max(0.0, min(1.0, float(session_quality))),
        "volatility_fit": max(0.0, min(1.0, float(volatility_fit))),
        "spread_cost": max(0.0, min(1.0, float(spread_cost))),
    }

    total_w = sum(float(w.get(k, 0)) for k in components) or 1.0
    raw = sum(components[k] * float(w.get(k, 0)) for k in components) / total_w
    score = raw * 100.0

    min_samples = int(hist_cfg.get("min_samples", 8))
    penalty = float(
        low_sample_penalty
        if low_sample_penalty is not None
        else hist_cfg.get("low_sample_confidence_penalty", 0.08)
    )
    if sample_size < min_samples:
        score = max(0.0, score - penalty * 100.0)
        history_note = history_note or (
            "No recent comparable pattern" if sample_size == 0
            else f"Only {sample_size} comparable cases; confidence reduced"
        )

    # Absolute ceiling — never present certainty; news boost already capped upstream
    score_cap = float(cfg.get("score_cap", 97.0))
    news_boost_cap = float(cfg.get("news_boost_cap", 0.08))
    # If news component was pushed above neutral, clamp excess contribution
    news_excess = max(0.0, components["news_alignment"] - 0.5)
    if news_excess > news_boost_cap:
        # Recompute with capped news component
        components["news_alignment"] = 0.5 + news_boost_cap
        raw = sum(components[k] * float(w.get(k, 0)) for k in components) / total_w
        score = raw * 100.0
        if sample_size < min_samples:
            score = max(0.0, score - penalty * 100.0)

    score = max(0.0, min(score_cap, score))
    return ConfidenceBreakdown(
        score=score,
        tier=tier_for_score(score, cfg),
        breakdown=components,
        sample_size=int(sample_size),
        history_note=history_note,
        calibrated=False,
    )
