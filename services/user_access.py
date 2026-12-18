# services/user_access.py
"""User approval status and prediction access checks."""
import os

from db.models import User
from db.session import SessionLocal

DEFAULT_SIGNALS_QUOTA = int(os.getenv("DEFAULT_SIGNALS_QUOTA", "5"))
FEEDBACK_DUE_HOURS = int(os.getenv("FEEDBACK_DUE_HOURS", "2"))


def get_user(user_id: int) -> User | None:
    db = SessionLocal()
    try:
        return db.query(User).filter(User.id == user_id).first()
    finally:
        db.close()


def user_status(user: User) -> str:
    status = getattr(user, "status", None)
    if status:
        return status
    return "active" if user.is_active else "pending"


def can_use_predictions(user: User | None) -> tuple[bool, str]:
    if not user:
        return False, "User not found"
    status = user_status(user)
    if status == "pending":
        user = activate_pending_user(user.id) or user
        status = user_status(user)
    if status == "banned" or not user.is_active:
        return False, "Account is suspended — contact support."
    if user.signals_remaining <= 0:
        return False, f"Free trial quota exhausted ({DEFAULT_SIGNALS_QUOTA} predictions total across web and Telegram). Contact admin to top up."
    return True, ""


def activate_pending_user(user_id: int) -> User | None:
    """Activate an account left 'pending' from when registration needed admin approval."""
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            return None
        if user_status(user) == "pending":
            user.status = "active"
            user.is_active = True
            if (user.signals_remaining or 0) <= 0:
                user.signals_remaining = DEFAULT_SIGNALS_QUOTA
            db.commit()
            db.refresh(user)
        db.expunge(user)
        return user
    finally:
        db.close()


def decrement_quota(user_id: int, amount: int = 1) -> tuple[bool, str]:
    """Spend `amount` predictions at once, or none. Atomic: two analyses started at the
    same moment can never both spend the last prediction."""
    from sqlalchemy import update

    amount = max(1, int(amount))
    activate_pending_user(user_id)
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).first()
        ok, msg = can_use_predictions(user)
        if not ok:
            return False, msg
        result = db.execute(
            update(User)
            .where(User.id == user_id, User.signals_remaining >= amount)
            .values(signals_remaining=User.signals_remaining - amount)
        )
        db.commit()
        if result.rowcount != 1:
            left = db.query(User.signals_remaining).filter(User.id == user_id).scalar() or 0
            if left <= 0:
                return False, can_use_predictions(db.query(User).filter(User.id == user_id).first())[1]
            return False, f"This needs {amount} predictions and you have {left} left."
        left = db.query(User.signals_remaining).filter(User.id == user_id).scalar()
        return True, f"Quota remaining: {left}"
    finally:
        db.close()


def increment_quota(user_id: int, amount: int = 1) -> None:
    """Refund prediction quota (e.g. after a failed analyze/predict). Atomic."""
    from sqlalchemy import update

    if amount <= 0:
        return
    db = SessionLocal()
    try:
        db.execute(update(User).where(User.id == user_id)
                   .values(signals_remaining=User.signals_remaining + int(amount)))
        db.commit()
    finally:
        db.close()


def remaining_quota(user_id: int) -> int:
    db = SessionLocal()
    try:
        return int(db.query(User.signals_remaining).filter(User.id == user_id).scalar() or 0)
    finally:
        db.close()
