# admin_panel.py
"""Admin panel: UI (served at /admin) + JSON API (/admin/api/*).

Everything on the platform is controllable from here:
  - dashboard: totals, system health, data freshness
  - users: search, promote/demote, ban/unban, delete
  - signals: list, create manual signal (override the AI)
  - trades: list all, force-close
  - models & data: per-pair model metrics, retrain, delete, refresh CSVs
  - predict: run the full pipeline for any pair from the browser
  - settings: supported pairs and confidence floor, persisted in DB
  - logs: live tail of the application log

Every /admin/api/* route (except login) requires a JWT belonging to a
user with role='admin'.
"""
import glob
import json
import os
import secrets
import threading
import time
import re
from datetime import datetime, timedelta, timezone

import joblib
from flask import Blueprint, jsonify, request, send_from_directory  # type: ignore

from ml.scopes import default_model_name
from services.feed_guard import last_block_reason
from engine.data import DATA_DIR, active_provider, csv_path, get_data, normalize_symbol, validate_interval, supported_intervals
from engine.model_trainer import MODEL_DIR  # legacy artifact listing only
from engine.pipeline import predict_symbol
from utils import settings
from utils.config import (
    ALPHA_VANTAGE_API_KEY, CORS_ORIGINS, DATA_PROVIDER, FETCH_COOLDOWN_MINUTES,
    INTERVAL, OANDA_API_KEY, OANDA_ENV, TELEGRAM_BOT_TOKEN,
)
from utils.logger import LOG_FILE, get_logger
from utils.security import admin_required, check_password, hash_password
from utils import mailer
from services.user_service import login_user
from services.signal_service import create_signal
from services.trade_service import close_trade, OUTCOME_WIN, OUTCOME_LOSS, OUTCOME_NEUTRAL
from services.admin_audit import log_admin_action
from db.models import (
    Account, AdminLog, ModelVersion, PasswordReset, PredictionReview,
    Setting, Signal, TelegramLink, Trade, TrainingRecord, User, UserFeedback,
)
from db.session import SessionLocal

log = get_logger("admin")

admin_bp = Blueprint("admin", __name__)

_refresh_state = {"running": False, "progress": "", "started_at": None}

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__)))
ADMIN_DIST = os.path.join(PROJECT_ROOT, "static", "admin")


def _serialize(obj):
    out = {}
    for c in obj.__table__.columns:
        val = getattr(obj, c.name)
        if isinstance(val, datetime):
            val = val.isoformat()
        out[c.name] = val
    return out


def _user_email_fields(user, telegram_link: TelegramLink | None = None) -> dict:
    """Raw email + admin-friendly display label."""
    email = (user.email or "").strip()
    if email.endswith("@telegram.local"):
        chat = email[3:].split("@", 1)[0] if email.startswith("tg_") else None
        if telegram_link and telegram_link.chat_id:
            chat = telegram_link.chat_id
        label = f"Telegram · chat {chat}" if chat else f"Telegram · {user.username}"
        return {"email": email, "email_display": label, "email_kind": "telegram"}
    if not email:
        return {"email": None, "email_display": "—", "email_kind": "missing"}
    return {"email": email, "email_display": email, "email_kind": "standard"}


def _outcome_score_meta(score: int | None) -> dict:
    if score == OUTCOME_WIN:
        return {
            "outcome_score_label": "Win +10",
            "scoring_help": "Profitable close — +10 points for model feedback weighting.",
        }
    if score == OUTCOME_LOSS:
        return {
            "outcome_score_label": "Loss -5",
            "scoring_help": "Losing close — -5 points for model feedback weighting.",
        }
    if score == OUTCOME_NEUTRAL:
        return {
            "outcome_score_label": "Neutral 0",
            "scoring_help": "Breakeven close — 0 points.",
        }
    return {
        "outcome_score_label": "—",
        "scoring_help": "Outcome score is set when a trade closes: +10 win, -5 loss, 0 breakeven.",
    }


def _serialize_trade(trade: Trade) -> dict:
    row = _serialize(trade)
    row.update(_outcome_score_meta(trade.outcome_score))
    return row


def _backtest_summary(report: dict | None) -> dict | None:
    if not report:
        return None
    pairs = report.get("pairs") or []
    if not pairs and report.get("symbol"):
        pairs = [report]
    if not pairs:
        return None
    best = max(pairs, key=lambda p: (p.get("win_rate") or 0, p.get("trades") or 0))
    return {
        "symbol": best.get("symbol"),
        "win_rate": best.get("win_rate"),
        "trades": best.get("trades"),
        "avg_rr": best.get("avg_rr"),
        "generated_at": report.get("generated_at"),
    }


def _read_latest_backtest() -> dict | None:
    path = os.path.join(PROJECT_ROOT, "logs", "backtest_report.json")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            report = json.load(fh)
        report["summary"] = _backtest_summary(report)
        return report
    except Exception:
        return None


def _persist_backtest_result(symbol: str, result: dict) -> None:
    logs_dir = os.path.join(PROJECT_ROOT, "logs")
    os.makedirs(logs_dir, exist_ok=True)
    path = os.path.join(logs_dir, "backtest_report.json")
    payload = {"generated_at": datetime.now(timezone.utc).isoformat(), "interval": INTERVAL, "pairs": []}
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as fh:
                existing = json.load(fh)
            payload["pairs"] = [
                p for p in (existing.get("pairs") or [])
                if p.get("symbol", "").upper() != symbol.upper()
            ]
        except Exception:
            pass
    payload["pairs"].append(result)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)


# ---------------------------------------------------------------------
# React admin UI (built to static/admin) + JSON API (/admin/api/*)
# ---------------------------------------------------------------------
@admin_bp.route("/admin")
@admin_bp.route("/admin/")
@admin_bp.route("/admin/<path:path>")
def admin_ui(path=""):
    """Serve the React admin SPA; fallback message if not built yet."""
    dist = ADMIN_DIST
    index = os.path.join(dist, "index.html")
    if not os.path.isdir(dist) or not os.path.exists(index):
        return (
            "<h1>Admin UI not built</h1>"
            "<p>Run <code>python run.py build-admin</code> or "
            "<code>python run.py</code> (builds automatically).</p>"
            "<p>Dev mode: <code>python run.py dev</code> → "
            "<a href='http://127.0.0.1:5174/admin/'>http://127.0.0.1:5174/admin/</a></p>",
            503,
        )
    if path and os.path.isfile(os.path.join(dist, path)):
        return send_from_directory(dist, path)
    return send_from_directory(dist, "index.html")


@admin_bp.route("/admin/api/login", methods=["POST"])
def api_login():
    data = request.get_json(silent=True) or {}
    email, password = data.get("email"), data.get("password")
    if not email or not password:
        return jsonify({"error": "Email and password required"}), 400
    result, err = login_user(email=email, password=password)
    if err == "pending_approval":
        return jsonify({"error": "Account pending approval."}), 403
    if err == "account_suspended":
        return jsonify({"error": "Account suspended."}), 403
    if not result:
        return jsonify({"error": "Invalid credentials"}), 401
    if getattr(result["user"], "role", "user") != "admin":
        return jsonify({"error": "Admin access required"}), 403
    return jsonify({
        "token": result["token"],
        "refresh_token": result.get("refresh_token"),
        "username": result["user"].username,
        "must_change_password": result.get("must_change_password", False),
    })


# ---------------------------------------------------------------------
# Password reset (forgot / reset / change)
# ---------------------------------------------------------------------
RESET_CODE_TTL_MINUTES = 15
RESET_MAX_ATTEMPTS = 5
MIN_PASSWORD_LENGTH = 8
_GENERIC_FORGOT_MSG = (
    "If that email belongs to an admin account, a reset code has been sent. "
    "It is valid for 15 minutes."
)


@admin_bp.route("/admin/api/forgot", methods=["POST"])
def api_forgot():
    """Issue a 6-digit reset code for an ADMIN account.

    The response never reveals whether the email exists (no account
    enumeration). The code is stored hashed with a 15-minute expiry.
    When SMTP is not configured the code is written to the server log so
    the operator can complete the reset from the machine itself.
    """
    email = ((request.get_json(silent=True) or {}).get("email") or "").strip().lower()
    if not email:
        return jsonify({"error": "Email required"}), 400

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.email == email).first()
        if not user or getattr(user, "role", "user") != "admin" or not user.is_active:
            log.info("Password reset requested for non-admin/unknown email %s", email)
            return jsonify({"message": _GENERIC_FORGOT_MSG})

        code = f"{secrets.randbelow(1_000_000):06d}"

        # One live code per user: retire any previous ones.
        db.query(PasswordReset).filter(
            PasswordReset.user_id == user.id, PasswordReset.used == False  # noqa: E712
        ).update({PasswordReset.used: True})
        db.add(PasswordReset(
            user_id=user.id,
            code_hash=hash_password(code),
            expires_at=datetime.utcnow() + timedelta(minutes=RESET_CODE_TTL_MINUTES),
        ))
        db.commit()

        sent = mailer.send_email(
            to=user.email,
            subject="SmartFlow AI — admin password reset code",
            body=(
                f"Hello {user.username},\n\n"
                f"Your admin password reset code is: {code}\n\n"
                f"It expires in {RESET_CODE_TTL_MINUTES} minutes. "
                "If you did not request this, you can ignore this email.\n"
            ),
        )
        if not sent:
            # Self-hosted fallback: the operator reads the code from the
            # server log (logs/smartflow.log). Configure SMTP_* to email it.
            log.warning(
                "SMTP unavailable — password reset code for %s: %s (valid %d min)",
                user.email, code, RESET_CODE_TTL_MINUTES,
            )
        return jsonify({"message": _GENERIC_FORGOT_MSG})
    finally:
        db.close()


@admin_bp.route("/admin/api/reset", methods=["POST"])
def api_reset():
    """Set a new password given a valid, unexpired reset code."""
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    code = (data.get("code") or "").strip()
    new_password = data.get("new_password") or ""

    if not email or not code:
        return jsonify({"error": "Email and code required"}), 400
    if len(new_password) < MIN_PASSWORD_LENGTH:
        return jsonify({"error": f"Password must be at least {MIN_PASSWORD_LENGTH} characters"}), 400

    invalid = jsonify({"error": "Invalid or expired reset code"}), 400
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.email == email).first()
        if not user:
            return invalid
        reset = (
            db.query(PasswordReset)
            .filter(
                PasswordReset.user_id == user.id,
                PasswordReset.used == False,  # noqa: E712
                PasswordReset.expires_at > datetime.utcnow(),
            )
            .order_by(PasswordReset.id.desc())
            .first()
        )
        if not reset or reset.attempts >= RESET_MAX_ATTEMPTS:
            return invalid

        if not check_password(code, reset.code_hash):
            reset.attempts += 1
            if reset.attempts >= RESET_MAX_ATTEMPTS:
                reset.used = True  # burn the code after too many tries
            db.commit()
            return invalid

        user.password_hash = hash_password(new_password)
        user.must_change_password = False
        reset.used = True
        db.commit()
        log.info("Password reset completed for %s", user.email)
        return jsonify({"message": "Password reset. You can sign in with the new password."})
    finally:
        db.close()


