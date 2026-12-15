# engine/intraday_gates.py
"""Hard intraday profile gates: kill zone, ATR/RR levels, spread, news, day limits."""
from __future__ import annotations

from datetime import datetime, time as dtime, timezone

import pandas as pd

from config.trade_profile import TradeProfile, get_profile
from utils.logger import get_logger

log = get_logger("engine.intraday_gates")


def _as_ny_time(ts) -> dtime | None:
    if ts is None:
        return None
    if isinstance(ts, str):
        try:
            ts = pd.Timestamp(ts)
        except Exception:
            return None
    if isinstance(ts, pd.Timestamp):
        if ts.tzinfo is None:
            # Data pipeline normalises to America/New_York naive
            return ts.time()
        return ts.tz_convert("America/New_York").time()
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            return ts.time()
        return ts.astimezone(timezone.utc).astimezone(
            __import__("zoneinfo").ZoneInfo("America/New_York")
        ).time()
    return None


def _in_window(t: dtime, start: dtime, end: dtime) -> bool:
    if start <= end:
        return start <= t < end
    # wraps midnight
    return t >= start or t < end


def active_profile_killzone(ts, profile: TradeProfile | None = None) -> str | None:
    profile = profile or get_profile()
    t = _as_ny_time(ts)
    if t is None:
        return None
    for kz in profile.kill_zones:
        if _in_window(t, kz.start, kz.end):
            return kz.name
    return None


def check_killzone_gate(analysis: dict, profile: TradeProfile | None = None) -> dict:
    profile = profile or get_profile(analysis.get("trading_style"))
    if not profile.require_kill_zone:
        return {"ok": True, "killzone": analysis.get("killzone"), "reason": None}
    ts = analysis.get("last_time")
    kz = active_profile_killzone(ts, profile) or analysis.get("killzone")
    # Only London / NewYork from the profile count — ignore LondonClose etc.
    allowed = {z.name for z in profile.kill_zones}
    if kz in allowed:
        return {"ok": True, "killzone": kz, "reason": None}
    return {
        "ok": False,
        "killzone": kz,
        "reason": "Outside intraday kill zones (London 02:00-05:00 / NY 07:00-10:00 NY)",
    }


def check_spread_vs_sl(
    spread_pips: float | None,
    sl_pips: float | None,
    profile: TradeProfile | None = None,
) -> dict:
    profile = profile or get_profile()
    if sl_pips is None or sl_pips <= 0:
        return {"ok": True, "reason": None, "pct": None, "assumed": False}
    # Live spread unknown (candle feeds carry none): judge with the profile's typical
    # spread instead of skipping the check, so a stop the spread would eat is still vetoed.
    assumed = spread_pips is None
    if assumed:
        spread_pips = float(profile.spread_pips_default)
    pct = 100.0 * float(spread_pips) / float(sl_pips)
    if pct > profile.max_spread_pct_of_sl:
        label = "typical spread" if assumed else "Spread"
        return {
            "ok": False,
            "reason": (
                f"{label} {spread_pips:.1f} pips is {pct:.0f}% of SL "
                f"(max {profile.max_spread_pct_of_sl:.0f}%)"
            ),
            "pct": pct,
            "assumed": assumed,
        }
    return {"ok": True, "reason": None, "pct": pct, "assumed": assumed}


def structure_atr_for_profile(analysis: dict, profile: TradeProfile | None = None) -> float:
    """Prefer M15 ATR injected on analysis; else fall back to entry ATR."""
    profile = profile or get_profile()
    for key in ("structure_atr", "m15_atr", "htf_atr"):
        val = analysis.get(key)
        if val is not None and float(val) > 0:
            return float(val)
    return float(analysis.get("atr") or 0.0)


