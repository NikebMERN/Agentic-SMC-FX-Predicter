# engine/chart_overlays.py
"""Chart payload: candles + the analysis drawn on them + what a WAIT is waiting for.

Everything is expressed in UTC epoch seconds so any chart library can plot it.
The engine's candle clock is New York (DATA_TZ); conversion happens here once.

`waiting_for` turns the vetoes behind a WAIT_FOR_CONFIRMATION into concrete,
drawable conditions (a zone to refine into, a level to break, a pool to sweep,
a time window). `limit_plan` is the same idea as a pending order the user can
place now: entry inside the aligned zone, stop beyond it, target unchanged.
It is a plan, never an order: nothing is sent to a broker.
"""
from __future__ import annotations

from datetime import datetime, time as dtime, timedelta, timezone

import pandas as pd

from utils.config import DATA_TZ

MIN_RR = 1.5
KILL_ZONES_NY = ((dtime(2, 0), dtime(5, 0), "London kill zone"), (dtime(7, 0), dtime(10, 0), "New York kill zone"))


def _epoch(ts) -> int | None:
    if ts is None or (isinstance(ts, float) and pd.isna(ts)):
        return None
    t = pd.Timestamp(ts)
    if t.tzinfo is None:
        t = t.tz_localize(DATA_TZ, ambiguous=False, nonexistent="shift_forward")
    return int(t.tz_convert("UTC").timestamp())


def _pip(symbol: str) -> float:
    s = symbol.upper()
    if s.startswith("XAU"):
        return 0.01
    return 0.01 if s.endswith("JPY") else 0.0001


def _bull(direction) -> bool | None:
    d = str(direction or "").lower()
    if d in ("bullish", "buy", "long", "buy_bias"):
        return True
    if d in ("bearish", "sell", "short", "sell_bias"):
        return False
    return None


def _aligned_zones(analysis: dict, bull: bool, price: float) -> list[dict]:
    """Untouched OB/FVG/breaker zones on the correct side of price for the bias."""
    want = "bullish" if bull else "bearish"
    out = []
    for kind, rows in (("Order block", analysis.get("valid_order_blocks") or []),
                       ("FVG", [g for g in analysis.get("fvgs") or [] if g.get("status") != "filled"]),
                       ("Breaker", analysis.get("breakers") or [])):
        for z in rows:
            if z.get("direction") != want:
                continue
            lo, hi = float(z["low"]), float(z["high"])
            if (bull and hi < price) or (not bull and lo > price):
                out.append({"kind": kind, "low": lo, "high": hi, "time": z.get("time")})
    out.sort(key=lambda z: abs(((z["low"] + z["high"]) / 2) - price))
    return out


def _next_kill_zone(now_ny: datetime) -> tuple[str, datetime]:
    for day in range(0, 4):
        d = (now_ny + timedelta(days=day)).date()
        if d.weekday() == 5:
            continue
        for start, _end, name in KILL_ZONES_NY:
            begin = datetime.combine(d, start, tzinfo=now_ny.tzinfo)
            if begin > now_ny and not (d.weekday() == 6 and start < dtime(17, 0)):
                return name, begin
    return KILL_ZONES_NY[0][2], now_ny + timedelta(days=1)


