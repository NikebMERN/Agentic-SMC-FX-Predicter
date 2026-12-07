"""Population Stability Index helpers for feature drift."""
from __future__ import annotations

import numpy as np

DEFAULT_PSI_THRESHOLD = 0.25


def population_stability_index(
    expected: np.ndarray | list[float],
    actual: np.ndarray | list[float],
    *,
    buckets: int = 10,
    eps: float = 1e-6,
) -> float:
    """PSI between baseline (expected/train) and live (actual) distributions."""
    exp = np.asarray(expected, dtype=float)
    act = np.asarray(actual, dtype=float)
    exp = exp[np.isfinite(exp)]
    act = act[np.isfinite(act)]
    if len(exp) < 5 or len(act) < 5:
        return 0.0
    # Shared quantile edges from baseline
    quantiles = np.linspace(0, 100, buckets + 1)
    edges = np.unique(np.percentile(exp, quantiles))
    if len(edges) < 3:
        # Degenerate baseline — compare means coarsely
        return 0.0 if abs(float(exp.mean()) - float(act.mean())) < eps else DEFAULT_PSI_THRESHOLD
    exp_counts, _ = np.histogram(exp, bins=edges)
    act_counts, _ = np.histogram(act, bins=edges)
    exp_pct = exp_counts / max(exp_counts.sum(), 1)
    act_pct = act_counts / max(act_counts.sum(), 1)
    exp_pct = np.clip(exp_pct, eps, None)
    act_pct = np.clip(act_pct, eps, None)
    # Renormalize after clip
    exp_pct = exp_pct / exp_pct.sum()
    act_pct = act_pct / act_pct.sum()
    psi = float(np.sum((act_pct - exp_pct) * np.log(act_pct / exp_pct)))
    return psi


def max_feature_psi(
    baseline: dict[str, list[float]],
    live: dict[str, list[float]],
    *,
    keys: list[str] | None = None,
) -> dict:
    """Return per-feature PSI and the max across key meta features."""
    feature_keys = keys or sorted(set(baseline) & set(live))
    per_feature = {}
    for key in feature_keys:
        per_feature[key] = population_stability_index(baseline.get(key, []), live.get(key, []))
    max_key = max(per_feature, key=per_feature.get) if per_feature else None
    return {
        "per_feature": per_feature,
        "max_psi": float(per_feature[max_key]) if max_key else 0.0,
        "max_feature": max_key,
    }
