"""Shared helpers and validity filters for named setups."""
from __future__ import annotations

from typing import Any, Iterable

from core.types import SetupResult, Zone, not_found


def clamp01(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def pd_zone(analysis: dict) -> str:
    return str((analysis.get("premium_discount") or {}).get("zone") or "equilibrium")


def pd_ok_for_direction(direction: str, analysis: dict) -> bool:
    zone = pd_zone(analysis)
    if direction == "bullish":
        return zone == "discount"
    if direction == "bearish":
        return zone == "premium"
    return False


def htf_direction(analysis: dict, mtf_ctx: dict | None = None) -> str:
    htf = analysis.get("htf_bias") or {}
    d = htf.get("direction")
    if d in ("bullish", "bearish"):
        return d
    if mtf_ctx:
        bias = (mtf_ctx.get("htf_bias") or {}).get("direction")
        if bias in ("bullish", "bearish"):
            return bias
    label = str(analysis.get("higher_timeframe_bias") or "").lower()
    if "bull" in label:
        return "bullish"
    if "bear" in label:
        return "bearish"
    return "neutral"


def killzone_name(analysis: dict) -> str | None:
    return analysis.get("killzone")


def in_killzone(analysis: dict, allowed: Iterable[str] | None = None) -> bool:
    kz = killzone_name(analysis)
    if not kz:
        return False
    if allowed is None:
        return True
    allowed_l = {a.lower() for a in allowed}
    return kz.lower() in allowed_l or any(a in kz.lower() for a in allowed_l)


def session_info(analysis: dict) -> dict:
    return analysis.get("session") or {}


def structure_events(analysis: dict) -> list[dict]:
    return list((analysis.get("structure") or {}).get("events") or [])


def latest_event(analysis: dict, kinds: Iterable[str] | None = None) -> dict | None:
    events = structure_events(analysis)
    if kinds:
        kinds_u = {k.upper() for k in kinds}
        events = [e for e in events if str(e.get("kind", "")).upper() in kinds_u]
    return events[-1] if events else None


def events_in_order(analysis: dict, sequence: list[str], direction: str) -> bool:
    """True if kinds appear in order (not necessarily contiguous) for direction."""
    want = [s.upper() for s in sequence]
    found: list[str] = []
    for ev in structure_events(analysis):
        if ev.get("direction") != direction:
            continue
        kind = str(ev.get("kind", "")).upper()
        if kind in want and (not found or want.index(kind) >= len(found) - 1):
            if not found:
                if kind == want[0]:
                    found.append(kind)
            else:
                next_idx = len(found)
                if next_idx < len(want) and kind == want[next_idx]:
                    found.append(kind)
                elif kind == found[-1]:
                    continue
    return len(found) >= len(want)


def bos_and_choch_same_leg(analysis: dict, direction: str) -> bool:
    """Reject setups that treat BOS and CHoCH as the same impulse leg."""
    events = [e for e in structure_events(analysis) if e.get("direction") == direction]
    if len(events) < 2:
        return False
    last_two = events[-2:]
    kinds = {str(e.get("kind", "")).upper() for e in last_two}
    if not ({"BOS", "CHOCH"} <= kinds or {"BOS", "MSS"} <= kinds):
        return False
    pos_a, pos_b = last_two[0].get("pos"), last_two[1].get("pos")
    if pos_a is None or pos_b is None:
        return False
    # Same leg if very close in bars and share origin
    origin_a = last_two[0].get("origin_pos")
    origin_b = last_two[1].get("origin_pos")
    if origin_a is not None and origin_b is not None and origin_a == origin_b:
        return True
    return abs(int(pos_b) - int(pos_a)) <= 3


def recent_sweeps(analysis: dict, direction: str | None = None, max_bars_ago: int = 30) -> list[dict]:
    sweeps = list(analysis.get("sweeps") or [])
    out = []
    for s in sweeps:
        if s.get("bars_ago", 0) > max_bars_ago:
            continue
        if direction and s.get("bias") != direction:
            continue
        out.append(s)
    return out


def matching_obs(analysis: dict, direction: str, *, statuses: Iterable[str] | None = None) -> list[dict]:
    blocks = list(analysis.get("valid_order_blocks") or analysis.get("order_blocks") or [])
    statuses_l = {s.lower() for s in statuses} if statuses else None
    out = []
    for ob in blocks:
        if ob.get("direction") != direction:
            continue
        if statuses_l and str(ob.get("status", "")).lower() not in statuses_l:
            continue
        out.append(ob)
    return out


def matching_fvgs(analysis: dict, direction: str) -> list[dict]:
    return [
        g for g in (analysis.get("fvgs") or [])
        if g.get("direction") == direction and g.get("status") != "filled"
    ]


def matching_breakers(analysis: dict, direction: str) -> list[dict]:
    return [b for b in (analysis.get("breakers") or []) if b.get("direction") == direction]


def mitigation_blocks(analysis: dict, direction: str) -> list[dict]:
    blocks = analysis.get("mitigation_blocks") or [
        b for b in (analysis.get("order_blocks") or [])
        if b.get("status") == "mitigated"
    ]
    return [b for b in blocks if b.get("direction") == direction]


def zone_from_block(block: dict) -> Zone:
    return Zone(low=float(block["low"]), high=float(block["high"]))


def price_near_zone(price: float, zone: Zone, atr: float, mult: float = 0.35) -> bool:
    if zone.contains(price):
        return True
    buf = max(atr * mult, 1e-9)
    return (zone.low - buf) <= price <= (zone.high + buf)


def quality_from_parts(
    *,
    structure: float = 0.0,
    location: float = 0.0,
    liquidity: float = 0.0,
    displacement: float = 0.0,
    confluence: float = 0.0,
) -> float:
    return clamp01(
        0.30 * structure
        + 0.25 * location
        + 0.20 * liquidity
        + 0.15 * displacement
        + 0.10 * confluence
    )


def apply_validity_filters(
    result: SetupResult,
    analysis: dict,
    *,
    require_pd: bool = True,
    require_killzone: bool = False,
    allowed_killzones: Iterable[str] | None = None,
    require_htf: bool = False,
    mtf_ctx: dict | None = None,
) -> SetupResult:
    """Reject or penalize invalid setups. Mutates a copy conceptually via new object."""
    if not result.found or not result.direction:
        return result

    warnings = list(result.warnings)
    reasons = list(result.reasons)
    quality = float(result.quality_score)

    if bos_and_choch_same_leg(analysis, result.direction):
        return not_found(result.name, "BOS and CHoCH on the same leg")

    if require_pd and not pd_ok_for_direction(result.direction, analysis):
        return not_found(
            result.name,
            f"contradictory zone: {result.direction} not valid in {pd_zone(analysis)}",
        )

    htf = htf_direction(analysis, mtf_ctx)
    if require_htf and htf == "neutral":
        return not_found(result.name, "ICT model requires HTF bias")
    if htf in ("bullish", "bearish") and htf != result.direction:
        quality *= 0.55
        warnings.append(f"counter-HTF bias ({htf})")

    if require_killzone and not in_killzone(analysis, allowed_killzones):
        return not_found(result.name, "ICT model outside required killzone")

    # Mixed direction: latest structure vs setup
    last = latest_event(analysis)
    if last and last.get("direction") and last.get("direction") != result.direction:
        if str(last.get("kind", "")).upper() in {"CHOCH", "MSS"}:
            return not_found(result.name, "mixed directions vs latest CHoCH/MSS")

    return SetupResult(
        name=result.name,
        found=True,
        direction=result.direction,
        zone=result.zone,
        trigger=result.trigger,
        invalidation=result.invalidation,
        quality_score=clamp01(quality),
        shape_similarity=result.shape_similarity,
        reasons=reasons,
        warnings=warnings,
        meta=dict(result.meta),
    )


def make_setup(
    name: str,
    direction: str,
    zone: Zone | None,
    *,
    trigger: float | None = None,
    invalidation: float | None = None,
    quality: float = 0.5,
    reasons: list[str] | None = None,
    meta: dict[str, Any] | None = None,
) -> SetupResult:
    price_trigger = trigger
    if price_trigger is None and zone is not None:
        price_trigger = zone.mid()
    inv = invalidation
    if inv is None and zone is not None:
        inv = zone.low if direction == "bullish" else zone.high
    return SetupResult(
        name=name,
        found=True,
        direction=direction,
        zone=zone,
        trigger=price_trigger,
        invalidation=inv,
        quality_score=clamp01(quality),
        reasons=list(reasons or []),
        meta=dict(meta or {}),
    )
