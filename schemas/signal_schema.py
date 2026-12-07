"""Pydantic-ish dataclasses for the enriched signal API contract."""
from __future__ import annotations

from typing import Any

try:
    from pydantic import BaseModel, Field
except ImportError:  # pragma: no cover
    BaseModel = object  # type: ignore
    def Field(default=None, **kwargs):  # type: ignore
        return default


class ZoneModel(BaseModel):
    low: float
    high: float


class SetupModel(BaseModel):
    name: str
    found: bool
    direction: str | None = None
    zone: ZoneModel | None = None
    trigger: float | None = None
    invalidation: float | None = None
    quality_score: float = 0.0
    shape_similarity: float = 0.0
    reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ConfidenceModel(BaseModel):
    score: float
    tier: str
    breakdown: dict[str, float] = Field(default_factory=dict)
    sample_size: int = 0
    history_note: str | None = None
    calibrated: bool = False


class PlanModel(BaseModel):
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


class SignalV2Model(BaseModel):
    setup: SetupModel | None = None
    confidence: ConfidenceModel | None = None
    plan: PlanModel | None = None
    news: dict[str, Any] = Field(default_factory=dict)
    mtf_alignment: float = 0.0
    warnings: list[str] = Field(default_factory=list)
    disclaimer: str = "Signals are probabilistic and for education only — not financial advice."
