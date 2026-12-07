"""Named ICT composite setups."""
from __future__ import annotations

from datetime import time as dtime
from typing import Any, Callable

from core.patterns.smc_setups import _best_fvg, _best_ob, _empty, _latest_event, _pd_ok, _price, _recent_sweep
from core.types import SetupResult, Zone

Detector = Callable[[dict[str, Any]], SetupResult]

_SILVER_BULLET = (dtime(10, 0), dtime(11, 0))  # NY local = US/Eastern feed clock


def _bar_time(analysis: dict):
    raw = analysis.get("last_time")
    if raw is None:
        return None
    try:
        import pandas as pd
        ts = pd.Timestamp(raw)
        return ts.time()
    except Exception:
        return None


def _in_window(t, start: dtime, end: dtime) -> bool:
    if t is None:
        return False
    return start <= t < end


def asian_judas(analysis: dict) -> SetupResult:
    sid, name = "ict.asian_judas", "Asian range Judas sweep in London KZ, MSS, FVG/OTE"
    kz = analysis.get("killzone")
    if kz not in ("London", "LondonOpen"):
        return _empty(sid, name)
    for direction in ("bullish", "bearish"):
        sweep = _recent_sweep(analysis, direction)
        mss = _latest_event(analysis, {"MSS", "CHoCH"}, direction)
        fvg = _best_fvg(analysis, direction)
        ote = analysis.get("ote") or analysis.get("premium_discount")
        if not (sweep and mss):
            continue
        if fvg:
            zone = Zone(float(fvg["low"]), float(fvg["high"]))
        elif ote and isinstance(ote, dict) and ote.get("low") is not None:
            zone = Zone(float(ote["low"]), float(ote.get("high") or ote["low"]))
        else:
            continue
        inv = float(sweep.get("level") or zone.low)
        return SetupResult(
            True, direction, zone, _price(analysis) or zone.mid(), inv, 0.8, sid, name,
            reasons=["Judas sweep", "London KZ", f"{mss['kind']}", "FVG/OTE"],
        )
    return _empty(sid, name)


def ny_am_london_sweep(analysis: dict) -> SetupResult:
    sid, name = "ict.ny_am_london_sweep", "NY AM sweep of London high/low, MSS, OB"
    kz = analysis.get("killzone")
    if kz not in ("NewYork", "NewYorkAM", "Overlap"):
        # still allow if session weight high
        sess = analysis.get("session") or {}
        if "NewYork" not in str(sess) and kz is None:
            return _empty(sid, name)
    for direction in ("bullish", "bearish"):
        sweep = _recent_sweep(analysis, direction)
        mss = _latest_event(analysis, {"MSS", "CHoCH"}, direction)
        ob = _best_ob(analysis, direction)
        if not (sweep and mss and ob):
            continue
        zone = Zone(float(ob["low"]), float(ob["high"]))
        return SetupResult(
            True, direction, zone, _price(analysis) or zone.mid(),
            float(sweep.get("level") or zone.low), 0.78, sid, name,
            reasons=["NY AM London sweep", f"{mss['kind']}", "OB"],
        )
    return _empty(sid, name)


def silver_bullet(analysis: dict) -> SetupResult:
    sid, name = "ict.silver_bullet", "Silver Bullet FVG after displacement (10:00-11:00 NY)"
    t = _bar_time(analysis)
    if not _in_window(t, *_SILVER_BULLET):
        # also accept if analysis flags silver bullet
        if not (analysis.get("silver_bullet") or (analysis.get("session") or {}).get("silver_bullet")):
            return _empty(sid, name)
    for direction in ("bullish", "bearish"):
        fvg = _best_fvg(analysis, direction)
        ev = _latest_event(analysis, {"BOS", "MSS", "CHoCH"}, direction)
        if not fvg or not ev or not ev.get("displacement"):
            # FVG with displacement flag
            if not fvg or not fvg.get("displacement"):
                continue
        zone = Zone(float(fvg["low"]), float(fvg["high"]))
        inv = zone.low if direction == "bullish" else zone.high
        return SetupResult(
            True, direction, zone, _price(analysis) or zone.mid(), inv, 0.85, sid, name,
            reasons=["Silver Bullet window", "Displacement FVG"],
        )
    return _empty(sid, name)


