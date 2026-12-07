"""Pluggable economic calendar / news risk layer."""
from __future__ import annotations

import os
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from core.config_loader import get_section
from core.types import NewsContext


class NewsProvider(ABC):
    @abstractmethod
    def upcoming_events(self, symbol: str, horizon_hours: float = 4.0) -> list[dict[str, Any]]:
        raise NotImplementedError


class FinnhubProvider(NewsProvider):
    """Finnhub economic calendar (requires FINNHUB_API_KEY)."""

    def __init__(self, api_key: str | None = None, session: requests.Session | None = None):
        self.api_key = api_key or os.getenv("FINNHUB_API_KEY", "")
        self._session = session

    def upcoming_events(self, symbol: str, horizon_hours: float = 4.0) -> list[dict[str, Any]]:
        if not self.api_key:
            return []
        now = datetime.now(timezone.utc)
        end = now + timedelta(hours=horizon_hours)
        owns = self._session is None
        session = self._session or requests.Session()
        try:
            resp = session.get(
                "https://finnhub.io/api/v1/calendar/economic",
                params={
                    "from": now.strftime("%Y-%m-%d"),
                    "to": end.strftime("%Y-%m-%d"),
                    "token": self.api_key,
                },
                timeout=15.0,
            )
            if resp.status_code >= 400:
                return []
            data = resp.json() or {}
            rows = data.get("economicCalendar") or data.get("data") or []
            sym = symbol.upper().replace("/", "")
            currencies = {sym[:3], sym[3:6]} if len(sym) >= 6 else {sym}
            out = []
            for row in rows:
                ccy = str(row.get("country") or row.get("currency") or "").upper()
                # Finnhub uses country codes; map common ones lightly
                mapped = {"US": "USD", "GB": "GBP", "EU": "EUR", "JP": "JPY", "AU": "AUD", "CA": "CAD", "CH": "CHF", "NZ": "NZD"}.get(ccy, ccy)
                if mapped and mapped not in currencies and ccy not in currencies:
                    continue
                impact = str(row.get("impact") or "").lower()
                if impact not in {"high", "3", "red", "medium", "2"}:
                    continue
                out.append(
                    {
                        "title": row.get("event") or row.get("title") or "Economic event",
                        "impact": "high" if impact in {"high", "3", "red"} else "medium",
                        "currency": mapped or ccy,
                        "time": row.get("time") or row.get("date"),
                        "actual": row.get("actual"),
                        "estimate": row.get("estimate") or row.get("forecast"),
                        "previous": row.get("prev") or row.get("previous"),
                    }
                )
            return out
        except Exception:
            return []
        finally:
            if owns:
                session.close()


class MemoryProvider(NewsProvider):
    """Test/injector provider."""

    def __init__(self, events: list[dict[str, Any]] | None = None):
        self.events = list(events or [])

    def upcoming_events(self, symbol: str, horizon_hours: float = 4.0) -> list[dict[str, Any]]:
        return list(self.events)


def get_provider() -> NewsProvider:
    cfg = get_section("news")
    name = (cfg.get("provider") or "finnhub").lower()
    if name == "finnhub":
        return FinnhubProvider()
    return MemoryProvider()


def evaluate_news(
    symbol: str,
    *,
    direction: str | None = None,
    horizon_hours: float = 4.0,
    provider: NewsProvider | None = None,
    now: datetime | None = None,
) -> NewsContext:
    cfg = get_section("news")
    before = int(cfg.get("block_before_minutes", 30))
    after = int(cfg.get("block_after_minutes", 15))
    provider = provider or get_provider()
    items = provider.upcoming_events(symbol, horizon_hours=horizon_hours)
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    high = [i for i in items if str(i.get("impact", "")).lower() in {"high", "3", "red"}]
    block = False
    risk = 0.0
    bias = "neutral"

    for it in high:
        ts = _parse_time(it.get("time"))
        if ts is None:
            risk = max(risk, 0.4)
            continue
        delta_min = (ts - now).total_seconds() / 60.0
        if -after <= delta_min <= before:
            block = True
            risk = 1.0
            it["influenced"] = True
        elif 0 < delta_min <= horizon_hours * 60:
            risk = max(risk, 0.6)
            it["influenced"] = True
        # actual vs estimate bias
        actual, est = it.get("actual"), it.get("estimate")
        if actual is not None and est is not None and direction:
            try:
                a, e = float(actual), float(est)
                ccy = str(it.get("currency") or "")
                # positive surprise → bullish for that ccy (simplified)
                surprise_up = a > e
                pair = symbol.upper().replace("/", "")
                if len(pair) >= 6 and ccy:
                    base, quote = pair[:3], pair[3:6]
                    if ccy == base:
                        tech_buy = direction.upper() in {"BUY", "BULLISH"}
                        aligned = (surprise_up and tech_buy) or ((not surprise_up) and (not tech_buy))
                    elif ccy == quote:
                        tech_buy = direction.upper() in {"BUY", "BULLISH"}
                        aligned = (surprise_up and not tech_buy) or ((not surprise_up) and tech_buy)
                    else:
                        aligned = None
                    if aligned is True:
                        bias = "aligned"
                    elif aligned is False:
                        bias = "conflict"
            except (TypeError, ValueError):
                pass

    if block:
        bias = "block"
    return NewsContext(risk=risk, bias=bias, items=items, block=block)


def _parse_time(raw: Any) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(raw, tz=timezone.utc)
    text = str(raw).strip()
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def news_alignment_score(ctx: NewsContext) -> float:
    if ctx.block or ctx.bias == "block":
        return 0.0
    if ctx.bias == "conflict":
        return max(0.0, 0.35 - 0.2 * ctx.risk)
    if ctx.bias == "aligned":
        return min(1.0, 0.7 + 0.15)  # modest boost, capped
    return max(0.4, 1.0 - ctx.risk)
