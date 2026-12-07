"""Shared typed signal engine (setups, fuzzy, confidence, risk, news).

Clients (web, Telegram) consume this through the Flask API only.
Primitives stay in ``engine/``; this package composes them into named setups.
"""
from core.types import (
    ConfidenceBreakdown,
    SetupResult,
    SignalBundle,
    Zone,
)
from core.pipeline import build_signal_bundle, detect_setups

__all__ = [
    "ConfidenceBreakdown",
    "SetupResult",
    "SignalBundle",
    "Zone",
    "build_signal_bundle",
    "detect_setups",
]
