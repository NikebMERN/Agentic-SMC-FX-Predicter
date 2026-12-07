"""Setup name → detector registry."""
from __future__ import annotations

from typing import Callable

from core.setups.ict_setups import ICT_SETUP_NAMES, detect_ict_setups
from core.setups.smc_setups import SMC_SETUP_NAMES, detect_smc_setups
from core.types import SetupResult

SetupFn = Callable[[dict, dict | None], list[SetupResult]]

SETUP_REGISTRY: dict[str, str] = {
    **{n: "smc" for n in SMC_SETUP_NAMES},
    **{n: "ict" for n in ICT_SETUP_NAMES},
}


def list_setups() -> list[str]:
    return sorted(SETUP_REGISTRY.keys())


def get_setup(name: str) -> str | None:
    return SETUP_REGISTRY.get(name)


def run_all_setups(
    analysis: dict,
    mtf_ctx: dict | None = None,
    *,
    strategy_mode: str = "both",
) -> list[SetupResult]:
    mode = (strategy_mode or "both").lower()
    results: list[SetupResult] = []
    if mode in ("both", "smc"):
        results.extend(detect_smc_setups(analysis, mtf_ctx))
    if mode in ("both", "ict"):
        results.extend(detect_ict_setups(analysis, mtf_ctx))
    return results


def best_setup(results: list[SetupResult], min_quality: float = 0.35) -> SetupResult | None:
    found = [r for r in results if r.found and r.quality_score >= min_quality]
    if not found:
        return None
    found.sort(key=lambda r: (r.quality_score * 0.7 + r.shape_similarity * 0.3), reverse=True)
    return found[0]
