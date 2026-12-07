"""Nine SMC named setups (bullish and bearish variants each)."""
from __future__ import annotations

from core.setups.base import (
    apply_validity_filters,
    latest_event,
    make_setup,
    matching_breakers,
    matching_fvgs,
    matching_obs,
    mitigation_blocks,
    price_near_zone,
    quality_from_parts,
    recent_sweeps,
    structure_events,
    zone_from_block,
)
from core.types import SetupResult, Zone, not_found


def _bos_pullback_to_ob(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"smc_bos_ob_{'discount' if direction == 'bullish' else 'premium'}"
    bos = latest_event(analysis, ("BOS",))
    if not bos or bos.get("direction") != direction:
        return not_found(name, "no matching BOS")
    obs = matching_obs(analysis, direction, statuses=("fresh", "mitigated"))
    if not obs:
        return not_found(name, "no OB in direction")
    price = float(analysis.get("price") or 0)
    atr = float(analysis.get("atr") or 0) or 1e-6
    ob = obs[-1]
    zone = zone_from_block(ob)
    if not price_near_zone(price, zone, atr):
        return not_found(name, "price not at OB pullback")
    disp = 1.0 if bos.get("displacement") else 0.55
    quality = quality_from_parts(
        structure=0.9, location=0.85, liquidity=0.4, displacement=disp, confluence=0.5
    )
    result = make_setup(
        name, direction, zone,
        trigger=zone.mid(),
        invalidation=zone.low if direction == "bullish" else zone.high,
        quality=quality,
        reasons=[f"BOS {direction} then pullback to OB"],
        meta={"bos_pos": bos.get("pos"), "ob_pos": ob.get("pos")},
    )
    return apply_validity_filters(result, analysis, require_pd=True, mtf_ctx=mtf_ctx)


def _bos_pullback_to_fvg(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"smc_bos_fvg_{'discount' if direction == 'bullish' else 'premium'}"
    bos = latest_event(analysis, ("BOS",))
    if not bos or bos.get("direction") != direction:
        return not_found(name, "no matching BOS")
    fvgs = matching_fvgs(analysis, direction)
    if not fvgs:
        return not_found(name, "no FVG in direction")
    price = float(analysis.get("price") or 0)
    atr = float(analysis.get("atr") or 0) or 1e-6
    gap = fvgs[-1]
    zone = Zone(low=float(gap["low"]), high=float(gap["high"]))
    if not price_near_zone(price, zone, atr):
        return not_found(name, "price not at FVG pullback")
    disp = 1.0 if gap.get("displacement") or bos.get("displacement") else 0.6
    quality = quality_from_parts(
        structure=0.85, location=0.8, liquidity=0.35, displacement=disp, confluence=0.45
    )
    result = make_setup(
        name, direction, zone,
        quality=quality,
        reasons=[f"BOS {direction} then pullback to FVG"],
        meta={"bos_pos": bos.get("pos"), "fvg_pos": gap.get("pos")},
    )
    return apply_validity_filters(result, analysis, require_pd=True, mtf_ctx=mtf_ctx)


def _eq_sweep_choch_ob(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"smc_eq_sweep_choch_ob_{direction}"
    sweeps = recent_sweeps(analysis, direction)
    if not sweeps:
        return not_found(name, "no equal high/low sweep")
    choch = latest_event(analysis, ("CHoCH", "MSS"))
    if not choch or choch.get("direction") != direction:
        return not_found(name, "no CHoCH/MSS after sweep")
    if choch.get("pos", 0) < sweeps[-1].get("pos", 0):
        return not_found(name, "wrong event order: CHoCH before sweep")
    obs = matching_obs(analysis, direction, statuses=("fresh", "mitigated"))
    if not obs:
        return not_found(name, "no OB entry")
    zone = zone_from_block(obs[-1])
    quality = quality_from_parts(
        structure=0.95, location=0.8, liquidity=1.0, displacement=0.7, confluence=0.7
    )
    result = make_setup(
        name, direction, zone,
        invalidation=float(sweeps[-1]["level"]),
        quality=quality,
        reasons=["Equal H/L sweep → CHoCH → OB entry"],
        meta={"sweep_pos": sweeps[-1].get("pos"), "choch_pos": choch.get("pos")},
    )
    return apply_validity_filters(result, analysis, require_pd=True, mtf_ctx=mtf_ctx)


def _eq_sweep_choch_fvg(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"smc_eq_sweep_choch_fvg_{direction}"
    sweeps = recent_sweeps(analysis, direction)
    if not sweeps:
        return not_found(name, "no equal high/low sweep")
    choch = latest_event(analysis, ("CHoCH", "MSS"))
    if not choch or choch.get("direction") != direction:
        return not_found(name, "no CHoCH/MSS after sweep")
    if choch.get("pos", 0) < sweeps[-1].get("pos", 0):
        return not_found(name, "wrong event order")
    fvgs = matching_fvgs(analysis, direction)
    if not fvgs:
        return not_found(name, "no FVG entry")
    gap = fvgs[-1]
    zone = Zone(low=float(gap["low"]), high=float(gap["high"]))
    quality = quality_from_parts(
        structure=0.9, location=0.75, liquidity=1.0, displacement=0.75, confluence=0.65
    )
    result = make_setup(
        name, direction, zone,
        invalidation=float(sweeps[-1]["level"]),
        quality=quality,
        reasons=["Equal H/L sweep → CHoCH → FVG entry"],
    )
    return apply_validity_filters(result, analysis, require_pd=True, mtf_ctx=mtf_ctx)


def _inducement_sweep_ob(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"smc_inducement_sweep_ob_{direction}"
    # Inducement ≈ minor swing liquidity taken before true move
    swings = analysis.get("swings")
    sweeps = recent_sweeps(analysis, direction, max_bars_ago=20)
    if not sweeps:
        return not_found(name, "no inducement sweep")
    obs = matching_obs(analysis, direction, statuses=("fresh",))
    if not obs:
        return not_found(name, "no fresh OB after inducement")
    # Prefer sweep of swing (not only pool) as inducement fingerprint
    inducement = next((s for s in reversed(sweeps) if s.get("source") == "swing"), sweeps[-1])
    zone = zone_from_block(obs[-1])
    quality = quality_from_parts(
        structure=0.7, location=0.8, liquidity=0.9, displacement=0.5,
        confluence=0.6 if inducement.get("source") == "swing" else 0.4,
    )
    result = make_setup(
        name, direction, zone,
        invalidation=float(inducement["level"]),
        quality=quality,
        reasons=["Inducement sweep then OB"],
        meta={"inducement_source": inducement.get("source"), "swings_present": swings is not None},
    )
    return apply_validity_filters(result, analysis, require_pd=True, mtf_ctx=mtf_ctx)


def _failed_ob_choch_breaker(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"smc_failed_ob_breaker_{direction}"
    breakers = matching_breakers(analysis, direction)
    if not breakers:
        return not_found(name, "no breaker block")
    choch = latest_event(analysis, ("CHoCH", "MSS"))
    if not choch or choch.get("direction") != direction:
        return not_found(name, "no CHoCH confirming breaker")
    br = breakers[-1]
    zone = zone_from_block(br)
    price = float(analysis.get("price") or 0)
    atr = float(analysis.get("atr") or 0) or 1e-6
    if not price_near_zone(price, zone, atr, mult=0.5):
        return not_found(name, "no breaker retest")
    quality = quality_from_parts(
        structure=0.9, location=0.85, liquidity=0.7, displacement=0.6, confluence=0.75
    )
    result = make_setup(
        name, direction, zone,
        quality=quality,
        reasons=["Failed OB → CHoCH → breaker retest"],
    )
    return apply_validity_filters(result, analysis, require_pd=True, mtf_ctx=mtf_ctx)


def _choch_mitigation_retest(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"smc_choch_mitigation_{direction}"
    choch = latest_event(analysis, ("CHoCH", "MSS"))
    if not choch or choch.get("direction") != direction:
        return not_found(name, "no CHoCH")
    mblocks = mitigation_blocks(analysis, direction)
    if not mblocks:
        return not_found(name, "no mitigation block")
    mb = mblocks[-1]
    zone = zone_from_block(mb)
    price = float(analysis.get("price") or 0)
    atr = float(analysis.get("atr") or 0) or 1e-6
    if not price_near_zone(price, zone, atr):
        return not_found(name, "no mitigation retest")
    quality = quality_from_parts(
        structure=0.85, location=0.8, liquidity=0.5, displacement=0.55, confluence=0.6
    )
    result = make_setup(
        name, direction, zone,
        quality=quality,
        reasons=["CHoCH → mitigation block retest"],
    )
    return apply_validity_filters(result, analysis, require_pd=True, mtf_ctx=mtf_ctx)


def _supply_demand_flip(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"smc_sd_flip_{direction}"
    # Supply/demand flip ≈ breaker or invalidated OB that flipped polarity
    breakers = matching_breakers(analysis, direction)
    flipped = breakers
    if not flipped:
        # Fall back: mitigated OB of opposite polarity near price after structure flip
        opp = "bearish" if direction == "bullish" else "bullish"
        mblocks = mitigation_blocks(analysis, opp)
        choch = latest_event(analysis, ("CHoCH", "MSS", "BOS"))
        if not mblocks or not choch or choch.get("direction") != direction:
            return not_found(name, "no supply/demand flip zone")
        zone = zone_from_block(mblocks[-1])
    else:
        zone = zone_from_block(flipped[-1])
    price = float(analysis.get("price") or 0)
    atr = float(analysis.get("atr") or 0) or 1e-6
    if not price_near_zone(price, zone, atr, mult=0.45):
        return not_found(name, "no flip-zone retest")
    quality = quality_from_parts(
        structure=0.8, location=0.85, liquidity=0.55, displacement=0.5, confluence=0.7
    )
    result = make_setup(
        name, direction, zone,
        quality=quality,
        reasons=["Supply/demand flip zone retest"],
    )
    return apply_validity_filters(result, analysis, require_pd=True, mtf_ctx=mtf_ctx)


def _ob_fvg_confluence(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"smc_ob_fvg_confluence_{direction}"
    obs = matching_obs(analysis, direction, statuses=("fresh", "mitigated"))
    fvgs = matching_fvgs(analysis, direction)
    if not obs or not fvgs:
        return not_found(name, "need both OB and FVG")
    atr = float(analysis.get("atr") or 0) or 1e-6
    price = float(analysis.get("price") or 0)
    best = None
    best_overlap = 0.0
    for ob in obs[-5:]:
        oz = zone_from_block(ob)
        for g in fvgs[-5:]:
            gz = Zone(low=float(g["low"]), high=float(g["high"]))
            overlap_low = max(oz.low, gz.low)
            overlap_high = min(oz.high, gz.high)
            if overlap_high <= overlap_low:
                continue
            overlap = (overlap_high - overlap_low) / max(oz.high - oz.low, atr * 0.1)
            if overlap > best_overlap:
                best_overlap = overlap
                best = Zone(low=overlap_low, high=overlap_high)
    if best is None or best_overlap < 0.15:
        return not_found(name, "OB and FVG do not overlap")
    if not price_near_zone(price, best, atr):
        return not_found(name, "price not in OB+FVG confluence")
    quality = quality_from_parts(
        structure=0.75, location=0.95, liquidity=0.5, displacement=0.7,
        confluence=min(1.0, best_overlap),
    )
    result = make_setup(
        name, direction, best,
        quality=quality,
        reasons=["OB + FVG confluence"],
        meta={"overlap": round(best_overlap, 3)},
    )
    return apply_validity_filters(result, analysis, require_pd=True, mtf_ctx=mtf_ctx)


def detect_smc_setups(analysis: dict, mtf_ctx: dict | None = None) -> list[SetupResult]:
    """Run all SMC setups for both directions."""
    out: list[SetupResult] = []
    for direction in ("bullish", "bearish"):
        out.append(_bos_pullback_to_ob(analysis, direction, mtf_ctx))
        out.append(_bos_pullback_to_fvg(analysis, direction, mtf_ctx))
        out.append(_eq_sweep_choch_ob(analysis, direction, mtf_ctx))
        out.append(_eq_sweep_choch_fvg(analysis, direction, mtf_ctx))
        out.append(_inducement_sweep_ob(analysis, direction, mtf_ctx))
        out.append(_failed_ob_choch_breaker(analysis, direction, mtf_ctx))
        out.append(_choch_mitigation_retest(analysis, direction, mtf_ctx))
        out.append(_supply_demand_flip(analysis, direction, mtf_ctx))
        out.append(_ob_fvg_confluence(analysis, direction, mtf_ctx))
    return out


SMC_SETUP_NAMES = [
    "smc_bos_ob_discount",
    "smc_bos_ob_premium",
    "smc_bos_fvg_discount",
    "smc_bos_fvg_premium",
    "smc_eq_sweep_choch_ob_bullish",
    "smc_eq_sweep_choch_ob_bearish",
    "smc_eq_sweep_choch_fvg_bullish",
    "smc_eq_sweep_choch_fvg_bearish",
    "smc_inducement_sweep_ob_bullish",
    "smc_inducement_sweep_ob_bearish",
    "smc_failed_ob_breaker_bullish",
    "smc_failed_ob_breaker_bearish",
    "smc_choch_mitigation_bullish",
    "smc_choch_mitigation_bearish",
    "smc_sd_flip_bullish",
    "smc_sd_flip_bearish",
    "smc_ob_fvg_confluence_bullish",
    "smc_ob_fvg_confluence_bearish",
]
