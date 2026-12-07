"""Normalized feature vectors for setup templates and live extraction."""
from __future__ import annotations

from typing import Any

import numpy as np

from core.config_loader import section


# Ideal templates: relative features in [0, 1] space where possible
IDEAL_TEMPLATES: dict[str, dict[str, float]] = {
    "default": {
        "retracement": 0.70,
        "displacement_atr": 1.50,
        "gap_atr": 0.45,
        "sweep_depth_atr": 0.25,
        "sequence_score": 1.0,
        "session_score": 0.85,
        "pd_score": 1.0,
    },
    "smc_bos_ob": {
        "retracement": 0.55,
        "displacement_atr": 1.4,
        "gap_atr": 0.2,
        "sweep_depth_atr": 0.1,
        "sequence_score": 1.0,
        "session_score": 0.7,
        "pd_score": 1.0,
    },
    "smc_eq_sweep": {
        "retracement": 0.5,
        "displacement_atr": 1.3,
        "gap_atr": 0.3,
        "sweep_depth_atr": 0.35,
        "sequence_score": 1.0,
        "session_score": 0.8,
        "pd_score": 1.0,
    },
    "ict_ote": {
        "retracement": 0.70,
        "displacement_atr": 1.6,
        "gap_atr": 0.4,
        "sweep_depth_atr": 0.2,
        "sequence_score": 1.0,
        "session_score": 0.9,
        "pd_score": 1.0,
    },
    "ict_silver_bullet": {
        "retracement": 0.5,
        "displacement_atr": 1.8,
        "gap_atr": 0.55,
        "sweep_depth_atr": 0.15,
        "sequence_score": 1.0,
        "session_score": 1.0,
        "pd_score": 0.9,
    },
}


FEATURE_KEYS = [
    "retracement",
    "displacement_atr",
    "gap_atr",
    "sweep_depth_atr",
    "sequence_score",
    "session_score",
    "pd_score",
]


def _template_key(setup_name: str) -> str:
    n = setup_name.lower()
    if "silver_bullet" in n:
        return "ict_silver_bullet"
    if "ote" in n or "displacement_mss" in n or "breaker_ote" in n:
        return "ict_ote"
    if "eq_sweep" in n or "judas" in n or "inducement" in n:
        return "smc_eq_sweep"
    if "bos_ob" in n or "bos_fvg" in n:
        return "smc_bos_ob"
    return "default"


def ideal_template(setup_name: str) -> dict[str, float]:
    return dict(IDEAL_TEMPLATES.get(_template_key(setup_name), IDEAL_TEMPLATES["default"]))


def extract_features(analysis: dict, setup_name: str, direction: str | None = None) -> dict[str, float]:
    """Extract the same normalized features from live analysis (no look-ahead)."""
    atr = float(analysis.get("atr") or 0) or 1e-6
    price = float(analysis.get("price") or 0)
    rng = analysis.get("dealing_range") or {}
    span = max(float(rng.get("high", price) or price) - float(rng.get("low", price) or price), atr)
    pd_info = analysis.get("premium_discount") or {}
    position = float(pd_info.get("position") or 0.5)

    # Retracement from dealing-range position (OTE-ish)
    if direction == "bullish":
        retracement = 1.0 - position
    elif direction == "bearish":
        retracement = position
    else:
        retracement = abs(position - 0.5) * 2

    events = (analysis.get("structure") or {}).get("events") or []
    disp = 0.0
    if events:
        last = events[-1]
        if last.get("displacement"):
            disp = 1.6
        # Estimate body/ATR if df present
        df = analysis.get("df")
        if df is not None and last.get("pos") is not None:
            i = int(last["pos"])
            if 0 <= i < len(df):
                body = abs(float(df["Close"].iloc[i]) - float(df["Open"].iloc[i]))
                disp = body / atr

    fvgs = analysis.get("fvgs") or []
    gap_atr = 0.0
    for g in reversed(fvgs):
        if direction and g.get("direction") != direction:
            continue
        gap_atr = (float(g["high"]) - float(g["low"])) / atr
        break

    sweeps = analysis.get("sweeps") or []
    sweep_depth = 0.0
    if sweeps:
        # Approximate depth as ATR fraction using bars_ago decay
        sweep_depth = min(1.0, 0.4 / max(1, int(sweeps[-1].get("bars_ago", 1)) ** 0.5)) * 1.2

    sequence_score = 1.0 if events else 0.3
    session = analysis.get("session") or {}
    session_score = float(session.get("weight") or (0.85 if analysis.get("killzone") else 0.4))

    zone = str(pd_info.get("zone") or "equilibrium")
    if direction == "bullish":
        pd_score = 1.0 if zone == "discount" else (0.4 if zone == "equilibrium" else 0.0)
    elif direction == "bearish":
        pd_score = 1.0 if zone == "premium" else (0.4 if zone == "equilibrium" else 0.0)
    else:
        pd_score = 0.5

    return {
        "retracement": float(np.clip(retracement, 0, 1.5)),
        "displacement_atr": float(np.clip(disp, 0, 4)),
        "gap_atr": float(np.clip(gap_atr, 0, 3)),
        "sweep_depth_atr": float(np.clip(sweep_depth, 0, 2)),
        "sequence_score": float(np.clip(sequence_score, 0, 1)),
        "session_score": float(np.clip(session_score, 0, 1)),
        "pd_score": float(np.clip(pd_score, 0, 1)),
        "_span_atr": span / atr,
    }


def feature_vector(features: dict[str, float]) -> np.ndarray:
    return np.array([float(features.get(k, 0.0)) for k in FEATURE_KEYS], dtype=float)
