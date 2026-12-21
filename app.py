# app.py
import json
import os
import threading
import time
import uuid

from flask import Flask, request, jsonify, Response, stream_with_context, g  # type: ignore
from flask_cors import CORS  # type: ignore
from flask_limiter import Limiter  # type: ignore
from utils.client_ip import client_ip

from engine.data import DataUnavailableError, normalize_symbol, validate_interval, supported_intervals
from engine.pipeline import predict_symbol
from utils.config import (
    CORS_ORIGINS,
    INTERVAL,
    IS_DEVELOPMENT,
    MARKET_STREAMS_ENABLED,
    RATELIMIT_STORAGE_URI,
)
from utils.logger import get_logger
from utils.settings import get_supported_pairs
from utils import settings as runtime_settings
from utils.compliance import assert_safe_wording, DISCLAIMER
from utils.security import generate_token, token_required, approved_user_required, prediction_access_required, exchange_refresh_token, generate_refresh_token, revoke_refresh_tokens
from services.user_access import decrement_quota, increment_quota, DEFAULT_SIGNALS_QUOTA
from services.user_service import (
    change_password, login_user, register_user, request_password_reset,
    reset_password, validate_password,
)
from services.account_service import create_account, get_account_by_id, set_default_account, update_balance, delete_account
from services.trade_service import open_trade, get_trades, close_trade, get_trade_by_id
from services.signal_service import create_signal, get_signals
from db.models import Account, User
from db.session import SessionLocal, get_db

log = get_logger("api")
from utils.error_tracking import init_error_tracking
init_error_tracking()
if os.getenv("APP_ENV", "production").strip().lower() == "production":
    from run import assert_production_ready
    assert_production_ready("api")

app = Flask(__name__)
CORS(app, origins=CORS_ORIGINS)
if CORS_ORIGINS == ["*"]:
    log.warning("CORS allows every origin — set CORS_ORIGINS in production.")

# Brute-force protection. In-memory storage is right for the single-process
# deployment; point it at Redis when scaling out.
limiter = Limiter(
    client_ip,
    app=app,
    default_limits=["200 per minute"],
    storage_uri=RATELIMIT_STORAGE_URI,
)

DATA_FOLDER = "data"


@app.before_request
def request_context():
    g.request_started = time.perf_counter()
    g.request_id = (
        request.headers.get("X-Request-ID")
        or request.headers.get("CF-Ray")
        or uuid.uuid4().hex
    )


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers["X-Request-ID"] = getattr(g, "request_id", "")
    duration_ms = (time.perf_counter() - getattr(g, "request_started", time.perf_counter())) * 1000
    log.info(
        "request id=%s method=%s path=%s status=%s duration_ms=%.1f cf_ray=%s",
        getattr(g, "request_id", "-"), request.method, request.path,
        resp.status_code, duration_ms, request.headers.get("CF-Ray", "-"),
    )
    return resp


@app.errorhandler(500)
def internal_error(error):
    log.error(
        "Unhandled API error request_id=%s",
        getattr(g, "request_id", "-"),
        exc_info=(type(error), error, error.__traceback__),
    )
    return jsonify({"error": "Internal server error", "request_id": getattr(g, "request_id", None)}), 500


# ---------------- ADMIN PANEL ----------------
from admin_panel import admin_bp  # noqa: E402
from user_panel import user_bp  # noqa: E402
app.register_blueprint(admin_bp)
app.register_blueprint(user_bp)

from flask_sock import Sock  # noqa: E402
sock = Sock(app)
limiter.limit("10 per minute")(app.view_functions["admin.api_login"])
limiter.limit("5 per minute")(app.view_functions["admin.api_forgot"])
limiter.limit("5 per minute")(app.view_functions["admin.api_reset"])

# ---------------- UTILS ----------------
def serialize(obj):
    """Convert SQLAlchemy model instance into dict."""
    return {c.name: getattr(obj, c.name) for c in obj.__table__.columns}


def risk_lot_size(
    balance: float,
    risk_pct: float,
    entry: float,
    stop_loss: float,
    symbol: str,
    take_profit: float | None = None,
    leverage: int = 100,
) -> float:
    """Lot size so that hitting the SL loses balance * risk_pct (floored micro lots)."""
    from services.risk import size_trade

    # risk_pct on Account is historically a fraction (0.01); size_trade wants percent points.
    pct = float(risk_pct)
    if pct <= 0.05:
        pct = pct * 100.0
    sized = size_trade(
        symbol=symbol,
        entry=entry,
        stop_loss=stop_loss,
        take_profit=take_profit,
        balance=balance,
        risk_pct=pct,
        leverage=leverage,
    )
    if sized.get("action") == "NO_TRADE":
        return 0.0
    return float(sized.get("lots") or 0.0)


# ---------------- AUTH ROUTES ----------------
@app.route("/register", methods=["POST"])
@limiter.limit("10 per minute")
def register():
    data = request.get_json()
    username, email, password = data.get("username"), data.get("email"), data.get("password")
    if not username or not email or not password:
        return jsonify({"error": "All fields are required"}), 400
    username, email = str(username).strip(), str(email).strip().lower()
    import re
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", email) or len(email) > 120:
        return jsonify({"error": "Enter a valid email address"}), 400
    if not re.fullmatch(r"[\w.\-]{3,40}", username):
        return jsonify({"error": "Username must be 3-40 letters, numbers, dots, dashes or underscores"}), 400
    policy_error = validate_password(password)
    if policy_error:
        return jsonify({"error": policy_error}), 400
    from services import email_verification as ev
    if ev.is_disposable(email):
        return jsonify({"error": "Temporary email addresses are not accepted. Use your real email."}), 400
    if ev.email_in_use(email):
        return jsonify({"error": "An account already exists for this email. Sign in or reset your password."}), 400
    needs_code = ev.verification_required()
    from utils import mailer
    if needs_code and not mailer.is_configured() and not IS_DEVELOPMENT:
        log.error("Sign-up refused: email verification is on but SMTP_* is not configured.")
        return jsonify({"error": "Sign-up is temporarily unavailable (email service not configured). Try again later."}), 503
    user = register_user(
        username=username, email=email, password=password,
        ip_hash=ev.fingerprint(client_ip()),
        device_hash=ev.fingerprint(str(data.get("device_id") or "")[:128] or None),
        verified=not needs_code,
    )
    if not user:
        return jsonify({"error": "Username or email already exists"}), 400
    if not needs_code:
        return jsonify({
            "message": "Registration complete." + (
                f" You have {user.signals_remaining} free trial predictions." if user.signals_remaining else
                " A free trial was already used on this device or network, so this account starts with 0 predictions."
            ),
            "status": "active", "needs_verification": False,
            "signals_remaining": user.signals_remaining, "user_id": user.id,
        }), 201
    code, sent, _ = ev.issue_code(user.id)
    body = {
        "message": f"Account created. We emailed a 6-digit code to {email}: enter it to activate your account and free trial.",
        "status": "unverified", "needs_verification": True, "email": email,
        "signals_remaining": 0, "user_id": user.id,
    }
    if not sent and IS_DEVELOPMENT:
        body["dev_code"] = code  # no SMTP locally: keep the flow testable
        body["message"] = "SMTP not configured (development mode): use the code shown."
    return jsonify(body), 201


@app.route("/verify-email", methods=["POST"])
@limiter.limit("10 per minute")
def verify_email_route():
    data = request.get_json(silent=True) or {}
    email, code = str(data.get("email") or "").strip(), str(data.get("code") or "").strip()
    if not email or not code:
        return jsonify({"error": "Email and code are required"}), 400
    from services.email_verification import verify
    ok, message, info = verify(email, code)
    if not ok:
        return jsonify({"error": message}), 400
    return jsonify({"message": message, **(info or {})})