def apply_level_profile_caps(
    levels: dict,
    analysis: dict,
    direction: str,
    profile: TradeProfile | None = None,
) -> dict:
    """Cap SL by N×ATR; reject TP beyond 1.5×ATR or RR < min."""
    profile = profile or get_profile(analysis.get("trading_style"))
    out = dict(levels)
    reasons: list[str] = []
    price = float(analysis.get("price") or levels.get("entry") or 0)
    atr = structure_atr_for_profile(analysis, profile)
    if not price or atr <= 0:
        out["profile_reject_reasons"] = reasons
        return out

    bullish = direction == "bullish"
    entry = float(levels.get("entry") or price)
    stop = levels.get("stop_loss")
    target = levels.get("take_profit")
    if stop is None or target is None:
        out["profile_reject_reasons"] = reasons
        return out

    stop = float(stop)
    target = float(target)
    stop_dist = abs(entry - stop)
    max_sl = profile.max_sl_atr_mult * atr
    if stop_dist > max_sl:
        # Cap to N×ATR and recompute; if structure was the basis, mark reject if still needed
        capped = max_sl
        stop = entry - capped if bullish else entry + capped
        stop_dist = capped
        out["stop_loss"] = round(stop, 5 if not str(analysis.get("symbol", "")).upper().endswith("JPY") else 3)
        out["stop_basis"] = "structure_atr_cap"
        out["stop_exceeds_cap"] = True
        reasons.append(
            f"SL capped/rejected: structure stop > {profile.max_sl_atr_mult}×ATR"
        )

    tp_dist = abs(target - entry)
    max_tp = profile.max_tp_atr_mult * atr
    if tp_dist > max_tp:
        out["profile_reject"] = True
        reasons.append(
            f"TP distance {tp_dist:.5f} > {profile.max_tp_atr_mult}×ATR ({max_tp:.5f})"
        )

    risk = abs(entry - float(out["stop_loss"]))
    reward = abs(float(out.get("take_profit")) - entry)
    rr = reward / risk if risk > 0 else 0.0
    out["risk_reward"] = round(rr, 2)
    if rr < profile.min_risk_reward:
        out["profile_reject"] = True
        reasons.append(f"RR {rr:.2f} below profile minimum {profile.min_risk_reward}")

    # Pip fields
    symbol = str(analysis.get("symbol", "EURUSD")).upper()
    pip = 0.01 if symbol.endswith("JPY") else 0.0001
    out["sl_pips"] = round(risk / pip, 1)
    out["tp_pips"] = round(reward / pip, 1)
    out["profile_reject_reasons"] = reasons
    if reasons and out.get("stop_exceeds_cap") and "SL capped" in reasons[0]:
        # Wide SL after cap still counts as reject when original was beyond cap
        out["profile_reject"] = True
    return out


def collect_intraday_vetoes(
    analysis: dict,
    levels: dict,
    *,
    spread_ok: bool = True,
    spread_pips: float | None = None,
    profile: TradeProfile | None = None,
    user_id: int | None = None,
    account_id: int | None = None,
) -> list[str]:
    """Return VETO strings for hard intraday profile rules."""
    profile = profile or get_profile(analysis.get("trading_style"))
    if profile.name != "intraday" and analysis.get("trading_style", "intraday") != "intraday":
        return []

    vetoes: list[str] = []

    kz = check_killzone_gate(analysis, profile)
    if not kz["ok"]:
        vetoes.append(f"VETO: {kz['reason']}")

    capped = apply_level_profile_caps(levels, analysis, analysis.get("direction") or "bullish", profile)
    for reason in capped.get("profile_reject_reasons") or []:
        vetoes.append(f"VETO: {reason}")

    sl_pips = capped.get("sl_pips") or levels.get("sl_pips")
    if spread_pips is None:
        spread_pips = analysis.get("spread_pips")
    spread_gate = check_spread_vs_sl(spread_pips, sl_pips, profile)
    if not spread_gate["ok"]:
        vetoes.append(f"VETO: {spread_gate['reason']}")
    if not spread_ok:
        vetoes.append("VETO: spread exceeds threshold")

    try:
        from services.news_filter import is_high_impact_near
        ts = analysis.get("last_time")
        if isinstance(ts, pd.Timestamp):
            ts = ts.to_pydatetime()
        news = is_high_impact_near(
            analysis.get("symbol", ""),
            ts,
            minutes=profile.news_block_minutes,
        )
        if news.get("blocked"):
            vetoes.append(f"VETO: {news['reason']}")
    except Exception as exc:
        log.debug("news filter unavailable: %s", exc)

    try:
        from services.day_limits import check_day_limits
        day = check_day_limits(
            analysis.get("symbol", ""),
            user_id=user_id,
            account_id=account_id,
            profile=profile,
        )
        if not day.get("allowed"):
            vetoes.append(f"VETO: {day['reason']}")
    except Exception as exc:
        log.debug("day limits unavailable: %s", exc)

    return vetoes
