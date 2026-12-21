"""90-day comparable setup history with Wilson lower-bound scoring."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from core.config_loader import section
from utils.logger import get_logger

log = get_logger("core.history.comparable")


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
    """Resolved past predictions of the same setup/direction/pair from the database.

    Only predictions with a SignalOutcome (TP/SL hit, or the time-stop exit at the
    actual price) count; a time-stop case is a win when its R multiple is positive.
    """
    try:
        import json
        from db.models import PredictionReview, SignalOutcome
        from db.session import SessionLocal
        from services.training_collector import not_collected
    except Exception as exc:
        log.warning("comparable history: database unavailable (%s)", exc)
        return []

    cutoff = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).replace(tzinfo=None)
    pair_n = pair.upper().replace("/", "").replace("_", "")
    db = SessionLocal()
    try:
        rows = (
            db.query(PredictionReview, SignalOutcome)
            .join(SignalOutcome, SignalOutcome.prediction_id == PredictionReview.id)
            .filter(PredictionReview.created_at >= cutoff)
            .filter(PredictionReview.symbol == pair_n, not_collected())
            .order_by(PredictionReview.created_at.desc())
            .limit(2000)
            .all()
        )
    except Exception as exc:
        log.warning("comparable history query failed: %s", exc)
        return []
    finally:
        db.close()

    out: list[ComparableCase] = []
    for review, so in rows:
        try:
            features = json.loads(review.features_json or "{}")
        except (TypeError, ValueError):
            features = {}
        if (features.get("named_setup") or None) != setup_name:
            continue
        mapped = _normalize_direction(so.rule_direction or review.direction or review.predicted_action)
        if mapped != direction:
            continue
        outcome = (so.outcome or "").upper()
        r_mult = float(so.r_multiple or 0.0)
        if outcome in {"TP_BEFORE_SL", "TP"}:
            won = True
        elif outcome in {"SL_BEFORE_TP", "SL"}:
            won = False
        elif outcome in {"EXPIRED", "TIME_OUT"}:
            won = r_mult > 0
        else:
            continue  # neutral / unresolved
        when = review.created_at
        out.append(
            ComparableCase(
                setup_name=setup_name,
                direction=direction,
                pair=pair_n,
                session=features.get("session"),
                won=won,
                r_multiple=r_mult,
                when=when.replace(tzinfo=timezone.utc) if when else None,
                htf_bias=features.get("htf_bias"),
            )
        )
    return out


def _normalize_direction(value) -> str | None:
    v = str(value or "").upper()
    if v in {"BUY", "BUY_BIAS", "BULLISH", "LONG"} or v.startswith("BUY"):
        return "bullish"
    if v in {"SELL", "SELL_BIAS", "BEARISH", "SHORT"} or v.startswith("SELL"):
        return "bearish"
    return None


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
