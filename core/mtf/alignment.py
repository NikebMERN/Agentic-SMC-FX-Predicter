"""Multi-timeframe alignment including W1 parent."""
from __future__ import annotations

from typing import Any

WEEKLY_TF = "weekly"

# Canonical top-down order
TF_ORDER = ("weekly", "daily", "240min", "60min", "15min", "5min", "1min")


def _dir_of(bias: Any) -> str:
    if bias is None:
        return "neutral"
    if isinstance(bias, dict):
        d = (bias.get("direction") or bias.get("bias") or bias.get("bias_label") or "neutral")
    else:
        d = str(bias)
    d = str(d).lower()
    if "bull" in d or d in ("buy", "long"):
        return "bullish"
    if "bear" in d or d in ("sell", "short"):
        return "bearish"
    return "neutral"


def mtf_alignment_score(
    *,
    direction: str,
    biases: dict[str, Any] | None,
    pd_arrays_aligned: int = 0,
    pd_arrays_total: int = 0,
) -> float:
    """
    How many TFs agree on direction (+ PD array agreement).
    biases keys should include weekly/daily/240min/60min/15min/5min when available.
    """
    biases = biases or {}
    checked = 0
    agree = 0
    for tf in TF_ORDER:
        if tf not in biases:
            continue
        checked += 1
        if _dir_of(biases[tf]) == direction:
            agree += 1
        elif _dir_of(biases[tf]) == "neutral":
            agree += 0.4
    tf_score = (agree / checked) if checked else 0.5
    if pd_arrays_total > 0:
        pd_score = pd_arrays_aligned / pd_arrays_total
        return float(0.75 * tf_score + 0.25 * pd_score)
    return float(tf_score)


def extract_biases_from_mtf_context(mtf_context: dict | None, analysis: dict | None = None) -> dict[str, Any]:
    """Pull bias map from topdown context / analysis for alignment scoring."""
    out: dict[str, Any] = {}
    analysis = analysis or {}
    if analysis.get("higher_timeframe_bias"):
        out["daily"] = analysis["higher_timeframe_bias"]
    if analysis.get("htf_bias"):
        out["240min"] = analysis["htf_bias"]
    if analysis.get("structure"):
        trend = analysis["structure"].get("trend")
        out["15min"] = {1: "bullish", -1: "bearish"}.get(trend, "neutral")
    ctx = mtf_context or {}
    for key in ("weekly_bias", "daily_bias", "h4_bias", "h1_bias", "parent_bias"):
        if key in ctx:
            tf = {
                "weekly_bias": "weekly",
                "daily_bias": "daily",
                "h4_bias": "240min",
                "h1_bias": "60min",
                "parent_bias": "240min",
            }[key]
            out[tf] = ctx[key]
    layers = ctx.get("layers") or ctx.get("timeframes") or {}
    if isinstance(layers, dict):
        for tf, info in layers.items():
            if isinstance(info, dict) and ("bias" in info or "direction" in info):
                out[str(tf)] = info
    return out
