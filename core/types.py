"""Typed inputs/outputs for the shared core signal engine."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class Zone:
    low: float
    high: float

    def mid(self) -> float:
        return (self.low + self.high) / 2.0

    def contains(self, price: float) -> bool:
        return self.low <= price <= self.high

    def to_dict(self) -> dict[str, float]:
        return {"low": self.low, "high": self.high}


@dataclass
class SetupResult:
    """Uniform return type for every SMC/ICT setup detector."""

    name: str
    found: bool
    direction: str | None = None  # bullish | bearish
    zone: Zone | None = None
    trigger: float | None = None
    invalidation: float | None = None
    quality_score: float = 0.0  # 0-1
    shape_similarity: float = 0.0  # 0-1
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "found": self.found,
            "direction": self.direction,
            "zone": self.zone.to_dict() if self.zone else None,
            "trigger": self.trigger,
            "invalidation": self.invalidation,
            "quality_score": round(float(self.quality_score), 4),
            "shape_similarity": round(float(self.shape_similarity), 4),
            "reasons": list(self.reasons),
            "warnings": list(self.warnings),
            "meta": dict(self.meta),
        }


@dataclass
class ConfidenceBreakdown:
    score: float  # 0-100
    tier: str  # low | medium | high
    breakdown: dict[str, float] = field(default_factory=dict)
    sample_size: int = 0
    history_note: str | None = None
    calibrated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": round(float(self.score), 2),
            "tier": self.tier,
            "breakdown": {k: round(float(v), 4) for k, v in self.breakdown.items()},
            "sample_size": int(self.sample_size),
            "history_note": self.history_note,
            "calibrated": self.calibrated,
        }


@dataclass
class TradePlan:
    entry: float | None = None
    sl: float | None = None
    tp1: float | None = None
    tp2: float | None = None
    sl_pips: float | None = None
    tp1_pips: float | None = None
    tp2_pips: float | None = None
    rr: float | None = None
    lot_size: float | None = None
    risk_pct: float | None = None
    risk_money: float | None = None
    expected_hold_hours: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SignalBundle:
    """API-facing signal payload extensions."""

    setup: SetupResult | None = None
    confidence: ConfidenceBreakdown | None = None
    plan: TradePlan | None = None
    news: dict[str, Any] = field(default_factory=dict)
    sentiment: dict[str, Any] = field(default_factory=dict)
    mtf_alignment: float = 0.0
    warnings: list[str] = field(default_factory=list)
    disclaimer: str = (
        "Signals are probabilistic and for education only — not financial advice."
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "setup": self.setup.to_dict() if self.setup else None,
            "confidence": self.confidence.to_dict() if self.confidence else None,
            "plan": self.plan.to_dict() if self.plan else None,
            "news": self.news,
            "sentiment": self.sentiment,
            "mtf_alignment": round(float(self.mtf_alignment), 4),
            "warnings": list(self.warnings),
            "disclaimer": self.disclaimer,
        }


def not_found(name: str, reason: str = "setup criteria not met") -> SetupResult:
    return SetupResult(name=name, found=False, reasons=[reason], quality_score=0.0)
