"""Named SMC composite setups (bullish/bearish variants via direction)."""
from __future__ import annotations

from typing import Any, Callable

from core.types import SetupResult, Zone


Detector = Callable[[dict[str, Any]], SetupResult]


def _empty(setup_id: str, name: str) -> SetupResult:
    return SetupResult(
        found=False,
        direction="neutral",
        zone=None,
        trigger=None,
        invalidation=None,
        quality_score=0.0,
        setup_id=setup_id,
        setup_name=name,
    )


def _price(analysis: dict) -> float:
    return float(analysis.get("last_close") or analysis.get("close") or 0.0)


def _pd_ok(analysis: dict, direction: str) -> bool:
    zone = (analysis.get("premium_discount") or {}).get("zone")
    if direction == "bullish":
        return zone in ("discount", "equilibrium", None)
    return zone in ("premium", "equilibrium", None)


def _latest_event(analysis: dict, kinds: set[str], direction: str | None = None):
    events = (analysis.get("structure") or {}).get("events") or []
    for ev in reversed(events):
        if ev.get("kind") in kinds and (direction is None or ev.get("direction") == direction):
            return ev
    return None


def _best_ob(analysis: dict, direction: str):
    obs = analysis.get("valid_order_blocks") or analysis.get("order_blocks") or []
    cands = [o for o in obs if o.get("direction") == direction and o.get("status") != "invalidated"]
    return cands[-1] if cands else None


def _best_fvg(analysis: dict, direction: str):
    fvgs = analysis.get("fvgs") or []
    cands = [g for g in fvgs if g.get("direction") == direction and g.get("status") != "filled"]
    return cands[-1] if cands else None


def _recent_sweep(analysis: dict, bias: str):
    sweeps = analysis.get("sweeps") or []
    matching = [s for s in sweeps if s.get("bias") == bias]
    return matching[-1] if matching else None


def bos_pullback_ob(analysis: dict) -> SetupResult:
    sid, name = "smc.bos_ob", "BOS pullback to OB in discount/premium"
    for direction in ("bullish", "bearish"):
        bos = _latest_event(analysis, {"BOS", "MSS"}, direction)
        ob = _best_ob(analysis, direction)
        if not bos or not ob or not _pd_ok(analysis, direction):
            continue
        zone = Zone(float(ob["low"]), float(ob["high"]))
        price = _price(analysis)
        if not zone.contains(price, tol=(zone.high - zone.low) * 0.35) and price != 0:
            # allow approaching zone
            if direction == "bullish" and price > zone.high * 1.002:
                continue
            if direction == "bearish" and price < zone.low * 0.998:
                continue
        inv = zone.low if direction == "bullish" else zone.high
        return SetupResult(
            True, direction, zone, price or zone.mid(), inv, 0.75, sid, name,
            reasons=[f"{bos['kind']} {direction}", "OB pullback zone"],
        )
    return _empty(sid, name)


def bos_pullback_fvg(analysis: dict) -> SetupResult:
    sid, name = "smc.bos_fvg", "BOS pullback to FVG in discount/premium"
    for direction in ("bullish", "bearish"):
        bos = _latest_event(analysis, {"BOS", "MSS"}, direction)
        fvg = _best_fvg(analysis, direction)
        if not bos or not fvg or not _pd_ok(analysis, direction):
            continue
        zone = Zone(float(fvg["low"]), float(fvg["high"]))
        price = _price(analysis)
        inv = zone.low if direction == "bullish" else zone.high
        return SetupResult(
            True, direction, zone, price or zone.mid(), inv, 0.72, sid, name,
            reasons=[f"{bos['kind']} {direction}", "FVG entry"],
        )
    return _empty(sid, name)


def sweep_choch_ob(analysis: dict) -> SetupResult:
    sid, name = "smc.sweep_choch_ob", "Equal H/L sweep, CHoCH, OB entry"
    for direction in ("bullish", "bearish"):
        sweep = _recent_sweep(analysis, direction)
        choch = _latest_event(analysis, {"CHoCH", "MSS"}, direction)
        ob = _best_ob(analysis, direction)
        if not (sweep and choch and ob):
            continue
        zone = Zone(float(ob["low"]), float(ob["high"]))
        inv = float(sweep.get("level") or (zone.low if direction == "bullish" else zone.high))
        return SetupResult(
            True, direction, zone, _price(analysis) or zone.mid(), inv, 0.82, sid, name,
            reasons=["Liquidity sweep", f"{choch['kind']}", "OB entry"],
        )
    return _empty(sid, name)


def sweep_choch_fvg(analysis: dict) -> SetupResult:
    sid, name = "smc.sweep_choch_fvg", "Equal H/L sweep, CHoCH, FVG entry"
    for direction in ("bullish", "bearish"):
        sweep = _recent_sweep(analysis, direction)
        choch = _latest_event(analysis, {"CHoCH", "MSS"}, direction)
        fvg = _best_fvg(analysis, direction)
        if not (sweep and choch and fvg):
            continue
        zone = Zone(float(fvg["low"]), float(fvg["high"]))
        inv = float(sweep.get("level") or (zone.low if direction == "bullish" else zone.high))
        return SetupResult(
            True, direction, zone, _price(analysis) or zone.mid(), inv, 0.8, sid, name,
            reasons=["Liquidity sweep", f"{choch['kind']}", "FVG entry"],
        )
    return _empty(sid, name)


