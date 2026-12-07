# services/news_filter.py
"""High-impact news filter hook.

No calendar provider is wired by default — callers get a clear result.
Plug in a provider by setting NEWS_FILTER_PROVIDER or registering events
via ``register_events`` (tests / future integrations).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable

from utils.logger import get_logger

log = get_logger("services.news_filter")

# In-memory event store for tests / optional injectors.
_EVENTS: list["NewsEvent"] = []


@dataclass(frozen=True)
class NewsEvent:
    symbol: str  # pair or currency code, e.g. EURUSD / USD
    when: datetime
    impact: str = "high"  # high | medium | low
    title: str = ""


def clear_events() -> None:
    _EVENTS.clear()


def register_events(events: Iterable[NewsEvent]) -> None:
    _EVENTS.extend(events)


def _event_matches_symbol(event: NewsEvent, symbol: str) -> bool:
    sym = (symbol or "").upper().replace("/", "").replace("_", "")
    key = (event.symbol or "").upper().replace("/", "").replace("_", "")
    if not key or key in ("ALL", "*"):
        return True
    if key == sym:
        return True
    # Currency-level events (USD, EUR, ...)
    if len(key) == 3 and key in sym:
        return True
    return False


def is_high_impact_near(
    symbol: str,
    ts: datetime | None = None,
    *,
    minutes: int | None = None,
    before_minutes: int | None = None,
    after_minutes: int | None = None,
) -> dict:
    """Return whether trading should be blocked around high-impact news.

    Uses schema NewsThresholds defaults when before/after not provided.
    """
    try:
        from config.trade_profile import get_profile
        profile_minutes = get_profile().news_block_minutes
    except Exception:
        profile_minutes = 15

    try:
        from schemas.threshold_schema import NewsThresholds
        news_cfg = NewsThresholds()
        default_before = news_cfg.news_block_before_minutes
        default_after = news_cfg.news_block_after_minutes
        avoid = news_cfg.avoid_high_impact_news
        force = news_cfg.high_news_force_no_trade
    except Exception:
        default_before, default_after, avoid, force = 30, 30, True, True

    if minutes is not None:
        before = after = int(minutes)
    else:
        before = int(before_minutes if before_minutes is not None else min(default_before, profile_minutes))
        after = int(after_minutes if after_minutes is not None else min(default_after, profile_minutes))

    now = ts or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    if not avoid:
        return {"blocked": False, "reason": None, "event": None}

    for event in _EVENTS:
        if (event.impact or "").lower() != "high":
            continue
        if not _event_matches_symbol(event, symbol):
            continue
        when = event.when
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        window_start = when - timedelta(minutes=before)
        window_end = when + timedelta(minutes=after)
        if window_start <= now <= window_end:
            reason = (
                f"High-impact news within {before}/{after} min window"
                + (f": {event.title}" if event.title else "")
            )
            log.info("News filter blocked %s: %s", symbol, reason)
            return {
                "blocked": bool(force),
                "reason": reason,
                "event": {
                    "symbol": event.symbol,
                    "when": when.isoformat(),
                    "impact": event.impact,
                    "title": event.title,
                },
            }

    # Fall through to pluggable core provider (Finnhub) when no injected events matched.
    try:
        from core.news.provider import evaluate_news

        ctx = evaluate_news(symbol, horizon_hours=max(before, after) / 60.0 + 1.0)
        if ctx.block:
            title = (ctx.items[0].get("title") if ctx.items else None) or "high-impact event"
            reason = f"High-impact news window: {title}"
            log.info("News filter blocked %s via provider: %s", symbol, reason)
            return {
                "blocked": bool(force),
                "reason": reason,
                "event": ctx.items[0] if ctx.items else None,
                "news_risk": ctx.risk,
                "news_bias": ctx.bias,
                "items": ctx.items,
            }
        if ctx.unavailable:
            return {
                "blocked": False,
                "reason": f"news unavailable: {ctx.unavailable_reason or 'feed down'}",
                "event": None,
                "news_risk": ctx.risk,
                "news_bias": "unavailable",
                "items": [],
                "news_unavailable": True,
            }
        return {
            "blocked": False,
            "reason": None,
            "event": None,
            "news_risk": ctx.risk,
            "news_bias": ctx.bias,
            "items": ctx.items,
        }
    except Exception as exc:
        log.warning("core news provider unavailable: %s", exc)
        return {
            "blocked": False,
            "reason": f"news unavailable: {exc}",
            "event": None,
            "news_unavailable": True,
            "news_risk": 0.55,
            "news_bias": "unavailable",
            "items": [],
        }
