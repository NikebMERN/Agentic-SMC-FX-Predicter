"""Recent-history comparison (90d) with Wilson lower-bound history_score."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from core.config_loader import get_section
from core.types import HistoryStats


def wilson_lower_bound(wins: int, n: int, z: float = 1.96) -> float:
    """Wilson score interval lower bound for a binomial proportion."""
    if n <= 0:
        return 0.0
    p = wins / n
    z2 = z * z
    denom = 1 + z2 / n
    centre = p + z2 / (2 * n)
    margin = z * math.sqrt((p * (1 - p) + z2 / (4 * n)) / n)
    return max(0.0, (centre - margin) / denom)


@dataclass
class PastOutcome:
    setup_id: str
    direction: str
    pair: str
    session: str | None
    htf_bias: str | None
    win: bool
    r_multiple: float
    hold_minutes: float | None = None
    mae: float | None = None
    when: datetime | None = None
    volatility_bucket: str | None = None


def _bucket_vol(atr_pct: float | None) -> str:
    if atr_pct is None:
        return "unknown"
    if atr_pct < 0.05:
        return "low"
    if atr_pct < 0.15:
        return "mid"
    return "high"


def filter_comparable(
    past: Iterable[PastOutcome],
    *,
    setup_id: str,
    direction: str,
    pair: str,
    session: str | None,
    htf_bias: str | None,
    volatility_bucket: str | None,
    now: datetime | None = None,
    lookback_days: int = 90,
) -> list[PastOutcome]:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    cutoff = now - timedelta(days=lookback_days)
    out = []
    for p in past:
        if p.setup_id != setup_id or p.direction != direction:
            continue
        if p.pair.upper() != pair.upper():
            continue
        if p.when and p.when.replace(tzinfo=p.when.tzinfo or timezone.utc) < cutoff:
            continue
        # soft context filters
        if session and p.session and p.session != session:
            continue
        if htf_bias and p.htf_bias and p.htf_bias.lower() != str(htf_bias).lower():
            continue
        if volatility_bucket and p.volatility_bucket and p.volatility_bucket != volatility_bucket:
            continue
        out.append(p)
    return out


def history_score_for_setup(
    past: Iterable[PastOutcome] | None,
    *,
    setup_id: str,
    direction: str,
    pair: str,
    session: str | None = None,
    htf_bias: str | None = None,
    atr_pct: float | None = None,
    now: datetime | None = None,
) -> HistoryStats:
    cfg = get_section("history")
    min_samples = int(cfg.get("min_samples", 8))
    neutral = float(cfg.get("neutral_score", 0.45))
    lookback = int(cfg.get("lookback_days", 90))

    if not past:
        return HistoryStats(
            n=0,
            history_score=neutral,
            note="No recent comparable pattern",
        )

    comps = filter_comparable(
        past,
        setup_id=setup_id,
        direction=direction,
        pair=pair,
        session=session,
        htf_bias=htf_bias,
        volatility_bucket=_bucket_vol(atr_pct),
        now=now,
        lookback_days=lookback,
    )
    n = len(comps)
    if n < min_samples:
        # Never block — neutral/low score + note
        wins = sum(1 for c in comps if c.win)
        wr = (wins / n) if n else None
        avg_r = (sum(c.r_multiple for c in comps) / n) if n else None
        return HistoryStats(
            n=n,
            win_rate=wr,
            avg_r=avg_r,
            history_score=neutral * (0.8 if n == 0 else 0.9),
            note="No recent comparable pattern",
        )

    wins = sum(1 for c in comps if c.win)
    wr = wins / n
    avg_r = sum(c.r_multiple for c in comps) / n
    holds = [c.hold_minutes for c in comps if c.hold_minutes is not None]
    maes = [c.mae for c in comps if c.mae is not None]
    score = wilson_lower_bound(wins, n)
    return HistoryStats(
        n=n,
        win_rate=wr,
        avg_r=avg_r,
        avg_hold_minutes=(sum(holds) / len(holds)) if holds else None,
        mae_avg=(sum(maes) / len(maes)) if maes else None,
        history_score=score,
        note=None,
    )