def inducement_sweep_ob(analysis: dict) -> SetupResult:
    """Inducement ≈ minor swing beyond equal liquidity then reverse into OB."""
    sid, name = "smc.inducement_sweep_ob", "Inducement, sweep, OB"
    pools = analysis.get("pools") or []
    for direction in ("bullish", "bearish"):
        sweep = _recent_sweep(analysis, direction)
        ob = _best_ob(analysis, direction)
        if not sweep or not ob:
            continue
        # Inducement proxy: pool exists on opposite side before sweep
        opp = "buyside" if direction == "bullish" else "sellside"
        # for bullish grab sellside then go up — inducement often opposite
        has_pool = any(p.get("side") == ("sellside" if direction == "bullish" else "buyside") for p in pools)
        if not has_pool:
            continue
        zone = Zone(float(ob["low"]), float(ob["high"]))
        return SetupResult(
            True, direction, zone, _price(analysis) or zone.mid(),
            float(sweep.get("level") or zone.low), 0.7, sid, name,
            reasons=["Inducement liquidity", "Sweep", "OB"],
            meta={"inducement_proxy": True},
        )
    return _empty(sid, name)


def failed_ob_breaker(analysis: dict) -> SetupResult:
    sid, name = "smc.failed_ob_breaker", "Failed OB, CHoCH, breaker retest"
    breakers = analysis.get("breakers") or []
    choch = _latest_event(analysis, {"CHoCH", "MSS"})
    if not breakers:
        return _empty(sid, name)
    br = breakers[-1]
    direction = br.get("direction")
    if direction not in ("bullish", "bearish"):
        return _empty(sid, name)
    if choch and choch.get("direction") != direction:
        return _empty(sid, name)
    zone = Zone(float(br["low"]), float(br["high"]))
    inv = zone.low if direction == "bullish" else zone.high
    return SetupResult(
        True, direction, zone, _price(analysis) or zone.mid(), inv, 0.78, sid, name,
        reasons=["Breaker retest", "Failed OB polarity flip"],
    )


def choch_mitigation_retest(analysis: dict) -> SetupResult:
    sid, name = "smc.choch_mitigation", "CHoCH, mitigation block retest"
    for direction in ("bullish", "bearish"):
        choch = _latest_event(analysis, {"CHoCH", "MSS"}, direction)
        blocks = analysis.get("mitigation_blocks") or []
        # fallback: mitigated OBs
        if not blocks:
            blocks = [
                o for o in (analysis.get("valid_order_blocks") or [])
                if o.get("status") == "mitigated" and o.get("direction") == direction
            ]
        else:
            blocks = [b for b in blocks if b.get("direction") == direction]
        if not choch or not blocks:
            continue
        b = blocks[-1]
        zone = Zone(float(b["low"]), float(b["high"]))
        inv = zone.low if direction == "bullish" else zone.high
        return SetupResult(
            True, direction, zone, _price(analysis) or zone.mid(), inv, 0.68, sid, name,
            reasons=[f"{choch['kind']}", "Mitigation retest"],
        )
    return _empty(sid, name)


def supply_demand_flip(analysis: dict) -> SetupResult:
    """S/D flip approximated by breaker or OB that flipped polarity."""
    sid, name = "smc.sd_flip", "Supply/demand flip zone retest"
    breakers = analysis.get("breakers") or []
    if not breakers:
        return _empty(sid, name)
    br = breakers[-1]
    direction = br.get("direction")
    if direction not in ("bullish", "bearish"):
        return _empty(sid, name)
    zone = Zone(float(br["low"]), float(br["high"]))
    price = _price(analysis)
    if price and not zone.contains(price, tol=(zone.high - zone.low)):
        # still accept as forming
        pass
    inv = zone.low if direction == "bullish" else zone.high
    return SetupResult(
        True, direction, zone, price or zone.mid(), inv, 0.65, sid, name,
        reasons=["Supply/demand polarity flip", "Retest"],
    )


def ob_fvg_confluence(analysis: dict) -> SetupResult:
    sid, name = "smc.ob_fvg_confluence", "OB + FVG confluence"
    for direction in ("bullish", "bearish"):
        ob = _best_ob(analysis, direction)
        fvg = _best_fvg(analysis, direction)
        if not ob or not fvg:
            continue
        # Intersection
        low = max(float(ob["low"]), float(fvg["low"]))
        high = min(float(ob["high"]), float(fvg["high"]))
        if low >= high:
            continue
        zone = Zone(low, high)
        inv = zone.low if direction == "bullish" else zone.high
        return SetupResult(
            True, direction, zone, _price(analysis) or zone.mid(), inv, 0.88, sid, name,
            reasons=["OB∩FVG confluence"],
        )
    return _empty(sid, name)


SMC_DETECTORS: list[Detector] = [
    bos_pullback_ob,
    bos_pullback_fvg,
    sweep_choch_ob,
    sweep_choch_fvg,
    inducement_sweep_ob,
    failed_ob_breaker,
    choch_mitigation_retest,
    supply_demand_flip,
    ob_fvg_confluence,
]