def power_of_three(analysis: dict) -> SetupResult:
    sid, name = "ict.power_of_three", "Power of 3 with daily bias"
    amm = analysis.get("amm_phase") or analysis.get("market_maker_model") or {}
    phase = (amm.get("phase") if isinstance(amm, dict) else amm) or ""
    htf = (analysis.get("higher_timeframe_bias") or "").lower()
    for direction in ("bullish", "bearish"):
        if direction == "bullish" and "bear" in htf:
            continue
        if direction == "bearish" and "bull" in htf:
            continue
        if str(phase).upper() not in ("DISTRIBUTION", "MANIPULATION", "EXPANSION", "ACCUMULATION", ""):
            pass
        sweep = _recent_sweep(analysis, direction)
        mss = _latest_event(analysis, {"MSS", "CHoCH", "BOS"}, direction)
        fvg = _best_fvg(analysis, direction) or _best_ob(analysis, direction)
        if not (sweep and mss and fvg):
            continue
        zone = Zone(float(fvg["low"]), float(fvg["high"]))
        return SetupResult(
            True, direction, zone, _price(analysis) or zone.mid(),
            float(sweep.get("level") or zone.low), 0.7, sid, name,
            reasons=["PO3 / AMD", f"Daily bias {htf or 'n/a'}", f"{mss['kind']}"],
            meta={"amm_phase": phase},
        )
    return _empty(sid, name)


def smt_divergence(analysis: dict) -> SetupResult:
    """SMT requires correlated pair — use analysis['smt'] if provided, else not found."""
    sid, name = "ict.smt_divergence", "SMT divergence at sweep, MSS, entry"
    smt = analysis.get("smt") or {}
    if not smt.get("divergence"):
        return _empty(sid, name)
    direction = smt.get("direction")
    if direction not in ("bullish", "bearish"):
        return _empty(sid, name)
    mss = _latest_event(analysis, {"MSS", "CHoCH"}, direction)
    zone_src = _best_ob(analysis, direction) or _best_fvg(analysis, direction)
    if not mss or not zone_src:
        return _empty(sid, name)
    zone = Zone(float(zone_src["low"]), float(zone_src["high"]))
    return SetupResult(
        True, direction, zone, _price(analysis) or zone.mid(), zone.low, 0.77, sid, name,
        reasons=["SMT divergence", f"{mss['kind']}"],
        meta={"smt": smt},
    )


def displacement_mss_ote(analysis: dict) -> SetupResult:
    sid, name = "ict.displacement_mss_ote", "Displacement + MSS, OTE (62-79%)"
    for direction in ("bullish", "bearish"):
        mss = _latest_event(analysis, {"MSS", "CHoCH"}, direction)
        if not mss or not mss.get("displacement"):
            # allow FVG displacement
            fvg = _best_fvg(analysis, direction)
            if not mss or not (fvg and fvg.get("displacement")):
                continue
        ote = analysis.get("ote")
        if not ote or not isinstance(ote, dict):
            # derive from dealing range
            rng = analysis.get("dealing_range") or {}
            if not rng or rng.get("high") is None:
                continue
            span = float(rng["high"]) - float(rng["low"])
            if direction == "bullish":
                ote = {"low": float(rng["high"]) - 0.79 * span, "high": float(rng["high"]) - 0.618 * span}
            else:
                ote = {"low": float(rng["low"]) + 0.618 * span, "high": float(rng["low"]) + 0.79 * span}
        zone = Zone(float(ote["low"]), float(ote["high"]))
        inv = zone.low if direction == "bullish" else zone.high
        return SetupResult(
            True, direction, zone, _price(analysis) or zone.mid(), inv, 0.83, sid, name,
            reasons=["Displacement", "MSS/CHoCH", "OTE 62-79%"],
        )
    return _empty(sid, name)