@admin_bp.route("/admin/api/change-password", methods=["POST"])
@admin_required
def api_change_password(admin_id):
    """Logged-in password change (requires the current password)."""
    data = request.get_json(silent=True) or {}
    current = data.get("current_password") or ""
    new_password = data.get("new_password") or ""
    if len(new_password) < MIN_PASSWORD_LENGTH:
        return jsonify({"error": f"Password must be at least {MIN_PASSWORD_LENGTH} characters"}), 400

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == admin_id).first()
        if not user:
            return jsonify({"error": "User not found"}), 404
        if not getattr(user, "must_change_password", False):
            if not check_password(current, user.password_hash):
                return jsonify({"error": "Current password is incorrect"}), 401
        user.password_hash = hash_password(new_password)
        user.must_change_password = False
        db.commit()
        log.info("Admin %s changed their password", admin_id)
        log_admin_action(admin_id, "change_password", "user", admin_id)
        return jsonify({"message": "Password changed."})
    finally:
        db.close()


# ---------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------
@admin_bp.route("/admin/api/overview")
@admin_required
def overview(admin_id):
    stats = {"users": 0, "accounts": 0, "signals": 0, "trades": 0, "open_trades": 0}
    db_ok = True
    db = SessionLocal()
    try:
        stats["users"] = db.query(User).count()
        stats["accounts"] = db.query(Account).count()
        stats["signals"] = db.query(Signal).count()
        stats["trades"] = db.query(Trade).count()
        stats["open_trades"] = db.query(Trade).filter(Trade.status == "OPEN").count()
    except Exception as exc:
        db_ok = False
        log.warning("overview: DB stats unavailable: %s", exc)
    finally:
        db.close()

    pairs = settings.get_supported_pairs()
    data_status = []
    cache_pairs_count = 0
    for pair in pairs:
        path = csv_path(pair, INTERVAL)
        entry = {"symbol": pair, "exists": os.path.exists(path)}
        if entry["exists"]:
            cache_pairs_count += 1
            entry["age_minutes"] = round((time.time() - os.path.getmtime(path)) / 60, 1)
            entry["size_kb"] = round(os.path.getsize(path) / 1024, 1)
        data_status.append(entry)

    cached_csv_files = len(glob.glob(os.path.join(DATA_DIR, f"*_{INTERVAL}.csv")))
    if cache_pairs_count == 0 and cached_csv_files > 0:
        cache_pairs_count = cached_csv_files

    provider = active_provider()
    oanda_set = bool(OANDA_API_KEY)
    av_set = bool(ALPHA_VANTAGE_API_KEY)
    any_key_set = oanda_set or av_set
    live_fetch = provider != "none"

    threshold_summary = {"active": False, "version_tag": None, "version_id": None}
    try:
        from services.threshold_service import get_active_version
        tv = get_active_version()
        if tv:
            threshold_summary = {
                "active": True,
                "version_tag": tv.version_tag,
                "version_id": tv.id,
                "created_at": tv.created_at.isoformat() if tv.created_at else None,
            }
    except Exception:
        pass

    accuracy_by_pair = []
    try:
        from services.pair_performance import list_pair_performance
        accuracy_by_pair = list_pair_performance(limit=20)
    except Exception:
        pass

    return jsonify({
        "stats": stats,
        "health": {
            "database": db_ok,
            "data_provider_config": DATA_PROVIDER,
            "data_provider": provider,
            "active_provider": provider,
            "oanda_key_set": oanda_set,
            "alpha_vantage_key_set": av_set,
            "alpha_vantage_key": av_set,
            "any_api_key_set": any_key_set,
            "live_fetch_available": live_fetch,
            "data_provider_error": last_block_reason(provider),
            "cache_pairs_count": cache_pairs_count,
            "cached_csv_files": cached_csv_files,
            "data_ready": live_fetch or any_key_set or cache_pairs_count > 0,
            "telegram_bot": bool(TELEGRAM_BOT_TOKEN),
            "models_on_disk": len(glob.glob(os.path.join(MODEL_DIR, "*_*.joblib"))),
            "log_file_kb": round(os.path.getsize(LOG_FILE) / 1024, 1) if os.path.exists(LOG_FILE) else 0,
            "refresh_running": _refresh_state["running"],
        },
        "data_status": data_status,
        "interval": INTERVAL,
        "server_time": datetime.now(timezone.utc).isoformat(),
        "latest_backtest": _read_latest_backtest(),
        "thresholds": threshold_summary,
        "accuracy_by_pair": accuracy_by_pair,
    })


# ---------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------
@admin_bp.route("/admin/api/users")
@admin_required
def list_users(admin_id):
    q = (request.args.get("q") or "").strip()
    db = SessionLocal()
    try:
        query = db.query(User)
        if q:
            like = f"%{q}%"
            query = query.filter((User.username.like(like)) | (User.email.like(like)))
        users = query.order_by(User.id.desc()).limit(200).all()
        out = []
        for u in users:
            row = _serialize(u)
            row.pop("password_hash", None)
            out.append(row)
        return jsonify({"users": out})
    finally:
        db.close()


@admin_bp.route("/admin/api/users/<int:user_id>")
@admin_required
def get_user_detail(admin_id, user_id):
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            return jsonify({"error": "User not found"}), 404
        tg = db.query(TelegramLink).filter(TelegramLink.user_id == user_id).first()
        profile = _serialize(user)
        profile.pop("password_hash", None)
        profile.update(_user_email_fields(user, tg))
        counts = {
            "signals": db.query(Signal).filter(Signal.user_id == user_id).count(),
            "trades": db.query(Trade).filter(Trade.user_id == user_id).count(),
            "predictions": db.query(PredictionReview).filter(PredictionReview.user_id == user_id).count(),
            "feedback": db.query(UserFeedback).join(
                PredictionReview, UserFeedback.prediction_id == PredictionReview.id
            ).filter(PredictionReview.user_id == user_id).count(),
        }
        log_admin_action(admin_id, "view_user", "user", user_id)
        return jsonify({
            "user": profile,
            "telegram": {
                "linked": tg is not None,
                "chat_id": tg.chat_id if tg else None,
            },
            "counts": counts,
        })
    finally:
        db.close()


@admin_bp.route("/admin/api/users/<int:user_id>/history")
@admin_required
def get_user_history(admin_id, user_id):
    from services.prediction_review import list_reviews
    from services.training_service import list_training_records

    limit = min(int(request.args.get("limit", 50)), 200)
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            return jsonify({"error": "User not found"}), 404
        signals = (
            db.query(Signal).filter(Signal.user_id == user_id)
            .order_by(Signal.id.desc()).limit(limit).all()
        )
        trades = (
            db.query(Trade).filter(Trade.user_id == user_id)
            .order_by(Trade.id.desc()).limit(limit).all()
        )
        predictions = list_reviews(user_id=user_id, limit=limit)
        all_records = list_training_records(limit=500)
        pred_ids = {p["id"] for p in predictions}
        training = [r for r in all_records if r.get("user_id") == user_id or r.get("prediction_id") in pred_ids]
        log_admin_action(admin_id, "view_user_history", "user", user_id)
        return jsonify({
            "user_id": user_id,
            "predictions": predictions,
            "signals": [_serialize(s) for s in signals],
            "trades": [_serialize_trade(t) for t in trades],
            "training_records": training[:limit],
        })
    finally:
        db.close()


@admin_bp.route("/admin/api/users/<int:user_id>/role", methods=["POST"])
@admin_required
def set_role(admin_id, user_id):
    role = (request.get_json(silent=True) or {}).get("role")
    if role not in ("user", "admin"):
        return jsonify({"error": "role must be 'user' or 'admin'"}), 400
    if user_id == admin_id and role != "admin":
        return jsonify({"error": "You cannot demote yourself"}), 400
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            return jsonify({"error": "User not found"}), 404
        user.role = role
        db.commit()
        log_admin_action(admin_id, "set_role", "user", user_id, {"role": role})
        log.info("Admin %s set role of user %s to %s", admin_id, user_id, role)
        return jsonify({"message": f"User {user_id} is now {role}"})
    finally:
        db.close()


@admin_bp.route("/admin/api/users/<int:user_id>/ban", methods=["POST"])
@admin_required
def set_ban(admin_id, user_id):
    banned = bool((request.get_json(silent=True) or {}).get("banned", True))
    if user_id == admin_id:
        return jsonify({"error": "You cannot ban yourself"}), 400
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            return jsonify({"error": "User not found"}), 404
        if banned:
            user.status = "banned"
            user.is_active = False
        elif user.status == "banned":
            user.status = "active"
            user.is_active = True
        db.commit()
        log_admin_action(admin_id, "ban" if banned else "unban", "user", user_id)
        log.info("Admin %s %s user %s", admin_id, "banned" if banned else "unbanned", user_id)
        return jsonify({"message": f"User {user_id} {'banned' if banned else 'unbanned'}"})
    finally:
        db.close()


@admin_bp.route("/admin/api/users/<int:user_id>/trading", methods=["GET"])
@admin_required
def admin_user_trading(admin_id, user_id):
    """A user's saved strategy settings, wallet/risk and 90-day verified performance."""
    from engine.strictness import for_confidence
    from services.shared_profile import get_preferences, get_trading_profile
    from services.user_performance import user_performance
    prefs = get_preferences(user_id)
    strict = for_confidence(prefs["min_confidence"])
    return jsonify({
        "preferences": prefs,
        "strictness": strict.to_dict() if strict else None,
        "profile": get_trading_profile(user_id),
        "performance": user_performance(user_id, days=90),
    })


@admin_bp.route("/admin/api/performance/curve", methods=["GET"])
@admin_required
def admin_performance_curve(admin_id):
    """Platform equity curve in R from verified outcomes of every user's signals."""
    from services.user_performance import user_performance
    try:
        days = max(1, min(int(request.args.get("days", 90)), 365))
    except ValueError:
        return jsonify({"error": "days must be a number"}), 400
    return jsonify(user_performance(None, days=days))


@admin_bp.route("/admin/api/risk-controls", methods=["GET", "PUT"])
@admin_required
def admin_risk_controls(admin_id):
    from services.risk_controls import list_controls, update_controls
    if request.method == "PUT":
        data = request.get_json(silent=True) or {}
        try:
            out = update_controls(data)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        log_admin_action(admin_id, "risk_controls_update", "settings", None, data)
        return jsonify(out)
    return jsonify(list_controls())


@admin_bp.route("/admin/api/quota-requests", methods=["GET"])
@admin_required
def admin_quota_requests(admin_id):
    from services.quota_requests import list_for_admin
    status = request.args.get("status", "pending")
    return jsonify({"requests": list_for_admin(status)})


@admin_bp.route("/admin/api/quota-requests/<int:request_id>/<decision>", methods=["POST"])
@admin_required
def admin_decide_quota_request(admin_id, request_id, decision):
    from services.quota_requests import QuotaRequestError, decide_request
    if decision not in ("approve", "reject"):
        return jsonify({"error": "decision must be approve or reject"}), 400
    data = request.get_json(silent=True) or {}
    amount = data.get("amount")
    try:
        row = decide_request(
            request_id, admin_id,
            approve=decision == "approve",
            amount=int(amount) if amount not in (None, "") else None,
            note=data.get("note"),
        )
    except (QuotaRequestError, ValueError) as exc:
        return jsonify({"error": str(exc)}), getattr(exc, "code", 400)
    log_admin_action(
        admin_id, f"quota_request_{decision}", "quota_request", request_id,
        {"granted": row.get("granted_amount"), "user_id": row.get("user_id")},
    )
    return jsonify({"request": row})


