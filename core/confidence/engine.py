"""Weighted + optionally calibrated confidence 0-100 with breakdown."""
from __future__ import annotations

import math
from typing import Any

from core.config_loader import get_section
from core.types import ConfidenceBreakdown, ConfidenceTier


def tier_for(score: float) -> ConfidenceTier:
    tiers = get_section("confidence").get("tiers") or {}
    low_max = float(tiers.get("low_max", 50))
    med_max = float(tiers.get("medium_max", 70))
    if score < low_max:
        return "low"
    if score <= med_max:
        return "medium"
    return "high"


def _calibrate(raw_01: float) -> float:
    mode = (get_section("confidence").get("calibration") or "identity")
    x = max(0.0, min(1.0, raw_01))
    if mode == "logistic":
        # gentle logistic centered at 0.5
        return 1.0 / (1.0 + math.exp(-6 * (x - 0.5)))
    return x


def compute_confidence(
    *,
    shape_similarity: float,
    setup_quality: float,
    mtf_alignment: float,
    history_score: float,
    news_alignment: float,
    session_quality: float,
    volatility_fit: float,
    spread_cost: float,
    thin_history: bool = False,
) -> tuple[float, ConfidenceBreakdown, ConfidenceTier]:
    weights = get_section("confidence").get("weights") or {}
    breakdown = ConfidenceBreakdown(
        shape_similarity=float(shape_similarity),
        setup_quality=float(setup_quality),
        mtf_alignment=float(mtf_alignment),
        history_score=float(history_score),
        news_alignment=float(news_alignment),
        session_quality=float(session_quality),
        volatility_fit=float(volatility_fit),
        spread_cost=float(spread_cost),
    )
    components = breakdown.to_dict()
    # normalize weights
    wsum = sum(float(weights.get(k, 0)) for k in components) or 1.0
    raw = sum(float(weights.get(k, 0)) / wsum * float(components[k]) for k in components)
    if thin_history:
        raw *= 0.9  # reduce confidence when few comparable cases — never block
    calibrated = _calibrate(raw)
    score = round(100.0 * calibrated, 1)
    return score, breakdown, tier_for(score)