def nwog_ndog_reaction(analysis: dict) -> SetupResult:
    sid, name = "ict.nwog_ndog", "NWOG/NDOG reaction"
    gaps = analysis.get("opening_gaps") or analysis.get("nwog_ndog") or []
    if not gaps:
        # construct from PDH/PDL if available as proxy gap reaction
        pd = analysis.get("pdh_pdl") or {}
        if not pd:
            return _empty(sid, name)
        price = _price(analysis)
        if not price:
            return _empty(sid, name)
        # reaction toward PD array
        if pd.get("pdl") and abs(price - float(pd["pdl"])) / price < 0.0015:
            direction = "bullish"
            zone = Zone(float(pd["pdl"]) * 0.999, float(pd["pdl"]) * 1.001)
        elif pd.get("pdh") and abs(price - float(pd["pdh"])) / price < 0.0015:
            direction = "bearish"
            zone = Zone(float(pd["pdh"]) * 0.999, float(pd["pdh"]) * 1.001)
        else:
            return _empty(sid, name)
        return SetupResult(
            True, direction, zone, price, zone.low if direction == "bullish" else zone.high,
            0.55, sid, name, reasons=["PDH/PDL reaction proxy for NDOG"], warnings=["Proxy gap"],
        )
    g = gaps[-1]
    direction = g.get("direction", "neutral")
    if direction not in ("bullish", "bearish"):
        return _empty(sid, name)
    zone = Zone(float(g["low"]), float(g["high"]))
    return SetupResult(
        True, direction, zone, _price(analysis) or zone.mid(),
        zone.low if direction == "bullish" else zone.high, 0.7, sid, name,
        reasons=["Opening gap reaction"],
    )


def rejection_block(analysis: dict) -> SetupResult:
    sid, name = "ict.rejection_block", "Rejection block at HTF PD array"
    for direction in ("bullish", "bearish"):
        sweep = _recent_sweep(analysis, direction)
        if not sweep or not _pd_ok(analysis, direction):
            continue
        # Rejection block ≈ sweep candle body zone
        level = float(sweep.get("level") or 0)
        if not level:
            continue
        atr = float(analysis.get("atr") or abs(_price(analysis) - level) or 0.0005)
        if direction == "bullish":
            zone = Zone(level, level + 0.5 * atr)
        else:
            zone = Zone(level - 0.5 * atr, level)
        return SetupResult(
            True, direction, zone, _price(analysis) or zone.mid(), level, 0.66, sid, name,
            reasons=["Rejection at HTF PD array", "Sweep candle"],
        )
    return _empty(sid, name)


def propulsion_block(analysis: dict) -> SetupResult:
    sid, name = "ict.propulsion_block", "Propulsion block continuation"
    for direction in ("bullish", "bearish"):
        bos = _latest_event(analysis, {"BOS", "MSS"}, direction)
        ob = _best_ob(analysis, direction)
        if not bos or not ob or not bos.get("displacement"):
            continue
        # Propulsion: OB created by impulsive continuation after first pullback held
        zone = Zone(float(ob["low"]), float(ob["high"]))
        return SetupResult(
            True, direction, zone, _price(analysis) or zone.mid(),
            zone.low if direction == "bullish" else zone.high, 0.68, sid, name,
            reasons=["Propulsion / continuation OB", "Displacement"],
        )
    return _empty(sid, name)


def breaker_ote(analysis: dict) -> SetupResult:
    sid, name = "ict.breaker_ote", "Breaker block + OTE"
    breakers = analysis.get("breakers") or []
    if not breakers:
        return _empty(sid, name)
    br = breakers[-1]
    direction = br.get("direction")
    if direction not in ("bullish", "bearish"):
        return _empty(sid, name)
    ote = analysis.get("ote")
    rng = analysis.get("dealing_range") or {}
    if not ote and rng.get("high") is not None:
        span = float(rng["high"]) - float(rng["low"])
        if direction == "bullish":
            ote = {"low": float(rng["high"]) - 0.79 * span, "high": float(rng["high"]) - 0.618 * span}
        else:
            ote = {"low": float(rng["low"]) + 0.618 * span, "high": float(rng["low"]) + 0.79 * span}
    if not ote:
        return _empty(sid, name)
    # Intersection breaker ∩ OTE
    low = max(float(br["low"]), float(ote["low"]))
    high = min(float(br["high"]), float(ote["high"]))
    if low >= high:
        # near overlap ok
        zone = Zone(float(br["low"]), float(br["high"]))
        q = 0.6
    else:
        zone = Zone(low, high)
        q = 0.84
    return SetupResult(
        True, direction, zone, _price(analysis) or zone.mid(),
        zone.low if direction == "bullish" else zone.high, q, sid, name,
        reasons=["Breaker ∩ OTE"],
    )


ICT_DETECTORS: list[Detector] = [
    asian_judas,
    ny_am_london_sweep,
    silver_bullet,
    power_of_three,
    smt_divergence,
    displacement_mss_ote,
    nwog_ndog_reaction,
    rejection_block,
    propulsion_block,
    breaker_ote,
]
