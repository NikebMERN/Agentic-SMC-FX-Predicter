"""Shape similarity between ideal templates and live features."""
from __future__ import annotations

import numpy as np

from core.config_loader import section
from core.fuzzy.features import (
    FEATURE_KEYS,
    extract_features,
    feature_vector,
    ideal_template,
)
from core.types import SetupResult


def _band_score(value: float, ideal: float, low: float, high: float) -> float:
    if low <= value <= high:
        # Partial credit peaks at ideal
        span = max(high - low, 1e-9)
        return float(max(0.0, 1.0 - abs(value - ideal) / span))
    # Outside band: linear decay
    if value < low:
        return float(max(0.0, 1.0 - (low - value) / max(abs(ideal), 1e-6)))
    return float(max(0.0, 1.0 - (value - high) / max(abs(ideal), 1e-6)))


def compute_shape_similarity(setup_name: str, analysis: dict, direction: str | None = None) -> float:
    fuzzy_cfg = section("fuzzy")
    ote_band = fuzzy_cfg.get("ote_band") or [0.55, 0.85]
    live = extract_features(analysis, setup_name, direction)
    ideal = ideal_template(setup_name)

    scores = []
    # Retracement uses OTE-style tolerance band
    scores.append(
        _band_score(
            live["retracement"],
            ideal["retracement"],
            float(ote_band[0]),
            float(ote_band[1]),
        )
    )
    for key in FEATURE_KEYS:
        if key == "retracement":
            continue
        ideal_v = float(ideal.get(key, 0.5))
        live_v = float(live.get(key, 0.0))
        # Relative tolerance ±40% of ideal (or absolute 0.25 floor)
        tol = max(0.25, abs(ideal_v) * 0.4)
        scores.append(_band_score(live_v, ideal_v, ideal_v - tol, ideal_v + tol))

    banded = float(np.mean(scores)) if scores else 0.0

    # Cosine fallback blend
    v_live = feature_vector(live)
    v_ideal = feature_vector(ideal)
    denom = (np.linalg.norm(v_live) * np.linalg.norm(v_ideal))
    cosine = float(np.dot(v_live, v_ideal) / denom) if denom > 1e-9 else 0.0
    cosine = max(0.0, min(1.0, cosine))
    return float(max(0.0, min(1.0, 0.7 * banded + 0.3 * cosine)))


def enrich_setups_with_similarity(results: list[SetupResult], analysis: dict) -> list[SetupResult]:
    from core.config_loader import section
    from core.types import not_found

    fuzzy_cfg = section("fuzzy")
    min_sim = float(fuzzy_cfg.get("min_shape_similarity", 0.4))
    out: list[SetupResult] = []
    for r in results:
        if not r.found:
            out.append(r)
            continue
        sim = compute_shape_similarity(r.name, analysis, r.direction)
        r.shape_similarity = sim
        if sim < min_sim:
            rejected = not_found(
                r.name,
                f"shape_similarity {sim:.2f} below min_shape_similarity {min_sim:.2f}",
            )
            rejected.shape_similarity = sim
            rejected.warnings = list(r.warnings) + ["fuzzy false-positive filter"]
            out.append(rejected)
            continue
        # Soft-blend quality with shape similarity
        r.quality_score = max(0.0, min(1.0, 0.75 * r.quality_score + 0.25 * sim))
        out.append(r)
    return out
