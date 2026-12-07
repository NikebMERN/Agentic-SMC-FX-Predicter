"""Pluggable economic calendar / headlines providers."""
from __future__ import annotations

import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from core.config_loader import section


@dataclass
class CalendarEvent:
    when: datetime
    currency: str
    title: str
    impact: str = "medium"  # high|medium|low
    actual: float | str | None = None
    forecast: float | str | None = None
    previous: float | str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "when": self.when.isoformat(),
            "currency": self.currency,
            "title": self.title,
            "impact": self.impact,
            "actual": self.actual,
            "forecast": self.forecast,
            "previous": self.previous,
        }


@dataclass
class Headline:
    title: str
    published: datetime | None = None
    currencies: list[str] = field(default_factory=list)
    sentiment: float = 0.0  # -1..1
    impact: str = "low"
    source: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "published": self.published.isoformat() if self.published else None,
            "currencies": self.currencies,
            "sentiment": self.sentiment,
            "impact": self.impact,
            "source": self.source,
        }


class NewsProvider(ABC):
    name: str = "base"

    @abstractmethod
    def calendar(self, symbol: str, horizon_hours: float = 4.0) -> list[CalendarEvent]:
        ...

    @abstractmethod
    def headlines(self, symbol: str, limit: int = 10) -> list[Headline]:
        ...


class NoneProvider(NewsProvider):
    name = "none"

    def calendar(self, symbol: str, horizon_hours: float = 4.0) -> list[CalendarEvent]:
        return []

    def headlines(self, symbol: str, limit: int = 10) -> list[Headline]:
        return []


class FinnhubProvider(NewsProvider):
    name = "finnhub"

    def __init__(self, api_key: str | None = None):
        self.api_key = api_key or os.getenv("FINNHUB_API_KEY", "")

    def calendar(self, symbol: str, horizon_hours: float = 4.0) -> list[CalendarEvent]:
        if not self.api_key:
            return []
        try:
            import urllib.request
            import json
            from datetime import timedelta
            now = datetime.now(timezone.utc)
            end = now + timedelta(hours=horizon_hours + 24)
            url = (
                f"https://finnhub.io/api/v1/calendar/economic"
                f"?from={now.date()}&to={end.date()}&token={self.api_key}"
            )
            with urllib.request.urlopen(url, timeout=8) as resp:
                data = json.loads(resp.read().decode())
            events = []
            for row in (data.get("economicCalendar") or [])[:50]:
                cur = str(row.get("country") or row.get("currency") or "").upper()
                impact = str(row.get("impact") or "medium").lower()
                when_s = row.get("time") or row.get("date")
                try:
                    when = datetime.fromisoformat(str(when_s).replace("Z", "+00:00"))
                except Exception:
                    continue
                events.append(
                    CalendarEvent(
                        when=when,
                        currency=cur[:3] if cur else "",
                        title=str(row.get("event") or row.get("title") or "Economic event"),
                        impact="high" if "high" in impact else ("low" if "low" in impact else "medium"),
                        actual=row.get("actual"),
                        forecast=row.get("estimate") or row.get("forecast"),
                        previous=row.get("prev") or row.get("previous"),
                    )
                )
            return events
        except Exception:
            return []

    def headlines(self, symbol: str, limit: int = 10) -> list[Headline]:
        # Finnhub forex news is limited; return empty without hard failure
        return []


class FMPProvider(NewsProvider):
    name = "fmp"

    def __init__(self, api_key: str | None = None):
        self.api_key = api_key or os.getenv("FMP_API_KEY", "")

    def calendar(self, symbol: str, horizon_hours: float = 4.0) -> list[CalendarEvent]:
        if not self.api_key:
            return []
        try:
            import urllib.request
            import json
            from datetime import timedelta
            now = datetime.now(timezone.utc)
            end = now + timedelta(days=1)
            url = (
                f"https://financialmodelingprep.com/stable/economic-calendar"
                f"?from={now.date()}&to={end.date()}&apikey={self.api_key}"
            )
            with urllib.request.urlopen(url, timeout=8) as resp:
                data = json.loads(resp.read().decode())
            if not isinstance(data, list):
                return []
            out = []
            for row in data[:50]:
                when_s = row.get("date")
                try:
                    when = datetime.fromisoformat(str(when_s).replace("Z", "+00:00"))
                except Exception:
                    continue
                out.append(
                    CalendarEvent(
                        when=when,
                        currency=str(row.get("currency") or "")[:3].upper(),
                        title=str(row.get("event") or "Economic event"),
                        impact=str(row.get("impact") or "medium").lower(),
                        actual=row.get("actual"),
                        forecast=row.get("estimate"),
                        previous=row.get("previous"),
                    )
                )
            return out
        except Exception:
            return []

    def headlines(self, symbol: str, limit: int = 10) -> list[Headline]:
        return []


def get_news_provider(name: str | None = None) -> NewsProvider:
    cfg = section("news")
    name = (name or os.getenv("NEWS_PROVIDER") or cfg.get("provider") or "none").lower()
    if name == "finnhub":
        return FinnhubProvider()
    if name == "fmp":
        return FMPProvider()
    return NoneProvider()