@app.route("/resend-verification", methods=["POST"])
@limiter.limit("3 per minute")
def resend_verification_route():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email") or "").strip()
    if not email:
        return jsonify({"error": "Email is required"}), 400
    from services.email_verification import resend
    code, sent, error = resend(email)
    if error and "wait" in error:
        return jsonify({"error": error}), 429
    body = {"message": "If that account needs verifying, a new code has been sent."}
    if code and not sent:
        if IS_DEVELOPMENT:
            body.update({"dev_code": code, "message": "SMTP not configured (development mode): use the code shown."})
        else:
            return jsonify({"error": "The email service is not available right now. Try again later."}), 503
    return jsonify(body)

@app.route("/login", methods=["POST"])
@limiter.limit("10 per minute")
def login():
    data = request.get_json()
    email, password = data.get("email"), data.get("password")
    if not email or not password:
        return jsonify({"error": "Email and password required"}), 400
    result = login_user(email=email, password=password)
    if isinstance(result, tuple):
        payload, err = result
    else:
        payload, err = result, None
    if err == "account_suspended":
        return jsonify({"error": "Account suspended.", "status": "banned"}), 403
    if err == "email_unverified":
        return jsonify({
            "error": "Confirm your email first: enter the 6-digit code we sent you.",
            "status": "unverified", "email": email.strip().lower(),
        }), 403
    if not payload:
        return jsonify({"error": "Invalid credentials"}), 401
    user = payload["user"]
    status = getattr(user, "status", "active")
    return jsonify({
        "message": "Login successful",
        "token": payload["token"],
        "refresh_token": payload.get("refresh_token"),
        "user_id": user.id,
        "username": user.username,
        "status": status,
        "signals_remaining": user.signals_remaining,
        "must_change_password": payload.get("must_change_password", False),
    })

@app.route("/refresh", methods=["POST"])
@limiter.limit("30 per minute")
def refresh_token_route():
    data = request.get_json(silent=True) or {}
    raw = data.get("refresh_token") or ""
    result = exchange_refresh_token(raw)
    if not result:
        return jsonify({"error": "Invalid or expired refresh token"}), 401
    return jsonify({
        "token": result["access_token"],
        "access_token": result["access_token"],
        "refresh_token": result["refresh_token"],
        "user_id": result["user_id"],
    })

@app.route("/logout", methods=["POST"])
@token_required
def logout(user_id):
    revoke_refresh_tokens(user_id)
    return jsonify({"message": "Logged out"})

@app.route("/forgot-password", methods=["POST"])
@limiter.limit("5 per minute")
def forgot_password():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip()
    if not email:
        return jsonify({"error": "Email is required"}), 400

    result = request_password_reset(email)
    # Never reveal whether the account exists.
    response = {"message": "If that email is registered, a reset code has been sent."}

    if result["user_exists"] and not result["sent"]:
        if IS_DEVELOPMENT:
            # No SMTP locally — surface the code so the flow stays testable.
            response["dev_code"] = result["code"]
            response["message"] = "SMTP not configured (development mode) — use dev_code."
        else:
            log.error("Password reset email could not be sent — configure SMTP_* env vars.")
            return jsonify({"error": "Password reset email service is not configured. Contact the administrator."}), 503

    return jsonify(response)

@app.route("/reset-password", methods=["POST"])
@limiter.limit("5 per minute")
def reset_password_route():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip()
    code = (data.get("code") or "").strip()
    new_password = data.get("new_password") or ""
    if not email or not code or not new_password:
        return jsonify({"error": "email, code and new_password are required"}), 400
    ok, message = reset_password(email, code, new_password)
    if not ok:
        return jsonify({"error": message}), 400
    return jsonify({"message": message})

@app.route("/change-password", methods=["POST"])
@token_required
def change_password_route(user_id):
    data = request.get_json(silent=True) or {}
    ok, message = change_password(
        user_id, data.get("current_password") or "", data.get("new_password") or ""
    )
    if not ok:
        return jsonify({"error": message}), 400
    return jsonify({"message": message})

# ---------------- ACCOUNT ROUTES ----------------
@app.route("/accounts/create", methods=["POST"])
@approved_user_required
def create_new_account(user_id):
    data = request.get_json()
    name = data.get("name")
    balance = data.get("balance", 0)
    risk_pct = data.get("risk_pct", 0.01)
    leverage = data.get("leverage", 100)

    account = create_account(user_id, name, balance, risk_pct, leverage)

    return jsonify({
        "message": "Account created",
        "account": {
            "id": account.id,
            "user_id": account.user_id,
            "name": account.name,
            "balance": account.balance,
            "risk_pct": account.base_risk_pct,
            "leverage": account.leverage
        }
    })

@app.route("/accounts/all", methods=["GET"])
@approved_user_required
def list_accounts(user_id):
    db = SessionLocal()
    try:
        accounts = db.query(Account).filter_by(user_id=user_id).all()
        return jsonify({"user_id": user_id, "accounts": [serialize(a) for a in accounts]})
    finally:
        db.close()

@app.route("/accounts/<int:account_id>", methods=["GET"])
@approved_user_required
def get_account(user_id, account_id):
    account = get_account_by_id(user_id, account_id)
    if not account:
        return jsonify({"error": "Account not found"}), 404
    return jsonify(serialize(account))

@app.route("/accounts/set_default/<int:account_id>", methods=["PUT"])
@approved_user_required
def set_default(user_id, account_id):
    account = set_default_account(user_id, account_id)
    if not account:
        return jsonify({"error": "Account not found"}), 404
    return jsonify({"message": f"Account {account_id} set as default"})

@app.route("/accounts/update_balance/<int:account_id>", methods=["PUT"])
@approved_user_required
def update_account_balance(user_id, account_id):
    data = request.get_json() or {}
    new_balance = data.get("new_balance")
    if new_balance is None:
        return jsonify({"error": "New balance is required"}), 400
    account = update_balance(account_id, new_balance, user_id=user_id)
    if not account:
        return jsonify({"error": "Account not found"}), 404
    return jsonify({"message": f"Account {account_id} balance updated"})

@app.route("/accounts/delete/<int:account_id>", methods=["DELETE"])
@approved_user_required
def delete_account_route(user_id, account_id):
    success = delete_account(account_id, user_id=user_id)
    if not success:
        return jsonify({"error": "Account not found or could not be deleted"}), 404
    return jsonify({"message": f"Account {account_id} deleted"})

# ---------------- TRADE ROUTES ----------------
@app.route("/trades", methods=["GET"])
@approved_user_required
def list_trades(user_id):
    trades = get_trades(user_id)
    return jsonify({"user_id": user_id, "trades": [serialize(t) for t in trades]})

@app.route("/close-trade/<int:trade_id>", methods=["POST"])
@approved_user_required
def close_trade_route(user_id, trade_id):
    """
    Close a trade by ID. Determines if TP/SL was hit automatically or user closed manually.
    Expects optional JSON body: { "manual_close": true } to force manual close
    """
    from services.trade_service import get_trade_by_id
    existing = get_trade_by_id(trade_id)
    if not existing:
        return jsonify({"error": "Trade not found"}), 404
    if existing.user_id != user_id:
        return jsonify({"error": "Unauthorized"}), 403

    data = request.get_json(silent=True) or {}
    manual_close = data.get("manual_close", False)

    try:
        trade = close_trade(trade_id, manual_close=manual_close)
        if not trade:
            return jsonify({"error": "Trade not found"}), 404

        scenario = "Manual Close"
        if not manual_close:
            if trade.pnl and trade.pnl > 0:
                scenario = "Take Profit Hit"
            elif trade.pnl and trade.pnl < 0:
                scenario = "Stop Loss Hit"
            else:
                scenario = "Flat Close"

        # pnl = price_change * 100000 * lots, so invert to approximate exit price
        price_change = (trade.pnl or 0) / (100_000 * trade.lot_size) if trade.lot_size else 0
        if trade.side.upper() == "SELL":
            price_change = -price_change
        response = {
            "trade_id": trade.id,
            "symbol": trade.symbol,
            "side": trade.side,
            "entry_price": trade.entry_price,
            "exit_price": round(trade.entry_price + price_change, 5),
            "lot_size": trade.lot_size,
            "pnl": trade.pnl,
            "outcome_score": trade.outcome_score,
            "scenario": scenario,
            "closed_at": trade.closed_at.isoformat() if trade.closed_at else None
        }

        return jsonify(response), 200

    except Exception as e:
        log.exception("close_trade failed")
        return jsonify({"error": str(e)}), 500


