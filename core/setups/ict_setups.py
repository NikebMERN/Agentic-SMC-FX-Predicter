"""Ten ICT named setups (bullish and bearish variants each)."""
from __future__ import annotations

from datetime import time as dtime

from core.setups.base import (
    apply_validity_filters,
    htf_direction,
    in_killzone,
    latest_event,
    make_setup,
    matching_breakers,
    matching_fvgs,
    matching_obs,
    price_near_zone,
    quality_from_parts,
    recent_sweeps,
    session_info,
    zone_from_block,
)
from core.types import SetupResult, Zone, not_found


def _in_ny_silver_bullet(analysis: dict) -> bool:
    session = session_info(analysis)
    sb = session.get("silver_bullet")
    if sb and "NewYorkAM" in str(sb):
        return True
    # Fallback: check timestamp in 10:00-11:00 NY
    ts = analysis.get("last_time")
    if ts is None:
        return False
    try:
        t = ts.time() if hasattr(ts, "time") else dtime(0, 0)
    except Exception:
        return False
    return dtime(10, 0) <= t < dtime(11, 0)


def _ote_zone(analysis: dict) -> dict | None:
    return analysis.get("ote")


def _price_in_ote(analysis: dict, direction: str) -> bool:
    ote = _ote_zone(analysis)
    if not ote or ote.get("direction") != direction:
        return False
    price = float(analysis.get("price") or 0)
    return float(ote["low"]) <= price <= float(ote["high"])


def _asian_range(analysis: dict) -> dict | None:
    """Approximate Asian range from session highs/lows on recent bars."""
    df = analysis.get("df")
    if df is None or len(df) < 20:
        return None
    # Asian session ~ 19:00-02:00 NY; use last overnight extremes when available
    try:
        hours = df.index.hour
        mask = (hours >= 19) | (hours < 2)
        asian = df.loc[mask].tail(48)
        if asian.empty:
            asian = df.tail(12)
        return {
            "high": float(asian["High"].max()),
            "low": float(asian["Low"].min()),
        }
    except Exception:
        return {
            "high": float(df["High"].tail(12).max()),
            "low": float(df["Low"].tail(12).min()),
        }