@admin_bp.route("/admin/api/users/<int:user_id>/approve", methods=["POST"])
@admin_required
def approve_user_route(admin_id, user_id):
    from services.user_service import approve_user
    from services.user_access import DEFAULT_SIGNALS_QUOTA

    data = request.get_json(silent=True) or {}
    quota = int(data.get("signals_remaining", DEFAULT_SIGNALS_QUOTA))
    user = approve_user(user_id, quota)
    if not user:
        return jsonify({"error": "User not found"}), 404
    log_admin_action(
        admin_id, "approve_user", "user", user_id,
        {"signals_remaining": quota},
    )
    log.info("Admin %s approved user %s with quota %s", admin_id, user_id, quota)
    from services.notification_service import notify_quota_updated
    notify_quota_updated(user.id, signals_remaining=user.signals_remaining, reason="approved")
    return jsonify({
        "message": f"User {user_id} approved with {quota} predictions",
        "user": {k: v for k, v in _serialize(user).items() if k != "password_hash"},
    })


@admin_bp.route("/admin/api/users/<int:user_id>", methods=["DELETE"])
@admin_required
def delete_user(admin_id, user_id):
    if user_id == admin_id:
        return jsonify({"error": "You cannot delete yourself"}), 400
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            return jsonify({"error": "User not found"}), 404
        db.delete(user)
        db.commit()
        log_admin_action(admin_id, "delete_user", "user", user_id)
        log.info("Admin %s deleted user %s", admin_id, user_id)
        return jsonify({"message": f"User {user_id} deleted"})
    finally:
        db.close()


# ---------------------------------------------------------------------
# Signals & trades
# ---------------------------------------------------------------------
@admin_bp.route("/admin/api/signals")
@admin_required
def list_all_signals(admin_id):
    symbol = (request.args.get("symbol") or "").strip().upper()
    db = SessionLocal()
    try:
        query = db.query(Signal)
        if symbol:
            query = query.filter(Signal.symbol == symbol)
        signals = query.order_by(Signal.id.desc()).limit(100).all()
        return jsonify({"signals": [_serialize(s) for s in signals]})
    finally:
        db.close()


@admin_bp.route("/admin/api/signals", methods=["POST"])
@admin_required
def create_manual_signal(admin_id):
    data = request.get_json(silent=True) or {}
    try:
        symbol = normalize_symbol(data.get("symbol", ""))
        side = data.get("side", "").upper()
        entry_price = float(data.get("entry_price"))
        confidence = float(data.get("confidence", 1.0))
        if side not in ("BUY", "SELL"):
            raise ValueError("side must be BUY or SELL")
    except (TypeError, ValueError) as exc:
        return jsonify({"error": f"Invalid signal: {exc}"}), 400
    db = SessionLocal()
    try:
        signal = create_signal(
            user_id=admin_id, symbol=symbol, timeframe=INTERVAL, side=side,
            confidence=confidence, entry_price=entry_price, db=db,
        )
        log_admin_action(admin_id, "create_signal", "signal", signal.id)
        log.info("Admin %s created manual signal %s", admin_id, signal.id)
        from services.notifier import broadcast_signal
        broadcast_signal(
            signal,
            f"Manual signal #{signal.id}: {side} {symbol} @ {entry_price} (confidence {confidence:.0%})",
        )
        return jsonify({"message": f"Signal {signal.id} created", "signal": _serialize(signal)})
    finally:
        db.close()


@admin_bp.route("/admin/api/signals/<int:signal_id>", methods=["DELETE"])
@admin_required
def delete_signal(admin_id, signal_id):
    db = SessionLocal()
    try:
        signal = db.query(Signal).filter(Signal.id == signal_id).first()
        if not signal:
            return jsonify({"error": "Signal not found"}), 404
        db.delete(signal)
        db.commit()
        log_admin_action(admin_id, "delete_signal", "signal", signal_id)
        log.info("Admin %s deleted signal %s", admin_id, signal_id)
        return jsonify({"message": f"Signal {signal_id} deleted"})
    finally:
        db.close()


@admin_bp.route("/admin/api/trades")
@admin_required
def list_all_trades(admin_id):
    db = SessionLocal()
    try:
        trades = db.query(Trade).order_by(Trade.id.desc()).limit(100).all()
        return jsonify({"trades": [_serialize_trade(t) for t in trades]})
    finally:
        db.close()


@admin_bp.route("/admin/api/trades/<int:trade_id>/close", methods=["POST"])
@admin_required
def force_close_trade(admin_id, trade_id):
    try:
        trade = close_trade(trade_id, manual_close=True)
        if not trade:
            return jsonify({"error": "Trade not found"}), 404
        log_admin_action(admin_id, "force_close_trade", "trade", trade_id, {"pnl": trade.pnl})
        log.info("Admin %s force-closed trade %s (pnl %s)", admin_id, trade_id, trade.pnl)
        return jsonify({"message": f"Trade {trade_id} closed", "pnl": trade.pnl})
    except Exception as exc:
        log.exception("force close failed")
        return jsonify({"error": str(exc)}), 500


# ---------------------------------------------------------------------
# Models & data
# ---------------------------------------------------------------------
@admin_bp.route("/admin/api/models")
@admin_required
def list_models(admin_id):
    models = []
    db_files = set()
    db = SessionLocal()
    try:
        versions = db.query(ModelVersion).order_by(ModelVersion.id.desc()).limit(50).all()
        for v in versions:
            fname = os.path.basename(v.path) if v.path else ""
            if fname:
                db_files.add(fname)
            models.append({
                "id": v.id,
                "name": v.display_name or default_model_name(v.id, v.symbol),
                "file": fname,
                "symbol": v.symbol,
                "interval": v.interval,
                "active": v.is_active,
                "metrics": {
                    "samples": v.samples,
                    "val_accuracy": v.val_accuracy,
                    "trained_at": v.trained_at.isoformat() if v.trained_at else None,
                },
                "source": "db",
            })
    finally:
        db.close()
    for path in sorted(glob.glob(os.path.join(MODEL_DIR, "*_*.joblib"))):
        fname = os.path.basename(path)
        if fname in db_files:
            continue
        models.append(_legacy_model_entry(path))
    return jsonify({"models": models})


# Legacy per-pair direction models (model/SYMBOL_interval.joblib) are no longer used
# by predictions. Reading each file's metadata means unpickling a large forest, so it
# is cached until the file changes (the list took >10 s with ~60 files).
_legacy_meta_cache: dict[str, tuple[tuple, dict]] = {}


def _legacy_model_entry(path: str) -> dict:
    stat = os.stat(path)
    key = (stat.st_mtime, stat.st_size)
    cached = _legacy_meta_cache.get(path)
    if cached and cached[0] == key:
        return dict(cached[1])
    entry = {
        "file": os.path.basename(path),
        "size_kb": round(stat.st_size / 1024, 1),
        "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
        "source": "legacy",
    }
    try:
        bundle = joblib.load(path)
        if isinstance(bundle, dict):
            entry["symbol"] = bundle.get("symbol")
            entry["interval"] = bundle.get("interval")
            entry["metrics"] = bundle.get("metrics")
    except Exception as exc:
        entry["error"] = f"unreadable: {exc}"
    _legacy_meta_cache[path] = (key, entry)
    return dict(entry)


@admin_bp.route("/admin/api/models/retrain", methods=["POST"])
@admin_required
def retrain_model(admin_id):
    """Start a meta-model retrain in the background. Optional: scope (currency, gold or
    both), or symbol to retrain the models that learn from that pair."""
    from ml.scopes import SCOPES
    data = request.get_json(silent=True) or {}
    scope = data.get("scope")
    if scope is not None and scope not in SCOPES:
        return jsonify({"error": "scope must be currency, gold or both"}), 400
    pairs = None
    raw_symbol = (data.get("symbol") or "").strip()
    if raw_symbol:
        try:
            pairs = [normalize_symbol(raw_symbol)]
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    return _start_retrain_response(admin_id, "retrain_model", pairs, scopes=[scope] if scope else None)


def _start_retrain_response(admin_id, action, pairs, on_complete=None, extra=None, scopes=None):
    """Shared by every retrain button: 202 + run_id, or 409 when one is running."""
    from services.nightly_retrain import start_retrain
    try:
        started = start_retrain(run_type="MANUAL", pairs=pairs, scopes=scopes, on_complete=on_complete)
    except Exception as exc:
        log.exception("could not start retrain")
        return jsonify({"error": f"Could not start the retrain: {exc}"}), 500
    if started.get("status") == "BUSY":
        return jsonify({"error": started["reason"], "code": "retrain_running"}), 409
    log_admin_action(admin_id, action, "training_run", started["run_id"], {"pairs": pairs or "all", "scopes": scopes or "all", **(extra or {})})
    log.info("Admin %s started MANUAL retrain run %s (%s)", admin_id, started["run_id"], pairs or "all pairs")
    return jsonify({
        "message": "Retrain started",
        "run_id": started["run_id"],
        "status": "RUNNING",
        "pairs": pairs,
        **(extra or {}),
    }), 202


@admin_bp.route("/admin/api/models/<name>", methods=["DELETE"])
@admin_required
def delete_model(admin_id, name):
    # Restrict to plain joblib filenames inside MODEL_DIR (no path tricks).
    if os.path.basename(name) != name or not name.endswith(".joblib"):
        return jsonify({"error": "Invalid model name"}), 400
    path = os.path.join(MODEL_DIR, name)
    if not os.path.exists(path):
        return jsonify({"error": "Model not found"}), 404
    os.remove(path)
    db = SessionLocal()
    try:
        db.query(ModelVersion).filter(ModelVersion.path.like(f"%{name}")).update(
            {ModelVersion.is_active: False}, synchronize_session=False
        )
        db.commit()
    finally:
        db.close()
    log_admin_action(admin_id, "delete_model", "model", name)
    log.info("Admin %s deleted model %s", admin_id, name)
    return jsonify({"message": f"{name} deleted"})


@admin_bp.route("/admin/api/data/refresh", methods=["POST"])
@admin_required
def refresh_data(admin_id):
    data = request.get_json(silent=True) or {}
    if data.get("all"):
        if _refresh_state["running"]:
            return jsonify({"error": "A refresh-all run is already in progress"}), 409

        def worker():
            from batch_fetch import refresh_all
            _refresh_state.update(running=True, started_at=datetime.now(timezone.utc).isoformat())
            try:
                refresh_all()
            finally:
                _refresh_state["running"] = False

        threading.Thread(target=worker, daemon=True, name="refresh-all").start()
        log_admin_action(admin_id, "refresh_all", "data", "all")
        log.info("Admin %s started refresh-all", admin_id)
        return jsonify({"message": "Refresh of all pairs started in the background"})

    try:
        symbol = normalize_symbol(data.get("symbol", ""))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        df, source = get_data(symbol, INTERVAL, fetch=True)
        return jsonify({"message": f"{symbol}: {len(df)} candles ({source})"})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@admin_bp.route("/admin/api/data/refresh/status")