# ---------------- SIGNAL ROUTES ----------------
@app.route("/signals", methods=["GET"])
@approved_user_required
def list_signals(user_id):
    db = SessionLocal()
    signals = get_signals(user_id, db)
    return jsonify({"user_id": user_id, "signals": [serialize(s) for s in signals]})

# ---------------- PREDICTION ROUTES ----------------
@app.route("/healthz", methods=["GET"])
@app.route("/v1/healthz", methods=["GET"])
@app.route("/health", methods=["GET"])
def healthz():
    from services.runtime_monitor import record_heartbeat
    record_heartbeat("api")
    return jsonify({
        "status": "alive",
        "service": "api",
        "release": os.getenv("RENDER_GIT_COMMIT") or os.getenv("APP_RELEASE"),
    })


@app.route("/readyz", methods=["GET"])
@app.route("/v1/readyz", methods=["GET"])
@app.route("/ready", methods=["GET"])
def readyz():
    from services.runtime_monitor import record_heartbeat, redis_health
    record_heartbeat("api")
    db_ok = True
    db_latency_ms = None
    started = time.perf_counter()
    db = None
    try:
        db = SessionLocal()
        db.execute(__import__("sqlalchemy").text("SELECT 1"))
        db_latency_ms = round((time.perf_counter() - started) * 1000, 2)
    except Exception as exc:
        db_ok = False
        log.warning("Readiness database check failed: %s", exc)
    finally:
        if db:
            db.close()
    from engine.model_trainer import MODEL_DIR
    from utils.config import TELEGRAM_BOT_TOKEN
    from engine.data import provider_health
    from db.models import NotificationDelivery
    queue_pending = 0
    try:
        health_db = SessionLocal()
        queue_pending = health_db.query(NotificationDelivery).filter(
            NotificationDelivery.status.in_(("pending", "retry", "processing"))
        ).count()
        health_db.close()
    except Exception:
        pass
    redis = redis_health()
    redis_public = {
        key: value for key, value in redis.items()
        if key in {"configured", "healthy", "latency_ms"}
    }
    redis_required = bool(os.getenv("REDIS_URL"))
    ready = db_ok and (redis["healthy"] or not redis_required)
    payload = {
        "status": "ready" if ready else "not_ready",
        "database": {"healthy": db_ok, "latency_ms": db_latency_ms},
        "redis": redis_public,
        "data_dir_writable": os.access(DATA_FOLDER, os.W_OK),
        "models_dir": os.path.isdir(MODEL_DIR),
        "bot_configured": bool(TELEGRAM_BOT_TOKEN),
        "provider_health": {
            provider: {"healthy": details.get("healthy", True)}
            for provider, details in provider_health().items()
        },
        "notification_queue_pending": queue_pending,
    }
    return jsonify(payload), 200 if ready else 503


@app.route("/openapi.json", methods=["GET"])
@app.route("/v1/openapi.json", methods=["GET"])
def openapi_spec():
    """Minimal OpenAPI 3 document for the signal contract."""
    return jsonify({
        "openapi": "3.0.3",
        "info": {
            "title": "SmartFlow AI Signal API",
            "version": "1.0.0",
            "description": (
                "SMC/ICT intraday signal API. Signals are probabilistic "
                "and not financial advice."
            ),
        },
        "paths": {
            "/v1/healthz": {"get": {"summary": "Liveness", "responses": {"200": {"description": "alive"}}}},
            "/v1/readyz": {"get": {"summary": "Readiness", "responses": {"200": {"description": "ready"}, "503": {"description": "not ready"}}}},
            "/v1/analyze": {
                "post": {
                    "summary": "Run SMC/ICT analysis",
                    "security": [{"bearerAuth": []}],
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "symbol": {"type": "string"},
                                        "strategy": {"type": "string", "enum": ["both", "smc", "ict"]},
                                        "trading_style": {"type": "string"},
                                        "fetch": {"type": "boolean"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {
                        "200": {
                            "description": "Prediction with setup, confidenceBreakdown, plan, news",
                        },
                        "401": {"description": "Unauthorized"},
                    },
                }
            },
        },
        "components": {
            "securitySchemes": {
                "bearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}
            }
        },
    })


@app.route("/telegram/link-code", methods=["POST"])
@token_required
def telegram_link_code(user_id):
    from services.telegram_link import create_link_code
    code = create_link_code(user_id)
    return jsonify({"message": "Use /link CODE in Telegram within 15 minutes.", "code": code})


def _check_kill_switch(symbol: str) -> tuple[bool, str]:
    enabled = runtime_settings.get("predictions_enabled", "true")
    if str(enabled).strip().lower() in {"0", "false", "no", "off"}:
        return False, "Predictions are temporarily disabled by the administrator."
    disabled_raw = runtime_settings.get("disabled_pairs", "") or ""
    disabled = {p.strip().upper() for p in disabled_raw.split(",") if p.strip()}
    sym = symbol.upper()
    if sym in disabled:
        return False, f"Predictions are disabled for {sym}."
    return True, ""


def _user_has_disclosure(user_id: int) -> bool:
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).first()
        return bool(user and getattr(user, "risk_disclosure_accepted_at", None))
    finally:
        db.close()


def _parse_horizon(data: dict) -> str:
    from engine.trading_style import normalize_trading_style
    return normalize_trading_style(data.get("horizon") or data.get("trading_style") or "intraday")


def _check_and_decrement_quota(user_id: int) -> tuple[bool, str]:
    return decrement_quota(user_id)


@app.route("/me/accept-disclosure", methods=["POST"])
@approved_user_required
def accept_disclosure(user_id):
    from datetime import datetime
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            return jsonify({"error": "User not found"}), 404
        user.risk_disclosure_accepted_at = datetime.utcnow()
        db.commit()
        return jsonify({
            "message": "Risk disclosure accepted.",
            "disclaimer": DISCLAIMER,
            "risk_disclosure_accepted_at": user.risk_disclosure_accepted_at.isoformat(),
        })
    finally:
        db.close()


@app.route("/me", methods=["GET"])
@token_required
def me(user_id):
    from services.user_access import get_user
    user = get_user(user_id)
    if not user:
        return jsonify({"error": "User not found"}), 404
    return jsonify({
        "user_id": user.id,
        "username": user.username,
        "email": user.email,
        "status": getattr(user, "status", "active"),
        "signals_remaining": user.signals_remaining,
        "role": user.role,
        "risk_disclosure_accepted": bool(getattr(user, "risk_disclosure_accepted_at", None)),
        "email_verified": bool(getattr(user, "email_verified_at", None)) or user.role == "admin",
        "disclaimer": DISCLAIMER,
    })


