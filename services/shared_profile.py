# services/shared_profile.py
"""One trading profile per user, shared by the web app and the Telegram bot.

Balance and risk live on the user's default Account row (what the web risk planner
edits), so /setbalance in Telegram and "Save wallet" on the web change the same value.
Stats and history come from the same prediction/outcome tables the web journal uses.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from db.models import Account, PredictionReview, SignalOutcome
from db.session import SessionLocal
from utils.logger import get_logger

log = get_logger("services.shared_profile")

DEFAULT_RISK_PCT = 1.0  # percent


def _default_account(db, user_id: int) -> Account | None:
    accounts = db.query(Account).filter(Account.user_id == user_id).all()
    if not accounts:
        return None
    return next((a for a in accounts if a.is_default), accounts[0])


def _pct(stored: float | None) -> float:
    """Accounts store risk as a fraction (0.01); older rows may hold percent points."""
    if not stored or stored <= 0:
        return DEFAULT_RISK_PCT
    return stored * 100.0 if stored <= 0.05 else float(stored)


def get_trading_profile(user_id: int) -> dict:
    """{"balance", "risk_pct" (percent), "account_id", "has_account"}"""
    db = SessionLocal()
    try:
        acct = _default_account(db, user_id)
        if not acct:
            return {"balance": None, "risk_pct": DEFAULT_RISK_PCT, "account_id": None, "has_account": False}
        return {
            "balance": float(acct.balance) if acct.balance else None,
            "risk_pct": round(_pct(acct.base_risk_pct), 4),
            "account_id": acct.id,
            "has_account": True,
        }
    finally:
        db.close()


def _upsert(user_id: int, *, balance: float | None = None, risk_pct: float | None = None) -> dict:
    db = SessionLocal()
    try:
        acct = _default_account(db, user_id)
        if not acct:
            acct = Account(
                user_id=user_id, name="Main", balance=0.0,
                base_risk_pct=DEFAULT_RISK_PCT / 100.0, leverage=100, is_default=True,
            )
            db.add(acct)
        if balance is not None:
            acct.balance = float(balance)
        if risk_pct is not None:
            acct.base_risk_pct = float(risk_pct) / 100.0
        db.commit()
    finally:
        db.close()
    return get_trading_profile(user_id)


def set_balance(user_id: int, balance: float) -> dict:
    if balance <= 0:
        raise ValueError("Balance must be positive")
    return _upsert(user_id, balance=balance)


def set_risk_pct(user_id: int, risk_pct: float) -> dict:
    from services.risk_controls import get_control
    cap = get_control("max_risk_pct")
    if not 0 < risk_pct <= cap:
        raise ValueError(f"Risk per trade must be between 0.1% and {cap:g}% (platform limit)")
    return _upsert(user_id, risk_pct=risk_pct)


WIN = {"TP_BEFORE_SL", "TP"}
LOSS = {"SL_BEFORE_TP", "SL"}


def user_stats(user_id: int, days: int = 30) -> dict:
    """Signal and outcome counts for the last `days` (same data as the web journal)."""
    cutoff = datetime.utcnow() - timedelta(days=days)
    db = SessionLocal()
    try:
        rows = (
            db.query(PredictionReview, SignalOutcome)
            .outerjoin(SignalOutcome, SignalOutcome.prediction_id == PredictionReview.id)
            .filter(PredictionReview.user_id == user_id, PredictionReview.created_at >= cutoff)
            .all()
        )
    finally:
        db.close()
    total = len(rows)
    trade = [r for r, _ in rows if (r.predicted_action or "").upper().startswith(("BUY", "SELL"))]
    resolved = [(r, o) for r, o in rows if o is not None and not r.is_shadow]
    wins = sum(1 for _, o in resolved if (o.outcome or "").upper() in WIN or
               ((o.outcome or "").upper() == "EXPIRED" and (o.r_multiple or 0) > 0))
    losses = sum(1 for _, o in resolved if (o.outcome or "").upper() in LOSS or
                 ((o.outcome or "").upper() == "EXPIRED" and (o.r_multiple or 0) <= 0))
    decided = wins + losses
    r_values = [o.r_multiple for _, o in resolved if o.r_multiple is not None]
    return {
        "days": days,
        "analyses": total,
        "trade_signals": len(trade),
        "resolved": decided,
        "wins": wins,
        "losses": losses,
        "win_rate": round(wins / decided * 100, 1) if decided else None,
        "avg_r": round(sum(r_values) / len(r_values), 2) if r_values else None,
    }


def user_history(user_id: int, limit: int = 10) -> list[dict]:
    db = SessionLocal()
    try:
        rows = (
            db.query(PredictionReview, SignalOutcome)
            .outerjoin(SignalOutcome, SignalOutcome.prediction_id == PredictionReview.id)
            .filter(PredictionReview.user_id == user_id)
            .order_by(PredictionReview.created_at.desc())
            .limit(limit)
            .all()
        )
        return [
            {
                "id": r.id,
                "symbol": r.symbol,
                "action": r.predicted_action,
                "confidence": r.final_confidence or r.predicted_confidence,
                "entry": r.entry_price,
                "when": r.created_at.isoformat() if r.created_at else None,
                "outcome": o.outcome if o else None,
                "r_multiple": o.r_multiple if o else None,
                "status": r.status,
            }
            for r, o in rows
        ]
    finally:
        db.close()


# --- Preferences (web + Telegram) -------------------------------------------
PREFERENCE_DEFAULTS = {
    "strategy": "both",
    "trading_style": "intraday",
    "timeframe_mode": "auto",          # auto | custom
    "timeframes": None,                # {bias, structure, entry, execution} when custom
    "min_confidence": 55,              # percent; lower = riskier trades, higher = stricter
    "daily_target_pct": 2.0,
    "max_daily_loss_pct": 3.0,
    "pair_sort": "tradeable",
    "web_signals_to_telegram": True,
    "ready_alerts": True,
    # Which AI model scores the user's analyses: "latest" (current champion for each
    # pair/timeframe/style), "rules" (rule engine only) or "pinned" (model_pins below).
    "model_mode": "latest",
    "model_pins": {},                  # {"EURUSD|5min|intraday": model_version_id}
}

MODEL_MODES = ("latest", "rules", "pinned")


def _validate_preferences(raw: dict) -> dict:
    from engine.strictness import floor
    from engine.trading_style import normalize_breakdown, normalize_trading_style
    from services.pair_ranking import SORT_METHODS

    out: dict = {}
    if "strategy" in raw:
        v = str(raw["strategy"]).lower()
        if v not in ("both", "smc", "ict"):
            raise ValueError("Strategy must be SMC + ICT, SMC only or ICT only")
        out["strategy"] = v
    if "trading_style" in raw:
        out["trading_style"] = normalize_trading_style(raw["trading_style"])
    if "timeframe_mode" in raw:
        v = str(raw["timeframe_mode"]).lower()
        if v not in ("auto", "custom"):
            raise ValueError("Timeframe mode must be auto or custom")
        out["timeframe_mode"] = v
    if "timeframes" in raw:
        tfs = raw["timeframes"]
        if tfs:
            out["timeframes"] = normalize_breakdown(tfs)  # ValueError with a readable message
        else:
            out["timeframes"] = None
    if "min_confidence" in raw:
        v = float(raw["min_confidence"])
        lo = round(floor() * 100)
        if not lo <= v <= 90:
            raise ValueError(f"Minimum confidence must be between {lo}% and 90%")
        out["min_confidence"] = round(v)
    if "daily_target_pct" in raw:
        v = float(raw["daily_target_pct"])
        if not 0.1 <= v <= 20:
            raise ValueError("Daily profit target must be between 0.1% and 20%")
        out["daily_target_pct"] = v
    if "max_daily_loss_pct" in raw:
        from services.risk_controls import get_control
        cap = float(get_control("daily_loss_limit_pct"))
        v = float(raw["max_daily_loss_pct"])
        if not 0.5 <= v <= cap:
            raise ValueError(f"Max daily loss must be between 0.5% and {cap:g}% (platform limit)")
        out["max_daily_loss_pct"] = v
    if "pair_sort" in raw:
        if raw["pair_sort"] not in SORT_METHODS:
            raise ValueError("Unknown pair sort")
        out["pair_sort"] = raw["pair_sort"]
    for key in ("web_signals_to_telegram", "ready_alerts"):
        if key in raw:
            out[key] = bool(raw[key])
    if "model_mode" in raw:
        if raw["model_mode"] not in MODEL_MODES:
            raise ValueError("Model must be latest, rules or pinned")
        out["model_mode"] = raw["model_mode"]
    if "model_pins" in raw:
        out["model_pins"] = _validate_model_pins(raw["model_pins"])
    return out


def _validate_model_pins(raw) -> dict:
    """{group key: version id}; every id must be a trained model of that pair/timeframe/style."""
    from db.models import ModelVersion
    if not isinstance(raw, dict):
        raise ValueError("model_pins must be an object")
    if len(raw) > 200:
        raise ValueError("Too many model choices")
    pins = {}
    for key, vid in raw.items():
        if vid in (None, "", "latest"):
            continue
        try:
            vid = int(vid)
        except (TypeError, ValueError):
            raise ValueError("Model choice must be a model id") from None
        pins[str(key)] = vid
    if pins:
        db = SessionLocal()
        try:
            rows = {r.id: r for r in db.query(ModelVersion).filter(ModelVersion.id.in_(list(pins.values()))).all()}
        finally:
            db.close()
        for key, vid in pins.items():
            row = rows.get(vid)
            if not row or f"{row.symbol}|{row.interval}|{row.trading_style}" != key:
                raise ValueError(f"Model #{vid} is not a model for {key.replace('|', ' ')}")
    return pins


def get_preferences(user_id: int) -> dict:
    import json
    from db.models import UserPreference
    db = SessionLocal()
    try:
        row = db.query(UserPreference).filter(UserPreference.user_id == user_id).first()
        stored = json.loads(row.data) if row and row.data else {}
    except (ValueError, TypeError):
        stored = {}
    finally:
        db.close()
    prefs = {**PREFERENCE_DEFAULTS, **{k: v for k, v in stored.items() if k in PREFERENCE_DEFAULTS}}
    if prefs["timeframe_mode"] == "custom" and not prefs.get("timeframes"):
        prefs["timeframe_mode"] = "auto"
    return prefs


def set_preferences(user_id: int, raw: dict) -> dict:
    """Validate and merge. Raises ValueError with a user-readable message."""
    import json
    from db.models import UserPreference
    clean = _validate_preferences(raw or {})
    merged = {**get_preferences(user_id), **clean}
    if merged.get("timeframe_mode") == "custom" and not merged.get("timeframes"):
        raise ValueError("Choose the four timeframes for a custom breakdown")
    db = SessionLocal()
    try:
        row = db.query(UserPreference).filter(UserPreference.user_id == user_id).first()
        if not row:
            row = UserPreference(user_id=user_id, data="{}")
            db.add(row)
        row.data = json.dumps(merged)
        db.commit()
    finally:
        db.close()
    return merged


def analysis_kwargs(user_id: int, overrides: dict | None = None) -> dict:
    """predict_symbol kwargs from saved preferences, with optional per-request overrides."""
    prefs = get_preferences(user_id)
    o = overrides or {}
    mode = o.get("timeframe_mode") or prefs["timeframe_mode"]
    tfs = o.get("timeframes") if "timeframes" in o else prefs.get("timeframes")
    return {
        "strategy_mode": o.get("strategy") or prefs["strategy"],
        "trading_style": o.get("trading_style") or prefs["trading_style"],
        "timeframes": tfs if mode == "custom" and tfs else None,
        "min_confidence": o.get("min_confidence") if o.get("min_confidence") not in (None, "") else prefs["min_confidence"],
    }