@admin_required
def refresh_status(admin_id):
    return jsonify(_refresh_state)


@admin_bp.route("/admin/api/predict", methods=["POST"])
@admin_required
def admin_predict(admin_id):
    data = request.get_json(silent=True) or {}
    try:
        symbol = normalize_symbol(data.get("symbol", ""))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    raw_interval = data.get("interval")
    if raw_interval is not None and raw_interval != "":
        try:
            interval = validate_interval(str(raw_interval))
        except ValueError as exc:
            return jsonify({"error": str(exc), "supported_intervals": supported_intervals()}), 400
    else:
        interval = INTERVAL
    fetch = bool(data.get("fetch", True))
    raw_strategy = data.get("strategy")
    if raw_strategy is None or raw_strategy == "":
        raw_strategy = data.get("strategy_mode")
    try:
        from engine.confluence import normalize_strategy_mode
        strategy = normalize_strategy_mode(raw_strategy)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    horizon = (data.get("horizon") or data.get("trading_style") or "intraday").strip().lower()
    mtf_flag = data.get("mtf")
    try:
        result = predict_symbol(
            symbol,
            interval=interval if raw_interval else None,
            fetch=fetch,
            strategy_mode=strategy,
            mtf=bool(mtf_flag) if mtf_flag is not None else None,
            trading_style=horizon,
        )
        return jsonify(result)
    except Exception as exc:
        log.exception("admin predict failed")
        return jsonify({"error": str(exc)}), 500


# ---------------------------------------------------------------------
# Settings & config & logs
# ---------------------------------------------------------------------
@admin_bp.route("/admin/api/settings")
@admin_required
def get_settings(admin_id):
    from engine.confluence import SL_MAX_PCT_DEFAULT, TP_MAX_PCT_DEFAULT
    from config.smc_ict_thresholds import DEFAULT_THRESHOLDS
    from utils.thresholds import get_thresholds, list_pair_thresholds
    return jsonify({
        "effective": {
            "supported_pairs": settings.get_supported_pairs(),
            "min_final_confidence": settings.get_float("min_final_confidence", 0.55),
            "broadcast_signals": settings.get_broadcast_signals(),
            "predictions_enabled": settings.get("predictions_enabled", "true"),
            "disabled_pairs": settings.get("disabled_pairs", ""),
            "sl_max_pct": settings.get_float("sl_max_pct", SL_MAX_PCT_DEFAULT),
            "tp_max_pct": settings.get_float("tp_max_pct", TP_MAX_PCT_DEFAULT),
            "ml_mode": settings.get("ml_mode", "fresh"),
            "trading_thresholds": get_thresholds(),
        },
        "stored": {
            "supported_pairs": settings.get("supported_pairs", "") or "",
            "disabled_pairs": settings.get("disabled_pairs", "") or "",
            "min_final_confidence": settings.get("min_final_confidence", ""),
            "broadcast_signals": settings.get("broadcast_signals", ""),
            "predictions_enabled": settings.get("predictions_enabled", ""),
            "sl_max_pct": settings.get("sl_max_pct", ""),
            "tp_max_pct": settings.get("tp_max_pct", ""),
        },
        "threshold_defaults": DEFAULT_THRESHOLDS.model_dump(),
        "pair_thresholds": list_pair_thresholds(),
        "overrides": settings.all_settings(),
    })


@admin_bp.route("/admin/api/settings", methods=["POST"])
@admin_required
def update_settings(admin_id):
    data = request.get_json(silent=True) or {}
    applied = {}

    if "supported_pairs" in data:
        raw = data["supported_pairs"]
        pairs = [p.strip().upper() for p in str(raw).split(",") if p.strip()]
        try:
            pairs = [normalize_symbol(p) for p in pairs]
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if not pairs:
            return jsonify({"error": "At least one pair required"}), 400
        settings.set("supported_pairs", ",".join(pairs))
        applied["supported_pairs"] = pairs

    if "min_final_confidence" in data:
        try:
            value = float(data["min_final_confidence"])
        except (TypeError, ValueError):
            return jsonify({"error": "min_final_confidence must be a number"}), 400
        if not 0.30 <= value <= 0.95:
            return jsonify({"error": "min_final_confidence must be between 0.30 and 0.95"}), 400
        settings.set("min_final_confidence", str(value))
        applied["min_final_confidence"] = value

    if "broadcast_signals" in data:
        value = bool(data["broadcast_signals"])
        settings.set("broadcast_signals", "true" if value else "false")
        applied["broadcast_signals"] = value

    if "predictions_enabled" in data:
        value = bool(data["predictions_enabled"])
        settings.set("predictions_enabled", "true" if value else "false")
        applied["predictions_enabled"] = value

    if "disabled_pairs" in data:
        raw = data["disabled_pairs"]
        pairs = [p.strip().upper() for p in str(raw).split(",") if p.strip()]
        for p in pairs:
            try:
                normalize_symbol(p)
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
        settings.set("disabled_pairs", ",".join(pairs))
        applied["disabled_pairs"] = pairs

    # Max SL/TP distance as a percent of price. Same limits as the Risk controls page.
    from services.risk_controls import CONTROLS as _RISK_CONTROLS
    bounds = {c["key"]: c for c in _RISK_CONTROLS}
    for key, name in (("sl_max_pct", "Max stop-loss distance"), ("tp_max_pct", "Max take-profit distance")):
        raw = data.get(key)
        if raw is None or str(raw).strip() == "":
            continue  # field left empty: keep the current value
        try:
            value = round(float(raw), 4)
        except (TypeError, ValueError):
            return jsonify({"error": f"{name} must be a number (percent of price)"}), 400
        if str(value) == str(settings.get(key, "") or ""):
            continue  # unchanged: never block saving other settings
        low, high = bounds[key]["min"], bounds[key]["max"]
        if not low <= value <= high:
            return jsonify({"error": f"{name} must be between {low:g}% and {high:g}% of price"}), 400
        settings.set(key, str(value))
        applied[key] = value

    if "ml_mode" in data:
        value = str(data["ml_mode"]).strip().lower()
        if value not in ("fresh", "active"):
            return jsonify({"error": "ml_mode must be 'fresh' (retrain each request) or 'active' (use the activated model version)"}), 400
        settings.set("ml_mode", value)
        applied["ml_mode"] = value

    if "trading_thresholds" in data and isinstance(data["trading_thresholds"], dict):
        from utils.thresholds import get_thresholds
        from services.threshold_service import patch_active_version
        from schemas.threshold_schema import ThresholdValidationError
        from services.threshold_service import _flat_to_nested_patch
        try:
            patch = _flat_to_nested_patch(data["trading_thresholds"])
            patch_active_version(patch, admin_id, notes="Updated from settings page")
            merged = get_thresholds()
        except ThresholdValidationError as exc:
            return jsonify({"error": str(exc), "details": exc.errors}), 400
        applied["trading_thresholds"] = merged

    if not applied:
        return jsonify({"error": "Nothing to update"}), 400
    log.info("Admin %s updated settings: %s", admin_id, applied)
    log_admin_action(admin_id, "update_settings", "settings", None, applied)
    return jsonify({
        "message": "Settings saved",
        "applied": applied,
        "stored": {
            "supported_pairs": settings.get("supported_pairs", "") or "",
            "disabled_pairs": settings.get("disabled_pairs", "") or "",
        },
    })


@admin_bp.route("/admin/api/thresholds/active")
@admin_required
def thresholds_active(admin_id):
    from services.threshold_service import get_active_version_payload
    return jsonify(get_active_version_payload())


@admin_bp.route("/admin/api/thresholds/resolve")
@admin_required
def thresholds_resolve(admin_id):
    from services.threshold_service import resolve_thresholds
    pair = request.args.get("pair", "EURUSD")
    interval = request.args.get("interval", "60min")
    style = request.args.get("style", "intraday")
    thresholds, version_id = resolve_thresholds(pair, interval, style)
    return jsonify({
        "pair": pair.upper(),
        "interval": interval,
        "trading_style": style,
        "threshold_version_id": version_id,
        "config": thresholds.model_dump(),
    })


@admin_bp.route("/admin/api/thresholds/active", methods=["PATCH"])
@admin_required
def thresholds_patch_active(admin_id):
    from schemas.threshold_schema import ThresholdValidationError
    from services.threshold_service import patch_active_version
    data = request.get_json(silent=True) or {}
    patch = data.get("patch") or data.get("config") or data
    if not isinstance(patch, dict):
        return jsonify({"error": "patch object required"}), 400
    try:
        row = patch_active_version(patch, admin_id, notes=data.get("notes"))
    except ThresholdValidationError as exc:
        return jsonify({"error": str(exc), "details": exc.errors}), 400
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    log_admin_action(admin_id, "threshold_version_create", "threshold", row.id, {"tag": row.version_tag})
    return jsonify({"message": "New threshold version created and activated", "version": row.id, "tag": row.version_tag})


@admin_bp.route("/admin/api/thresholds/versions", methods=["GET", "POST"])
@admin_required
def threshold_versions(admin_id):
    from schemas.threshold_schema import ThresholdValidationError, validate_threshold_config
    from services.threshold_service import create_version, list_history
    if request.method == "GET":
        limit = min(int(request.args.get("limit", 50)), 200)
        return jsonify({"versions": list_history(limit)})
    data = request.get_json(silent=True) or {}
    config = data.get("config")
    tag = str(data.get("version_tag") or data.get("tag") or "").strip()
    if not tag or not isinstance(config, dict):
        return jsonify({"error": "version_tag and config required"}), 400
    try:
        validate_threshold_config(config)
        row = create_version(config, tag, admin_id, data.get("notes"), activate=bool(data.get("activate")))
    except ThresholdValidationError as exc:
        return jsonify({"error": str(exc), "details": exc.errors}), 400
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    log_admin_action(admin_id, "threshold_version_create", "threshold", row.id, {"tag": tag})
    return jsonify({"message": "Version created", "version": row.id, "tag": row.version_tag})


@admin_bp.route("/admin/api/thresholds/versions/<int:version_id>")
@admin_required
def threshold_version_detail(admin_id, version_id):
    import json
    from db.models import ThresholdVersion
    from services.threshold_service import _serialize_version
    db = SessionLocal()
    try:
        row = db.query(ThresholdVersion).filter(ThresholdVersion.id == version_id).first()
        if not row:
            return jsonify({"error": "Threshold version not found"}), 404
        try:
            config = json.loads(row.config_json) if row.config_json else {}
        except json.JSONDecodeError:
            config = {}
        return jsonify({"version": _serialize_version(row), "config": config})
    finally:
        db.close()


@admin_bp.route("/admin/api/thresholds/versions/<int:version_id>/activate", methods=["POST"])
@admin_required
def threshold_activate(admin_id, version_id):
    from services.threshold_service import activate_version
    try:
        row = activate_version(version_id, admin_id)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 404
    log_admin_action(admin_id, "threshold_version_activate", "threshold", version_id, {"tag": row.version_tag})
    return jsonify({"message": "Version activated", "version": version_id, "tag": row.version_tag})