@app.route("/my/reviews/<int:review_id>/feedback", methods=["POST"])
@approved_user_required
def submit_review_feedback(user_id, review_id):
    data = request.get_json(silent=True) or {}
    from services.user_feedback_service import submit_feedback
    ok, msg, row = submit_feedback(
        user_id,
        review_id,
        data.get("feedback", ""),
        data.get("comment"),
        kind=data.get("kind"),
        screenshot_path=data.get("screenshot"),
        account_type=data.get("account_type"),
        execution_delay_ms=data.get("execution_delay_ms"),
        manual_notes=data.get("manual_notes"),
        entry=data.get("entry"),
    )
    if not ok:
        code = 404 if "not found" in msg.lower() else 409 if "already" in msg.lower() else 400
        return jsonify({"error": msg}), code
    from services.feedback_fields import split_feedback_fields
    trade_entry, outcome = split_feedback_fields(row)
    return jsonify({
        "message": msg,
        "trade_entry": trade_entry,
        "feedback": outcome,
        "submitted_at": row.submitted_at.isoformat() if row.submitted_at else None,
    })


@app.route("/my/reviews", methods=["GET"])
@token_required
def my_reviews(user_id):
    from services.prediction_review import list_reviews
    status = request.args.get("status")
    limit = min(int(request.args.get("limit", 100)), 200)
    return jsonify({"reviews": list_reviews(status=status, user_id=user_id, limit=limit)})


@app.route("/my/history", methods=["GET"])
@token_required
def my_history(user_id):
    from services.prediction_history import get_user_history
    hours = min(int(request.args.get("hours", 24)), 168)
    limit = min(int(request.args.get("limit", 100)), 200)
    return jsonify(get_user_history(user_id, hours=hours, limit=limit))


@app.route("/my/performance", methods=["GET"])
@token_required
def my_performance(user_id):
    """Equity curve (R and $), win rate over time and breakdowns from verified outcomes."""
    from services.user_performance import user_performance
    try:
        days = max(1, min(int(request.args.get("days", 90)), 365))
    except ValueError:
        return jsonify({"error": "days must be a number"}), 400
    entered_only = request.args.get("entered_only", "").lower() in ("1", "true", "yes")
    return jsonify(user_performance(user_id, days=days, entered_only=entered_only))


@app.route("/my/performance/trades", methods=["GET"])
@token_required
def my_trade_performance(user_id):
    """Results of the trades the user took (paper wallet): $ and R, balance curve, breakdowns."""
    from services.user_performance import trade_performance
    try:
        days = max(1, min(int(request.args.get("days", 90)), 365))
    except ValueError:
        return jsonify({"error": "days must be a number"}), 400
    return jsonify(trade_performance(user_id, days=days))


@app.route("/my/reviews/<int:review_id>/candles", methods=["GET"])
@token_required
def my_review_candles(user_id, review_id):
    from services.prediction_history import get_review_candles
    bars = min(int(request.args.get("bars", 48)), 120)
    data = get_review_candles(user_id, review_id, bars=bars)
    if not data:
        return jsonify({"error": "Review not found"}), 404
    return jsonify(data)


@app.route("/notifications", methods=["GET"])
@token_required
def list_user_notifications(user_id):
    from services.notification_service import list_notifications, unread_count
    unread_only = request.args.get("unread") == "1"
    limit = min(int(request.args.get("limit", 30)), 100)
    return jsonify({
        "notifications": list_notifications(user_id, unread_only=unread_only, limit=limit),
        "unread_count": unread_count(user_id),
    })


@app.route("/notifications/<int:notification_id>/read", methods=["PATCH", "POST"])
@token_required
def mark_user_notification_read(user_id, notification_id):
    from services.notification_service import mark_read
    if not mark_read(notification_id, user_id):
        return jsonify({"error": "Notification not found"}), 404
    return jsonify({"message": "Marked as read"})


@app.route("/notifications/read-all", methods=["POST"])
@token_required
def mark_all_user_notifications_read(user_id):
    from services.notification_service import mark_all_read, unread_count
    updated = mark_all_read(user_id)
    return jsonify({"message": f"Marked {updated} as read", "unread_count": unread_count(user_id)})


@app.route("/my/confirmations", methods=["GET"])
@token_required
def list_my_confirmations(user_id):
    from services.confirmation_monitor import list_watches
    from services.telegram_link import get_chat_id
    return jsonify({"watches": list_watches(user_id), "telegram_linked": bool(get_chat_id(user_id))})


@app.route("/my/confirmations/<int:watch_id>/cancel", methods=["POST"])
@token_required
def cancel_my_confirmation(user_id, watch_id):
    from services.confirmation_monitor import cancel_watch
    if not cancel_watch(user_id, watch_id):
        return jsonify({"error": "This setup is not being watched"}), 404
    return jsonify({"message": "Stopped watching"})


@app.route("/my/confirmations/<int:watch_id>", methods=["GET"])
@approved_user_required
def get_confirmation_watch(user_id, watch_id):
    from services.confirmation_monitor import get_watch
    data = get_watch(user_id, watch_id)
    if not data:
        return jsonify({"error": "Confirmation watch not found"}), 404
    return jsonify(data)


@app.route("/my/confirmations/<int:watch_id>/materialize", methods=["POST"])
@approved_user_required
def materialize_confirmation_watch(user_id, watch_id):
    from services.confirmation_monitor import materialize_review
    ok, msg, data = materialize_review(user_id, watch_id)
    if not ok:
        code = 404 if "not found" in msg.lower() else 409 if "not confirmed" in msg.lower() else 400
        return jsonify({"error": msg}), code
    return jsonify({"message": msg, **data})


@app.route("/my/confirmations/<int:watch_id>/analyze", methods=["POST"])
@approved_user_required
def analyze_confirmation_watch(user_id, watch_id):
    if not _user_has_disclosure(user_id):
        return jsonify({
            "error": "You must accept the risk disclosure before running predictions.",
            "code": "disclosure_required",
            "disclaimer": DISCLAIMER,
        }), 403
    from services.confirmation_monitor import analyze_fresh
    ok, msg, data = analyze_fresh(user_id, watch_id)
    if not ok:
        code = 404 if "not found" in msg.lower() else 429 if "quota" in msg.lower() else 400
        return jsonify({"error": msg}), code
    return jsonify({"message": msg, **data})


@app.route("/my/models", methods=["GET"])
@token_required
def my_models(user_id):
    """Every AI model the platform has trained, for the Settings model picker."""
    from services.ml_service import list_models_for_users
    from services.shared_profile import get_preferences
    prefs = get_preferences(user_id)
    return jsonify({
        "groups": list_models_for_users(),
        "model_mode": prefs.get("model_mode", "latest"),
        "model_pins": prefs.get("model_pins") or {},
    })


