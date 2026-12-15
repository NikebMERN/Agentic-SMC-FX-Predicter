# engine/strictness.py
"""User confidence level -> how strict the decision rules are.

Lower confidence = more (riskier) trades: a limited number of *soft* quality
rules may be relaxed; each relaxed rule costs confidence and is listed on the
signal so the user sees exactly what was bent.
Higher confidence = fewer, cleaner trades: a higher reward:risk minimum and
lower-timeframe execution confirmation are required.

HARD rules are never relaxed at any level: bad/stale data, spread, news,
daily-loss/day limits, missing stop or target, stop beyond the maximum
distance, higher-timeframe conflict, market closed, reward:risk below 1.2.
"""
from __future__ import annotations

from dataclasses import dataclass

from utils import settings

# Phrases that identify soft (quality/timing) vetoes. Everything else is hard.
SOFT_MARKERS = (
    "only valid in discount", "only valid in premium",      # premium/discount
    "mid-range equilibrium",                                 # equilibrium
    "liquidity sweep",                                       # narrative: sweep
    "displaced mss", "mss/choch", "displacement",            # narrative: structure
    "refined into", "refine",                                # narrative: zone
    "kill zone", "killzone",                                 # timing
    "risk/reward", "rr ",                                    # RR between floor and style min
    "structure stop >",                                      # ATR stop cap: lot shrinks, $ risk unchanged
    "insufficient edge", "valid confluence",                 # weak but present confluence
)
HARD_MARKERS = ("spread", "candle data", "stale", "news", "daily", "day limit", "loss limit",
                "no invalidation", "no target", "maximum stop", "conflict", "market is closed",
                "drawdown", "paused", "trades today", "concurrent")
RR_ABSOLUTE_FLOOR = 1.2
PENALTY_PER_RELAXED_RULE = 0.05


@dataclass(frozen=True)
class Strictness:
    level: str                 # very_aggressive | aggressive | standard | strict
    min_confidence: float      # 0..1, the user's chosen threshold
    max_relaxed_rules: int     # soft vetoes allowed to pass
    min_rr: float | None       # override of the style minimum (None = style default)
    require_execution: bool    # lower-TF confirmation required before BUY/SELL

    def to_dict(self) -> dict:
        return {
            "level": self.level,
            "min_confidence": round(self.min_confidence, 3),
            "max_relaxed_rules": self.max_relaxed_rules,
            "min_rr": self.min_rr,
            "require_execution": self.require_execution,
            "description": describe(self),
        }


def floor() -> float:
    """Admin-set lowest confidence a user may choose (default 35 %)."""
    return max(0.2, min(0.9, settings.get_float("user_min_confidence_floor", 0.35)))


def for_confidence(pct: float | int | None) -> Strictness | None:
    """Map a 0-100 (or 0-1) confidence preference to rule strictness. None -> engine default."""
    if pct is None or pct == "":
        return None
    c = float(pct)
    if c > 1:
        c /= 100.0
    c = max(floor(), min(0.95, c))
    if c < 0.45:
        return Strictness("very_aggressive", c, 3, None, False)
    if c < 0.55:
        return Strictness("aggressive", c, 2, None, True)
    if c < 0.70:
        return Strictness("standard", c, 0, None, True)
    return Strictness("strict", c, 0, 2.0, True)


def describe(s: Strictness) -> str:
    pct = f"{s.min_confidence:.0%}"
    if s.level == "very_aggressive":
        return (f"Very aggressive ({pct}): up to 3 quality rules (premium/discount, kill zone, sweep, MSS, "
                "zone refinement, ATR stop cap, reward:risk >= 1.2) may be relaxed and lower-TF confirmation "
                "is skipped. More trades, lower win rate. Safety rules always apply.")
    if s.level == "aggressive":
        return (f"Aggressive ({pct}): up to 2 quality rules may be relaxed (each costs 5 % confidence). "
                "Safety rules always apply.")
    if s.level == "strict":
        return (f"Strict ({pct}): every rule must pass, reward:risk ≥ 2 and lower-TF confirmation required. "
                "Fewer, cleaner trades.")
    return f"Standard ({pct}): every rule must pass. Balanced."


def is_soft(veto: str) -> bool:
    text = veto.lower()
    if any(h in text for h in HARD_MARKERS):
        return False
    return any(m in text for m in SOFT_MARKERS)


def split_vetoes(vetoes: list[str], rr: float | None) -> tuple[list[str], list[str]]:
    """(hard, soft). RR vetoes are soft only above the absolute floor."""
    hard, soft = [], []
    for v in vetoes:
        text = v.lower()
        if ("risk/reward" in text or "rr " in text) and (rr is None or rr < RR_ABSOLUTE_FLOOR):
            hard.append(v)
        elif "confidence" in text and "below" in text:
            hard.append(v)  # the user's own threshold is never relaxed
        elif is_soft(v):
            soft.append(v)
        else:
            hard.append(v)
    return hard, soft