@admin_bp.route("/admin/api/thresholds/overrides", methods=["GET"])
@admin_required
def threshold_overrides_list(admin_id):
    from services.threshold_service import list_overrides
    return jsonify({"overrides": list_overrides()})


@admin_bp.route("/admin/api/thresholds/overrides/<symbol>", methods=["GET", "PATCH"])
@admin_required
def threshold_overrides(admin_id, symbol):
    from schemas.threshold_schema import ThresholdValidationError
    from services.threshold_service import list_overrides, save_override
    try:
        sym = normalize_symbol(symbol) if symbol != "*" else "*"
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    interval = (request.args.get("interval") or "*").strip()
    style = (request.args.get("style") or "*").strip()
    if request.method == "GET":
        rows = [r for r in list_overrides() if r["symbol"] == sym.upper()]
        return jsonify({"symbol": sym, "overrides": rows})
    data = request.get_json(silent=True) or {}
    patch = data.get("patch") or data
    if not isinstance(patch, dict):
        return jsonify({"error": "patch object required"}), 400
    iv = str(data.get("interval") or interval or "*")
    st = str(data.get("trading_style") or data.get("style") or style or "*")
    try:
        saved = save_override(sym, iv, st, patch, admin_id)
    except ThresholdValidationError as exc:
        return jsonify({"error": str(exc), "details": exc.errors}), 400
    log_admin_action(admin_id, "threshold_override_update", "threshold_override", sym, {"interval": iv, "style": st})
    return jsonify({"message": "Override saved", **saved})


@admin_bp.route("/admin/api/thresholds/backtest", methods=["POST"])
@admin_required
def threshold_backtest_route(admin_id):
    from engine.data import get_data
    from services.threshold_backtest import compare_threshold_versions, run_threshold_backtest
    from services.threshold_service import resolve_thresholds
    data = request.get_json(silent=True) or {}
    symbol = str(data.get("symbol") or "EURUSD").upper()
    interval = str(data.get("interval") or "60min")
    style = str(data.get("trading_style") or "intraday")
    version_a = data.get("version_a_id")
    version_b = data.get("version_b_id")
    try:
        df, _ = get_data(symbol, interval, fetch=False)
    except Exception as exc:
        return jsonify({"error": f"Data unavailable: {exc}"}), 400
    if version_a and version_b:
        result = compare_threshold_versions(symbol, df, int(version_a), int(version_b), trading_style=style, interval=interval)
    else:
        thresholds, vid = resolve_thresholds(symbol, interval, style)
        result = run_threshold_backtest(symbol, df, thresholds, trading_style=style, interval=interval)
        result["threshold_version_id"] = vid
    log_admin_action(admin_id, "threshold_backtest", "threshold", symbol, {"interval": interval})
    return jsonify(result)


@admin_bp.route("/admin/api/thresholds/<symbol>", methods=["GET", "POST"])
@admin_required
def pair_thresholds(admin_id, symbol):
    from utils.thresholds import get_thresholds, save_pair_thresholds
    try:
        sym = normalize_symbol(symbol)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    interval = (request.args.get("interval") or "*").strip()
    if request.method == "GET":
        return jsonify({"symbol": sym, "interval": interval, "thresholds": get_thresholds(sym, interval)})
    data = request.get_json(silent=True) or {}
    iv = str(data.get("interval") or interval or "*")
    updates = data.get("thresholds") or data
    if not isinstance(updates, dict):
        return jsonify({"error": "thresholds object required"}), 400
    merged = save_pair_thresholds(sym, iv, updates)
    log_admin_action(admin_id, "update_pair_thresholds", "pair", sym, {"interval": iv})
    return jsonify({"message": "Pair thresholds saved", "symbol": sym, "interval": iv, "thresholds": merged})


@admin_bp.route("/admin/api/users/<int:user_id>/quota", methods=["POST"])
@admin_required
def set_user_quota(admin_id, user_id):
    amount = int((request.get_json(silent=True) or {}).get("signals_remaining", 0))
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            return jsonify({"error": "User not found"}), 404
        user.signals_remaining = max(0, amount)
        db.commit()
        db.refresh(user)
        log_admin_action(admin_id, "set_quota", "user", user_id, {"signals_remaining": user.signals_remaining})
        from services.notification_service import notify_quota_updated
        notify_quota_updated(user.id, signals_remaining=user.signals_remaining, reason="updated by admin")
        row = _serialize(user)
        row.pop("password_hash", None)
        return jsonify({
            "message": f"Quota set to {user.signals_remaining}",
            "user": row,
        })
    finally:
        db.close()


@admin_bp.route("/admin/api/training-records")
@admin_required
def list_training_records_route(admin_id):
    from services.training_service import list_training_records, sync_training_records
    status = (request.args.get("status") or "").strip() or None
    limit = min(int(request.args.get("limit", 100)), 500)
    ready_only = request.args.get("ready") == "1"
    conflicts_only = request.args.get("conflicts") == "1" or status == "CONFLICTS"
    if status == "CONFLICTS":
        status = None
    if request.args.get("refresh") == "1":
        synced = sync_training_records(limit=limit)
        log.info("Admin %s refreshed %s training records", admin_id, synced)
    records = list_training_records(
        status=status,
        limit=limit,
        ready_only=ready_only,
        conflicts_only=conflicts_only,
    )
    ready_count = sum(1 for r in records if r.get("training_ready"))
    manual_count = sum(1 for r in records if r.get("needs_manual_review"))
    return jsonify({
        "records": records,
        "ready_count": ready_count,
        "manual_review_count": manual_count,
        "count": len(records),
    })


@admin_bp.route("/admin/api/training-records/refresh", methods=["POST"])
@admin_required
def refresh_training_records(admin_id):
    from services.training_service import sync_training_records
    limit = min(int((request.get_json(silent=True) or {}).get("limit", 500)), 1000)
    synced = sync_training_records(limit=limit)
    log_admin_action(admin_id, "refresh_training_records", "training_record", None, {"synced": synced})
    return jsonify({"message": f"Cross-checked {synced} records", "synced": synced})


@admin_bp.route("/admin/api/training-records/approve-clean", methods=["POST"])
@admin_required
def approve_clean_training_records(admin_id):
    from services.training_service import approve_clean_records
    result = approve_clean_records()
    log_admin_action(admin_id, "approve_clean_training_records", "training_record", None, result)
    return jsonify({
        "message": f"Approved {result['approved']} clean record(s)"
        + (f"; {result['skipped']} skipped (no usable feature snapshot)" if result["skipped"] else ""),
        **result,
    })


@admin_bp.route("/admin/api/training-records/<int:record_id>/review", methods=["PATCH"])
@admin_required
def review_training_record_route(admin_id, record_id):
    from services.training_service import review_training_record
    data = request.get_json(silent=True) or {}
    status = (data.get("admin_status") or "").strip().upper()
    if status not in {"PENDING_REVIEW", "APPROVED", "REJECTED", "NEEDS_MORE_DATA"}:
        return jsonify({"error": "Invalid admin_status"}), 400
    row = review_training_record(
        record_id,
        admin_status=status,
        admin_notes=data.get("admin_notes"),
        label_quality_score=data.get("label_quality_score"),
    )
    if not row:
        return jsonify({"error": "Training record not found"}), 404
    log_admin_action(admin_id, "review_training_record", "training_record", record_id, {
        "admin_status": status,
        "label_quality_score": row.label_quality_score,
    })
    return jsonify({"message": "Training record updated", "record": {
        "id": row.id,
        "admin_status": row.admin_status,
        "conflict": row.conflict,
    }})


@admin_bp.route("/admin/api/training-records/<int:record_id>/governance", methods=["PATCH"])
@admin_required
def govern_training_record(admin_id, record_id):
    data = request.get_json(silent=True) or {}
    tier = (data.get("dataset_tier") or "").upper()
    if tier and tier not in {"PENDING_REVIEW", "APPROVED", "REJECTED", "GOLD"}:
        return jsonify({"error": "Invalid dataset_tier"}), 400
    db = SessionLocal()
    try:
        row = db.query(TrainingRecord).filter(TrainingRecord.id == record_id).first()
        if not row:
            return jsonify({"error": "Training record not found"}), 404
        if tier:
            row.dataset_tier = tier
            row.admin_locked = True  # automatic re-checks keep the admin's tier
        if "suspicious" in data:
            row.suspicious = bool(data["suspicious"])
            row.admin_locked = True
        if "institutional_example" in data:
            row.institutional_example = bool(data["institutional_example"])
            if row.institutional_example and row.validation_score and row.validation_score >= 0.9:
                row.dataset_tier = "GOLD"
        if data.get("merge_into_id"):
            target = db.query(TrainingRecord).filter(TrainingRecord.id == int(data["merge_into_id"])).first()
            if not target or target.id == row.id:
                return jsonify({"error": "Invalid merge target"}), 400
            row.duplicate_of_id = target.id
            row.dataset_tier = "REJECTED"
            row.suspicious = True
            row.admin_locked = True
        if "final_label" in data:
            row.final_label = str(data["final_label"]).lower()
        if "admin_notes" in data:
            row.admin_notes = data["admin_notes"]
        row.reviewed_at = datetime.utcnow()
        db.commit()
        log_admin_action(admin_id, "govern_training_record", "training_record", record_id, data)
        return jsonify({"record": _serialize(row)})
    finally:
        db.close()


@admin_bp.route("/admin/api/datasets", methods=["GET", "POST"])
@admin_required
def dataset_versions_route(admin_id):
    from db.models import DatasetVersion
    if request.method == "POST":
        from services.dataset_service import create_dataset_version
        data = request.get_json(silent=True) or {}
        version = create_dataset_version(
            data.get("tier", "APPROVED"), created_by=admin_id,
            parent_version_id=data.get("parent_version_id"),
        )
        log_admin_action(admin_id, "create_dataset_version", "dataset_version", version.id)
        return jsonify({"version": _serialize(version)}), 201
    db = SessionLocal()
    try:
        rows = db.query(DatasetVersion).order_by(DatasetVersion.id.desc()).limit(200).all()
        return jsonify({"versions": [_serialize(row) for row in rows]})
    finally:
        db.close()


@admin_bp.route("/admin/api/datasets/<int:version_id>/promote", methods=["POST"])
@admin_required
def promote_dataset_route(admin_id, version_id):
    from services.dataset_service import promote_dataset
    if not promote_dataset(version_id):
        return jsonify({"error": "Dataset version not found"}), 404
    log_admin_action(admin_id, "promote_dataset", "dataset_version", version_id)
    return jsonify({"message": "Dataset promoted"})


@admin_bp.route("/admin/api/training-records/export")
@admin_required
def export_training_records(admin_id):
    from services.training_service import export_approved_records
    limit = min(int(request.args.get("limit", 5000)), 10000)
    records = export_approved_records(limit=limit)
    log_admin_action(admin_id, "export_training_records", "training_record", None, {"count": len(records)})
    return jsonify({"records": records, "count": len(records)})


@admin_bp.route("/admin/api/training-records/dataset")
@admin_required
def export_training_dataset_route(admin_id):
    from services.training_service import export_training_dataset
    limit = min(int(request.args.get("limit", 5000)), 10000)
    symbol = (request.args.get("symbol") or "").strip().upper() or None
    samples = export_training_dataset(limit=limit, symbol=symbol, approved_only=True)
    log_admin_action(
        admin_id, "export_training_dataset", "training_record", None,
        {"count": len(samples), "symbol": symbol},
    )
    return jsonify({
        "version": 1,
        "description": "Cross-checked feature vectors with verified market labels for model training",
        "symbol_filter": symbol,
        "count": len(samples),
        "samples": samples,
    })