def _judas_london(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"ict_judas_london_{direction}"
    if not in_killzone(analysis, ("london",)):
        return not_found(name, "outside London killzone")
    asian = _asian_range(analysis)
    if not asian:
        return not_found(name, "no Asian range")
    sweeps = recent_sweeps(analysis, direction)
    if not sweeps:
        return not_found(name, "no Asian range sweep (Judas)")
    # Sweep should pierce Asian high (bearish Judas) or low (bullish Judas)
    sw = sweeps[-1]
    level = float(sw["level"])
    if direction == "bullish" and level > asian["low"] + (asian["high"] - asian["low"]) * 0.35:
        # Prefer sweeps near Asian low for bullish
        if abs(level - asian["low"]) > abs(level - asian["high"]):
            return not_found(name, "sweep not of Asian low")
    if direction == "bearish" and abs(level - asian["high"]) > abs(level - asian["low"]):
        return not_found(name, "sweep not of Asian high")
    mss = latest_event(analysis, ("MSS", "CHoCH"))
    if not mss or mss.get("direction") != direction:
        return not_found(name, "no MSS after Judas sweep")
    entry_zone = None
    fvgs = matching_fvgs(analysis, direction)
    if fvgs:
        g = fvgs[-1]
        entry_zone = Zone(low=float(g["low"]), high=float(g["high"]))
    elif _price_in_ote(analysis, direction):
        ote = _ote_zone(analysis)
        entry_zone = Zone(low=float(ote["low"]), high=float(ote["high"]))
    if entry_zone is None:
        return not_found(name, "no FVG/OTE entry after MSS")
    quality = quality_from_parts(
        structure=0.9, location=0.85, liquidity=0.95, displacement=0.7, confluence=0.8
    )
    result = make_setup(
        name, direction, entry_zone,
        invalidation=level,
        quality=quality,
        reasons=["Asian sweep (Judas) in London → MSS → FVG/OTE"],
    )
    return apply_validity_filters(
        result, analysis, require_pd=True, require_killzone=True,
        allowed_killzones=("london",), require_htf=True, mtf_ctx=mtf_ctx,
    )


def _ny_am_london_sweep(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"ict_ny_am_london_sweep_{direction}"
    if not in_killzone(analysis, ("newyork", "ny")):
        return not_found(name, "outside NY killzone")
    sweeps = recent_sweeps(analysis, direction)
    if not sweeps:
        return not_found(name, "no London high/low sweep")
    mss = latest_event(analysis, ("MSS", "CHoCH"))
    if not mss or mss.get("direction") != direction:
        return not_found(name, "no MSS")
    obs = matching_obs(analysis, direction, statuses=("fresh", "mitigated"))
    if not obs:
        return not_found(name, "no OB entry")
    zone = zone_from_block(obs[-1])
    quality = quality_from_parts(
        structure=0.9, location=0.8, liquidity=1.0, displacement=0.65, confluence=0.75
    )
    result = make_setup(
        name, direction, zone,
        invalidation=float(sweeps[-1]["level"]),
        quality=quality,
        reasons=["NY AM sweep of London H/L → MSS → OB"],
    )
    return apply_validity_filters(
        result, analysis, require_pd=True, require_killzone=True,
        allowed_killzones=("newyork", "ny"), require_htf=True, mtf_ctx=mtf_ctx,
    )


def _silver_bullet(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"ict_silver_bullet_{direction}"
    if not _in_ny_silver_bullet(analysis):
        return not_found(name, "outside 10:00-11:00 NY Silver Bullet window")
    events = (analysis.get("structure") or {}).get("events") or []
    displaced = [
        e for e in events
        if e.get("direction") == direction and e.get("displacement")
    ]
    if not displaced:
        return not_found(name, "no displacement before FVG")
    fvgs = matching_fvgs(analysis, direction)
    if not fvgs:
        return not_found(name, "no FVG after displacement")
    gap = fvgs[-1]
    if gap.get("pos", 0) < displaced[-1].get("pos", 0):
        return not_found(name, "FVG before displacement")
    zone = Zone(low=float(gap["low"]), high=float(gap["high"]))
    price = float(analysis.get("price") or 0)
    atr = float(analysis.get("atr") or 0) or 1e-6
    if not price_near_zone(price, zone, atr):
        return not_found(name, "price not reacting to Silver Bullet FVG")
    quality = quality_from_parts(
        structure=0.8, location=0.85, liquidity=0.5, displacement=1.0, confluence=0.85
    )
    result = make_setup(
        name, direction, zone,
        quality=quality,
        reasons=["Silver Bullet: displacement FVG in 10-11 NY"],
    )
    return apply_validity_filters(
        result, analysis, require_pd=True, require_htf=True, mtf_ctx=mtf_ctx,
    )


def _power_of_3(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"ict_power_of_3_{direction}"
    htf = htf_direction(analysis, mtf_ctx)
    if htf != direction:
        return not_found(name, "daily/HTF bias required for Power of 3")
    mmm = analysis.get("market_maker_model") or {}
    phase = str(mmm.get("phase") or mmm.get("model") or "").lower()
    # Accumulation/manipulation/distribution heuristic + sweep + structure
    sweeps = recent_sweeps(analysis, direction)
    mss = latest_event(analysis, ("MSS", "CHoCH", "BOS"))
    if not sweeps or not mss or mss.get("direction") != direction:
        return not_found(name, "Po3 needs manipulation sweep + expansion structure")
    fvgs = matching_fvgs(analysis, direction)
    obs = matching_obs(analysis, direction)
    if not fvgs and not obs:
        return not_found(name, "no expansion entry zone")
    if fvgs:
        zone = Zone(low=float(fvgs[-1]["low"]), high=float(fvgs[-1]["high"]))
    else:
        zone = zone_from_block(obs[-1])
    phase_bonus = 0.15 if any(k in phase for k in ("distrib", "manip", "expans", "amd")) else 0.0
    quality = quality_from_parts(
        structure=0.85, location=0.75, liquidity=0.9, displacement=0.7,
        confluence=0.6 + phase_bonus,
    )
    result = make_setup(
        name, direction, zone,
        invalidation=float(sweeps[-1]["level"]),
        quality=min(1.0, quality),
        reasons=["Power of 3 with daily bias"],
        meta={"mmm_phase": phase or None},
    )
    return apply_validity_filters(
        result, analysis, require_pd=True, require_htf=True, mtf_ctx=mtf_ctx,
    )


def _smt_divergence(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"ict_smt_divergence_{direction}"
    # Without a correlated pair feed, approximate SMT as sweep + failed continuation + MSS
    sweeps = recent_sweeps(analysis, direction)
    if not sweeps:
        return not_found(name, "no sweep for SMT context")
    mss = latest_event(analysis, ("MSS", "CHoCH"))
    if not mss or mss.get("direction") != direction:
        return not_found(name, "no MSS after SMT-style sweep")
    # Divergent structure: prior BOS opposite then MSS
    events = (analysis.get("structure") or {}).get("events") or []
    prior_opp = any(
        e.get("direction") and e.get("direction") != direction
        and e.get("pos", 0) < mss.get("pos", 0)
        for e in events[-6:]
    )
    if not prior_opp:
        return not_found(name, "no divergent prior structure (SMT proxy)")
    obs = matching_obs(analysis, direction) or matching_fvgs(analysis, direction)
    if not obs:
        return not_found(name, "no entry after SMT/MSS")
    block = obs[-1]
    zone = zone_from_block(block) if "low" in block and "high" in block else Zone(
        low=float(block["low"]), high=float(block["high"])
    )
    quality = quality_from_parts(
        structure=0.85, location=0.7, liquidity=0.95, displacement=0.6, confluence=0.55
    )
    result = make_setup(
        name, direction, zone,
        invalidation=float(sweeps[-1]["level"]),
        quality=quality,
        reasons=["SMT divergence proxy at sweep → MSS → entry"],
        warnings=["SMT without correlated pair feed uses structural proxy"],
    )
    return apply_validity_filters(
        result, analysis, require_pd=True, require_htf=True, mtf_ctx=mtf_ctx,
    )


def _displacement_mss_ote(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"ict_displacement_mss_ote_{direction}"
    mss = latest_event(analysis, ("MSS", "CHoCH"))
    if not mss or mss.get("direction") != direction or not mss.get("displacement"):
        # Allow BOS with displacement + MSS nearby
        bos = latest_event(analysis, ("BOS", "MSS", "CHoCH"))
        if not bos or bos.get("direction") != direction or not bos.get("displacement"):
            return not_found(name, "no displaced MSS/structure")
        mss = bos
    if not _price_in_ote(analysis, direction):
        return not_found(name, "price not in OTE 62-79%")
    ote = _ote_zone(analysis)
    zone = Zone(low=float(ote["low"]), high=float(ote["high"]))
    quality = quality_from_parts(
        structure=0.95, location=0.9, liquidity=0.4, displacement=1.0, confluence=0.7
    )
    result = make_setup(
        name, direction, zone,
        quality=quality,
        reasons=["Displacement + MSS → OTE entry"],
    )
    return apply_validity_filters(
        result, analysis, require_pd=True, require_htf=False, mtf_ctx=mtf_ctx,
    )


def _nwog_ndog(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"ict_nwog_ndog_{direction}"
    pdh = analysis.get("pdh_pdl") or {}
    pwh = analysis.get("pwh_pwl") or {}
    price = float(analysis.get("price") or 0)
    atr = float(analysis.get("atr") or 0) or 1e-6
    levels = []
    if pdh.get("pdh") is not None:
        levels.append(("pdh", float(pdh["pdh"])))
    if pdh.get("pdl") is not None:
        levels.append(("pdl", float(pdh["pdl"])))
    if pwh.get("pwh") is not None:
        levels.append(("pwh", float(pwh["pwh"])))
    if pwh.get("pwl") is not None:
        levels.append(("pwl", float(pwh["pwl"])))
    if not levels:
        return not_found(name, "no NDOG/NWOG reference levels")
    # Reaction: price within ATR of a gap/level consistent with direction
    near = []
    for label, lvl in levels:
        if abs(price - lvl) <= atr * 0.6:
            if direction == "bullish" and label in ("pdl", "pwl", "pdh"):
                near.append((label, lvl))
            if direction == "bearish" and label in ("pdh", "pwh", "pdl"):
                near.append((label, lvl))
    if not near:
        return not_found(name, "no NWOG/NDOG reaction")
    label, lvl = near[-1]
    zone = Zone(low=lvl - atr * 0.15, high=lvl + atr * 0.15)
    quality = quality_from_parts(
        structure=0.55, location=0.9, liquidity=0.6, displacement=0.4, confluence=0.5
    )
    result = make_setup(
        name, direction, zone,
        trigger=lvl,
        invalidation=lvl - atr if direction == "bullish" else lvl + atr,
        quality=quality,
        reasons=[f"NWOG/NDOG reaction at {label}"],
    )
    return apply_validity_filters(result, analysis, require_pd=True, mtf_ctx=mtf_ctx)


def _rejection_block(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"ict_rejection_block_{direction}"
    df = analysis.get("df")
    if df is None or len(df) < 5:
        return not_found(name, "insufficient candles")
    # Rejection block: candle with long wick into HTF PD array then close back
    row = df.iloc[-2]
    body = abs(float(row["Close"]) - float(row["Open"]))
    rng = max(float(row["High"]) - float(row["Low"]), 1e-9)
    upper = float(row["High"]) - max(float(row["Open"]), float(row["Close"]))
    lower = min(float(row["Open"]), float(row["Close"])) - float(row["Low"])
    atr = float(analysis.get("atr") or 0) or 1e-6
    if direction == "bullish":
        if lower < max(body * 1.5, atr * 0.4) or float(row["Close"]) <= float(row["Open"]):
            return not_found(name, "no bullish rejection wick")
        zone = Zone(low=float(row["Low"]), high=float(min(row["Open"], row["Close"])))
    else:
        if upper < max(body * 1.5, atr * 0.4) or float(row["Close"]) >= float(row["Open"]):
            return not_found(name, "no bearish rejection wick")
        zone = Zone(low=float(max(row["Open"], row["Close"])), high=float(row["High"]))
    # Prefer HTF PD array context (premium/discount already enforced)
    quality = quality_from_parts(
        structure=0.6, location=0.85, liquidity=0.45, displacement=0.35, confluence=0.55
    )
    result = make_setup(
        name, direction, zone,
        quality=quality,
        reasons=["Rejection block at HTF PD array"],
    )
    return apply_validity_filters(
        result, analysis, require_pd=True, require_htf=True, mtf_ctx=mtf_ctx,
    )


def _propulsion_block(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"ict_propulsion_block_{direction}"
    # Propulsion: consecutive OBs / FVG in trend after BOS continuation
    bos = latest_event(analysis, ("BOS",))
    if not bos or bos.get("direction") != direction:
        return not_found(name, "no continuation BOS")
    obs = matching_obs(analysis, direction, statuses=("fresh",))
    fvgs = matching_fvgs(analysis, direction)
    if len(obs) < 1 or not fvgs:
        return not_found(name, "need OB+FVG propulsion stack")
    # Propulsion block ≈ overlapping fresh OB ahead of FVG in trend
    ob = obs[-1]
    gap = fvgs[-1]
    if gap.get("pos", 0) < ob.get("pos", 0) and direction == "bullish":
        pass  # still ok if close
    zone = zone_from_block(ob)
    price = float(analysis.get("price") or 0)
    atr = float(analysis.get("atr") or 0) or 1e-6
    if not price_near_zone(price, zone, atr, mult=0.5):
        return not_found(name, "no propulsion retest")
    quality = quality_from_parts(
        structure=0.85, location=0.8, liquidity=0.4, displacement=0.75, confluence=0.7
    )
    result = make_setup(
        name, direction, zone,
        quality=quality,
        reasons=["Propulsion block continuation"],
    )
    return apply_validity_filters(result, analysis, require_pd=True, mtf_ctx=mtf_ctx)


def _breaker_ote(analysis: dict, direction: str, mtf_ctx: dict | None = None) -> SetupResult:
    name = f"ict_breaker_ote_{direction}"
    breakers = matching_breakers(analysis, direction)
    if not breakers:
        return not_found(name, "no breaker block")
    if not _price_in_ote(analysis, direction):
        # Allow confluence: breaker overlaps OTE
        ote = _ote_zone(analysis)
        if not ote or ote.get("direction") != direction:
            return not_found(name, "no OTE with breaker")
        br = breakers[-1]
        overlap_low = max(float(br["low"]), float(ote["low"]))
        overlap_high = min(float(br["high"]), float(ote["high"]))
        if overlap_high <= overlap_low:
            return not_found(name, "breaker and OTE do not overlap")
        zone = Zone(low=overlap_low, high=overlap_high)
    else:
        ote = _ote_zone(analysis)
        br = breakers[-1]
        zone = Zone(
            low=max(float(br["low"]), float(ote["low"])),
            high=min(float(br["high"]), float(ote["high"])),
        )
        if zone.high <= zone.low:
            zone = Zone(low=float(ote["low"]), high=float(ote["high"]))
    price = float(analysis.get("price") or 0)
    atr = float(analysis.get("atr") or 0) or 1e-6
    if not price_near_zone(price, zone, atr, mult=0.45):
        return not_found(name, "price not at breaker+OTE")
    quality = quality_from_parts(
        structure=0.9, location=0.95, liquidity=0.65, displacement=0.6, confluence=0.85
    )
    result = make_setup(
        name, direction, zone,
        quality=quality,
        reasons=["Breaker block + OTE"],
    )
    return apply_validity_filters(
        result, analysis, require_pd=True, require_htf=True, mtf_ctx=mtf_ctx,
    )


def detect_ict_setups(analysis: dict, mtf_ctx: dict | None = None) -> list[SetupResult]:
    out: list[SetupResult] = []
    for direction in ("bullish", "bearish"):
        out.append(_judas_london(analysis, direction, mtf_ctx))
        out.append(_ny_am_london_sweep(analysis, direction, mtf_ctx))
        out.append(_silver_bullet(analysis, direction, mtf_ctx))
        out.append(_power_of_3(analysis, direction, mtf_ctx))
        out.append(_smt_divergence(analysis, direction, mtf_ctx))
        out.append(_displacement_mss_ote(analysis, direction, mtf_ctx))
        out.append(_nwog_ndog(analysis, direction, mtf_ctx))
        out.append(_rejection_block(analysis, direction, mtf_ctx))
        out.append(_propulsion_block(analysis, direction, mtf_ctx))
        out.append(_breaker_ote(analysis, direction, mtf_ctx))
    return out


ICT_SETUP_NAMES = [
    "ict_judas_london_bullish",
    "ict_judas_london_bearish",
    "ict_ny_am_london_sweep_bullish",
    "ict_ny_am_london_sweep_bearish",
    "ict_silver_bullet_bullish",
    "ict_silver_bullet_bearish",
    "ict_power_of_3_bullish",
    "ict_power_of_3_bearish",
    "ict_smt_divergence_bullish",
    "ict_smt_divergence_bearish",
    "ict_displacement_mss_ote_bullish",
    "ict_displacement_mss_ote_bearish",
    "ict_nwog_ndog_bullish",
    "ict_nwog_ndog_bearish",
    "ict_rejection_block_bullish",
    "ict_rejection_block_bearish",
    "ict_propulsion_block_bullish",
    "ict_propulsion_block_bearish",
    "ict_breaker_ote_bullish",
    "ict_breaker_ote_bearish",
]
