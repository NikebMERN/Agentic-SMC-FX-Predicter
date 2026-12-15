# services/ops_alerts.py
"""Operational alerts: failed data feeds and abnormal signal results.

Alerts go to every admin (website bell + Telegram if linked) and are rate
limited per alert key, so a feed that stays down does not spam. Nothing here
changes trading behaviour on its own; the admin uses the kill switch
(Settings -> predictions_enabled / disabled_pairs) to act.
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta

from utils.logger import get_logger

log = get_logger("services.ops_alerts")

ALERT_COOLDOWN_SECONDS = int(os.getenv("OPS_ALERT_COOLDOWN_SECONDS", "3600"))
FEED_FAILURE_THRESHOLD = int(os.getenv("FEED_FAILURE_ALERT_AFTER", "3"))
LOSS_STREAK_WINDOW = int(os.getenv("ABNORMAL_RESULTS_WINDOW", "10"))
LOSS_STREAK_MAX_LOSSES = int(os.getenv("ABNORMAL_RESULTS_MAX_LOSSES", "7"))

_last_sent: dict[str, float] = {}
_lock = threading.Lock()


def _should_send(key: str) -> bool:
    now = time.time()
    with _lock:
        if now - _last_sent.get(key, 0) < ALERT_COOLDOWN_SECONDS:
            return False
        _last_sent[key] = now
        return True


def alert_admins(key: str, title: str, body: str) -> bool:
    """Send one rate-limited alert to all admins. Returns True if sent."""
    if not _should_send(key):
        return False
    log.warning("OPS ALERT %s: %s — %s", key, title, body)
    try:
        from services.notification_service import notify_admins
        notify_admins(kind="ops_alert", title=title[:160], body=body, link="/operations", meta={"key": key})
    except Exception as exc:
        log.warning("ops alert (web) failed: %s", exc)
    try:
        from services.notifier import notify_admin
        notify_admin(f"⚠ {title}\n{body}")
    except Exception as exc:
        log.debug("ops alert (telegram) failed: %s", exc)
    return True


def feed_failure(provider: str, consecutive_failures: int, detail: str) -> None:
    """Called by the data layer after each failed fetch."""
    if consecutive_failures >= FEED_FAILURE_THRESHOLD:
        alert_admins(
            f"feed:{provider}",
            f"Data feed failing: {provider}",
            f"{consecutive_failures} consecutive failures. Last error: {detail[:300]}. "
            "Signals fall back to cached candles, which the stale-data check will block once too old.",
        )


def check_abnormal_results(now: datetime | None = None) -> dict | None:
    """Alert when recent verified outcomes look abnormal (losing streak)."""
    from db.models import PredictionReview, SignalOutcome
    from db.session import SessionLocal

    since = (now or datetime.utcnow()) - timedelta(days=7)
    db = SessionLocal()
    try:
        rows = (
            db.query(SignalOutcome)
            .join(PredictionReview, PredictionReview.id == SignalOutcome.prediction_id)
            .filter(PredictionReview.is_shadow.is_(False), SignalOutcome.verified_at >= since)
            .order_by(SignalOutcome.verified_at.desc())
            .limit(LOSS_STREAK_WINDOW)
            .all()
        )
        outcomes = [(o.outcome or "").upper() for o in rows]
        r_values = [o.r_multiple for o in rows if o.r_multiple is not None]
    finally:
        db.close()
    if len(outcomes) < LOSS_STREAK_WINDOW:
        return None
    losses = sum(1 for o in outcomes if o in {"SL_BEFORE_TP", "SL"})
    if losses < LOSS_STREAK_MAX_LOSSES:
        return None
    total_r = round(sum(r_values), 2) if r_values else None
    summary = {"window": len(outcomes), "losses": losses, "total_r": total_r}
    alert_admins(
        "results:loss_streak",
        "Abnormal results: losing streak",
        f"{losses} of the last {len(outcomes)} verified signals hit their stop (total {total_r}R). "
        "Consider pausing predictions (kill switch) and reviewing recent setups.",
    )
    return summary
