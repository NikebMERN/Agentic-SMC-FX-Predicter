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
        "parent": ["daily", "240min"],
        "structure": ["60min"],
        "setup": ["60min"],
        "execution": ["30min", "15min"],
    },
}

VALID_STYLES = frozenset(_BASE_STYLE_LADDERS.keys())

# Human-readable labels for API / UI
TF_LABELS = {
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
    "daily": "swing",
    "position": "swing",
}

# Order from highest to lowest timeframe, for validating custom breakdowns.
TF_ORDER = ["daily", "240min", "60min", "30min", "15min", "5min", "1min"]
LAYER_KEYS = ("bias", "structure", "entry", "execution")


TF_ALIASES = {
    "d": "daily", "d1": "daily", "1d": "daily", "day": "daily",
    "h4": "240min", "4h": "240min", "240": "240min",
    "h1": "60min", "1h": "60min", "60": "60min", "60m": "60min",
    "m30": "30min", "30m": "30min", "30": "30min",
    "m15": "15min", "15m": "15min", "15": "15min",
    "m5": "5min", "5m": "5min", "5": "5min",
    "m1": "1min", "1m": "1min", "1": "1min",
}


def normalize_breakdown(breakdown: dict | None) -> dict | None:
    """Validated {bias, structure, entry, execution} with canonical timeframe names."""
    ladder = custom_ladder(breakdown)
    if not ladder:
        return None
    return {"bias": ladder["parent"][0], "structure": ladder["structure"][0],
            "entry": ladder["setup"][0], "execution": ladder["execution"][0]}


def custom_ladder(breakdown: dict | None) -> dict[str, list[str]] | None:
    """Validate a user breakdown {bias, structure, entry, execution} into a ladder.

    Raises ValueError with a readable message when a timeframe is unknown or the
    breakdown is not top-down (each layer must be the same or a lower TF than
    the one above it).
    """
    if not breakdown:
        return None
    tfs = {}
    for key in LAYER_KEYS:
        tf = str(breakdown.get(key) or "").strip().lower()
        tf = TF_ALIASES.get(tf, tf)
        if tf not in TF_ORDER:
            raise ValueError(f"{key} timeframe must be one of {', '.join(TF_LABELS[t] for t in TF_ORDER)}")
        tfs[key] = tf
    ranks = [TF_ORDER.index(tfs[k]) for k in LAYER_KEYS]
    if ranks != sorted(ranks):
        raise ValueError("Timeframes must go from higher to lower: bias >= structure >= entry >= execution")
    if tfs["bias"] == tfs["entry"]:
        raise ValueError("Bias timeframe must be higher than the entry timeframe")
    return {
        "parent": [tfs["bias"]],
        "structure": [tfs["structure"]],
        "setup": [tfs["entry"]],
        "execution": [tfs["execution"]],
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


STYLE_INFO = {
    "scalping": {"label": "Scalp", "hold": "minutes to ~1 hour", "description": "Fast entries on 5M/1M inside a 1H/4H bias."},
    "intraday": {"label": "Intraday", "hold": "1 to 4 hours", "description": "15M structure, 5M entries, closed the same session."},
    "swing": {"label": "Daily / swing", "hold": "1 to 5 days", "description": "Daily/4H bias, 1H setups, 30M/15M entries."},
}

STRATEGY_INFO = {
    "both": {"label": "SMC + ICT", "description": "Structure, liquidity and PD arrays plus ICT timing (kill zones, OTE, silver bullet)."},
    "smc": {"label": "SMC only", "description": "Market structure, order blocks, FVGs and liquidity sweeps. No session timing."},
    "ict": {"label": "ICT only", "description": "Kill zones, OTE, premium/discount and the ICT entry models."},
}


def analysis_options() -> dict:
    """Everything a client needs to render the strategy / style / timeframe pickers."""
    styles = []
    for key in ("scalping", "intraday", "swing"):
        lad = ladder_for(key)
        styles.append({
            "value": key,
            **STYLE_INFO[key],
            "ladder": {
                "bias": lad["parent"][0],
                "structure": (lad.get("structure") or lad["parent"])[0],
                "entry": lad["setup"][0],
                "execution": (lad.get("execution") or lad["setup"])[0],
            },
            "timeframes": timeframe_labels(key),
        })
    return {
        "styles": styles,
        "strategies": [{"value": k, **v} for k, v in STRATEGY_INFO.items()],
        "timeframes": [{"value": tf, "label": TF_LABELS[tf]} for tf in TF_ORDER],
        "layers": [
            {"key": "bias", "label": "Bias", "help": "Higher-timeframe direction (where price is drawn)."},
            {"key": "structure", "label": "Structure", "help": "Swings, BOS/CHoCH and liquidity pools."},
            {"key": "entry", "label": "Entry", "help": "Setup detection: OB, FVG, breaker, sweep."},
            {"key": "execution", "label": "Execution", "help": "Lower-TF confirmation before entering."},
        ],
    }
