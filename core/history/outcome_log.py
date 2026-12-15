"""Persist signal features for self-training / history comparison."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from utils.logger import get_logger

log = get_logger("core.history.outcome_log")

# SIGNAL_OUTCOME_LOG overrides the location (tests point it at a temp file so they
# never feed fake signals into retraining data).
_LOCAL_LOG = Path(
    os.getenv("SIGNAL_OUTCOME_LOG")
    or Path(__file__).resolve().parent.parent.parent / "data" / "signal_outcomes.jsonl"
)


def log_signal_features(result: dict) -> None:
    """Append a training-friendly snapshot (never blocks the pipeline)."""
    decision = result.get("decision") or {}
    signal = result.get("signal_v2") or decision.get("signal_v2") or {}
    setup = (signal.get("setup") or {}) if isinstance(signal, dict) else {}
    conf = (signal.get("confidence") or {}) if isinstance(signal, dict) else {}
    row = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "symbol": result.get("symbol"),
        "interval": result.get("interval"),
        "action": decision.get("action"),
        "direction": decision.get("direction") or (setup.get("direction") if setup else None),
        "setup_name": setup.get("name") if setup else None,
        "quality_score": setup.get("quality_score") if setup else None,
        "shape_similarity": setup.get("shape_similarity") if setup else None,
        "confidence": decision.get("confidence"),
        "confidence_score": conf.get("score") if conf else None,
        "confidence_tier": conf.get("tier") if conf else None,
        "breakdown": conf.get("breakdown") if conf else None,
        "sample_size": conf.get("sample_size") if conf else 0,
        "entry": decision.get("entry"),
        "stop_loss": decision.get("stop_loss"),
        "take_profit": decision.get("take_profit"),
        "plan": signal.get("plan") if isinstance(signal, dict) else None,
        "mtf_alignment": signal.get("mtf_alignment") if isinstance(signal, dict) else None,
        "meta_feature_snapshot": result.get("meta_feature_snapshot"),
    }
    try:
        _LOCAL_LOG.parent.mkdir(parents=True, exist_ok=True)
        with _LOCAL_LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
    except Exception as exc:
        log.debug("local outcome log failed: %s", exc)

    # Best-effort DB annotation when prediction reviews exist
    try:
        from core.history.comparable import ComparableCase, register_cases
        # Placeholder memory entry without outcome (filled later by feedback)
        if setup.get("name") and setup.get("direction"):
            register_cases([
                ComparableCase(
                    setup_name=setup["name"],
                    direction=setup["direction"],
                    pair=str(result.get("symbol") or ""),
                    session=None,
                    won=False,
                    r_multiple=0.0,
                    when=datetime.now(timezone.utc),
                )
            ])
    except Exception:
        pass


def record_outcome(
    *,
    setup_name: str,
    direction: str,
    pair: str,
    won: bool,
    r_multiple: float,
    session: str | None = None,
    time_to_target_hours: float | None = None,
    mae_r: float | None = None,
    confidence_score: float | None = None,
) -> None:
    """Record realized outcome for history + calibration datasets."""
    from core.history.comparable import ComparableCase, register_cases

    register_cases([
        ComparableCase(
            setup_name=setup_name,
            direction=direction,
            pair=pair,
            session=session,
            won=won,
            r_multiple=r_multiple,
            time_to_target_hours=time_to_target_hours,
            mae_r=mae_r,
            when=datetime.now(timezone.utc),
        )
    ])
    try:
        row = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "type": "outcome",
            "setup_name": setup_name,
            "direction": direction,
            "pair": pair,
            "won": won,
            "r_multiple": r_multiple,
            "confidence_score": confidence_score,
            "time_to_target_hours": time_to_target_hours,
            "mae_r": mae_r,
        }
        _LOCAL_LOG.parent.mkdir(parents=True, exist_ok=True)
        with _LOCAL_LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
    except Exception:
        pass
