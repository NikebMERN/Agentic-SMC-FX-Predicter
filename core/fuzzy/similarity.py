"""Fuzzy pattern recognition: adaptive swings + template similarity."""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from core.config_loader import get_section


def adaptive_swings(df: pd.DataFrame, atr_period: int = 14, atr_mult: float = 0.5) -> pd.DataFrame:
    """ATR-scaled fractal swings (not fixed pip distance)."""
    if df is None or len(df) < atr_period + 5:
        return pd.DataFrame(columns=["pos", "price", "kind"])

    high = df["High"].to_numpy()
    low = df["Low"].to_numpy()
    # Wilder-ish ATR
    prev_close = df["Close"].shift(1)
    tr = pd.concat(
        [
            (df["High"] - df["Low"]).abs(),
            (df["High"] - prev_close).abs(),
            (df["Low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr = tr.rolling(atr_period, min_periods=atr_period).mean().to_numpy()

    swings = []
    # adaptive window: 2..5 based on ATR percentile
    for i in range(3, len(df) - 3):
        a = atr[i]
        if not np.isfinite(a) or a <= 0:
            w = 2
        else:
            w = 2 if a < np.nanmedian(atr[np.isfinite(atr)]) else 3
        left_h = high[i - w : i]
        right_h = high[i + 1 : i + 1 + w]
        left_l = low[i - w : i]
        right_l = low[i + 1 : i + 1 + w]
        if high[i] >= left_h.max() and high[i] >= right_h.max():
            # significance vs ATR
            if high[i] - max(low[i - w : i + w + 1].min(), 0) >= atr_mult * a:
                swings.append({"pos": i, "price": float(high[i]), "kind": "high"})
        if low[i] <= left_l.min() and low[i] <= right_l.min():
            if high[i - w : i + w + 1].max() - low[i] >= atr_mult * a:
                swings.append({"pos": i, "price": float(low[i]), "kind": "low"})
    return pd.DataFrame(swings)


def _ideal_template(setup_id: str) -> dict[str, float]:
    cfg = get_section("fuzzy")
    ote = cfg.get("ote_band", [0.55, 0.85])
    return {
        "retracement": (ote[0] + ote[1]) / 2,
        "displacement_atr": float(cfg.get("displacement_atr_ideal", 1.5)),
        "gap_atr": float(cfg.get("fvg_atr_ideal", 0.35)),
        "sequence_ok": 1.0,
        "session_fit": 1.0,
    }


def extract_features(analysis: dict[str, Any], setup_id: str = "") -> dict[str, float]:
    """Normalized feature vector from live analysis context."""
    atr = float(analysis.get("atr") or 0.0) or 1e-6
    pd_pos = float((analysis.get("premium_discount") or {}).get("position") or 0.5)
    # retracement proxy from PD position
    retracement = abs(pd_pos - 0.5) * 2  # 0 at mid, 1 at extreme — invert for OTE-ish
    ote_proxy = 1.0 - abs(pd_pos - 0.3) if analysis.get("direction") == "bullish" else 1.0 - abs(pd_pos - 0.7)
    events = (analysis.get("structure") or {}).get("events") or []
    disp = 1.0 if events and events[-1].get("displacement") else 0.0
    fvgs = analysis.get("fvgs") or []
    gap_atr = 0.0
    if fvgs:
        g = fvgs[-1]
        gap_atr = abs(float(g.get("high", 0)) - float(g.get("low", 0))) / atr
    kz = 1.0 if analysis.get("killzone") else 0.35
    return {
        "retracement": float(np.clip(ote_proxy if ote_proxy == ote_proxy else retracement, 0, 1)),
        "displacement_atr": float(disp * get_section("fuzzy").get("displacement_atr_ideal", 1.5)),
        "gap_atr": float(gap_atr),
        "sequence_ok": 1.0 if events else 0.0,
        "session_fit": kz,
    }


def _band_score(value: float, ideal: float, low: float, high: float) -> float:
    if low <= value <= high:
        # closer to ideal → higher
        span = max(high - low, 1e-9)
        return 1.0 - 0.5 * abs(value - ideal) / span
    # outside band: linear decay
    if value < low:
        return max(0.0, 1.0 - (low - value) / max(abs(ideal), 1e-9))
    return max(0.0, 1.0 - (value - high) / max(abs(ideal), 1e-9))


def shape_similarity(analysis: dict[str, Any], setup_id: str) -> float:
    """Similarity 0-1 vs ideal template (tolerance bands + cosine)."""
    feats = extract_features(analysis, setup_id)
    ideal = _ideal_template(setup_id)
    cfg = get_section("fuzzy")
    ote = cfg.get("ote_band", [0.55, 0.85])

    band_scores = [
        _band_score(feats["retracement"], ideal["retracement"], float(ote[0]), float(ote[1])),
        _band_score(feats["displacement_atr"], ideal["displacement_atr"], 0.8, 3.0),
        _band_score(feats["gap_atr"], ideal["gap_atr"], 0.05, 1.5),
        feats["sequence_ok"],
        feats["session_fit"],
    ]
    # cosine
    keys = ["retracement", "displacement_atr", "gap_atr", "sequence_ok", "session_fit"]
    a = np.array([feats[k] for k in keys], dtype=float)
    b = np.array([ideal[k] for k in keys], dtype=float)
    denom = (np.linalg.norm(a) * np.linalg.norm(b)) or 1e-9
    cos = float(np.dot(a, b) / denom)
    cos = max(0.0, min(1.0, cos))
    return float(0.6 * float(np.mean(band_scores)) + 0.4 * cos)
