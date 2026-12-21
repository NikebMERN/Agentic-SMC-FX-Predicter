# services/ops_alerts.py
"""Operational alerts: failed data feeds and abnormal signal results.

Alerts go to every admin (website bell + Telegram if linked; feed outages also by
email) and are rate limited per alert key, so a feed that stays down does not spam.
The last send is read back from the notifications table, so a restart or redeploy does
not repeat an alert either. Nothing here
changes trading behaviour on its own; the admin uses the kill switch
(Settings -> predictions_enabled / disabled_pairs) to act.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone

from utils.logger import get_logger

log = get_logger("services.ops_alerts")

ALERT_COOLDOWN_SECONDS = int(os.getenv("OPS_ALERT_COOLDOWN_SECONDS", "3600"))
# A feed that stays down is announced once, then repeated this often as a reminder.
FEED_ALERT_COOLDOWN_SECONDS = int(os.getenv("FEED_ALERT_COOLDOWN_SECONDS", "86400"))
FEED_FAILURE_THRESHOLD = int(os.getenv("FEED_FAILURE_ALERT_AFTER", "3"))
LOSS_STREAK_WINDOW = int(os.getenv("ABNORMAL_RESULTS_WINDOW", "10"))
LOSS_STREAK_MAX_LOSSES = int(os.getenv("ABNORMAL_RESULTS_MAX_LOSSES", "7"))

_last_sent: dict[str, float] = {}
_lock = threading.Lock()


def _stored_last_sent(key: str) -> float:
    """When this alert was last sent, by any earlier process (epoch seconds, 0 = never)."""
    from db.models import Notification
    from db.session import SessionLocal
    try:
        db = SessionLocal()
        try:
            row = (
                db.query(Notification.created_at)
                .filter(Notification.kind == "ops_alert",
                        Notification.meta_json == json.dumps({"key": key}))
                .order_by(Notification.created_at.desc())
                .first()
            )
        finally:
            db.close()
    except Exception as exc:
        log.debug("alert history unavailable: %s", exc)
        return 0.0
    return row[0].replace(tzinfo=timezone.utc).timestamp() if row and row[0] else 0.0


def _should_send(key: str, cooldown: int) -> bool:
    now = time.time()
    with _lock:
        if key not in _last_sent:
            _last_sent[key] = _stored_last_sent(key)
        if now - _last_sent[key] < cooldown:
            return False
        _last_sent[key] = now
        return True


def _email_admin(title: str, body: str) -> None:
    from utils import mailer
    from utils.config import ADMIN_EMAIL
    if ADMIN_EMAIL and mailer.is_configured():
        mailer.send_email(ADMIN_EMAIL, f"SmartFlow: {title}", body)


def alert_admins(key: str, title: str, body: str, *, cooldown: int | None = None,
                 email: bool = False) -> bool:
    """Send one rate-limited alert to all admins. Returns True if sent."""
    if not _should_send(key, ALERT_COOLDOWN_SECONDS if cooldown is None else cooldown):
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
    if email:
        try:
            _email_admin(title, body)
        except Exception as exc:
            log.warning("ops alert (email) failed: %s", exc)
    return True


def _in_background(fn) -> None:
    """Email and Telegram can take many seconds; never hold up a price request for them."""
    threading.Thread(target=fn, daemon=True, name="ops-alert").start()


def feed_blocked(provider: str, title: str, body: str) -> None:
    """A provider refuses us (bad key): alert at once, then only the daily reminder."""
    _in_background(lambda: alert_admins(
        f"feed:{provider}", title, body, cooldown=FEED_ALERT_COOLDOWN_SECONDS, email=True))


def feed_recovered(provider: str) -> None:
    """Tell the admins a blocked feed works again, and let a later outage alert at once."""
    def _send() -> None:
        alert_admins(f"feed:{provider}:recovered", f"Data feed working again: {provider}",
                     "Live prices, charts and signals are back.", cooldown=0, email=True)
        with _lock:
            _last_sent[f"feed:{provider}"] = 0.0
    _in_background(_send)


def feed_failure(provider: str, consecutive_failures: int, detail: str) -> None:
    """Called by the data layer after each failed fetch."""
    if consecutive_failures >= FEED_FAILURE_THRESHOLD:
        alert_admins(
            f"feed:{provider}",
            f"Data feed failing: {provider}",
            f"{consecutive_failures} consecutive failures. Last error: {detail[:300]}. "
            "Signals fall back to cached candles, which the stale-data check will block once too old.",
            cooldown=FEED_ALERT_COOLDOWN_SECONDS, email=True,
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
