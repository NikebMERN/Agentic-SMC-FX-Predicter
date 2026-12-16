# services/risk_controls.py
"""Platform risk controls the admin can change from a friendly page.

Each control is a runtime setting (settings table) with a plain-language
label, safe bounds and the place in the engine that enforces it. Values
outside the bounds are refused, so the admin cannot set something unsafe
(e.g. 20 % risk per trade).
"""
from __future__ import annotations

from utils import settings

CONTROLS: list[dict] = [
    # --- Account protection ---
    {"key": "max_risk_pct", "group": "Account protection", "label": "Max risk per trade",
     "help": "Users can choose less, never more. Lot sizes are cut to this.", "unit": "%",
     "min": 0.1, "max": 2.0, "step": 0.1, "default": 1.0},
    {"key": "daily_loss_limit_pct", "group": "Account protection", "label": "Daily loss limit",
     "help": "After this loss in a day, new trades are blocked until tomorrow.", "unit": "%",
     "min": 0.5, "max": 5.0, "step": 0.5, "default": 3.0},
    {"key": "max_trades_per_day", "group": "Account protection", "label": "Max trades per day",
     "help": "Per user. Stops over-trading after a losing streak.", "unit": "trades",
     "min": 1, "max": 20, "step": 1, "default": 4, "integer": True},
    # --- Signal quality ---
    {"key": "min_final_confidence", "group": "Signal quality", "label": "Default minimum confidence",
     "help": "Used for users who have not picked their own level.", "unit": "%", "scale": 100,
     "min": 0.35, "max": 0.9, "step": 0.01, "default": 0.55},
    {"key": "user_min_confidence_floor", "group": "Signal quality", "label": "Lowest confidence a user may choose",
     "help": "Below ~45 % users get very aggressive signals with relaxed quality rules.", "unit": "%", "scale": 100,
     "min": 0.3, "max": 0.7, "step": 0.01, "default": 0.35},
    # --- Stops and targets ---
    {"key": "sl_min_pips", "group": "Stops & targets", "label": "Minimum stop distance",
     "help": "Stops are never placed closer than this (noise and spread).", "unit": "pips",
     "min": 2, "max": 30, "step": 0.5, "default": 5.0},
    {"key": "sl_max_pct", "group": "Stops & targets", "label": "Maximum stop distance",
     "help": "Setups whose protective structure is further away are rejected.", "unit": "% of price",
     "min": 0.05, "max": 3.0, "step": 0.05, "default": 0.4},
    {"key": "tp_max_pct", "group": "Stops & targets", "label": "Maximum target distance",
     "help": "Caps unrealistic targets.", "unit": "% of price",
     "min": 0.1, "max": 6.0, "step": 0.05, "default": 0.8},
]
_BY_KEY = {c["key"]: c for c in CONTROLS}


def get_control(key: str) -> float:
    c = _BY_KEY[key]
    value = settings.get_float(key, c["default"])
    return max(c["min"], min(c["max"], value))


def list_controls() -> dict:
    rows = []
    for c in CONTROLS:
        rows.append({**c, "value": get_control(c["key"])})
    toggles = {
        "predictions_enabled": str(settings.get("predictions_enabled", "true")).lower() not in ("0", "false", "no", "off"),
        "disabled_pairs": [p for p in (settings.get("disabled_pairs", "") or "").split(",") if p.strip()],
    }
    return {"controls": rows, "kill_switch": toggles}


def update_controls(values: dict) -> dict:
    """Validate everything first, then write. Raises ValueError listing every problem."""
    errors, clean = [], {}
    for key, raw in (values or {}).items():
        if key == "predictions_enabled":
            clean[key] = "true" if bool(raw) else "false"
            continue
        if key == "disabled_pairs":
            pairs = raw if isinstance(raw, list) else str(raw).split(",")
            clean[key] = ",".join(sorted({p.strip().upper() for p in pairs if p and p.strip()}))
            continue
        c = _BY_KEY.get(key)
        if not c:
            errors.append(f"Unknown control: {key}")
            continue
        try:
            v = float(raw)
        except (TypeError, ValueError):
            errors.append(f"{c['label']}: must be a number")
            continue
        if not c["min"] <= v <= c["max"]:
            scale = c.get("scale", 1)
            errors.append(f"{c['label']}: must be between {c['min'] * scale:g} and {c['max'] * scale:g} {c['unit']}")
            continue
        clean[key] = str(int(v) if c.get("integer") else v)
    if errors:
        raise ValueError("; ".join(errors))
    for key, value in clean.items():
        settings.set(key, value)
    return list_controls()
