"""90-day comparable setup history with Wilson lower-bound scoring."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from core.config_loader import section


def wilson_lower_bound(wins: int, n: int, z: float = 1.96) -> float:
    """Shrinkage-adjusted win rate (Wilson score interval lower bound)."""
    if n <= 0:
        return 0.0
    p = wins / n
    z2 = z * z
    denom = 1 + z2 / n
    centre = p + z2 / (2 * n)
    margin = z * math.sqrt((p * (1 - p) + z2 / (4 * n)) / n)
    return max(0.0, (centre - margin) / denom)


@dataclass
class ComparableCase:
    setup_name: str
    direction: str
    pair: str
    session: str | None
    won: bool
    r_multiple: float
    time_to_target_hours: float | None = None
    mae_r: float | None = None
    when: datetime | None = None
    volatility_regime: str | None = None
    htf_bias: str | None = None


@dataclass
class ComparableHistory:
    cases: list[ComparableCase] = field(default_factory=list)
    history_score: float = 0.45
    sample_size: int = 0
    win_rate: float = 0.0
    avg_r: float = 0.0
    avg_time_to_target: float | None = None
    max_adverse_excursion: float | None = None
    note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "history_score": round(self.history_score, 4),
            "sample_size": self.sample_size,
            "win_rate": round(self.win_rate, 4),
            "avg_r": round(self.avg_r, 4),
            "avg_time_to_target": self.avg_time_to_target,
            "max_adverse_excursion": self.max_adverse_excursion,
            "note": self.note,
        }


# In-memory store for tests / lightweight operation; production can inject DB cases.
_MEMORY: list[ComparableCase] = []


def clear_memory() -> None:
    _MEMORY.clear()


def register_cases(cases: Iterable[ComparableCase]) -> None:
    _MEMORY.extend(cases)


def _load_db_cases(
    setup_name: str,
    direction: str,
    pair: str,
    lookback_days: int,
) -> list[ComparableCase]:
    try:
        from db.models import db, PredictionReview
    except Exception:
        return []
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
        # Soft match on stored setup name in meta / reasoning when available
        q = (
            db.session.query(PredictionReview)
            .filter(PredictionReview.created_at >= cutoff)
            .order_by(PredictionReview.created_at.desc())
            .limit(500)
        )
        rows = q.all()
    except Exception:
        return []

    out: list[ComparableCase] = []
    pair_n = pair.upper().replace("/", "").replace("_", "")
    for row in rows:
        try:
            sym = (getattr(row, "symbol", None) or "").upper().replace("/", "").replace("_", "")
            if pair_n and sym and sym != pair_n:
                continue
            meta = getattr(row, "meta_json", None) or getattr(row, "feature_snapshot", None) or {}
            if isinstance(meta, str):
                import json
                meta = json.loads(meta)
            setup = (meta or {}).get("setup_name") or getattr(row, "setup_name", None)
            if setup and setup != setup_name:
                continue
            dir_ = (meta or {}).get("direction") or getattr(row, "predicted_direction", None)
            if dir_ and str(dir_).lower() not in {direction, direction[:4]}:
                # allow BUY/SELL mapping
                mapped = "bullish" if str(dir_).upper() in {"BUY", "BUY_BIAS", "BULLISH"} else (
                    "bearish" if str(dir_).upper() in {"SELL", "SELL_BIAS", "BEARISH"} else None
                )
                if mapped != direction:
                    continue
            outcome = getattr(row, "outcome", None) or (meta or {}).get("outcome")
            won = str(outcome).lower() in {"win", "tp", "success", "1", "true"}
            r_mult = float((meta or {}).get("r_multiple") or getattr(row, "r_multiple", 0) or 0)
            out.append(
                ComparableCase(
                    setup_name=setup_name,
                    direction=direction,
                    pair=sym or pair_n,
                    session=(meta or {}).get("session"),
                    won=won,
                    r_multiple=r_mult,
                    when=getattr(row, "created_at", None),
                    htf_bias=(meta or {}).get("htf_bias"),
                )
            )
        except Exception:
            continue
    return out


def score_comparable_history(
    setup_name: str,
    direction: str,
    pair: str,
    *,
    session: str | None = None,
    htf_bias: str | None = None,
    volatility_regime: str | None = None,
    now: datetime | None = None,
    cases: list[ComparableCase] | None = None,
) -> ComparableHistory:
    cfg = section("history")
    lookback = int(cfg.get("lookback_days", 90))
    min_samples = int(cfg.get("min_samples", 8))
    neutral = float(cfg.get("neutral_score", 0.45))
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=lookback)

    pool = list(cases) if cases is not None else list(_MEMORY)
    if cases is None:
        pool.extend(_load_db_cases(setup_name, direction, pair, lookback))

    matched: list[ComparableCase] = []
    for c in pool:
        if c.setup_name != setup_name or c.direction != direction:
            continue
        if c.pair and pair and c.pair.upper().replace("/", "") != pair.upper().replace("/", ""):
            continue
        if c.when and c.when.replace(tzinfo=c.when.tzinfo or timezone.utc) < cutoff:
            continue
        # Soft context filters — do not require exact match on all
        score_ctx = 0
        if session and c.session and c.session == session:
            score_ctx += 1
        if htf_bias and c.htf_bias and c.htf_bias == htf_bias:
            score_ctx += 1
        if volatility_regime and c.volatility_regime and c.volatility_regime == volatility_regime:
            score_ctx += 1
        matched.append(c)

    n = len(matched)
    if n == 0:
        return ComparableHistory(
            history_score=neutral,
            sample_size=0,
            note="No recent comparable pattern",
        )

    wins = sum(1 for c in matched if c.won)
    wr = wins / n
    avg_r = sum(c.r_multiple for c in matched) / n
    times = [c.time_to_target_hours for c in matched if c.time_to_target_hours is not None]
    maes = [c.mae_r for c in matched if c.mae_r is not None]
    hist_score = wilson_lower_bound(wins, n)

    note = None
    if n < min_samples:
        # Never block — neutral/low and note for confidence reduction
        hist_score = min(hist_score, neutral)
        note = "No recent comparable pattern" if n == 0 else (
            f"Only {n} comparable cases (min {min_samples}); confidence reduced"
        )

    return ComparableHistory(
        cases=matched,
        history_score=float(hist_score),
        sample_size=n,
        win_rate=float(wr),
        avg_r=float(avg_r),
        avg_time_to_target=(sum(times) / len(times)) if times else None,
        max_adverse_excursion=max(maes) if maes else None,
        note=note,
    )
