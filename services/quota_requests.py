# services/quota_requests.py
"""Prediction-quota requests: user asks (web or Telegram), admin approves or rejects.

Rules
  * one pending request per user at a time
  * amount 1..MAX_REQUEST_AMOUNT
  * approval adds the granted amount to the user's quota in the same transaction
  * the user is notified on the website and on Telegram (if linked); admins are
    notified when a request arrives
"""
from __future__ import annotations

import os
from datetime import datetime

from db.models import QuotaRequest, User
from db.session import SessionLocal
from utils.logger import get_logger

log = get_logger("services.quota_requests")

MAX_REQUEST_AMOUNT = int(os.getenv("MAX_QUOTA_REQUEST", "100"))
MAX_REASON_CHARS = 500


class QuotaRequestError(ValueError):
    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.code = code


def serialize(row: QuotaRequest, username: str | None = None) -> dict:
    return {
        "id": row.id,
        "user_id": row.user_id,
        "username": username,
        "requested_amount": row.requested_amount,
        "reason": row.reason,
        "source": row.source,
        "status": row.status,
        "granted_amount": row.granted_amount,
        "admin_note": row.admin_note,
        "quota_before": row.quota_before,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "decided_at": row.decided_at.isoformat() if row.decided_at else None,
    }


def create_request(user_id: int, amount, reason: str | None = None, source: str = "web") -> dict:
    try:
        amount = int(amount)
    except (TypeError, ValueError):
        raise QuotaRequestError("Amount must be a whole number")
    if not 1 <= amount <= MAX_REQUEST_AMOUNT:
        raise QuotaRequestError(f"Amount must be between 1 and {MAX_REQUEST_AMOUNT}")
    reason = (reason or "").strip()[:MAX_REASON_CHARS] or None

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise QuotaRequestError("User not found", 404)
        pending = (
            db.query(QuotaRequest)
            .filter(QuotaRequest.user_id == user_id, QuotaRequest.status == "pending")
            .first()
        )
        if pending:
            raise QuotaRequestError(
                f"You already have a pending request (#{pending.id} for {pending.requested_amount}). "
                "An admin will review it soon.",
                409,
            )
        row = QuotaRequest(
            user_id=user_id,
            requested_amount=amount,
            reason=reason,
            source=source if source in ("web", "telegram") else "web",
            status="pending",
            quota_before=user.signals_remaining,
            created_at=datetime.utcnow(),
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        data = serialize(row, user.username)
    finally:
        db.close()

    try:
        from services.notification_service import notify_admins
        notify_admins(
            kind="quota_request",
            title=f"Quota request #{data['id']} — {data['username']}",
            body=f"Asks for {amount} more predictions"
                 + (f": {reason}" if reason else "") + f" (current quota {data['quota_before']}).",
            link="/quota-requests",
            meta={"request_id": data["id"], "user_id": user_id, "username": data["username"],
                  "amount": amount, "message": reason},
        )
    except Exception as exc:
        log.warning("Admin notification for quota request %s failed: %s", data["id"], exc)
    return data


def list_for_user(user_id: int, limit: int = 20) -> list[dict]:
    db = SessionLocal()
    try:
        rows = (
            db.query(QuotaRequest)
            .filter(QuotaRequest.user_id == user_id)
            .order_by(QuotaRequest.id.desc())
            .limit(limit)
            .all()
        )
        return [serialize(r) for r in rows]
    finally:
        db.close()


def list_for_admin(status: str | None = "pending", limit: int = 200) -> list[dict]:
    db = SessionLocal()
    try:
        q = db.query(QuotaRequest, User.username).join(User, User.id == QuotaRequest.user_id)
        if status and status != "all":
            q = q.filter(QuotaRequest.status == status)
        rows = q.order_by(QuotaRequest.id.desc()).limit(limit).all()
        return [serialize(r, username) for r, username in rows]
    finally:
        db.close()


def cancel_request(user_id: int, request_id: int) -> dict:
    db = SessionLocal()
    try:
        row = db.query(QuotaRequest).filter(
            QuotaRequest.id == request_id, QuotaRequest.user_id == user_id,
        ).first()
        if not row:
            raise QuotaRequestError("Request not found", 404)
        if row.status != "pending":
            raise QuotaRequestError(f"Request is already {row.status}", 409)
        row.status = "cancelled"
        row.decided_at = datetime.utcnow()
        db.commit()
        return serialize(row)
    finally:
        db.close()


def decide_request(
    request_id: int,
    admin_id: int,
    *,
    approve: bool,
    amount: int | None = None,
    note: str | None = None,
) -> dict:
    note = (note or "").strip()[:MAX_REASON_CHARS] or None
    db = SessionLocal()
    try:
        row = db.query(QuotaRequest).filter(QuotaRequest.id == request_id).with_for_update().first()
        if not row:
            raise QuotaRequestError("Request not found", 404)
        if row.status != "pending":
            raise QuotaRequestError(f"Request is already {row.status}", 409)
        user = db.query(User).filter(User.id == row.user_id).with_for_update().first()
        if not user:
            raise QuotaRequestError("User not found", 404)
        row.admin_id = admin_id
        row.admin_note = note
        row.decided_at = datetime.utcnow()
        if approve:
            granted = int(amount if amount is not None else row.requested_amount)
            if not 1 <= granted <= 10 * MAX_REQUEST_AMOUNT:
                raise QuotaRequestError("Granted amount out of range")
            row.status = "approved"
            row.granted_amount = granted
            user.signals_remaining = int(user.signals_remaining or 0) + granted
        else:
            row.status = "rejected"
            row.granted_amount = 0
        db.commit()
        data = serialize(row, user.username)
        remaining = user.signals_remaining
    finally:
        db.close()

    _notify_user_decision(data, remaining)
    return data


def _notify_user_decision(data: dict, remaining: int) -> None:
    approved = data["status"] == "approved"
    title = "Quota request approved" if approved else "Quota request declined"
    body = (
        f"{data['granted_amount']} predictions added. You now have {remaining}."
        if approved
        else f"Your request for {data['requested_amount']} predictions was declined."
    )
    if data.get("admin_note"):
        body += f" Note: {data['admin_note']}"
    try:
        from services.notification_service import create_notification
        create_notification(
            data["user_id"], kind="quota_updated", title=title, body=body,
            link="/settings", meta={"request_id": data["id"], "signals_remaining": remaining},
        )
    except Exception as exc:
        log.warning("Web notification for quota request %s failed: %s", data["id"], exc)
    try:
        from services.notifier import notify_user
        notify_user(data["user_id"], f"{title}\n{body}")
    except Exception as exc:
        log.warning("Telegram notification for quota request %s failed: %s", data["id"], exc)
