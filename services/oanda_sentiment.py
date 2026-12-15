# services/oanda_sentiment.py
"""OANDA client positioning (position book) and order book: SENTIMENT CONTEXT ONLY.

These numbers describe what OANDA's retail clients hold and where their pending
orders sit. They are shown next to a signal for context and never change its
direction, confidence or size. OANDA publishes a new snapshot every 20 minutes
and only for major instruments, so a missing book is normal and is reported as
"unavailable" (never faked).
"""
from __future__ import annotations

import threading
import time

from utils.logger import get_logger

log = get_logger("services.oanda_sentiment")

CACHE_SECONDS = 20 * 60
NEAR_PRICE_PCT = 0.5  # clusters within ±0.5 % of the snapshot price
_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()


def _book(kind: str, instrument: str) -> dict | None:
    from services.market_pricing import _get
    data = _get(f"/v3/instruments/{instrument}/{kind}")
    return data.get(kind)


def _summarise(book: dict, label: str) -> dict:
    price = float(book["price"])
    buckets = book.get("buckets") or []
    longs = sum(float(b.get("longCountPercent", 0)) for b in buckets)
    shorts = sum(float(b.get("shortCountPercent", 0)) for b in buckets)
    total = longs + shorts or 1.0
    lo, hi = price * (1 - NEAR_PRICE_PCT / 100), price * (1 + NEAR_PRICE_PCT / 100)
    near = [b for b in buckets if lo <= float(b["price"]) <= hi]
    clusters = sorted(
        near,
        key=lambda b: float(b.get("longCountPercent", 0)) + float(b.get("shortCountPercent", 0)),
        reverse=True,
    )[:3]
    return {
        "source": f"OANDA {label}",
        "time": book.get("time"),
        "price": price,
        "long_pct": round(longs / total * 100, 1),
        "short_pct": round(shorts / total * 100, 1),
        "clusters_near_price": [
            {
                "price": float(b["price"]),
                "long_pct": float(b.get("longCountPercent", 0)),
                "short_pct": float(b.get("shortCountPercent", 0)),
            }
            for b in clusters
        ],
    }


def get_sentiment(symbol: str) -> dict:
    """{"available", "positioning", "orders", "note"} — context only, never a trade input."""
    from services.market_pricing import _config, _instrument

    symbol = symbol.upper()
    token, _ = _config()
    if not token:
        return {"available": False, "note": "Sentiment unavailable: OANDA is not configured."}
    now = time.time()
    with _lock:
        hit = _cache.get(symbol)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1]

    instrument = _instrument(symbol)
    out: dict = {"available": False, "context_only": True}
    errors = []
    for kind, key, label in (("positionBook", "positioning", "position book"),
                             ("orderBook", "orders", "order book")):
        try:
            book = _book(kind, instrument)
            if book and book.get("buckets"):
                out[key] = _summarise(book, label)
                out["available"] = True
            else:
                errors.append(f"{label}: empty")
        except Exception as exc:  # 400/404 for instruments without books, network, ...
            status = getattr(getattr(exc, "response", None), "status_code", None)
            errors.append(f"{label}: not published for this pair" if status in (400, 404)
                          else f"{label}: {str(exc)[:80]}")
    pos = out.get("positioning")
    if pos:
        crowd = "long" if pos["long_pct"] >= 60 else "short" if pos["short_pct"] >= 60 else None
        out["note"] = (
            f"OANDA clients are {pos['long_pct']}% long / {pos['short_pct']}% short"
            + (f" (crowded {crowd}; retail crowding is often contrarian)" if crowd else "")
            + ". Context only: it does not change this signal."
        )
    else:
        out["note"] = "Sentiment unavailable for this pair (" + "; ".join(errors) + ")."
    if errors:
        out["errors"] = errors
    with _lock:
        _cache[symbol] = (now, out)
    return out
