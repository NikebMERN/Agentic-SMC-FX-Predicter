"""Multi-timeframe alignment score 0-1."""
from __future__ import annotations

from core.config_loader import section


def _dir_from_label(label: str | None) -> str:
    s = str(label or "").lower()
    if "bull" in s:
        return "bullish"
    if "bear" in s:
        return "bearish"
    return "neutral"


def compute_mtf_alignment(
    analysis: dict,
    mtf_ctx: dict | None,
    direction: str | None,
) -> float:
    """How many TFs agree on direction / PD array. Counter-bias heavily penalized."""
    if not direction:
        return 0.0
    cfg = section("mtf")
    penalty = float(cfg.get("counter_bias_penalty", 0.25))

    votes: list[str] = []

    # Structure TF from analysis
    trend = (analysis.get("structure") or {}).get("trend", 0)
    if trend == 1:
        votes.append("bullish")
    elif trend == -1:
        votes.append("bearish")
    else:
        votes.append("neutral")

    htf = analysis.get("htf_bias") or {}
    votes.append(htf.get("direction") or _dir_from_label(analysis.get("higher_timeframe_bias")))

    if mtf_ctx:
        for key in ("structure_bias", "setup_bias", "execution_bias", "htf_bias", "liquidity_draw"):
            node = mtf_ctx.get(key)
            if isinstance(node, dict):
                votes.append(node.get("direction") or _dir_from_label(node.get("bias")))
            elif isinstance(node, str):
                votes.append(_dir_from_label(node))
        # Optional extended ladder snapshots
        for tf_snap in mtf_ctx.get("timeframe_biases") or []:
            if isinstance(tf_snap, dict):
                votes.append(tf_snap.get("direction") or _dir_from_label(tf_snap.get("bias")))

    # PD array agreement
    zone = (analysis.get("premium_discount") or {}).get("zone")
    pd_agree = (
        (direction == "bullish" and zone == "discount")
        or (direction == "bearish" and zone == "premium")
    )

    usable = [v for v in votes if v in ("bullish", "bearish", "neutral")]
    if not usable:
        return 0.35 if pd_agree else 0.2

    agree = sum(1 for v in usable if v == direction)
    oppose = sum(1 for v in usable if v in ("bullish", "bearish") and v != direction)
    neutral = sum(1 for v in usable if v == "neutral")
    n = len(usable)
    base = agree / n
    # Neutrals count as partial
    base += 0.25 * (neutral / n)
    if oppose:
        base = max(0.0, base - penalty * (oppose / n))
    if pd_agree:
        base = min(1.0, base + 0.1)
    else:
        base = max(0.0, base - 0.1)
    return float(max(0.0, min(1.0, base)))