@admin_bp.route("/admin/api/analytics")
@admin_required
def admin_analytics(admin_id):
    import json as _json
    from db.models import MarketVerification, PredictionReview, TrainingRecord
    from services.training_collector import not_collected
    db = SessionLocal()
    try:
        reviews = db.query(PredictionReview).filter(
            PredictionReview.status == "evaluated", not_collected()).all()
        by_pair: dict[str, dict] = {}
        by_interval: dict[str, dict] = {}
        by_horizon: dict[str, dict] = {}
        by_action: dict[str, int] = {}
        calibration: dict[str, dict] = {}
        no_trade_reasons: dict[str, int] = {}
        conflicts = db.query(TrainingRecord).filter(TrainingRecord.conflict.is_(True)).count()
        verify_failures = db.query(PredictionReview).filter(
            PredictionReview.status == "verification_failed"
        ).count()
        all_reviews = db.query(PredictionReview).filter(not_collected()).all()
        for r in all_reviews:
            by_action[r.predicted_action] = by_action.get(r.predicted_action, 0) + 1

        for r in reviews:
            pair = r.symbol
            iv = r.interval or "60min"
            hz = r.horizon or "intraday"
            by_pair.setdefault(pair, {"total": 0, "correct": 0})
            by_interval.setdefault(iv, {"total": 0, "correct": 0})
            by_horizon.setdefault(hz, {"total": 0, "correct": 0})
            by_pair[pair]["total"] += 1
            by_interval[iv]["total"] += 1
            by_horizon[hz]["total"] += 1
            if r.was_correct:
                by_pair[pair]["correct"] += 1
                by_interval[iv]["correct"] += 1
                by_horizon[hz]["correct"] += 1

            bucket = "high" if (r.predicted_confidence or 0) >= 0.7 else (
                "medium" if (r.predicted_confidence or 0) >= 0.55 else "low"
            )
            calibration.setdefault(bucket, {"total": 0, "correct": 0})
            calibration[bucket]["total"] += 1
            if r.was_correct:
                calibration[bucket]["correct"] += 1

            if r.predicted_action in ("NO_TRADE", "WAIT_FOR_CONFIRMATION") and r.scores_json:
                try:
                    scores = _json.loads(r.scores_json)
                except Exception:
                    scores = {}
                if not scores and r.predicted_action == "NO_TRADE":
                    no_trade_reasons["no_signals"] = no_trade_reasons.get("no_signals", 0) + 1

        def _accuracy(d):
            return {
                k: {
                    "total": v["total"],
                    "correct": v["correct"],
                    "accuracy": round(v["correct"] / v["total"], 4) if v["total"] else None,
                }
                for k, v in d.items()
            }

        return jsonify({
            "accuracy_by_pair": _accuracy(by_pair),
            "accuracy_by_interval": _accuracy(by_interval),
            "accuracy_by_horizon": _accuracy(by_horizon),
            "action_counts": by_action,
            "calibration": _accuracy(calibration),
            "conflict_count": conflicts,
            "verification_failure_count": verify_failures,
            "no_trade_reasons": no_trade_reasons,
            "total_predictions": len(all_reviews),
        })
    finally:
        db.close()


@admin_bp.route("/admin/api/reviews")
@admin_required
def list_prediction_reviews(admin_id):
    from services.prediction_review import list_reviews
    status = (request.args.get("status") or "").strip() or None
    symbol = (request.args.get("symbol") or "").strip().upper() or None
    conflicts_only = request.args.get("conflicts") == "1"
    correct_only = request.args.get("correct") == "1"
    limit = min(int(request.args.get("limit", 200)), 500)
    reviews = list_reviews(
        status=status,
        symbol=symbol,
        conflicts_only=conflicts_only,
        correct_only=correct_only,
        limit=limit,
    )
    return jsonify({"reviews": reviews, "count": len(reviews)})


@admin_bp.route("/admin/api/reviews/<int:review_id>/retrain", methods=["POST"])
@admin_required
def retrain_from_review(admin_id, review_id):
    """Retrain the meta-model for this review's pair (background run)."""
    from services.prediction_review import get_review, mark_reviews_after_retrain

    review = get_review(review_id)
    if not review:
        return jsonify({"error": "Review not found"}), 404
    return _start_retrain_response(
        admin_id, "retrain_from_review", [review.symbol.upper()],
        on_complete=lambda result: mark_reviews_after_retrain([review_id], result),
        extra={"review_ids": [review_id]},
    )


@admin_bp.route("/admin/api/reviews/bulk-retrain", methods=["POST"])
@admin_required
def bulk_retrain_reviews(admin_id):
    """Retrain the meta-model for the pairs of the selected reviews (background run)."""
    from services.prediction_review import mark_reviews_after_retrain, select_reviews_for_retrain

    data = request.get_json(silent=True) or {}
    review_ids = data.get("review_ids") or []
    use_all = bool(data.get("use_all"))
    try:
        selected = select_reviews_for_retrain(
            review_ids=[int(x) for x in review_ids] if review_ids else None,
            use_all=use_all,
            status=(data.get("status") or "evaluated").strip() or "evaluated" if use_all else None,
            symbol=(data.get("symbol") or "").strip().upper() or None,
            conflicts_only=bool(data.get("conflicts_only")),
            correct_only=bool(data.get("correct_only")),
        )
    except (TypeError, ValueError):
        return jsonify({"error": "review_ids must be numbers"}), 400
    if selected.get("error"):
        return jsonify(selected), 422
    ids = selected["review_ids"]
    return _start_retrain_response(
        admin_id, "bulk_retrain_reviews", selected["symbols"],
        on_complete=lambda result: mark_reviews_after_retrain(ids, result),
        extra={"review_ids": ids, "symbols": selected["symbols"], "reviews_processed": len(ids)},
    )


@admin_bp.route("/admin/api/reviews/<int:review_id>/dismiss", methods=["POST"])
@admin_required
def dismiss_review(admin_id, review_id):
    from services.prediction_review import set_review_status
    if not set_review_status(review_id, "dismissed"):
        return jsonify({"error": "Review not found"}), 404
    log_admin_action(admin_id, "dismiss_review", "review", review_id)
    return jsonify({"message": f"Review {review_id} dismissed"})


@admin_bp.route("/admin/api/models/candidates")
@admin_required
def list_model_candidates(admin_id):
    from services.feedback_service import get_model_candidates
    symbol = (request.args.get("symbol") or "").strip().upper() or None
    return jsonify({"candidates": get_model_candidates(symbol=symbol, interval=INTERVAL)})


@admin_bp.route("/admin/api/models/versions")
@admin_required
def list_model_versions(admin_id):
    """Every trained model version (active and historical) — the admin
    can re-activate any of them at any time."""
    symbol = (request.args.get("symbol") or "").strip().upper() or None
    limit = min(int(request.args.get("limit", 100)), 300)
    db = SessionLocal()
    try:
        q = db.query(ModelVersion).order_by(ModelVersion.id.desc())
        if symbol:
            q = q.filter(ModelVersion.symbol == symbol)
        rows = q.limit(limit).all()
        versions = []
        for r in rows:
            versions.append({
                "id": r.id,
                "name": r.display_name or default_model_name(r.id, r.symbol),
                "symbol": r.symbol,
                "interval": r.interval,
                "val_accuracy": r.val_accuracy,
                "samples": r.samples,
                "is_active": bool(r.is_active),
                "trained_at": r.trained_at.isoformat() if r.trained_at else None,
                # versions saved before per-version files share one path;
                # only file-backed versions can actually be re-activated
                "file_exists": bool(r.path and os.path.exists(r.path)),
                "file": os.path.basename(r.path) if r.path else None,
            })
        return jsonify({
            "versions": versions,
            "ml_mode": settings.get("ml_mode", "fresh"),
        })
    finally:
        db.close()


@admin_bp.route("/admin/api/models/versions/<int:version_id>/name", methods=["PATCH"])
@admin_required
def rename_model_version(admin_id, version_id):
    name = ((request.get_json(silent=True) or {}).get("name") or "").strip()
    if not name or len(name) > 64:
        return jsonify({"error": "Model name must be between 1 and 64 characters"}), 400
    db = SessionLocal()
    try:
        row = db.query(ModelVersion).filter(ModelVersion.id == version_id).first()
        if not row:
            return jsonify({"error": "Model version not found"}), 404
        row.display_name = name
        db.commit()
    finally:
        db.close()
    log_admin_action(admin_id, "rename_model", "model_version", version_id, {"name": name})
    return jsonify({"message": "Model name updated", "id": version_id, "name": name})


@admin_bp.route("/admin/api/models/versions/<int:version_id>/promote", methods=["POST"])
@admin_required
def promote_model_version_route(admin_id, version_id):
    from services.feedback_service import promote_model_version, get_pending_feedback, mark_samples_used

    row = promote_model_version(version_id)
    if not row:
        return jsonify({"error": "Model version not found"}), 404
    pending = get_pending_feedback(row.symbol, row.interval)
    if pending:
        mark_samples_used([s["id"] for s in pending])
    log_admin_action(admin_id, "promote_model", "model_version", version_id, {
        "symbol": row.symbol,
        "val_accuracy": row.val_accuracy,
    })
    return jsonify({
        "message": f"Promoted model v{version_id} for {row.symbol}",
        "symbol": row.symbol,
        "val_accuracy": row.val_accuracy,
    })


@admin_bp.route("/admin/api/backtest", methods=["POST"])
@admin_required
def admin_backtest(admin_id):
    from engine.backtest import run_backtest
    data = request.get_json(silent=True) or {}
    try:
        symbol = normalize_symbol(data.get("symbol", ""))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        try:
            df, _ = get_data(symbol, INTERVAL, fetch=bool(data.get("fetch", False)))
        except Exception as exc:
            # No cached candles (fresh server) and no fetch: a clear answer, not a server error.
            return jsonify({
                "error": f"No price data for {symbol} yet. Run it with fetch enabled first. ({exc})",
                "code": "no_data",
            }), 422
        result = run_backtest(df, symbol, max_bars=int(data.get("max_bars", 800)))
        if not result.get("error"):
            _persist_backtest_result(symbol, result)
        log_admin_action(admin_id, "backtest", "symbol", symbol, result)
        result["saved_to_report"] = not bool(result.get("error"))
        return jsonify(result)
    except Exception as exc:
        log.exception("backtest failed")
        return jsonify({"error": str(exc)}), 500


@admin_bp.route("/admin/api/audit")
@admin_required
def list_audit_logs(admin_id):
    action = (request.args.get("action") or "").strip()
    limit = min(int(request.args.get("limit", 100)), 500)
    db = SessionLocal()
    try:
        query = db.query(AdminLog)
        if action:
            query = query.filter(AdminLog.action == action)
        rows = query.order_by(AdminLog.id.desc()).limit(limit).all()
        return jsonify({"logs": [_serialize(r) for r in rows]})
    finally:
        db.close()


