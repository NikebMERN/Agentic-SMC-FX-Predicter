"""Setup catalog: run all named detectors and pick the best valid one."""
from __future__ import annotations

from typing import Any

from core.patterns.ict_setups import ICT_DETECTORS
from core.patterns.smc_setups import SMC_DETECTORS
from core.patterns.validity import validate_setup
from core.types import SetupResult

SETUP_CATALOG = {d.__name__: d for d in SMC_DETECTORS + ICT_DETECTORS}


def get_setup(name: str):
    return SETUP_CATALOG.get(name)


def detect_all_setups(
    analysis: dict[str, Any],
    *,
    htf_bias: str | None = None,
    killzone: str | None = None,
) -> list[SetupResult]:
    """Run every detector; return found+valid results sorted by quality."""
    kz = killzone or analysis.get("killzone")
    bias = htf_bias or analysis.get("higher_timeframe_bias")
    results: list[SetupResult] = []
    for detector in SMC_DETECTORS + ICT_DETECTORS:
        raw = detector(analysis)
        validated = validate_setup(raw, analysis=analysis, htf_bias=bias, killzone=kz)
        if validated.found:
            results.append(validated)
    results.sort(key=lambda r: (r.quality_score, r.shape_similarity), reverse=True)
    return results


def best_setup(analysis: dict[str, Any], **kwargs) -> SetupResult | None:
    found = detect_all_setups(analysis, **kwargs)
    return found[0] if found else None
