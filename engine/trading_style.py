# engine/trading_style.py
"""Trading style → multi-timeframe ladder for top-down SMC/ICT analysis."""
from __future__ import annotations

import os

# Baseline ladders. The "intraday" ladder is overridden by config.trade_profile
# (M15 bias / M5 entry / optional M1 refine) so env TF_* knobs take effect.
_BASE_STYLE_LADDERS: dict[str, dict[str, list[str]]] = {
    "scalping": {
        "parent": ["60min", "240min"],
        "structure": ["60min"],
        "setup": ["15min"],
        "execution": ["5min", "1min"],
    },
    "intraday": {
        "parent": ["15min"],
        "structure": ["15min"],
        "setup": ["5min"],
        "execution": ["5min", "1min"],
    },
    "swing": {
        "parent": ["weekly", "daily", "240min"],
        "structure": ["60min"],
        "setup": ["60min"],
        "execution": ["30min", "15min"],
    },
}

VALID_STYLES = frozenset(_BASE_STYLE_LADDERS.keys())

# Human-readable labels for API / UI
TF_LABELS = {
    "weekly": "W1",
    "week": "W1",
    "daily": "Daily",
    "240min": "4H",
    "60min": "1H",
    "30min": "30M",
    "15min": "15M",
    "5min": "5M",
    "3min": "3M",
    "1min": "1M",
}

HORIZON_ALIASES = {
    "scalp": "scalping",
    "scalping": "scalping",
    "intraday": "intraday",
    "day": "intraday",
    "swing": "swing",
}


def _intraday_ladder_from_profile() -> dict[str, list[str]]:
    try:
        from config.trade_profile import get_profile

        return get_profile("intraday").ladder()
    except Exception:
        structure = os.getenv("TF_STRUCTURE", "15min").strip() or "15min"
        setup = os.getenv("TF_SETUP", "5min").strip() or "5min"
        execution = os.getenv("TF_EXECUTION", "5min").strip() or "5min"
        refine = (os.getenv("TF_REFINE", "1min") or "").strip() or None
        exec_tfs = [execution]
        if refine and refine not in exec_tfs:
            exec_tfs.append(refine)
        return {
            "parent": [structure],
            "structure": [structure],
            "setup": [setup],
            "execution": exec_tfs,
        }


def _style_ladders() -> dict[str, dict[str, list[str]]]:
    ladders = {k: {lk: list(lv) for lk, lv in v.items()} for k, v in _BASE_STYLE_LADDERS.items()}
    ladders["intraday"] = _intraday_ladder_from_profile()
    return ladders


# Public alias kept for callers/tests that import STYLE_LADDERS
STYLE_LADDERS = _style_ladders()


def normalize_trading_style(raw: str | None) -> str:
    """Map horizon/tradingStyle input to scalping | intraday | swing."""
    key = (raw or "intraday").strip().lower().replace("-", "_")
    key = HORIZON_ALIASES.get(key, key)
    if key not in VALID_STYLES:
        return "intraday"
    return key


def ladder_for(style: str) -> dict[str, list[str]]:
    style = normalize_trading_style(style)
    if style == "intraday":
        return _intraday_ladder_from_profile()
    return _BASE_STYLE_LADDERS[style]


def all_timeframes(style: str) -> list[str]:
    """Unique ordered timeframes used for a style (deduped)."""
    lad = ladder_for(style)
    seen: set[str] = set()
    out: list[str] = []
    for layer in ("parent", "structure", "setup", "execution"):
        for tf in lad.get(layer, []):
            if tf not in seen:
                seen.add(tf)
                out.append(tf)
    return out


def timeframe_labels(style: str) -> list[str]:
    return [TF_LABELS.get(tf, tf) for tf in all_timeframes(style)]


def primary_entry_tf(style: str) -> str:
    """Default entry/analysis frame when MTF auto is selected."""
    lad = ladder_for(style)
    setup = lad.get("setup") or ["5min"]
    return setup[0]


def primary_execution_tf(style: str) -> str:
    lad = ladder_for(style)
    execution = lad.get("execution") or ["5min"]
    return execution[0]


def primary_structure_tf(style: str) -> str:
    lad = ladder_for(style)
    structure = lad.get("structure") or lad.get("parent") or ["15min"]
    return structure[0]
