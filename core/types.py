"""Shared typed contracts for the core signal engine."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

Direction = Literal["bullish", "bearish", "neutral"]
TradeDirection = Literal["BUY", "SELL", "NO_TRADE"]
ConfidenceTier = Literal["low", "medium", "high"]


@dataclass(frozen=True)
class Zone:
    low: float
    high: float

    def mid(self) -> float:
        return (self.low + self.high) / 2.0

    def contains(self, price: float, tol: float = 0.0) -> bool:
        return (self.low - tol) <= price <= (self.high + tol)


@dataclass
class SetupResult:
    """Return type for every named SMC/ICT setup detector."""

    found: bool
    direction: Direction
    zone: Zone | None
    trigger: float | None
    invalidation: float | None
    quality_score: float  # 0-1
    setup_id: str
    setup_name: str
    shape_similarity: float = 0.0
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        if self.zone is None:
            d["zone"] = None
        return d


@dataclass
class ConfidenceBreakdown:
    shape_similarity: float = 0.0
    setup_quality: float = 0.0
    mtf_alignment: float = 0.0
    history_score: float = 0.0
    news_alignment: float = 0.0
    session_quality: float = 0.0
    volatility_fit: float = 0.0
    spread_cost: float = 0.0

    def to_dict(self) -> dict[str, float]:
        return asdict(self)


@dataclass
class HistoryStats:
    n: int = 0
    win_rate: float | None = None
    avg_r: float | None = None
    avg_hold_minutes: float | None = None
    mae_avg: float | None = None
    note: str | None = None
    history_score: float = 0.45

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class NewsContext:
    risk: float = 0.0
    bias: str = "neutral"  # aligned | conflict | neutral | block
    items: list[dict[str, Any]] = field(default_factory=list)
    block: bool = False
    unavailable: bool = False
    unavailable_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RiskPlan:
    entry: float | None = None
    sl: float | None = None
    tp1: float | None = None
    tp2: float | None = None
    sl_pips: float | None = None
    tp1_pips: float | None = None
    tp2_pips: float | None = None
    rr: float | None = None
    lot_size: float = 0.0
    risk_pct: float = 0.0
    risk_money: float = 0.0
    reward_money_tp1: float = 0.0
    reward_money_tp2: float = 0.0
    margin: float = 0.0
    expected_hold_hours: dict[str, float] = field(default_factory=lambda: {"min": 1.0, "max": 4.0})
    rejected: bool = False
    reject_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SignalPayload:
    """Stable contract for web + Telegram clients."""

    pair: str
    direction: TradeDirection
    setup_id: str
    setup_name: str
    found: bool
    zone: dict[str, float] | None
    entry: float | None
    trigger: float | None
    invalidation: float | None
    sl: float | None
    tp1: float | None
    tp2: float | None
    sl_pips: float | None
    tp1_pips: float | None
    tp2_pips: float | None
    rr: float | None
    lot_size: float
    risk_pct: float
    risk_money: float
    expected_hold_hours: dict[str, float]
    confidence: float
    tier: ConfidenceTier
    confidence_breakdown: dict[str, float]
    history: dict[str, Any]
    news: dict[str, Any]
    reasons: list[str]
    warnings: list[str]
    sample_size: int
    mtf_alignment: float = 0.0
    shape_similarity: float = 0.0
    disclaimer: str = (
        "Probabilistic market bias only — not financial advice. "
        "No guaranteed profit. Past patterns do not ensure future results."
    )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
