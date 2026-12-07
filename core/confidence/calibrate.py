"""Isotonic/logistic calibration of confidence scores from past outcomes."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

import numpy as np

from core.types import ConfidenceBreakdown

_REGISTRY = Path(__file__).resolve().parent.parent.parent / "model" / "confidence_calibration.json"


def fit_isotonic(scores: Iterable[float], outcomes: Iterable[int]) -> dict:
    """Fit a simple isotonic map; falls back to identity bins if sklearn missing."""
    x = np.asarray(list(scores), dtype=float)
    y = np.asarray(list(outcomes), dtype=float)
    if len(x) < 20:
        return {"method": "identity", "n": int(len(x))}
    try:
        from sklearn.isotonic import IsotonicRegression
        iso = IsotonicRegression(out_of_bounds="clip")
        iso.fit(x, y)
        return {
            "method": "isotonic",
            "n": int(len(x)),
            "x": iso.X_thresholds_.tolist(),
            "y": iso.y_thresholds_.tolist(),
        }
    except Exception:
        # Bin average fallback
        bins = np.linspace(0, 100, 11)
        centers, means = [], []
        for i in range(len(bins) - 1):
            mask = (x >= bins[i]) & (x < bins[i + 1])
            if mask.sum() == 0:
                continue
            centers.append(float((bins[i] + bins[i + 1]) / 2))
            means.append(float(y[mask].mean() * 100.0))
        return {"method": "bins", "n": int(len(x)), "x": centers, "y": means}


def save_calibration(model: dict, path: Path | None = None) -> None:
    path = path or _REGISTRY
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(model, indent=2), encoding="utf-8")


def load_calibration(path: Path | None = None) -> dict | None:
    path = path or _REGISTRY
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _map_score(score: float, model: dict) -> float:
    if not model or model.get("method") in (None, "identity"):
        return score
    xs = model.get("x") or []
    ys = model.get("y") or []
    if len(xs) < 2 or len(ys) != len(xs):
        return score
    return float(np.interp(score, xs, ys))


def apply_calibration(breakdown: ConfidenceBreakdown, model: dict | None = None) -> ConfidenceBreakdown:
    model = model if model is not None else load_calibration()
    if not model:
        return breakdown
    calibrated = _map_score(breakdown.score, model)
    calibrated = max(0.0, min(100.0, calibrated))
    from core.confidence.formula import tier_for_score
    return ConfidenceBreakdown(
        score=calibrated,
        tier=tier_for_score(calibrated),
        breakdown=dict(breakdown.breakdown),
        sample_size=breakdown.sample_size,
        history_note=breakdown.history_note,
        calibrated=True,
    )