def build_waiting_for(analysis: dict, decision: dict, symbol: str, data_valid: bool = True) -> dict | None:
    if decision.get("action") != "WAIT_FOR_CONFIRMATION":
        return None
    bull = _bull(decision.get("direction"))
    price = float(analysis.get("price") or 0)
    if bull is None or price <= 0:
        return None
    reasons = [str(r).replace("VETO: ", "") for r in (decision.get("no_trade_reasons") or decision.get("vetoes") or [])]
    text = " | ".join(reasons).lower()
    pip = _pip(symbol)
    conditions: list[dict] = []
    zones = _aligned_zones(analysis, bull, price)

    if zones:
        z = zones[0]
        conditions.append({
            "type": "zone",
            "label": f"Retrace into the {'bullish' if bull else 'bearish'} {z['kind']}",
            "detail": f"{z['low']:.5g} – {z['high']:.5g} ({abs(price - (z['high'] if bull else z['low'])) / pip:.1f} pips away)",
            "low": z["low"], "high": z["high"], "time": _epoch(z["time"]),
        })

    if "mss" in text or "choch" in text or "displac" in text:
        swings = analysis.get("swings")
        level = None
        if isinstance(swings, pd.DataFrame) and not swings.empty:
            kind = "high" if bull else "low"
            side = swings[(swings["kind"] == kind)]
            side = side[side["price"] > price] if bull else side[side["price"] < price]
            if not side.empty:
                level = float(side.iloc[-1]["price"])
        if level:
            conditions.append({
                "type": "break",
                "label": f"Displaced candle {'closing above' if bull else 'closing below'} the last swing {'high' if bull else 'low'} (MSS/CHoCH)",
                "detail": f"close {'>' if bull else '<'} {level:.5g}",
                "price": level,
            })

    if "sweep" in text:
        pools = [p for p in analysis.get("pools") or []
                 if not p.get("swept") and p.get("side") == ("sellside" if bull else "buyside")]
        pools = [p for p in pools if (p["level"] < price if bull else p["level"] > price)]
        if pools:
            lvl = max(p["level"] for p in pools) if bull else min(p["level"] for p in pools)
            conditions.append({
                "type": "sweep",
                "label": f"Sweep of {'sell-side' if bull else 'buy-side'} liquidity then rejection",
                "detail": f"wick {'below' if bull else 'above'} {lvl:.5g}",
                "price": float(lvl),
            })

    pd_range = analysis.get("dealing_range") or {}
    if ("discount" in text or "premium" in text or "equilibrium" in text) and pd_range.get("low") and pd_range.get("high"):
        eq = (float(pd_range["low"]) + float(pd_range["high"])) / 2
        conditions.append({
            "type": "level",
            "label": f"Price back in {'discount (below' if bull else 'premium (above'} equilibrium)",
            "detail": f"{'<' if bull else '>'} {eq:.5g}",
            "price": eq,
        })

    if "kill zone" in text or "killzone" in text:
        now_ny = datetime.now(timezone.utc).astimezone(pd.Timestamp.now(tz=DATA_TZ).tzinfo)
        name, begin = _next_kill_zone(now_ny)
        conditions.append({
            "type": "time",
            "label": f"Wait for the {name}",
            "detail": f"opens {begin.astimezone(timezone.utc).strftime('%a %H:%M UTC')}",
            "at": int(begin.timestamp()),
        })

    stop = decision.get("stop_loss") or decision.get("invalidation_price")
    target = decision.get("take_profit") or decision.get("target_liquidity")
    if ("risk/reward" in text or "rr " in text) and stop and target:
        better = (float(target) + MIN_RR * float(stop)) / (1 + MIN_RR)
        conditions.append({
            "type": "level",
            "label": f"Better entry for 1:{MIN_RR} reward:risk",
            "detail": f"{'at or below' if bull else 'at or above'} {better:.5g}",
            "price": better,
        })

    # Never offer an order "to place now" priced from stale or broken candles.
    limit_plan = _limit_plan(zones, bull, price, target, analysis, symbol) if data_valid else None
    other = [r for r in reasons if not any(k in r.lower() for k in
             ("refine", "mss", "choch", "displac", "sweep", "discount", "premium", "equilibrium",
              "kill zone", "risk/reward", "rr "))]
    return {
        "direction": "BUY" if bull else "SELL",
        "conditions": conditions,
        "other_reasons": other,
        "limit_plan": limit_plan,
        "summary": (
            "Waiting for: " + "; ".join(c["label"] for c in conditions)
            if conditions else "Waiting for: " + ("; ".join(reasons[:2]) or "confirmation")
        ),
    }


def _limit_plan(zones, bull, price, target, analysis, symbol) -> dict | None:
    """A pending-order version of the setup: enter at the zone, stop beyond it."""
    if not zones:
        return None
    z = zones[0]
    pip = _pip(symbol)
    atr = float(analysis.get("atr") or 0)
    spread = float(analysis.get("spread_pips") or 0)
    buffer = max(0.25 * atr, 2 * pip) + spread * pip
    entry = (z["low"] + z["high"]) / 2
    stop = z["low"] - buffer if bull else z["high"] + buffer
    # Never tighter than 5 pips or than a stop where the spread is > 15 % of it.
    min_dist = max(5.0, spread / 0.15) * pip
    if abs(entry - stop) < min_dist:
        stop = entry - min_dist if bull else entry + min_dist
    if target is None:
        pools = [p["level"] for p in analysis.get("pools") or []
                 if not p.get("swept") and p.get("side") == ("buyside" if bull else "sellside")
                 and (p["level"] > price if bull else p["level"] < price)]
        target = (min(pools) if bull else max(pools)) if pools else None
    if target is None:
        return None
    target = float(target)
    risk, reward = abs(entry - stop), abs(target - entry)
    if risk <= 0 or (bull and target <= entry) or (not bull and target >= entry):
        return None
    rr = reward / risk
    return {
        "order": "BUY LIMIT" if bull else "SELL LIMIT",
        "entry": round(entry, 5),
        "stop_loss": round(stop, 5),
        "take_profit": round(target, 5),
        "risk_reward": round(rr, 2),
        "sl_pips": round(risk / pip, 1),
        "tp_pips": round(reward / pip, 1),
        "zone": f"{z['kind']} {z['low']:.5g}–{z['high']:.5g}",
        "valid_hours": 4,
        "acceptable": rr >= MIN_RR,
        "note": (
            "Pending order you can place now; it only fills if price returns to the zone. "
            "Cancel it if it has not filled in 4 hours or price breaks the stop first."
            if rr >= MIN_RR else
            f"Reward:risk {rr:.2f} is below {MIN_RR}: not recommended."
        ),
    }