@app.route("/my/preferences", methods=["GET", "PUT"])
@token_required
def my_preferences(user_id):
    """Strategy, style, timeframe breakdown, confidence level and limits (shared with Telegram)."""
    from engine.strictness import for_confidence
    from services.shared_profile import get_preferences, set_preferences
    if request.method == "PUT":
        try:
            prefs = set_preferences(user_id, request.get_json(silent=True) or {})
        except (TypeError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400
    else:
        prefs = get_preferences(user_id)
    from engine.strictness import floor
    from services.risk_controls import get_control
    strict = for_confidence(prefs["min_confidence"])
    return jsonify({
        "preferences": prefs,
        "strictness": strict.to_dict() if strict else None,
        "limits": {
            "max_risk_pct": get_control("max_risk_pct"),
            "daily_loss_limit_pct": get_control("daily_loss_limit_pct"),
            "max_trades_per_day": int(get_control("max_trades_per_day")),
            "confidence_floor": round(floor() * 100),
        },
    })


@app.route("/my/strictness", methods=["GET"])
@token_required
def my_strictness_preview(user_id):
    """What a confidence level means, for the live slider label."""
    from engine.strictness import floor, for_confidence
    level = for_confidence(request.args.get("confidence", 55))
    return jsonify({"strictness": level.to_dict(), "floor": round(floor() * 100)})


@app.route("/my/reviews/<int:review_id>/entry-check", methods=["GET"])
@approved_user_required
def my_entry_check(user_id, review_id):
    """Before Accept: is it still a good time to enter? (warnings only, never blocks)"""
    from services.entry_timing import check_review
    out = check_review(user_id, review_id)
    if out is None:
        return jsonify({"error": "Signal not found"}), 404
    return jsonify(out)


@app.route("/my/wallet", methods=["GET"])
@approved_user_required
def my_wallet(user_id):
    """Paper wallet: balance, open positions and settled results (stop/target)."""
    from services.paper_wallet import wallet_summary
    return jsonify(wallet_summary(user_id))


@app.route("/my/wallet/<int:prediction_id>/enter", methods=["POST"])
@approved_user_required
def my_wallet_enter(user_id, prediction_id):
    from services.paper_wallet import EntryError, open_position
    try:
        pos, msg = open_position(user_id, prediction_id, request.get_json(silent=True) or None)
    except EntryError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"position": pos, "message": msg}), (200 if pos else 400)


@app.route("/my/reviews/<int:review_id>/entry-plan", methods=["GET"])
@approved_user_required
def my_entry_plan(user_id, review_id):
    """For the "I entered" form: the signal's levels and our lot for the user's balance."""
    from services.paper_wallet import entry_plan
    plan = entry_plan(user_id, review_id)
    if plan is None:
        return jsonify({"error": "Signal not found"}), 404
    return jsonify(plan)


