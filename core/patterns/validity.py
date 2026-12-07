"""Central validity filters for named setups."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from core.config_loader import get_section
from core.types import SetupResult


def validate_setup(
    result: SetupResult,
    *,
    analysis: dict[str, Any] | None = None,
    htf_bias: str | None = None,
    killzone: str | None = None,
    ts: datetime | None = None,
) -> SetupResult:
    """Reject or warn on invalid setups. Returns a (possibly modified) copy-like update."""
    if not result.found:
        return result

    cfg = get_section("validity")
    warnings = list(result.warnings)
    reasons = list(result.reasons)
    analysis = analysis or {}

    # Mixed / neutral direction
    if result.direction not in ("bullish", "bearish"):
        return _reject(result, "Mixed or neutral direction")

    # Premium/discount conflict
    pd = (analysis.get("premium_discount") or {}).get("zone")
    if pd == "premium" and result.direction == "bullish":
        return _reject(result, "Long from premium rejected")
    if pd == "discount" and result.direction == "bearish":
        return _reject(result, "Short from discount rejected")

    # Same-leg BOS + CHoCH
    if cfg.get("reject_same_leg_bos_choch", True):
        events = (analysis.get("structure") or {}).get("events") or []
        if len(events) >= 2:
            a, b = events[-2], events[-1]
            kinds = {a.get("kind"), b.get("kind")}
            if kinds == {"BOS", "CHoCH"} and a.get("direction") == b.get("direction"):
                # Same directional leg producing both is invalid narrative
                if abs(int(a.get("pos", 0)) - int(b.get("pos", 0))) <= 3:
                    return _reject(result, "BOS and CHoCH on the same leg")

    # ICT-specific gates
    if result.setup_id.startswith("ict."):
        if cfg.get("require_killzone_for_ict", True) and not killzone and not analysis.get("killzone"):
            return _reject(result, "ICT model outside kill zone")
        bias = (htf_bias or analysis.get("higher_timeframe_bias") or "").lower()
        if cfg.get("require_htf_bias_for_ict", True):
            if bias in ("", "neutral", "mixed", "none"):
                warnings.append("ICT setup without clear HTF bias — quality reduced")
                result.quality_score = min(result.quality_score, 0.45)
            elif ("bull" in bias and result.direction == "bearish") or (
                "bear" in bias and result.direction == "bullish"
            ):
                return _reject(result, "ICT setup conflicts with HTF bias")

    # Zone sanity
    if result.zone and result.zone.low > result.zone.high:
        return _reject(result, "Contradictory zone bounds")

    result.warnings = warnings
    result.reasons = reasons
    return result


def _reject(result: SetupResult, reason: str) -> SetupResult:
    result.found = False
    result.quality_score = 0.0
    result.warnings = list(result.warnings) + [reason]
    result.reasons = list(result.reasons) + [f"Rejected: {reason}"]
    return result
