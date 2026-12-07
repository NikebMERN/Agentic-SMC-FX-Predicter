"""Walk-forward confidence recalibration from logged outcomes."""
from __future__ import annotations

import json
from pathlib import Path

from core.confidence.calibrate import apply_calibration, fit_isotonic, load_calibration, save_calibration
from core.history.outcome_log import _LOCAL_LOG
from utils.logger import get_logger

log = get_logger("core.confidence.retrain")


def _load_outcome_pairs(path: Path | None = None) -> tuple[list[float], list[int]]:
    path = path or _LOCAL_LOG
    scores: list[float] = []
    outcomes: list[int] = []
    if not path.exists():
        return scores, outcomes
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except Exception:
            continue
        if row.get("type") != "outcome":
            continue
        score = row.get("confidence_score")
        if score is None:
            continue
        scores.append(float(score))
        outcomes.append(1 if row.get("won") else 0)
    return scores, outcomes


def recalibrate_confidence(*, min_samples: int = 40) -> dict:
    """Fit a new calibration map; promote only if it beats identity on holdout."""
    scores, outcomes = _load_outcome_pairs()
    n = len(scores)
    if n < min_samples:
        return {"promoted": False, "reason": f"need {min_samples} outcomes, have {n}", "n": n}

    # Simple time-ordered holdout (last 25%)
    cut = int(n * 0.75)
    train_x, train_y = scores[:cut], outcomes[:cut]
    test_x, test_y = scores[cut:], outcomes[cut:]
    candidate = fit_isotonic(train_x, train_y)

    def _brier(xs, ys, model) -> float:
        from core.types import ConfidenceBreakdown
        err = 0.0
        for x, y in zip(xs, ys):
            bd = ConfidenceBreakdown(score=x, tier="medium", breakdown={})
            cal = apply_calibration(bd, model)
            p = cal.score / 100.0
            err += (p - y) ** 2
        return err / max(1, len(xs))

    identity = {"method": "identity", "n": n}
    old = load_calibration() or identity
    brier_old = _brier(test_x, test_y, old)
    brier_new = _brier(test_x, test_y, candidate)
    if brier_new < brier_old:
        save_calibration(candidate)
        log.info("Promoted confidence calibration (brier %.4f -> %.4f)", brier_old, brier_new)
        return {
            "promoted": True,
            "brier_old": brier_old,
            "brier_new": brier_new,
            "n": n,
            "model": candidate,
        }
    log.info("Kept prior calibration (brier new %.4f >= old %.4f)", brier_new, brier_old)
    return {
        "promoted": False,
        "reason": "candidate did not beat current out-of-sample",
        "brier_old": brier_old,
        "brier_new": brier_new,
        "n": n,
    }