@admin_bp.route("/admin/api/config")
@admin_required
def view_config(admin_id):
    return jsonify({
        "interval": INTERVAL,
        "fetch_cooldown_minutes": FETCH_COOLDOWN_MINUTES,
        "cors_origins": CORS_ORIGINS,
        "data_provider": DATA_PROVIDER,
        "active_provider": active_provider(),
        "oanda_env": OANDA_ENV,
        "oanda_key_set": bool(OANDA_API_KEY),
        "alpha_vantage_key_set": bool(ALPHA_VANTAGE_API_KEY),
        "telegram_bot_token_set": bool(TELEGRAM_BOT_TOKEN),
        "data_dir": DATA_DIR,
        "model_dir": MODEL_DIR,
    })


@admin_bp.route("/admin/api/logs")
@admin_required
def tail_logs(admin_id):
    lines = min(int(request.args.get("lines", 200)), 1000)
    severity = (request.args.get("severity") or "").upper()
    source = (request.args.get("source") or "").lower()
    search = (request.args.get("search") or "").lower()
    date_from = request.args.get("from")
    date_to = request.args.get("to")
    if not os.path.exists(LOG_FILE):
        return jsonify({"lines": [], "entries": []})
    with open(LOG_FILE, encoding="utf-8", errors="replace") as f:
        content = f.readlines()
    entries = []
    pattern = re.compile(r"^(?P<timestamp>[^|]+)\|\s*(?P<severity>\w+)\s*\|\s*(?P<logger>[^|]+)\|\s*(?P<message>.*)$")
    source_map = {
        "engine": "trading_engine", "pipeline": "prediction", "bot": "telegram",
        "telegram": "telegram", "worker": "worker", "scheduler": "scheduler",
        "ml": "ml_training", "database": "database", "sqlalchemy": "database",
        "deploy": "deployment", "app": "application", "api": "api",
    }
    for raw in content[-max(lines * 5, lines):]:
        line = raw.rstrip("\n")
        match = pattern.match(line)
        if match:
            entry = match.groupdict()
            logger_name = entry["logger"].strip().lower()
            entry["source"] = next((v for k, v in source_map.items() if k in logger_name), "application")
            entry = {k: v.strip() if isinstance(v, str) else v for k, v in entry.items()}
        else:
            entry = {"timestamp": "", "severity": "INFO", "logger": "", "message": line, "source": "application"}
        if severity and entry["severity"] != severity:
            continue
        if source and entry["source"] != source:
            continue
        if search and search not in line.lower():
            continue
        stamp = entry["timestamp"]
        if date_from and stamp and stamp[:10] < date_from:
            continue
        if date_to and stamp and stamp[:10] > date_to:
            continue
        entry["raw"] = line
        entries.append(entry)
    entries = entries[-lines:]
    return jsonify({"lines": [entry["raw"] for entry in entries], "entries": entries})


@admin_bp.route("/admin/api/notifications")
@admin_required
def list_admin_notifications(admin_id):
    from services.notification_service import list_notifications, unread_count
    unread_only = request.args.get("unread") == "1"
    limit = min(int(request.args.get("limit", 30)), 100)
    return jsonify({
        "notifications": list_notifications(admin_id, unread_only=unread_only, limit=limit),
        "unread_count": unread_count(admin_id),
    })


@admin_bp.route("/admin/api/notifications/<int:notification_id>/read", methods=["PATCH", "POST"])
@admin_required
def mark_admin_notification_read(admin_id, notification_id):
    from services.notification_service import mark_read
    if not mark_read(notification_id, admin_id):
        return jsonify({"error": "Notification not found"}), 404
    return jsonify({"message": "Marked as read"})


@admin_bp.route("/admin/api/notifications/read-all", methods=["POST"])
@admin_required
def mark_all_admin_notifications_read(admin_id):
    from services.notification_service import mark_all_read, unread_count
    updated = mark_all_read(admin_id)
    return jsonify({"message": f"Marked {updated} as read", "unread_count": unread_count(admin_id)})


# ---------------------------------------------------------------------
# ML Operations
# ---------------------------------------------------------------------
@admin_bp.route("/admin/api/ml/retrain-now", methods=["POST"])
@admin_required
def ml_retrain_now(admin_id):
    data = request.get_json(silent=True) or {}
    pairs = data.get("pairs") or None
    if pairs is not None:
        if not isinstance(pairs, list):
            return jsonify({"error": "pairs must be a list of symbols"}), 400
        try:
            pairs = [normalize_symbol(str(p)) for p in pairs]
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    return _start_retrain_response(admin_id, "ml_retrain_now", pairs)


@admin_bp.route("/admin/api/ml/training-runs")
@admin_required
def ml_training_runs(admin_id):
    from services.nightly_retrain import list_training_runs
    limit = min(int(request.args.get("limit", 30)), 100)
    return jsonify({"runs": list_training_runs(limit=limit)})


@admin_bp.route("/admin/api/ml/training-runs/<int:run_id>")
@admin_required
def ml_training_run(admin_id, run_id):
    from services.nightly_retrain import get_training_run
    run = get_training_run(run_id)
    if not run:
        return jsonify({"error": "Training run not found"}), 404
    return jsonify({"run": run})


@admin_bp.route("/admin/api/ml/training-readiness")
@admin_required
def ml_training_readiness(admin_id):
    """How many approved records exist vs what a retrain needs."""
    from services.nightly_retrain import training_readiness
    from services import training_autopilot, training_collector
    readiness = training_readiness()
    return jsonify({**readiness, "collector": training_collector.status(),
                    "autopilot": training_autopilot.status(readiness)})


@admin_bp.route("/admin/api/ml/live-win-rate")
@admin_required
def ml_live_win_rate(admin_id):
    """Win rate of the current and newest models on trades made after their training."""
    from services.model_live import live_win_rates
    return jsonify(live_win_rates())


@admin_bp.route("/admin/api/ml/training-autopilot", methods=["PUT"])
@admin_required
def ml_training_autopilot(admin_id):
    """Training mode (automatic or manual) and when automatic training starts."""
    from services import training_autopilot
    data = request.get_json(silent=True)
    try:
        config = training_autopilot.configure(data if isinstance(data, dict) else {})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    log_admin_action(admin_id, "update_training_autopilot", "settings", None, config)
    return jsonify({"message": "Training settings saved", **config})


@admin_bp.route("/admin/api/ml/training-defaults", methods=["POST"])
@admin_required
def ml_training_defaults(admin_id):
    """Put every training setting back to the recommended values."""
    from services import training_autopilot
    training_autopilot.reset_to_defaults()
    log_admin_action(admin_id, "reset_training_defaults", "settings", None, {})
    return jsonify({"message": "Training settings are back to the recommended defaults."})


@admin_bp.route("/admin/api/ml/training-check", methods=["POST"])
@admin_required
def ml_training_check(admin_id):
    """Run the background training check now instead of waiting for the timer."""
    from services import training_autopilot
    if not training_autopilot.start_cycle():
        return jsonify({"error": "A check is already running"}), 409
    log_admin_action(admin_id, "training_check_now", "settings", None, {})
    return jsonify({"message": "Check started"}), 202


@admin_bp.route("/admin/api/ml/training-collector", methods=["PUT"])
@admin_required
def ml_training_collector(admin_id):
    """Turn the background collector on or off and choose its pairs."""
    from services import training_collector
    data = request.get_json(silent=True) or {}
    enabled, pairs = data.get("enabled"), data.get("pairs")
    if enabled is not None and not isinstance(enabled, bool):
        return jsonify({"error": "enabled must be true or false"}), 400
    if pairs is not None and not isinstance(pairs, list):
        return jsonify({"error": "pairs must be a list"}), 400
    if enabled is None and pairs is None:
        return jsonify({"error": "Nothing to update"}), 400
    try:
        training_collector.configure(enabled=enabled, pairs=pairs)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    log_admin_action(admin_id, "update_training_collector", "settings", None,
                     {"enabled": enabled, "pairs": pairs})
    return jsonify({"message": "Training collector saved", "collector": training_collector.status()})


# Admin-tunable retrain minimums: request field -> (settings key, low, high)
_TRAINING_REQUIREMENT_FIELDS = {
    "min_total_records": ("ml_min_training_records", 30, 100000),
    "min_markets": ("ml_min_training_markets", 1, 100),
    "min_styles": ("ml_min_training_styles", 1, 3),
    "min_group_records": ("ml_min_group_records", 50, 100000),
    "walk_forward_train_days": ("walk_forward_train_days", 7, 365),
    "walk_forward_test_days": ("walk_forward_test_days", 1, 90),
}


@admin_bp.route("/admin/api/ml/training-requirements", methods=["PUT"])
@admin_required
def ml_training_requirements(admin_id):
    """Change the retrain minimums (whole numbers inside safe bounds)."""
    from services.nightly_retrain import training_requirements
    data = request.get_json(silent=True) or {}
    changes = {}
    for field, (key, low, high) in _TRAINING_REQUIREMENT_FIELDS.items():
        if field not in data:
            continue
        try:
            value = int(data[field])
        except (TypeError, ValueError):
            return jsonify({"error": f"{field} must be a whole number"}), 400
        if not low <= value <= high:
            return jsonify({"error": f"{field} must be between {low} and {high}"}), 400
        changes[key] = value
    if not changes:
        return jsonify({"error": "Nothing to update"}), 400
    for key, value in changes.items():
        settings.set(key, str(value))
    log_admin_action(admin_id, "update_training_requirements", "settings", None, changes)
    return jsonify({"message": "Training requirements saved", "requirements": training_requirements()})


@admin_bp.route("/admin/api/ml/model-versions")
@admin_required
def ml_model_versions(admin_id):
    from services.ml_service import list_model_versions
    symbol = request.args.get("symbol")
    interval = request.args.get("interval")
    return jsonify({"versions": list_model_versions(symbol, interval)})


@admin_bp.route("/admin/api/ml/model-versions/<int:version_id>/activate", methods=["POST"])
@admin_required
def ml_activate_version(admin_id, version_id):
    from services.ml_service import promote_version
    ok = promote_version(version_id)
    if not ok:
        return jsonify({"error": "Version not found"}), 404
    log_admin_action(admin_id, "ml_activate_version", "model_version", version_id, {})
    return jsonify({"message": "Activated", "version_id": version_id})


@admin_bp.route("/admin/api/ml/backtests")
@admin_required
def ml_backtests(admin_id):
    from db.models import BacktestRun
    db = SessionLocal()
    try:
        rows = db.query(BacktestRun).order_by(BacktestRun.id.desc()).limit(50).all()
        versions = {
            row.id: row for row in db.query(ModelVersion).filter(
                ModelVersion.id.in_([item.model_version_id for item in rows])
            ).all()
        } if rows else {}
        output = []
        for r in rows:
            version = versions.get(r.model_version_id)
            try:
                metrics = json.loads(version.metrics_json or "{}") if version else {}
            except json.JSONDecodeError:
                metrics = {}
            output.append({
                "id": r.id,
                "model_version_id": r.model_version_id,
                "symbol": r.symbol,
                "interval": r.interval,
                "win_rate": r.win_rate,
                "precision": r.precision,
                "f1": r.f1,
                "brier_score": r.brier_score,
                "profit_factor": metrics.get("profit_factor"),
                "expectancy": metrics.get("expectancy"),
                "sharpe_ratio": metrics.get("sharpe_ratio"),
                "max_drawdown": metrics.get("max_drawdown"),
                "confusion_matrix": metrics.get("confusion_matrix"),
                "feature_importance": metrics.get("feature_importance", []),
                "passed_promotion_gate": r.passed_promotion_gate,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            })
        return jsonify({"backtests": output})
    finally:
        db.close()


