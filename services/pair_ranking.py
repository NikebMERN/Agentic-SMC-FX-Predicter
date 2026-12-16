# services/pair_ranking.py
"""Order the currency-pair list: alphabetic, tradeable-now, majors, spread, volatility, popular.

"Tradeable now" scores each pair 0-100 from:
  * session activity: is each currency's home session open (DST-aware), London/NY overlap
  * kill zones (London 02-05, New York 07-10 New York time) for EUR/GBP/USD/CHF/CAD pairs
  * liquidity tier (majors > minors > exotics)
  * live OANDA spread relative to price (when available) and OANDA's tradeable flag
The weekend (Friday 17:00 to Sunday 17:00 New York) scores 0 with status "closed".
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from utils.logger import get_logger

log = get_logger("services.pair_ranking")

SORT_METHODS = {
    "tradeable": "Best to trade now",
    "alphabetic": "Alphabetic (A-Z)",
    "majors": "Majors first",
    "spread": "Tightest spread",
    "volatility": "Most volatile (ATR)",
    "popular": "Most analyzed (7 days)",
}
DEFAULT_SORT = "tradeable"

NY = ZoneInfo("America/New_York")
# (timezone, open hour, close hour) in local time
SESSIONS = {
    "sydney": (ZoneInfo("Australia/Sydney"), 7, 16),
    "tokyo": (ZoneInfo("Asia/Tokyo"), 9, 18),
    "london": (ZoneInfo("Europe/London"), 8, 17),
    "new_york": (NY, 8, 17),
}
CURRENCY_SESSION = {
    "AUD": "sydney", "NZD": "sydney",
    "JPY": "tokyo", "CNH": "tokyo", "HKD": "tokyo", "SGD": "tokyo", "KRW": "tokyo",
    "TWD": "tokyo", "MYR": "tokyo", "PHP": "tokyo", "IDR": "tokyo", "VND": "tokyo",
    "THB": "tokyo", "INR": "tokyo",
    "EUR": "london", "GBP": "london", "CHF": "london", "SEK": "london", "NOK": "london",
    "DKK": "london", "PLN": "london", "HUF": "london", "CZK": "london", "ZAR": "london",
    "TRY": "london", "ILS": "london", "SAR": "london", "AED": "london", "QAR": "london",
    "KWD": "london", "BHD": "london", "OMR": "london", "EGP": "london", "NGN": "london",
    "KES": "london", "ETB": "london",
    "USD": "new_york", "CAD": "new_york", "MXN": "new_york", "BRL": "new_york",
    "XAU": "london",  # gold: London fix and the London/New York overlap carry the volume
}
G8 = {"USD", "EUR", "JPY", "GBP", "CHF", "CAD", "AUD", "NZD"}
MAJORS = {"EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD"}
KILLZONE_CCY = {"EUR", "GBP", "USD", "CHF", "CAD"}

_vol_cache: dict[str, tuple[float, float | None]] = {}
_vol_lock = threading.Lock()
VOL_TTL_SECONDS = 600


def market_closed(now: datetime) -> bool:
    ny = now.astimezone(NY)
    wd, h = ny.weekday(), ny.hour  # Mon=0 .. Sun=6
    if wd == 5:
        return True
    if wd == 4 and h >= 17:
        return True
    if wd == 6 and h < 17:
        return True
    return False


def open_sessions(now: datetime) -> set[str]:
    out = set()
    for name, (tz, start, end) in SESSIONS.items():
        local = now.astimezone(tz)
        if local.weekday() < 5 and start <= local.hour < end:
            out.add(name)
    return out


def in_kill_zone(now: datetime) -> str | None:
    h = now.astimezone(NY).hour
    if 2 <= h < 5:
        return "London kill zone"
    if 7 <= h < 10:
        return "New York kill zone"
    return None


def liquidity_tier(symbol: str) -> float:
    if symbol in MAJORS:
        return 1.0
    if symbol == "XAUUSD":
        return 0.9  # deep market, but wider spread than the majors
    base, quote = symbol[:3], symbol[3:6]
    if base in G8 and quote in G8:
        return 0.8
    return 0.4


def _atr_pct(symbol: str) -> float | None:
    """Average true range of the last 96 cached 15-minute candles, as % of price."""
    now = time.time()
    with _vol_lock:
        hit = _vol_cache.get(symbol)
        if hit and now - hit[0] < VOL_TTL_SECONDS:
            return hit[1]
    value = None
    try:
        import pandas as pd
        from engine.data import DATA_DIR

        path = os.path.join(DATA_DIR, f"{symbol}_15min.csv")
        if os.path.exists(path):
            df = pd.read_csv(path).tail(97)
            high, low, close = df["High"], df["Low"], df["Close"]
            prev = close.shift(1)
            tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
            atr = float(tr.tail(96).mean())
            last = float(close.iloc[-1])
            value = round(atr / last * 100.0, 4) if last else None
    except Exception as exc:
        log.debug("ATR for %s unavailable: %s", symbol, exc)
    with _vol_lock:
        _vol_cache[symbol] = (now, value)
    return value


def _popularity(days: int = 7) -> dict[str, int]:
    try:
        from sqlalchemy import func
        from db.models import PredictionReview
        from db.session import SessionLocal

        cutoff = datetime.utcnow() - timedelta(days=days)
        db = SessionLocal()
        try:
            rows = (
                db.query(PredictionReview.symbol, func.count(PredictionReview.id))
                .filter(PredictionReview.created_at >= cutoff)
                .group_by(PredictionReview.symbol)
                .all()
            )
            return {s.upper(): int(n) for s, n in rows}
        finally:
            db.close()
    except Exception as exc:
        log.debug("popularity unavailable: %s", exc)
        return {}


def score_pair(symbol: str, now: datetime, sessions: set[str], live: dict | None) -> dict:
    base, quote = symbol[:3], symbol[3:6]
    reasons: list[str] = []
    if market_closed(now):
        return {"score": 0.0, "status": "closed", "reasons": ["Market closed (weekend)"]}
    if live is not None and not live.get("tradeable", True):
        return {"score": 0.0, "status": "halted", "reasons": ["Not tradeable at the broker right now"]}

    home = [CURRENCY_SESSION.get(c) for c in (base, quote)]
    active = [s for s in home if s and s in sessions]
    if len(active) == 2:
        activity = 1.0
        reasons.append("Both currencies' sessions open")
    elif len(active) == 1:
        activity = 0.6
        reasons.append(f"{active[0].replace('_', ' ').title()} session open")
    else:
        activity = 0.2
        reasons.append("Home sessions closed (thin liquidity)")
    if {"london", "new_york"} <= sessions and ({base, quote} & KILLZONE_CCY):
        activity = min(1.0, activity + 0.15)
        reasons.append("London/New York overlap")

    liquidity = liquidity_tier(symbol)
    if live and live.get("spread_bps") is not None:
        spread_score = max(0.0, min(1.0, 1.0 - float(live["spread_bps"]) / 5.0))
        reasons.append(f"Live spread {live['spread_pips']} pips")
    else:
        spread_score = 0.5  # unknown: neither rewarded nor fully penalised
        reasons.append("Live spread unknown")

    score = 100.0 * (0.45 * activity + 0.25 * liquidity + 0.30 * spread_score)
    kz = in_kill_zone(now)
    if kz and ({base, quote} & KILLZONE_CCY):
        score += 8.0
        reasons.append(kz)
    # Trading cost scales the whole score: a wide spread makes an otherwise
    # active pair a poor intraday candidate (2 bps free, 12+ bps -> x0.2).
    if live and live.get("spread_bps") is not None:
        cost_factor = max(0.2, min(1.0, 1.0 - (float(live["spread_bps"]) - 2.0) / 10.0))
        if cost_factor < 1.0:
            score *= cost_factor
            reasons.append("Wide spread for intraday")
    return {"score": round(min(score, 100.0), 1), "status": "open", "reasons": reasons}


def rank_pairs(
    pairs: list[str],
    sort: str = DEFAULT_SORT,
    *,
    now: datetime | None = None,
    live_prices: dict[str, dict] | None = None,
) -> dict:
    """Return {"sort", "pairs": [symbols in order], "details": [...], "spreads_live": bool}."""
    sort = sort if sort in SORT_METHODS else DEFAULT_SORT
    now = now or datetime.now(timezone.utc)
    pairs = [p.upper() for p in pairs]

    if live_prices is None:
        live_prices = {}
        if sort in ("tradeable", "spread"):
            from services.market_pricing import get_live_prices
            live_prices = get_live_prices(pairs)
    sessions = open_sessions(now)
    popularity = _popularity() if sort == "popular" else {}

    details = []
    for sym in pairs:
        live = live_prices.get(sym)
        row = {"symbol": sym, "tier": liquidity_tier(sym)}
        row.update(score_pair(sym, now, sessions, live))
        row["spread_pips"] = live.get("spread_pips") if live else None
        row["spread_bps"] = live.get("spread_bps") if live else None
        if sort == "volatility":
            row["atr_pct"] = _atr_pct(sym)
        if sort == "popular":
            row["analyses_7d"] = popularity.get(sym, 0)
        details.append(row)

    def missing_last(value, reverse=False):
        if value is None:
            return (1, 0.0)
        return (0, -value if reverse else value)

    if sort == "alphabetic":
        details.sort(key=lambda r: r["symbol"])
    elif sort == "majors":
        details.sort(key=lambda r: (-r["tier"], r["symbol"]))
    elif sort == "spread":
        details.sort(key=lambda r: (missing_last(r["spread_bps"]), r["symbol"]))
    elif sort == "volatility":
        details.sort(key=lambda r: (missing_last(r.get("atr_pct"), reverse=True), r["symbol"]))
    elif sort == "popular":
        details.sort(key=lambda r: (-r.get("analyses_7d", 0), r["symbol"]))
    else:
        details.sort(key=lambda r: (-r["score"], -r["tier"], r["symbol"]))

    return {
        "sort": sort,
        "sort_methods": SORT_METHODS,
        "pairs": [r["symbol"] for r in details],
        "details": details,
        "spreads_live": bool(live_prices),
        "open_sessions": sorted(sessions),
        "market_closed": market_closed(now),
        "generated_at": now.isoformat(),
    }
