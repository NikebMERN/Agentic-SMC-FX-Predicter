"""Per-signal news_risk and news_bias assessment."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from core.config_loader import section
from core.news.providers.base import CalendarEvent, Headline, get_news_provider
from services.news_filter import NewsEvent, is_high_impact_near, register_events


@dataclass
class NewsAssessment:
    risk: str = "low"  # low|medium|high|block|unavailable|not_checked
    bias: float = 0.0  # -1..1 alignment-agnostic directional lean for base currency
    alignment: float = 0.0  # -1..1 vs technical direction
    items: list[dict[str, Any]] = field(default_factory=list)
    block: bool = False
    size_mult: float = 1.0
    widen_sl: bool = False
    unavailable: bool = False
    checked: bool = True  # False when no news source is configured (NEWS_PROVIDER=none)
    source: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "risk": self.risk,
            "bias": round(self.bias, 4),
            "alignment": round(self.alignment, 4),
            "items": self.items,
            "block": self.block,
            "size_mult": self.size_mult,
            "widen_sl": self.widen_sl,
            "unavailable": self.unavailable,
            "checked": self.checked,
            "source": self.source,
        }


def _pair_currencies(symbol: str) -> tuple[str, str]:
    s = symbol.upper().replace("/", "").replace("_", "")
    if len(s) >= 6:
        return s[:3], s[3:6]
    return s[:3], ""


def _event_bias(event: CalendarEvent, base: str, quote: str) -> float:
    """Actual vs forecast → bias for the affected currency, mapped to pair."""
    if event.actual is None or event.forecast is None:
        return 0.0
    try:
        actual = float(event.actual)
        forecast = float(event.forecast)
    except (TypeError, ValueError):
        return 0.0
    if forecast == 0 and actual == 0:
        return 0.0
    delta = actual - forecast
    # Positive surprise for base is bullish for pair; for quote is bearish
    strength = max(-1.0, min(1.0, delta / (abs(forecast) + 1e-6)))
    cur = (event.currency or "").upper()
    if cur == base:
        return strength
    if cur == quote:
        return -strength
    return 0.0


def evaluate_news(
    symbol: str,
    direction: str | None,
    *,
    now: datetime | None = None,
    provider_name: str | None = None,
) -> NewsAssessment:
    cfg = section("news")
    now = now or datetime.now(timezone.utc)
    provider = get_news_provider(provider_name)
    horizon = float(cfg.get("trade_horizon_hours", 4))
    before = int(cfg.get("block_before_minutes", 30))
    after = int(cfg.get("block_after_minutes", 30))
    boost_cap = float(cfg.get("sentiment_boost_cap", 0.05))

    try:
        calendar = provider.calendar(symbol, horizon_hours=horizon)
        headlines = provider.headlines(symbol)
    except Exception as exc:
        provider._mark_unavailable(exc)
        calendar, headlines = [], []

    # Configured provider down / misconfigured → never fail-open as risk=low
    if getattr(provider, "unavailable", False) and provider.name != "none":
        return NewsAssessment(
            risk="unavailable",
            bias=0.0,
            alignment=-0.15,  # modest confidence penalty
            items=[{
                "title": "news unavailable",
                "impact": "medium",
                "detail": getattr(provider, "last_error", None) or "provider error",
            }],
            block=False,
            size_mult=0.75,
            widen_sl=True,
            unavailable=True,
        )

    # Sync high-impact into legacy news_filter for intraday gates
    try:
        register_events([
            NewsEvent(
                symbol=symbol,
                when=ev.when if ev.when.tzinfo else ev.when.replace(tzinfo=timezone.utc),
                impact=ev.impact,
                title=ev.title,
            )
            for ev in calendar
            if ev.impact == "high"
        ])
    except Exception:
        pass

    near = is_high_impact_near(
        symbol, now, before_minutes=before, after_minutes=after,
    )
    block = bool(near.get("blocked") or near.get("near"))

    base, quote = _pair_currencies(symbol)
    items: list[dict[str, Any]] = []
    bias_acc = 0.0
    n_bias = 0
    high_upcoming = False

    for ev in calendar:
        when = ev.when if ev.when.tzinfo else ev.when.replace(tzinfo=timezone.utc)
        delta_min = (when - now).total_seconds() / 60.0
        if -after <= delta_min <= horizon * 60:
            d = ev.to_dict()
            d["minutes_until"] = round(delta_min, 1)
            items.append(d)
            if ev.impact == "high":
                high_upcoming = True
            b = _event_bias(ev, base, quote)
            if b != 0:
                bias_acc += b
                n_bias += 1

    for h in headlines[:8]:
        items.append(h.to_dict())
        # Map headline sentiment to pair
        sent = float(h.sentiment)
        if base in (h.currencies or []) or not h.currencies:
            bias_acc += sent * 0.3
            n_bias += 1

    bias = (bias_acc / n_bias) if n_bias else 0.0
    bias = max(-1.0, min(1.0, bias))

    alignment = 0.0
    if direction in ("bullish", "bearish") and bias != 0:
        alignment = bias if direction == "bullish" else -bias
        # Cap boost (news cannot overwhelm technicals)
        if alignment > 0:
            alignment = min(alignment, min(0.25, boost_cap * 20))

    if block:
        risk = "block"
        size_mult = 0.0
        widen = True
    elif high_upcoming:
        risk = "high"
        size_mult = 0.5
        widen = True
    elif items:
        risk = "medium"
        size_mult = 0.75
        widen = False
    else:
        risk = "low"
        size_mult = 1.0
        widen = False

    checked = provider.name != "none"
    if not checked and risk == "low":
        # No calendar/headline source: say so instead of presenting "low risk".
        risk = "not_checked"
        items.append({
            "title": "News not checked: no news source configured (NEWS_PROVIDER=none)",
            "impact": "unknown",
        })

    return NewsAssessment(
        risk=risk,
        bias=bias,
        alignment=float(alignment),
        items=items,
        block=block,
        size_mult=size_mult,
        widen_sl=widen,
        unavailable=False,
        checked=checked,
        source=provider.name,
    )