@admin_bp.route("/admin/api/performance/pairs")
@admin_required
def performance_pairs(admin_id):
    from services.pair_performance import list_pair_performance
    return jsonify({"pairs": list_pair_performance()})


@admin_bp.route("/admin/api/performance/timeframes")
@admin_required
def performance_timeframes(admin_id):
    from services.pair_performance import list_pair_performance
    rows = list_pair_performance()
    by_tf: dict[str, list] = {}
    for r in rows:
        by_tf.setdefault(r["interval"], []).append(r)
    return jsonify({"timeframes": by_tf})


@admin_bp.route("/admin/api/ml/exports")
@admin_required
def ml_admin_exports(admin_id):
    from services.export_service import list_export_jobs
    return jsonify({"jobs": list_export_jobs(user_id=None, limit=50)})


@admin_bp.route("/admin/api/system/health")
@admin_required
def system_health(admin_id):
    from db.models import ConfirmationWatch, ExportJob, NotificationDelivery, TrainingRun
    from engine.data import provider_health
    from services.runtime_monitor import redis_health, record_heartbeat, service_heartbeats, system_resources

    record_heartbeat("api")
    db = SessionLocal()
    started = time.perf_counter()
    try:
        db.execute(__import__("sqlalchemy").text("SELECT 1"))
        database = {
            "healthy": True,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        }
        queue = {
            status: db.query(NotificationDelivery).filter(NotificationDelivery.status == status).count()
            for status in ("pending", "processing", "retry", "delivered", "skipped", "failed")
        }
        jobs = {
            "training_running": db.query(TrainingRun).filter(TrainingRun.status == "RUNNING").count(),
            "exports_queued": db.query(ExportJob).filter(ExportJob.status.in_(("QUEUED", "RUNNING"))).count(),
            "confirmations_watching": db.query(ConfirmationWatch).filter(
                ConfirmationWatch.status == "watching"
            ).count(),
        }
    except Exception as exc:
        database = {"healthy": False, "detail": str(exc)[:200]}
        queue, jobs = {}, {}
    finally:
        db.close()
    return jsonify({
        "database": database,
        "redis": redis_health(),
        "resources": system_resources(),
        "notification_queue": queue,
        "queue_size": sum(queue.get(key, 0) for key in ("pending", "processing", "retry")),
        "services": service_heartbeats(),
        "providers": provider_health(),
        "jobs": jobs,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    })


@admin_bp.route("/admin/api/system/restart", methods=["GET"])
@admin_required
def system_restart_capability(admin_id):
    from services.runtime_monitor import restart_capability
    return jsonify(restart_capability())


@admin_bp.route("/admin/api/system/restart", methods=["POST"])
@admin_required
def system_restart(admin_id):
    data = request.get_json(silent=True) or {}
    service = str(data.get("service", "")).strip().lower()
    if service not in {"api", "ai-worker", "scheduler", "all"}:
        return jsonify({"error": "service must be api, ai-worker, scheduler, or all"}), 400
    confirmation = str(data.get("confirmation", "")).strip()
    if confirmation != f"RESTART {service}":
        return jsonify({"error": f"confirmation must equal RESTART {service}"}), 400
    from services.runtime_monitor import request_restart
    result = request_restart(service, admin_id)
    log_admin_action(admin_id, "system_restart_requested", "service", service, result)
    status_code = result.pop("status")
    return jsonify(result), status_code


@admin_bp.route("/admin/api/jobs")
@admin_required
def monitor_jobs(admin_id):
    from db.models import ExportJob, NotificationDelivery, TrainingRun
    db = SessionLocal()
    try:
        training = db.query(TrainingRun).order_by(TrainingRun.id.desc()).limit(50).all()
        exports = db.query(ExportJob).order_by(ExportJob.id.desc()).limit(50).all()
        deliveries = db.query(NotificationDelivery).filter(
            NotificationDelivery.status.in_(("pending", "processing", "retry", "failed"))
        ).order_by(NotificationDelivery.id.desc()).limit(100).all()
        return jsonify({
            "training": [_serialize(row) for row in training],
            "exports": [_serialize(row) for row in exports],
            "deliveries": [_serialize(row) for row in deliveries],
        })
    finally:
        db.close()


@admin_bp.route("/admin/api/ml/monitoring")
@admin_required
def ml_monitoring(admin_id):
    from db.models import DatasetVersion, PredictionReview, ShadowEvaluation, TrainingRun
    from ml.model_registry import normalize_status
    from services.drift_monitor import get_paused_pairs
    from services.ml_service import get_active_model, get_challenger_model

    db = SessionLocal()
    try:
        tier_counts = {
            tier: db.query(TrainingRecord).filter(TrainingRecord.dataset_tier == tier).count()
            for tier in ("PENDING_REVIEW", "APPROVED", "REJECTED", "GOLD")
        }
        datasets = db.query(DatasetVersion).order_by(DatasetVersion.id.desc()).limit(30).all()
        models = db.query(ModelVersion).order_by(ModelVersion.id.desc()).limit(50).all()
        promotions = db.query(ShadowEvaluation).order_by(ShadowEvaluation.id.desc()).limit(50).all()
        runs = db.query(TrainingRun).order_by(TrainingRun.id.desc()).limit(30).all()
        model_rows = []
        champion_challenger = []
        seen_pairs = set()
        for model in models:
            try:
                metrics = json.loads(model.metrics_json or "{}")
            except json.JSONDecodeError:
                metrics = {}
            row = _serialize(model)
            status = normalize_status(model.status)
            row["status"] = status
            row["status_raw"] = model.status
            row["is_champion"] = status == "champion" or bool(model.is_active)
            row["metrics"] = metrics
            row["feature_importance"] = metrics.get("feature_importance", [])
            row["confusion_matrix"] = metrics.get("confusion_matrix")
            row["git_hash"] = metrics.get("git_hash")
            model_rows.append(row)
            pair_key = (model.symbol, model.interval, model.trading_style)
            if pair_key not in seen_pairs:
                seen_pairs.add(pair_key)
                champ = get_active_model(model.symbol, model.interval, model.trading_style)
                chall = get_challenger_model(model.symbol, model.interval, model.trading_style)
                champ_m = {}
                chall_m = {}
                if champ and champ.metrics_json:
                    try:
                        champ_m = json.loads(champ.metrics_json)
                    except json.JSONDecodeError:
                        champ_m = {}
                if chall and chall.metrics_json:
                    try:
                        chall_m = json.loads(chall.metrics_json)
                    except json.JSONDecodeError:
                        chall_m = {}
                champion_challenger.append({
                    "symbol": model.symbol,
                    "interval": model.interval,
                    "trading_style": model.trading_style,
                    "champion": {
                        "id": champ.id if champ else None,
                        "metrics": champ_m,
                        "status": normalize_status(champ.status) if champ else None,
                    },
                    "challenger": {
                        "id": chall.id if chall else None,
                        "metrics": chall_m,
                        "status": normalize_status(chall.status) if chall else None,
                    },
                })

        shadow_count = db.query(PredictionReview).filter(PredictionReview.is_shadow.is_(True)).count()
        training_ready = db.query(TrainingRecord).filter(
            TrainingRecord.admin_status == "APPROVED",
            TrainingRecord.dataset_tier.in_(("APPROVED", "GOLD")),
        ).count()
        paused = get_paused_pairs()
        drift_status = {
            key: {
                "paused": True,
                "reason": info.get("reason"),
                "paused_at": info.get("paused_at"),
                "metrics": info.get("metrics") or {},
            }
            for key, info in paused.items()
        }

        return jsonify({
            "dataset_size": sum(tier_counts.values()),
            "feedback_total": db.query(UserFeedback).count(),
            "training_dataset_size": training_ready,
            "shadow_count": shadow_count,
            "tiers": tier_counts,
            "datasets": [_serialize(row) for row in datasets],
            "models": model_rows,
            "champion_vs_challenger": champion_challenger,
            "drift_status": drift_status,
            "training_history": [_serialize(row) for row in runs],
            "promotion_history": [{
                **_serialize(row),
                "active_metrics": json.loads(row.active_metrics_json or "{}"),
                "candidate_metrics": json.loads(row.candidate_metrics_json or "{}"),
                "reasons": json.loads(row.reasons_json or "[]"),
            } for row in promotions],
        })
    finally:
        db.close()


def _performance_group(rows, key_fn):
    grouped = {}
    for review, outcome in rows:
        key = key_fn(review)
        item = grouped.setdefault(key, {"signals": 0, "wins": 0, "losses": 0, "returns": []})
        item["signals"] += 1
        if outcome and outcome.meta_label is not None:
            if outcome.meta_label == 1:
                item["wins"] += 1
                item["returns"].append(float(review.risk_reward_achieved or review.risk_reward_planned or 1.0))
            else:
                item["losses"] += 1
                item["returns"].append(-1.0)
    output = []
    for key, item in grouped.items():
        returns = item.pop("returns")
        gross_profit = sum(value for value in returns if value > 0)
        gross_loss = abs(sum(value for value in returns if value < 0))
        equity = 0.0
        peak = 0.0
        max_drawdown = 0.0
        for value in returns:
            equity += value
            peak = max(peak, equity)
            max_drawdown = max(max_drawdown, peak - equity)
        if len(returns) > 1:
            mean_return = sum(returns) / len(returns)
            variance = sum((value - mean_return) ** 2 for value in returns) / (len(returns) - 1)
            sharpe = mean_return / (variance ** 0.5) * (len(returns) ** 0.5) if variance > 0 else 0.0
        else:
            sharpe = 0.0
        item.update({
            "name": key,
            "win_rate": item["wins"] / (item["wins"] + item["losses"]) if item["wins"] + item["losses"] else None,
            "profit_factor": gross_profit / gross_loss if gross_loss else (999.0 if gross_profit else 0.0),
            "expectancy": sum(returns) / len(returns) if returns else None,
            "sharpe_ratio": sharpe,
            "max_drawdown": max_drawdown,
        })
        output.append(item)
    return sorted(output, key=lambda item: item["signals"], reverse=True)


@admin_bp.route("/admin/api/performance/overview")
@admin_required
def performance_overview(admin_id):
    from db.models import SignalOutcome
    db = SessionLocal()
    try:
        rows = db.query(PredictionReview, SignalOutcome).outerjoin(
            SignalOutcome, SignalOutcome.prediction_id == PredictionReview.id
        ).all()
        return jsonify({
            "market": _performance_group(rows, lambda _review: "All markets"),
            "pairs": _performance_group(rows, lambda review: review.symbol),
            "strategies": _performance_group(rows, lambda review: review.strategy_mode or "both"),
            "timeframes": _performance_group(rows, lambda review: review.interval or "60min"),
        })
    finally:
        db.close()
