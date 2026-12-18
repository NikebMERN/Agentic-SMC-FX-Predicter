# services/email_verification.py
"""Email verification and one free trial per person.

Sign-up creates the account with 0 predictions and emails a 6-digit code. Confirming the
code verifies the email and grants the free trial, unless this person already had one:

* the same mailbox cannot register twice, also when disguised (Gmail dots, +tags,
  googlemail.com), and throw-away email domains are refused;
* a browser/device that already received a trial does not get another;
* at most TRIAL_MAX_PER_IP trials per network (IP) per TRIAL_IP_WINDOW_DAYS.

IPs and device ids are stored only as salted SHA-256 hashes. An admin can always grant
predictions by hand (Users -> approve).
"""
from __future__ import annotations

import hashlib
import os
import secrets
from datetime import datetime, timedelta

from sqlalchemy import func

from db.models import EmailVerification, User
from db.session import SessionLocal
from utils import mailer
from utils.logger import get_logger
from utils.security import check_password, hash_password

log = get_logger("services.email_verification")

CODE_TTL_MINUTES = 30
MAX_ATTEMPTS = 5
RESEND_COOLDOWN_SECONDS = 60
TRIAL_MAX_PER_IP = int(os.getenv("TRIAL_MAX_PER_IP", "3"))
TRIAL_IP_WINDOW_DAYS = int(os.getenv("TRIAL_IP_WINDOW_DAYS", "30"))

DISPOSABLE_DOMAINS = {
    "mailinator.com", "guerrillamail.com", "guerrillamail.net", "guerrillamail.org", "sharklasers.com",
    "10minutemail.com", "10minutemail.net", "tempmail.com", "temp-mail.org", "temp-mail.io",
    "tempmailo.com", "tempail.com", "throwawaymail.com", "yopmail.com", "yopmail.net", "yopmail.fr",
    "getnada.com", "nada.email", "dispostable.com", "maildrop.cc", "mintemail.com", "trashmail.com",
    "trashmail.de", "fakeinbox.com", "mailnesia.com", "mohmal.com", "emailondeck.com", "spamgourmet.com",
    "mytemp.email", "tempr.email", "discard.email", "moakt.com", "burnermail.io", "inboxkitten.com",
    "mailpoof.com", "33mail.com", "spambox.us", "getairmail.com", "dropmail.me", "emailfake.com",
    "minuteinbox.com", "tmpmail.org", "tmpmail.net", "tmail.ws", "linshiyouxiang.net", "byom.de",
    "1secmail.com", "1secmail.net", "1secmail.org", "mailcatch.com", "spam4.me", "grr.la",
}


def verification_required() -> bool:
    """On unless EMAIL_VERIFICATION_REQUIRED=false (e.g. a private install with no mail server)."""
    return os.getenv("EMAIL_VERIFICATION_REQUIRED", "true").strip().lower() not in {"0", "false", "no", "off"}


def canonical_email(email: str) -> str:
    local, _, domain = (email or "").strip().lower().partition("@")
    if domain == "googlemail.com":
        domain = "gmail.com"
    local = local.split("+", 1)[0]
    if domain == "gmail.com":
        local = local.replace(".", "")
    return f"{local}@{domain}"[:120]


def is_disposable(email: str) -> bool:
    domain = (email or "").strip().lower().rpartition("@")[2]
    return any(domain == d or domain.endswith("." + d) for d in DISPOSABLE_DOMAINS)


def fingerprint(value: str | None) -> str | None:
    if not value:
        return None
    from utils.security import SECRET_KEY
    return hashlib.sha256(f"{SECRET_KEY}|{value}".encode()).hexdigest()


def email_in_use(email: str) -> bool:
    canon = canonical_email(email)
    db = SessionLocal()
    try:
        return db.query(User.id).filter(
            (User.email_canonical == canon) | (func.lower(User.email) == email.strip().lower())
        ).first() is not None
    finally:
        db.close()


