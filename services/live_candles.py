# services/live_candles.py
"""Newest candles for the live chart, including the candle that is still forming.

The analysis chart is a snapshot; the page polls this to keep the last candle moving,
append new candles as they open, and count down to the candle close. Data comes
straight from OANDA (one small request, cached a couple of seconds per pair and
timeframe so many viewers cost one upstream call).
"""
from __future__ import annotations

import threading
import time

import requests

from utils.logger import get_logger

log = get_logger("services.live_candles")

CACHE_SECONDS = 2.0
MAX_CANDLES = 500
INTERVAL_SECONDS = {
    "1min": 60, "5min": 300, "15min": 900, "30min": 1800,
    "60min": 3600, "240min": 14400, "daily": 86400, "day": 86400,
}

_cache: dict[tuple, tuple[float, dict]] = {}
_lock = threading.Lock()


class LiveCandlesUnavailable(RuntimeError):
    pass


def interval_seconds(interval: str) -> int:
    try:
        return INTERVAL_SECONDS[interval]
    except KeyError:
        raise ValueError(f"Unsupported interval {interval!r}") from None


def _fetch(symbol: str, interval: str, since: int | None, count: int | None = None) -> list[dict]:
    from engine.data import OANDA_GRANULARITY, to_oanda_instrument
    from services import feed_guard
    from services.market_pricing import _config, _request

    if not _config()[0]:
        raise LiveCandlesUnavailable("OANDA_API_KEY is not set")
    params = {"granularity": OANDA_GRANULARITY[interval], "price": "M"}
    if since:
        params.update({"from": str(int(since)), "count": MAX_CANDLES})
    else:
        params["count"] = max(1, min(int(count or 3), MAX_CANDLES))
    try:
        r = _request(f"/v3/instruments/{to_oanda_instrument(symbol)}/candles", timeout=8, **params)
        if r.status_code == 401:
            raise feed_guard.oanda_key_rejected()
    except (feed_guard.ProviderBlocked, requests.RequestException) as exc:
        raise LiveCandlesUnavailable(str(exc)) from exc
    if r.status_code != 200:
        raise LiveCandlesUnavailable(f"OANDA HTTP {r.status_code}")
    feed_guard.clear("oanda")
    out = []
    for c in r.json().get("candles") or []:
        mid = c.get("mid") or {}
        try:
            t = int(float(c["time"])) if str(c["time"]).replace(".", "").isdigit() else None
        except (KeyError, ValueError):
            t = None
        if t is None:
            from datetime import datetime
            t = int(datetime.fromisoformat(str(c["time"])[:19] + "+00:00").timestamp())
        out.append({
            "time": t,
            "open": float(mid["o"]), "high": float(mid["h"]),
            "low": float(mid["l"]), "close": float(mid["c"]),
            "complete": bool(c.get("complete")),
        })
    return out


def _saved(symbol: str, interval: str, count: int) -> list[dict]:
    """The newest candles already on this server, for when the live feed is down."""
    from engine.chart_overlays import _epoch
    from engine.data import _resample_cached, load_cached

    df = load_cached(symbol, interval)
    if df is None or df.empty:
        resampled = _resample_cached(symbol, interval)
        if resampled is None:
            return []
        df = resampled[0]
    bars: dict[int, dict] = {}  # keyed by time: the clock change repeats an hour
    for ts, r in df.tail(count).iterrows():
        t = _epoch(ts)
        bars[t] = {"time": t, "open": float(r["Open"]), "high": float(r["High"]),
                   "low": float(r["Low"]), "close": float(r["Close"]), "complete": True}
    return [bars[t] for t in sorted(bars)]


def latest(symbol: str, interval: str, since: int | None = None, count: int | None = None) -> dict:
    """{candles, interval_seconds, closes_at, server_time} for the chart.

    candles: every candle that opened at or after `since` (bounded), else the last few.
    closes_at: epoch second the forming candle closes.
    stale: True when the live feed is down and these are saved candles, which are only
    used to fill a chart (no `since`), never to extend a live one."""
    step = interval_seconds(interval)
    # Round `since` to the candle grid so many clients share one cache entry.
    since_key = (int(since) // step) * step if since else None
    count = None if since_key else max(1, min(int(count or 3), MAX_CANDLES))
    key = (symbol, interval, since_key, count)
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < (CACHE_SECONDS if not count or count <= 3 else 10):
            return hit[1]
    stale = False
    try:
        candles = _fetch(symbol, interval, since_key, count)
    except LiveCandlesUnavailable as exc:
        candles = _saved(symbol, interval, count) if count else []
        if not candles:
            raise
        stale = True
        log.info("Serving saved %s %s candles: %s", symbol, interval, exc)
    forming = next((c for c in reversed(candles) if not c["complete"]), None)
    last_open = (forming or (candles[-1] if candles else None) or {}).get("time")
    out = {
        "symbol": symbol,
        "interval": interval,
        "interval_seconds": step,
        "candles": candles,
        "closes_at": (last_open + step) if last_open and not stale else None,
        "stale": stale,
        "server_time": int(now),
    }
    with _lock:
        _cache[key] = (now, out)
        if len(_cache) > 2000:
            _cache.clear()
    return out
