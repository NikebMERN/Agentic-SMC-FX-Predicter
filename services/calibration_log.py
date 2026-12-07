"""Log signal features/outcomes for confidence recalibration (self-training)."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from utils.logger import get_logger

log = get_logger("services.calibration_log")


def log_signal_for_calibration(symbol: str, signal: dict[str, Any], *, source: str = "pipeline") -> None:
    """Persist a lightweight calibration row when DB models are available."""
    if not signal:
        return
    try:
        from db.session import SessionLocal
        from db.models import PredictionReview

        # Attach calibrated fields onto the newest pending review for this symbol if present
        db = SessionLocal()
        try:
            row = (
                db.query(PredictionReview)
                .filter(PredictionReview.symbol == symbol.upper())
                .order_by(PredictionReview.id.desc())
                .first()
            )
            if row is None:
                return
            scores = {
                "calibrated_confidence": signal.get("confidence"),
                "tier": signal.get("tier"),
                "breakdown": signal.get("confidence_breakdown"),
                "setup_id": signal.get("setup_id"),
                "history": signal.get("history"),
                "source": source,
                "logged_at": datetime.utcnow().isoformat(),
            }
            existing = {}
            if row.scores_json:
                try:
                    existing = json.loads(row.scores_json)
                except Exception:
                    existing = {}
            existing["core_calibration"] = scores
            row.scores_json = json.dumps(existing, default=str)
            if signal.get("confidence") is not None:
                row.final_confidence = float(signal["confidence"]) / 100.0
            db.commit()
        finally:
            db.close()
    except Exception as exc:
        log.debug("calibration log skipped: %s", exc)


def confidence_drift_psi(expected_bins: list[float], actual_bins: list[float], eps: float = 1e-6) -> float:
    """Population Stability Index between expected and actual confidence histograms."""
    if len(expected_bins) != len(actual_bins) or not expected_bins:
        return 0.0
    psi = 0.0
    for e, a in zip(expected_bins, actual_bins):
        e = max(float(e), eps)
        a = max(float(a), eps)
        psi += (a - e) * __import__("math").log(a / e)
    return float(psi)