def issue_code(user_id: int) -> tuple[str | None, bool, str | None]:
    """New code for the user (older ones stop working). Returns (code, sent, error)."""
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            return None, False, "Account not found"
        if user.email_verified_at:
            return None, False, "This email is already verified. Sign in."
        last = (
            db.query(EmailVerification)
            .filter(EmailVerification.user_id == user_id)
            .order_by(EmailVerification.id.desc())
            .first()
        )
        if last and last.created_at and (datetime.utcnow() - last.created_at).total_seconds() < RESEND_COOLDOWN_SECONDS:
            wait = RESEND_COOLDOWN_SECONDS - int((datetime.utcnow() - last.created_at).total_seconds())
            return None, False, f"Please wait {wait} seconds before asking for another code"
        db.query(EmailVerification).filter(
            EmailVerification.user_id == user_id, EmailVerification.used.is_(False)
        ).update({EmailVerification.used: True})
        code = f"{secrets.randbelow(1_000_000):06d}"
        db.add(EmailVerification(
            user_id=user_id, code_hash=hash_password(code),
            expires_at=datetime.utcnow() + timedelta(minutes=CODE_TTL_MINUTES),
            created_at=datetime.utcnow(),
        ))
        db.commit()
        email = user.email
    finally:
        db.close()
    sent = mailer.send_email(
        email,
        "SmartFlow AI - confirm your email",
        f"Your SmartFlow verification code is: {code}\n\n"
        f"Enter it on the sign-in page within {CODE_TTL_MINUTES} minutes to activate your account "
        "and your free trial.\n\nIf you did not create an account, ignore this email.",
    )
    log.info("Verification code issued for user %s (email sent: %s)", user_id, sent)
    return code, sent, None


def resend(email: str) -> tuple[str | None, bool, str | None]:
    """Never reveals whether the account exists: unknown emails look like a send."""
    db = SessionLocal()
    try:
        user = db.query(User).filter(func.lower(User.email) == (email or "").strip().lower()).first()
        user_id = user.id if user and not user.email_verified_at else None
    finally:
        db.close()
    if not user_id:
        return None, True, None
    return issue_code(user_id)


def _trial_blocked(db, user: User) -> str | None:
    if user.signup_device_hash and db.query(User.id).filter(
        User.id != user.id,
        User.signup_device_hash == user.signup_device_hash,
        User.trial_granted_at.isnot(None),
    ).first():
        return "device"
    if user.signup_ip_hash:
        since = datetime.utcnow() - timedelta(days=TRIAL_IP_WINDOW_DAYS)
        count = db.query(User.id).filter(
            User.id != user.id,
            User.signup_ip_hash == user.signup_ip_hash,
            User.trial_granted_at >= since,
        ).count()
        if count >= TRIAL_MAX_PER_IP:
            return "network"
    return None


def grant_trial_if_eligible(db, user: User) -> tuple[bool, str]:
    """Grant the free trial once per person; returns (granted, message). Caller commits."""
    from services.user_access import DEFAULT_SIGNALS_QUOTA

    if user.trial_granted_at:
        return False, "Your account is ready."
    blocked = _trial_blocked(db, user)
    if blocked:
        log.warning("Free trial refused for user %s (already used on this %s)", user.id, blocked)
        return False, (
            f"Your account is ready, but a free trial was already used on this {blocked}, "
            "so this account starts with 0 predictions. Contact support to get access."
        )
    user.trial_granted_at = datetime.utcnow()
    user.signals_remaining = max(user.signals_remaining or 0, DEFAULT_SIGNALS_QUOTA)
    return True, f"Email confirmed: your {DEFAULT_SIGNALS_QUOTA} free trial predictions are ready."


def verify(email: str, code: str) -> tuple[bool, str, dict | None]:
    """Check the code; on success verify the email and grant the trial."""
    db = SessionLocal()
    try:
        user = db.query(User).filter(func.lower(User.email) == (email or "").strip().lower()).first()
        if not user:
            return False, "Invalid or expired code", None
        if user.email_verified_at:
            return True, "Email already verified. Sign in.", {"signals_remaining": user.signals_remaining, "trial_granted": False}
        row = (
            db.query(EmailVerification)
            .filter(EmailVerification.user_id == user.id, EmailVerification.used.is_(False))
            .order_by(EmailVerification.id.desc())
            .first()
        )
        if not row or row.expires_at < datetime.utcnow():
            return False, "Invalid or expired code. Ask for a new one.", None
        if row.attempts >= MAX_ATTEMPTS:
            row.used = True
            db.commit()
            return False, "Too many wrong codes. Ask for a new one.", None
        if not check_password(str(code or "").strip(), row.code_hash):
            row.attempts += 1
            db.commit()
            return False, "Wrong code", None
        row.used = True
        user.email_verified_at = datetime.utcnow()
        granted, message = grant_trial_if_eligible(db, user)
        db.commit()
        log.info("User %s verified email (trial granted: %s)", user.id, granted)
        return True, message, {"signals_remaining": user.signals_remaining, "trial_granted": granted}
    finally:
        db.close()