def build_chart(analysis: dict, decision: dict, symbol: str, interval: str, bars: int = 160,
                waiting_for: dict | None = None) -> dict:
    df = analysis.get("df")
    if df is None or getattr(df, "empty", True):
        return {"candles": []}
    view = df.tail(bars)
    first_pos = len(df) - len(view)
    start_epoch = _epoch(view.index[0])
    candles = [
        {"time": _epoch(ts), "open": float(r["Open"]), "high": float(r["High"]),
         "low": float(r["Low"]), "close": float(r["Close"])}
        for ts, r in view.iterrows()
    ]

    def visible_start(t):
        e = _epoch(t)
        return max(e, start_epoch) if e else start_epoch

    zones = []
    for z in (analysis.get("valid_order_blocks") or [])[-6:]:
        zones.append({"kind": "ob", "label": f"{z['direction'][:4].title()} OB", "bull": z["direction"] == "bullish",
                      "low": z["low"], "high": z["high"], "from": visible_start(z.get("time"))})
    for g in [g for g in analysis.get("fvgs") or [] if g.get("status") != "filled"][-6:]:
        zones.append({"kind": "fvg", "label": f"{g['direction'][:4].title()} FVG", "bull": g["direction"] == "bullish",
                      "low": g["low"], "high": g["high"], "from": visible_start(g.get("time"))})
    for b in (analysis.get("breakers") or [])[-3:]:
        zones.append({"kind": "breaker", "label": "Breaker", "bull": b["direction"] == "bullish",
                      "low": b["low"], "high": b["high"], "from": visible_start(b.get("time"))})
    ote = analysis.get("ote") or {}
    if ote.get("low") and ote.get("high"):
        zones.append({"kind": "ote", "label": "OTE", "bull": ote.get("direction") == "bullish",
                      "low": ote["low"], "high": ote["high"], "from": start_epoch})

    levels = []
    for p in (analysis.get("pools") or []):
        if p.get("swept"):
            continue
        levels.append({"kind": "liquidity", "price": p["level"],
                       "label": "BSL" if p["side"] == "buyside" else "SSL"})
    levels = sorted(levels, key=lambda lv: abs(lv["price"] - float(analysis.get("price") or 0)))[:6]
    dr = analysis.get("dealing_range") or {}
    if dr.get("low") and dr.get("high"):
        levels.append({"kind": "eq", "price": (dr["low"] + dr["high"]) / 2, "label": "EQ (50%)"})
    for key, label in (("pdh", "PDH"), ("pdl", "PDL")):
        v = (analysis.get("pdh_pdl") or {}).get(key)
        if v:
            levels.append({"kind": "session", "price": v, "label": label})
    action = str(decision.get("action") or "").upper()
    tradeable = action.startswith(("BUY", "SELL"))
    for key, label, kind in (("entry", "Entry", "entry"), ("stop_loss", "SL", "sl"), ("take_profit", "TP", "tp")):
        v = decision.get(key)
        if v and tradeable:
            levels.append({"kind": kind, "price": float(v), "label": label})

    markers = []
    for ev in (analysis.get("structure") or {}).get("events") or []:
        if ev.get("pos", -1) >= first_pos:
            markers.append({"time": _epoch(ev.get("time")), "kind": ev["kind"],
                            "bull": ev.get("direction") == "bullish", "price": ev.get("level"),
                            "text": ev["kind"] + ("*" if ev.get("displacement") else "")})
    for s in analysis.get("sweeps") or []:
        if s.get("pos", -1) >= first_pos:
            markers.append({"time": _epoch(s.get("time")), "kind": "sweep",
                            "bull": s.get("bias") == "bullish", "price": s.get("level"),
                            "text": "Sweep"})
    markers = sorted([m for m in markers if m["time"]], key=lambda m: m["time"])

    return {
        "symbol": symbol,
        "interval": interval,
        "candles": candles,
        "zones": zones,
        "levels": levels,
        "markers": markers,
        "waiting_for": waiting_for,
        "premium_discount": analysis.get("premium_discount"),
        "timezone": "UTC",
        "action": action,
    }