@app.route("/my/trading-profile", methods=["GET", "PUT"])
@token_required
def my_trading_profile(user_id):
    """Wallet balance + risk %, shared with the Telegram bot (/setbalance, /setrisk)."""
    from services.shared_profile import get_trading_profile, set_balance, set_risk_pct
    if request.method == "PUT":
        data = request.get_json(silent=True) or {}
        try:
            if data.get("balance") not in (None, ""):
                set_balance(user_id, float(data["balance"]))
            if data.get("risk_pct") not in (None, ""):
                set_risk_pct(user_id, float(data["risk_pct"]))
        except (TypeError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400
    return jsonify(get_trading_profile(user_id))


def _quota_request_error(exc):
    return jsonify({"error": str(exc)}), getattr(exc, "code", 400)


@app.route("/my/quota-requests", methods=["POST"])
@token_required
@limiter.limit("10 per hour")
def create_quota_request(user_id):
    """Ask an admin for more predictions. Body: {amount, reason?}"""
    from services.quota_requests import QuotaRequestError, create_request
    data = request.get_json(silent=True) or {}
    try:
        row = create_request(user_id, data.get("amount", 10), data.get("reason") or data.get("message"), "web")
    except QuotaRequestError as exc:
        return _quota_request_error(exc)
    return jsonify({"message": "Request sent. You'll be notified when an admin decides.", "request": row}), 201


@app.route("/my/quota-requests", methods=["GET"])
@token_required
def my_quota_requests(user_id):
    from services.quota_requests import MAX_REQUEST_AMOUNT, list_for_user
    from services.user_access import get_user
    user = get_user(user_id)
    return jsonify({
        "requests": list_for_user(user_id),
        "signals_remaining": user.signals_remaining if user else 0,
        "max_amount": MAX_REQUEST_AMOUNT,
    })


@app.route("/my/quota-requests/<int:request_id>/cancel", methods=["POST"])
@token_required
def cancel_quota_request(user_id, request_id):
    from services.quota_requests import QuotaRequestError, cancel_request
    try:
        return jsonify({"request": cancel_request(user_id, request_id)})
    except QuotaRequestError as exc:
        return _quota_request_error(exc)


@app.route("/my/quota-request", methods=["POST"])
@token_required
def request_quota(user_id):
    """Legacy endpoint (notification bell): creates a standard request."""
    from services.quota_requests import QuotaRequestError, create_request
    data = request.get_json(silent=True) or {}
    try:
        create_request(user_id, data.get("amount", 10), data.get("message"), "web")
    except QuotaRequestError as exc:
        return _quota_request_error(exc)
    return jsonify({"message": "Quota request sent to admin."})


@app.route("/")
def index():
    return jsonify({
        "message": "SmartFlow AI API is running.",
        "web_app": "http://127.0.0.1:5173/",
        "admin_panel": f"http://127.0.0.1:{os.getenv('API_PORT', '5000')}/admin/",
        "health": "/healthz",
        "endpoints": {
            "GET /pairs": "List supported currency pairs",
            "GET /data": "List available data files",
            "POST /analyze": "{symbol} -> full SMC/ICT + ML prediction (no trade opened)",
            "POST /predict/<account_id>": "{symbol} -> SSE stream: fetch latest data, retrain, predict, open trade",
        },
    })

def _send_web_signal_to_telegram(user_id: int, result: dict) -> None:
    """Copy a web trade signal (BUY/SELL or WAIT) to the user's linked Telegram chat."""
    from utils.config import WEB_SIGNALS_TO_TELEGRAM
    action = str((result.get("decision") or {}).get("action") or "").upper()
    if not WEB_SIGNALS_TO_TELEGRAM or not (action.startswith(("BUY", "SELL")) or action == "WAIT_FOR_CONFIRMATION"):
        return
    try:
        from services.shared_profile import get_preferences
        if not get_preferences(user_id).get("web_signals_to_telegram", True):
            return
    except Exception:
        pass

    def _send():
        try:
            from services.core_api_client import format_signal_message
            from services.notifier import notify_user
            from utils.compliance import DISCLAIMER
            text = "From your web analysis:\n\n" + format_signal_message(result)
            if action == "WAIT_FOR_CONFIRMATION":
                text += "\n\nWe'll message you here when this setup is ready to enter."
            notify_user(user_id, f"{text}\n\n{DISCLAIMER}")
        except Exception as exc:
            log.warning("Could not copy web signal to Telegram for user %s: %s", user_id, exc)

    threading.Thread(target=_send, name="web-signal-telegram", daemon=True).start()


@app.route("/pairs", methods=["GET"])
def list_pairs():
    """Pair catalog. ?sort=tradeable|alphabetic|majors|spread|volatility|popular"""
    from services.pair_ranking import rank_pairs

    ranked = rank_pairs(get_supported_pairs(), request.args.get("sort", "tradeable"))
    ranked["interval"] = INTERVAL
    return jsonify(ranked)


@app.route("/calculator", methods=["POST"])
@token_required
def position_calculator(user_id):
    """Automated pip / position-size calculator.

    Body: {symbol, entry, stop_loss, take_profit, balance?, risk_pct?}
    Free to call (no prediction quota) so clients can recalculate live.
    """
    data = request.get_json(silent=True) or {}
    try:
        symbol = normalize_symbol(data.get("symbol", ""))
        from engine.risk_calc import pip_calculator
        raw_amount = data.get("risk_amount")
        calc = pip_calculator(
            symbol,
            float(data["entry"]),
            float(data["stop_loss"]),
            float(data["take_profit"]),
            float(data.get("balance", 1000)),
            float(data.get("risk_pct", 1.0)),
            risk_amount=float(raw_amount) if raw_amount not in (None, "") else None,
        )
        return jsonify(calc)
    except (KeyError, TypeError, ValueError) as exc:
        return jsonify({"error": f"Invalid calculator input: {exc}"}), 400

@app.route("/data", methods=["GET"])
@approved_user_required
def list_data_files(user_id):
    try:
        files = [f for f in os.listdir(DATA_FOLDER) if f.endswith(".csv")]
        return jsonify({"available_files": files})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _extract_symbol(data: dict) -> str:
    """Accept {'symbol': 'EURUSD'} or the legacy {'filename': 'EURUSD_60min.csv'}."""
    raw = data.get("symbol") or (data.get("filename") or "").split("_")[0]
    return normalize_symbol(raw)


def _parse_interval(data: dict) -> str:
    raw = data.get("interval")
    if raw is None or raw == "":
        return INTERVAL
    return validate_interval(str(raw))


def _parse_strategy(data: dict) -> str:
    from engine.confluence import normalize_strategy_mode
    raw = data.get("strategy")
    if raw is None or raw == "":
        raw = data.get("strategy_mode")
    try:
        return normalize_strategy_mode(raw)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc


@app.route("/opportunities", methods=["POST"])
@prediction_access_required
@limiter.limit("40 per minute")
def opportunities(user_id):
    """Start (or poll) a background scan of the most tradeable pairs.

    Returns {"status": "running", done, total} while it works and
    {"status": "done", "result": {...}} when finished. Only starting a new scan costs
    1 prediction (refunded if the scan fails); polling and fresh results are free.
    """
    from services.opportunities import job_key, job_status, start_scan_job
    from services.shared_profile import get_trading_profile
    from engine.confluence import normalize_strategy_mode

    from services.shared_profile import get_preferences
    from services.opportunities import scanning_blocked
    blocked = scanning_blocked()
    if blocked:
        return jsonify({"error": blocked}), 503
    data = request.get_json(silent=True) or {}
    prefs = get_preferences(user_id)
    try:
        strategy = normalize_strategy_mode(data.get("strategy") or prefs["strategy"])
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    style = _parse_horizon({"horizon": data.get("horizon") or prefs["trading_style"]})
    min_conf = float(data.get("min_confidence") or prefs["min_confidence"])
    key = job_key(style, strategy, min_conf)
    current = job_status(key)
    if current and (current["status"] in ("running", "done") or data.get("poll")):
        return jsonify(current)
    if data.get("poll"):
        return jsonify({"status": "none"})
    ok, quota_msg = _check_and_decrement_quota(user_id)
    if not ok:
        return jsonify({"error": quota_msg}), 429
    profile = get_trading_profile(user_id)
    state = start_scan_job(style, strategy, balance=profile["balance"], risk_pct=profile["risk_pct"],
                           min_confidence=min_conf, on_failure=lambda: increment_quota(user_id))
    return jsonify({**state, "quota": quota_msg}), 202


@app.route("/analysis/options", methods=["GET"])
def analysis_options_route():
    from engine.trading_style import analysis_options
    return jsonify(analysis_options())


@app.route("/analyze", methods=["POST"])
@prediction_access_required
def analyze(user_id):
    """Full pipeline (fetch latest CSV -> train -> predict) without touching accounts."""
    if not _user_has_disclosure(user_id):
        return jsonify({
            "error": "You must accept the risk disclosure before running predictions.",
            "code": "disclosure_required",
            "disclaimer": DISCLAIMER,
        }), 403

    data = request.get_json(silent=True) or {}
    try:
        symbol = _extract_symbol(data)
        # None -> the pipeline's default multi-timeframe stack (4H/1H/30m)
        interval = _parse_interval(data) if data.get("interval") else None
        from services.shared_profile import analysis_kwargs
        prefs_kw = analysis_kwargs(user_id, {
            "strategy": data.get("strategy") or data.get("strategy_mode"),
            "trading_style": data.get("horizon") or data.get("trading_style"),
            **({"timeframes": data.get("timeframes")} if "timeframes" in data else {}),
            "timeframe_mode": "custom" if data.get("timeframes") else (data.get("timeframe_mode") or None),
            "min_confidence": data.get("min_confidence"),
        })
        strategy = _parse_strategy({"strategy": prefs_kw["strategy_mode"]})
        horizon = _parse_horizon({"horizon": prefs_kw["trading_style"]})
    except ValueError as exc:
        return jsonify({"error": str(exc), "supported_intervals": supported_intervals()}), 400

    ks_ok, ks_msg = _check_kill_switch(symbol)
    if not ks_ok:
        return jsonify({"error": ks_msg, "code": "predictions_disabled"}), 403

    fetch = bool(data.get("fetch", True))
    mtf_flag = data.get("mtf")
    try:
        req_balance = float(data["balance"]) if data.get("balance") not in (None, "") else None
        req_risk = float(data["risk_pct"]) if data.get("risk_pct") not in (None, "") else None
    except (TypeError, ValueError):
        return jsonify({"error": "balance and risk_pct must be numbers"}), 400
    if (req_balance is not None and req_balance <= 0) or (
        req_risk is not None and not 0 < req_risk <= 5
    ):
        return jsonify({"error": "balance must be > 0 and risk_pct between 0 and 5 (percent)"}), 400
    timeframes = prefs_kw["timeframes"] if not interval else None
    min_conf = prefs_kw["min_confidence"]
    try:
        min_conf = float(min_conf) if min_conf not in (None, "") else None
    except (TypeError, ValueError):
        return jsonify({"error": "min_confidence must be a number (percent)"}), 400
    if timeframes is not None:
        from engine.trading_style import custom_ladder
        try:
            custom_ladder(timeframes)
        except (ValueError, AttributeError) as exc:
            return jsonify({"error": str(exc)}), 400

    # Validate everything first: a rejected request never costs quota.
    ok, quota_msg = _check_and_decrement_quota(user_id)
    if not ok:
        return jsonify({"error": quota_msg}), 429
    if req_balance is None or req_risk is None:
        # Fall back to the wallet shared with the Telegram bot (/setbalance, /setrisk)
        from services.shared_profile import get_trading_profile
        profile = get_trading_profile(user_id)
        req_balance = req_balance or profile["balance"]
        req_risk = req_risk or profile["risk_pct"]
    try:
        result = predict_symbol(
            symbol, interval=interval, fetch=fetch, strategy_mode=strategy,
            mtf=bool(mtf_flag) if mtf_flag is not None else None,
            trading_style=horizon,
            balance=req_balance,
            risk_pct=req_risk,
            user_id=user_id,
            timeframes=timeframes,
            min_confidence=min_conf,
        )
        decision = result.get("decision", {})
        from services.prediction_record import record_prediction_from_result
        review = record_prediction_from_result(
            user_id=user_id,
            result=result,
            horizon=horizon,
            source="web",
        )
        result["review_id"] = review.id if review else None
        result["quota"] = quota_msg
        _send_web_signal_to_telegram(user_id, result)
        return jsonify(result)
    except DataUnavailableError as exc:
        increment_quota(user_id)
        return jsonify({"error": f"{exc} This analysis was not counted.",
                        "code": "market_data_unavailable"}), 503
    except Exception as exc:
        increment_quota(user_id)
        log.exception("analyze failed for %s", symbol)
        return jsonify({
            "error": "Internal server error",
            "request_id": getattr(g, "request_id", None),
        }), 500


@app.route("/v1/analyze", methods=["POST"])
@prediction_access_required
def analyze_v1(user_id):
    """Versioned alias of /analyze."""
    return analyze(user_id)


@app.route("/predict/<int:account_id>", methods=["POST"])
@prediction_access_required
def predict_stream(user_id, account_id):
    """SSE stream: pull latest CSV for the pair, retrain its model on it,
    aggregate valid SMC+ICT signals, then record the signal and open a
    risk-sized trade on the account."""
    if not _user_has_disclosure(user_id):
        return jsonify({
            "error": "You must accept the risk disclosure before running predictions.",
            "code": "disclosure_required",
            "disclaimer": DISCLAIMER,
        }), 403

    data = request.get_json(silent=True) or {}
    try:
        symbol = _extract_symbol(data)
        # None -> the pipeline's default multi-timeframe stack (4H/1H/30m)
        interval = _parse_interval(data) if data.get("interval") else None
        strategy = _parse_strategy(data)
        horizon = _parse_horizon(data)
    except ValueError as exc:
        return jsonify({"error": str(exc), "supported_intervals": supported_intervals()}), 400

    ks_ok, ks_msg = _check_kill_switch(symbol)
    if not ks_ok:
        return jsonify({"error": ks_msg, "code": "predictions_disabled"}), 403

    account = get_account_by_id(user_id, account_id)
    if not account:
        return jsonify({"error": "Account not found or unauthorized"}), 404

    balance = account.balance or 1000
    risk_pct = account.base_risk_pct or 0.01

    ok, err = _check_and_decrement_quota(user_id)
    if not ok:
        return jsonify({"error": err}), 429

    mtf_flag = data.get("mtf")

    def event_stream():
        updates: list[str] = []

        def on_progress(stage, message):
            updates.append(f"data: [{stage.upper()}] {message}\n\n")

        try:
            yield f"data: [PREDICT] Starting prediction for {symbol} ({strategy})\n\n"
            result = predict_symbol(
                symbol, interval=interval, strategy_mode=strategy, on_progress=on_progress,
                mtf=bool(mtf_flag) if mtf_flag is not None else None,
                trading_style=horizon,
                balance=balance,
                risk_pct=(float(risk_pct) * 100.0 if float(risk_pct) <= 0.05 else float(risk_pct)),
                user_id=user_id,
                account_id=account_id,
            )
            for u in updates:
                yield u

            decision = result["decision"]
            yield f"data: [RESULT] {json.dumps(result, default=str)}\n\n"

            from engine.confluence import is_trade_action, trade_side_from_action
            trade_side = trade_side_from_action(decision["action"])
            if not is_trade_action(decision["action"]):
                yield f"data: [PREDICT] {symbol}: {decision['action']} — no position opened.\n\n"
                from services.prediction_record import record_prediction_from_result
                record_prediction_from_result(
                    user_id=user_id,
                    result=result,
                    horizon=horizon,
                    source="web",
                )
                return

            db = next(get_db())
            try:
                signal = create_signal(
                    user_id=user_id,
                    symbol=symbol,
                    timeframe=result["interval"],
                    side=trade_side,
                    confidence=decision["confidence"],
                    entry_price=decision["entry"],
                    stop_loss=decision.get("stop_loss"),
                    take_profit=decision.get("take_profit"),
                    db=db,
                )
                from services.prediction_record import record_prediction_from_result
                record_prediction_from_result(
                    user_id=user_id,
                    result=result,
                    horizon=horizon,
                    signal_id=signal.id,
                    source="web",
                )
                from utils.compliance import assert_safe_wording
                msg = assert_safe_wording(
                    f"SmartFlow signal #{signal.id}: {trade_side} {symbol} @ {decision['entry']} "
                    f"(SL {decision.get('stop_loss')}, TP {decision.get('take_profit')})"
                )
                from services.notifier import broadcast_signal
                broadcast_signal(signal, msg)
            finally:
                db.close()

            from utils import config as app_config
            from services.risk import size_trade as _size_trade

            pct = float(risk_pct)
            if pct <= 0.05:
                pct *= 100.0
            sized = _size_trade(
                symbol=symbol,
                entry=decision["entry"],
                stop_loss=decision["stop_loss"],
                take_profit=decision.get("take_profit"),
                balance=balance,
                risk_pct=pct,
                user_id=user_id,
                account_id=account_id,
            )
            result["position_sizing"] = sized
            if sized.get("action") == "NO_TRADE":
                yield (
                    f"data: [RISK] NO_TRADE sizing: {sized.get('reason')} "
                    f"(account balance {balance})\n\n"
                )
                yield f"data: [PREDICT] Prediction process completed.\n\n"
                return

            # Paper/practice default: do not auto-open unless explicitly enabled.
            if not getattr(app_config, "AUTO_OPEN_TRADES", False):
                yield (
                    f"data: [RISK] Auto-open disabled (paper mode). "
                    f"Suggested {sized.get('lots')} lots, risk ${sized.get('risk_$')}, "
                    f"margin ${sized.get('margin_required')}\n\n"
                )
                yield f"data: [PREDICT] Prediction process completed.\n\n"
                return

            lot_size = float(sized.get("lots") or 0.0)
            if lot_size <= 0:
                yield f"data: [RISK] Lot size is zero — trade not opened.\n\n"
                yield f"data: [PREDICT] Prediction process completed.\n\n"
                return

            trade = open_trade(
                user_id=user_id,
                account_id=account_id,
                symbol=symbol,
                side=trade_side,
                entry_price=decision["entry"],
                stop_loss=decision["stop_loss"],
                take_profit=decision["take_profit"],
                lot_size=lot_size,
                confidence=decision["confidence"],
            )
            yield (
                f"data: [TRADE] Opened trade {trade.id}: {decision['action']} {lot_size} lots, "
                f"SL {decision['stop_loss']}, TP {decision['take_profit']} (RR {decision['risk_reward']})\n\n"
            )
            yield f"data: [PREDICT] Prediction process completed.\n\n"

        except DataUnavailableError as exc:
            increment_quota(user_id)
            yield f"data: [ERROR] {exc}\n\n"
        except Exception:
            increment_quota(user_id)
            log.exception("predict stream failed for %s", symbol)
            rid = getattr(g, "request_id", None)
            yield (
                "data: [ERROR] Internal server error"
                + (f" (request_id={rid})" if rid else "")
                + "\n\n"
            )

    return Response(stream_with_context(event_stream()), mimetype="text/event-stream")


# ---------------- ALERTS ----------------
@app.route("/api/alerts/rules", methods=["GET"])
@token_required
def list_alert_rules(user_id):
    from services.alert_scanner import DIRECTIONS, list_rules
    from services.shared_profile import get_preferences
    from services.telegram_link import get_chat_id
    from services.user_access import remaining_quota
    return jsonify({
        "rules": list_rules(user_id),
        "telegram_linked": bool(get_chat_id(user_id)),
        "trading_style": get_preferences(user_id).get("trading_style") or "intraday",
        "signals_remaining": remaining_quota(user_id),
        "directions": list(DIRECTIONS),
    })


@app.route("/api/alerts/rules", methods=["POST"])
@token_required
def create_alert_rule(user_id):
    data = request.get_json(silent=True) or {}
    from services.alert_scanner import RuleError, create_rule
    data.pop("telegram_chat_id", None)  # alerts go to the user's own linked chat
    try:
        row = create_rule(user_id, data)
    except RuleError as exc:
        return jsonify({"error": str(exc)}), 400
    if not row:
        return jsonify({"error": "Failed to create rule"}), 500
    return jsonify({"id": row.id, "message": "Rule created"}), 201


@app.route("/api/alerts/rules/<int:rule_id>", methods=["PATCH"])
@token_required
def update_alert_rule(user_id, rule_id):
    data = request.get_json(silent=True) or {}
    from services.alert_scanner import RuleError, update_rule
    data.pop("telegram_chat_id", None)
    try:
        ok = update_rule(rule_id, user_id, data)
    except RuleError as exc:
        return jsonify({"error": str(exc)}), 400
    if not ok:
        return jsonify({"error": "Rule not found"}), 404
    return jsonify({"message": "Updated"})


@app.route("/api/alerts/rules/<int:rule_id>", methods=["DELETE"])
@token_required
def delete_alert_rule(user_id, rule_id):
    from services.alert_scanner import delete_rule
    if not delete_rule(rule_id, user_id):
        return jsonify({"error": "Rule not found"}), 404
    return jsonify({"message": "Deleted"})


@app.route("/api/entry-watches", methods=["GET"])
@approved_user_required
def entry_watches_list(user_id):
    """Your entry watches, plus your live BUY/SELL signals you can watch."""
    from services.entry_watch import candidates, list_watches
    from services.telegram_link import get_chat_id
    from services.user_access import remaining_quota
    return jsonify({"watches": list_watches(user_id), "candidates": candidates(user_id),
                    "telegram_linked": bool(get_chat_id(user_id)),
                    "signals_remaining": remaining_quota(user_id)})


@app.route("/api/entry-watches", methods=["POST"])
@approved_user_required
@limiter.limit("20 per minute")
def entry_watches_create(user_id):
    """Watch a signal until price reaches its entry zone (uses 1 prediction)."""
    from services.entry_watch import WatchError, create_watch
    from services.user_access import remaining_quota
    try:
        review_id = int((request.get_json(silent=True) or {}).get("review_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "review_id is required"}), 400
    try:
        watch = create_watch(user_id, review_id)
    except WatchError as exc:
        return jsonify({"error": str(exc)}), exc.status
    return jsonify({"watch": watch, "signals_remaining": remaining_quota(user_id)}), 201


@app.route("/api/entry-watches/<int:watch_id>", methods=["DELETE"])
@approved_user_required
def entry_watches_cancel(user_id, watch_id):
    """Stop watching (prediction refunded if it had not fired)."""
    from services.entry_watch import cancel_watch
    from services.user_access import remaining_quota
    out = cancel_watch(user_id, watch_id)
    if out is None:
        return jsonify({"error": "Watch not found"}), 404
    if out is False:
        return jsonify({"error": "This watch already finished"}), 409
    return jsonify({"ok": True, "signals_remaining": remaining_quota(user_id)})


@app.route("/api/alerts/rules/<int:rule_id>/check", methods=["POST"])
@token_required
def check_alert_rule(user_id, rule_id):
    """Analyze the rule's pairs now (one prediction each) and say whether each would alert."""
    from services.alert_scanner import QuotaError, preview_rule
    try:
        out = preview_rule(rule_id, user_id)
    except QuotaError as exc:
        return jsonify({"error": str(exc)}), 429
    if out is None:
        return jsonify({"error": "Rule not found"}), 404
    return jsonify(out)


@app.route("/api/alerts/events", methods=["GET"])
@token_required
def list_alert_events(user_id):
    from services.alert_scanner import list_events
    return jsonify({"events": list_events(user_id)})


@app.route("/api/alerts/telegram/connect", methods=["POST"])
@token_required
def connect_telegram_alerts(user_id):
    from db.models import TelegramLink
    from services.telegram_link import create_link_code
    data = request.get_json(silent=True) or {}
    db = SessionLocal()
    try:
        link = db.query(TelegramLink).filter(TelegramLink.user_id == user_id).first()
        if link:
            return jsonify({"telegram_chat_id": link.chat_id, "linked": True})
    finally:
        db.close()
    code = create_link_code(user_id)
    return jsonify({
        "linked": False,
        "link_code": code,
        "message": "Send this code to the Telegram bot to link your account.",
    })


# ---------------- EXPORTS ----------------
@app.route("/api/exports/predictions", methods=["POST"])
@token_required
def create_predictions_export(user_id):
    data = request.get_json(silent=True) or {}
    from services.export_service import create_export_job
    job = create_export_job(
        user_id=user_id,
        export_type=data.get("format", "CSV"),
        scope=data.get("scope", "predictions"),
    )
    if not job:
        return jsonify({"error": "Export failed"}), 500
    return jsonify({"job_id": job.id, "status": job.status}), 202


@app.route("/api/exports/<int:job_id>/download")
@token_required
def download_export(user_id, job_id):
    token = request.args.get("token", "")
    from services.export_service import get_download_path
    from flask import send_file
    path = get_download_path(job_id, user_id, token)
    if not path:
        return jsonify({"error": "Download unavailable or expired"}), 404
    return send_file(path, as_attachment=True)


@app.route("/api/exports", methods=["GET"])
@token_required
def list_exports(user_id):
    from services.export_service import list_export_jobs
    return jsonify({"jobs": list_export_jobs(user_id=user_id)})


# ---------------- LIVE MARKET ----------------
@app.route("/api/market/live/<pair>", methods=["GET"])
@approved_user_required
def market_live(user_id, pair):
    if not MARKET_STREAMS_ENABLED:
        return jsonify({"error": "Live market streams are disabled."}), 503
    from services.oanda_stream import get_latest_quote
    try:
        sym = _validate_market_pair(pair)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    quote = get_latest_quote(sym)
    return jsonify({"pair": sym, "quote": quote})


@app.route("/api/market/candles/<pair>", methods=["GET"])
@approved_user_required
@limiter.limit("120 per minute")
def market_candles(user_id, pair):
    """Newest candles (with the one still forming) for the live analysis chart.

    ?interval=5min&since=<epoch seconds of the last candle the page has>, or
    ?interval=15min&count=300 for the newest bars when switching timeframe."""
    from services.live_candles import LiveCandlesUnavailable, latest
    try:
        sym = _validate_market_pair(pair)
        interval = str(request.args.get("interval") or "5min")
        since = request.args.get("since", type=int)
        if since and since < time.time() - 60 * 60 * 24 * 60:
            since = None  # far older than the chart window: just send the newest candles
        count = request.args.get("count", type=int)
        return jsonify(latest(sym, interval, since, count))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except LiveCandlesUnavailable as exc:
        log.info("live candles unavailable for %s: %s", pair, exc)
        return jsonify({"error": "Live prices are unavailable right now.",
                        "code": "market_data_unavailable"}), 503
    except Exception:
        log.exception("live candles failed for %s", pair)
        return jsonify({"error": "Live candles unavailable right now."}), 503


def _validate_market_pair(pair: str) -> str:
    sym = normalize_symbol(pair)
    supported = {normalize_symbol(p) for p in get_supported_pairs()}
    if sym not in supported:
        raise ValueError(f"Unsupported currency pair: {sym}")
    return sym


def _websocket_user_id() -> int | None:
    token = None
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header.split(" ", 1)[1].strip()
    token = token or (request.args.get("token") or "").strip()
    if not token:
        return None
    try:
        import jwt  # type: ignore
        from utils.security import SECRET_KEY
        payload = jwt.decode(token, SECRET_KEY, algorithms=["HS256"])
        user_id = payload.get("user_id")
    except Exception:
        return None

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            return None
        status = getattr(user, "status", "active" if user.is_active else "pending")
        if status != "active" or not user.is_active:
            return None
        return int(user.id)
    finally:
        db.close()


@sock.route("/api/market/stream/<pair>")
def market_stream(ws, pair):
    import json as _json
    if not MARKET_STREAMS_ENABLED or not _websocket_user_id():
        ws.send(_json.dumps({"error": "Authentication required"}))
        ws.close()
        return
    try:
        sym = _validate_market_pair(pair)
    except ValueError as exc:
        ws.send(_json.dumps({"error": str(exc)}))
        ws.close()
        return
    from services.oanda_stream import subscribe, unsubscribe

    def on_tick(tick):
        try:
            ws.send(_json.dumps(tick))
        except Exception:
            pass

    try:
        subscribe(sym, on_tick)
    except RuntimeError as exc:
        ws.send(_json.dumps({"error": str(exc)}))
        ws.close()
        return
    try:
        while True:
            ws.receive(timeout=30)
    except Exception:
        pass
    finally:
        unsubscribe(sym, on_tick)


# ---------------- RUN ----------------
if __name__ == "__main__":
    app.run(debug=IS_DEVELOPMENT, use_reloader=False)
