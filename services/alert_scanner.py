"""User alert rules: every 15 minutes, check the user's pairs and message them when a
BUY/SELL signal meets their rule (Telegram on the linked chat, plus the website inbox).

Each pair is analyzed the way the user trades, from Settings: trading style (scalping,
intraday or swing, each with its own timeframe stack), strategy and AI model choice.

Predictions (quota): "Check now" spends one per pair analyzed (refunded if an analysis
fails). The background scan spends one per alert actually sent, and skips users with no
predictions left, so watching pairs without a signal costs nothing.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from db.models import AlertEvent, AlertRule
from db.session import SessionLocal
from engine.pipeline import predict_symbol
from services.notifier import send_message
from utils.logger import get_logger

log = get_logger("services.alert_scanner")

DEDUPE_HOURS = 4
DIRECTIONS = ("BUY_BIAS", "SELL_BIAS")
MAX_PAIRS = 10


class RuleError(ValueError):
    """Invalid alert rule input; the message is safe to show the user."""


def _parse_json(raw: str, default):
    try:
        return json.loads(raw) if raw else default
    except json.JSONDecodeError:
        return default


def _clean(data: dict, *, partial: bool) -> dict:
    """Validate rule fields; returns only the fields that were given (all when not partial)."""
    out: dict = {}
    if "pairs" in data or not partial:
        raw = data.get("pairs") or []
        if isinstance(raw, str):
            raw = raw.split(",")
        pairs = []
        for p in raw:
            p = str(p).strip().upper().replace("/", "")
            if p and p not in pairs:
                if not (3 <= len(p) <= 12 and p.isalnum()):
                    raise RuleError(f"'{p}' is not a valid pair")
                pairs.append(p)
        if not pairs:
            raise RuleError("Add at least one pair")
        if len(pairs) > MAX_PAIRS:
            raise RuleError(f"At most {MAX_PAIRS} pairs per rule")
        out["pairs"] = pairs
    if "allowed_directions" in data or not partial:
        dirs = [str(d) for d in (data.get("allowed_directions") or list(DIRECTIONS))]
        if not dirs or any(d not in DIRECTIONS for d in dirs):
            raise RuleError("Directions must be BUY_BIAS and/or SELL_BIAS")
        out["allowed_directions"] = list(dict.fromkeys(dirs))
    if "min_confidence" in data or not partial:
        try:
            conf = float(data.get("min_confidence", 0.6))
        except (TypeError, ValueError):
            raise RuleError("Minimum confidence must be a number") from None
        if conf > 1:
            conf /= 100.0
        if not 0.3 <= conf <= 0.95:
            raise RuleError("Minimum confidence must be between 30% and 95%")
        out["min_confidence"] = round(conf, 3)
    if "max_alerts_per_day" in data or not partial:
        try:
            cap = int(data.get("max_alerts_per_day", 10))
        except (TypeError, ValueError):
            raise RuleError("Max alerts per day must be a whole number") from None
        if not 1 <= cap <= 50:
            raise RuleError("Max alerts per day must be between 1 and 50")
        out["max_alerts_per_day"] = cap
    if "quiet_hours" in data:
        qh = data.get("quiet_hours")
        if qh:
            try:
                start, end = int(qh.get("start_hour")), int(qh.get("end_hour"))
            except (TypeError, ValueError, AttributeError):
                raise RuleError("Quiet hours need a start and end hour (0-23, UTC)") from None
            if not (0 <= start <= 23 and 0 <= end <= 23) or start == end:
                raise RuleError("Quiet hours need different start and end hours between 0 and 23 (UTC)")
            out["quiet_hours"] = {"start_hour": start, "end_hour": end}
        else:
            out["quiet_hours"] = None
    if "is_active" in data:
        out["is_active"] = bool(data["is_active"])
    return out


def list_rules(user_id: int) -> list[dict]:
    db = SessionLocal()
    try:
        rows = db.query(AlertRule).filter(AlertRule.user_id == user_id).order_by(AlertRule.id.desc()).all()
        since = datetime.utcnow() - timedelta(hours=24)
        stats = {}
        for r in rows:
            q = db.query(AlertEvent).filter(AlertEvent.alert_rule_id == r.id)
            last = q.filter(AlertEvent.status == "SENT").order_by(AlertEvent.sent_at.desc()).first()
            stats[r.id] = (
                q.filter(AlertEvent.status == "SENT", AlertEvent.sent_at >= since).count(),
                last.sent_at if last else None,
            )
        style = _user_style(user_id)
        return [_serialize_rule(r, *stats[r.id]) | {"trading_style": style} for r in rows]
    finally:
        db.close()


def create_rule(user_id: int, data: dict) -> AlertRule | None:
    """Raises RuleError for invalid input; returns None on a database failure."""
    clean = _clean(data, partial=False)
    db = SessionLocal()
    try:
        row = AlertRule(
            user_id=user_id,
            channel="TELEGRAM",
            telegram_chat_id=data.get("telegram_chat_id"),
            pairs_json=json.dumps(clean["pairs"]),
            min_confidence=clean["min_confidence"],
            allowed_directions_json=json.dumps(clean["allowed_directions"]),
            timeframes_json="[]",          # unused: the user's trading style decides
            trading_style=None,
            quiet_hours_json=json.dumps(clean["quiet_hours"]) if clean.get("quiet_hours") else None,
            max_alerts_per_day=clean["max_alerts_per_day"],
            is_active=clean.get("is_active", True),
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return row
    except Exception:
        log.exception("Create alert rule failed")
        db.rollback()
        return None
    finally:
        db.close()


def update_rule(rule_id: int, user_id: int, data: dict) -> bool:
    """Raises RuleError for invalid input; False when the rule is not the user's."""
    clean = _clean(data, partial=True)
    db = SessionLocal()
    try:
        row = db.query(AlertRule).filter(AlertRule.id == rule_id, AlertRule.user_id == user_id).first()
        if not row:
            return False
        for field in ("min_confidence", "max_alerts_per_day", "is_active"):
            if field in clean:
                setattr(row, field, clean[field])
        if "pairs" in clean:
            row.pairs_json = json.dumps(clean["pairs"])
        if "allowed_directions" in clean:
            row.allowed_directions_json = json.dumps(clean["allowed_directions"])
        if "quiet_hours" in clean:
            row.quiet_hours_json = json.dumps(clean["quiet_hours"]) if clean["quiet_hours"] else None
        row.updated_at = datetime.utcnow()
        db.commit()
        return True
    except Exception:
        log.exception("Update alert rule %s failed", rule_id)
        db.rollback()
        return False
    finally:
        db.close()


def delete_rule(rule_id: int, user_id: int) -> bool:
    db = SessionLocal()
    try:
        row = db.query(AlertRule).filter(AlertRule.id == rule_id, AlertRule.user_id == user_id).first()
        if not row:
            return False
        db.query(AlertEvent).filter(AlertEvent.alert_rule_id == row.id).delete(synchronize_session=False)
        db.delete(row)
        db.commit()
        return True
    finally:
        db.close()


def list_events(user_id: int, limit: int = 30) -> list[dict]:
    db = SessionLocal()
    try:
        rows = (
            db.query(AlertEvent)
            .join(AlertRule, AlertRule.id == AlertEvent.alert_rule_id)
            .filter(AlertRule.user_id == user_id)
            .order_by(AlertEvent.sent_at.desc(), AlertEvent.id.desc())
            .limit(limit)
            .all()
        )
        out = []
        for e in rows:
            symbol, action, style = ((e.signal_key or "").split("|") + ["", "", ""])[:3]
            out.append({
                "id": e.id, "rule_id": e.alert_rule_id, "status": e.status,
                "symbol": symbol or None, "action": action or None, "style": style or None,
                "error": e.error_message,
                "sent_at": e.sent_at.isoformat() if e.sent_at else None,
            })
        return out
    finally:
        db.close()


def _serialize_rule(row: AlertRule, sent_today: int = 0, last_sent_at=None) -> dict:
    return {
        "id": row.id,
        "channel": row.channel,
        "pairs": _parse_json(row.pairs_json, []),
        "min_confidence": row.min_confidence,
        "allowed_directions": _parse_json(row.allowed_directions_json, []),
        "quiet_hours": _parse_json(row.quiet_hours_json, None),
        "max_alerts_per_day": row.max_alerts_per_day,
        "is_active": row.is_active,
        "sent_today": sent_today,
        "last_sent_at": last_sent_at.isoformat() if last_sent_at else None,
        "in_quiet_hours": _in_quiet_hours(row),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _in_quiet_hours(rule: AlertRule) -> bool:
    qh = _parse_json(rule.quiet_hours_json, None)
    if not qh:
        return False
    now = datetime.utcnow()
    start_h = int(qh.get("start_hour", 22))
    end_h = int(qh.get("end_hour", 6))
    if start_h <= end_h:
        return start_h <= now.hour < end_h
    return now.hour >= start_h or now.hour < end_h


def _daily_count(rule_id: int) -> int:
    since = datetime.utcnow() - timedelta(hours=24)
    db = SessionLocal()
    try:
        return (
            db.query(AlertEvent)
            .filter(AlertEvent.alert_rule_id == rule_id, AlertEvent.sent_at >= since, AlertEvent.status == "SENT")
            .count()
        )
    finally:
        db.close()


def signal_key(symbol: str, action: str, style: str) -> str:
    return f"{symbol.upper()}|{action}|{style}"[:64]


def _user_style(user_id: int) -> str:
    try:
        from services.shared_profile import get_preferences
        return get_preferences(user_id).get("trading_style") or "intraday"
    except Exception:
        return "intraday"


def _analysis_settings(user_id: int) -> dict:
    """How this user trades (Settings): style, strategy, AI model choice."""
    from services.ml_service import model_choice_for
    from services.shared_profile import get_preferences
    try:
        prefs = get_preferences(user_id)
    except Exception:
        prefs = {}
    style = prefs.get("trading_style") or "intraday"
    return {"style": style, "strategy": prefs.get("strategy") or "both",
            "model": (prefs.get("model_mode") or "latest", json.dumps(prefs.get("model_pins") or {}, sort_keys=True))}


def _analyze(pair: str, user_id: int, cfg: dict) -> dict:
    return predict_symbol(pair, fetch=True, trading_style=cfg["style"], strategy_mode=cfg["strategy"],
                          user_id=user_id)


def _recent_duplicate(rule_id: int, key: str) -> bool:
    since = datetime.utcnow() - timedelta(hours=DEDUPE_HOURS)
    db = SessionLocal()
    try:
        return db.query(AlertEvent.id).filter(
            AlertEvent.alert_rule_id == rule_id,
            AlertEvent.signal_key == key,
            AlertEvent.status == "SENT",
            AlertEvent.sent_at >= since,
        ).first() is not None
    finally:
        db.close()


def _fmt(v):
    return "N/A" if v in (None, "") else v


def _format_alert(result: dict) -> str:
    d = result.get("decision") or {}
    sym = result.get("symbol", "")
    action = d.get("action", "NO_TRADE")
    side = "BUY" if action in ("BUY_BIAS", "BUY") else "SELL" if action in ("SELL_BIAS", "SELL") else action
    conf = float(d.get("confidence") or 0)
    lines = [
        f"\U0001F514 Alert - {sym} {side}",
        f"Confidence: {conf:.0%} | Style: {result.get('trading_style', 'intraday')} | Entry timeframe: {result.get('interval')}",
        f"Entry: {_fmt(d.get('entry'))}",
        f"Stop Loss: {_fmt(d.get('stop_loss') or d.get('invalidation_price'))}",
        f"Take Profit: {_fmt(d.get('take_profit') or d.get('target_liquidity'))}",
    ]
    if d.get("risk_reward"):
        lines.append(f"Risk Reward: {d['risk_reward']}")
    lines.append("Check price before entering; levels move if price has run.")
    return "\n".join(lines)


def _chat_for(rule: AlertRule) -> str | None:
    if rule.telegram_chat_id:
        return rule.telegram_chat_id
    from services.telegram_link import get_chat_id
    return get_chat_id(rule.user_id)


def _record(rule_id: int, key: str, status: str, error: str | None = None) -> None:
    db = SessionLocal()
    try:
        db.add(AlertEvent(alert_rule_id=rule_id, signal_key=key, status=status, error_message=error))
        db.commit()
    finally:
        db.close()


def _deliver(rule: AlertRule, result: dict, key: str) -> bool:
    """Telegram on the linked chat plus a website notification; one SENT/FAILED event."""
    msg = _format_alert(result)
    d = result.get("decision") or {}
    side = "BUY" if d.get("action") in ("BUY_BIAS", "BUY") else "SELL"
    website_ok = False
    try:
        from services.notification_service import create_notification
        website_ok = bool(create_notification(
            rule.user_id, kind="signal_alert",
            title=f"\U0001F514 Alert - {result.get('symbol')} {side}",
            body=msg, link="/predict", meta={"rule_id": rule.id, "signal": key},
        ))
    except Exception as exc:
        log.warning("alert website notification failed for rule %s: %s", rule.id, exc)
    chat = _chat_for(rule)
    telegram_ok = bool(chat) and send_message(chat, msg)
    if telegram_ok or website_ok:
        _record(rule.id, key, "SENT", None if telegram_ok else
                ("Telegram not linked" if not chat else "Telegram delivery failed") + "; shown on the website")
        return True
    _record(rule.id, key, "FAILED", "Telegram not linked" if not chat else "Telegram delivery failed")
    return False


def run_alert_scan() -> int:
    from services.user_access import decrement_quota, remaining_quota

    db = SessionLocal()
    try:
        rules = db.query(AlertRule).filter(AlertRule.is_active.is_(True)).all()
        db.expunge_all()
    finally:
        db.close()

    # One analysis per pair and way of trading per scan, shared by users who trade alike.
    cache: dict[tuple, dict | None] = {}

    def analyze(pair: str, user_id: int, cfg: dict) -> dict | None:
        k = (pair, cfg["style"], cfg["strategy"], cfg["model"])
        if k not in cache:
            try:
                cache[k] = _analyze(pair, user_id, cfg)
            except Exception as exc:
                log.warning("alert scan: %s (%s) failed: %s", pair, cfg["style"], exc)
                cache[k] = None
        return cache[k]

    sent = 0
    for rule in rules:
        if _in_quiet_hours(rule) or remaining_quota(rule.user_id) <= 0:
            continue
        remaining = (rule.max_alerts_per_day or 10) - _daily_count(rule.id)
        if remaining <= 0:
            continue
        cfg = _analysis_settings(rule.user_id)
        directions = _parse_json(rule.allowed_directions_json, list(DIRECTIONS))
        for pair in _parse_json(rule.pairs_json, []):
            if remaining <= 0:
                break
            result = analyze(str(pair).upper(), rule.user_id, cfg)
            if not result:
                continue
            decision = result.get("decision") or {}
            action = decision.get("action", "")
            if action not in directions or float(decision.get("confidence") or 0) < (rule.min_confidence or 0):
                continue
            key = signal_key(str(pair), action, cfg["style"])
            if _recent_duplicate(rule.id, key):
                continue
            ok, _ = decrement_quota(rule.user_id)  # one prediction per alert sent
            if not ok:
                break
            if _deliver(rule, result, key):
                sent += 1
                remaining -= 1
    if sent:
        log.info("Alert scan sent %d message(s)", sent)
    return sent


class QuotaError(Exception):
    """Not enough predictions for Check now; the message is safe to show."""


def preview_rule(rule_id: int, user_id: int) -> dict | None:
    """Analyze each pair of the rule now (one prediction per pair, refunded if an analysis
    fails) and say whether it would alert. Raises QuotaError when predictions run short."""
    from services.user_access import decrement_quota, increment_quota

    db = SessionLocal()
    try:
        rule = db.query(AlertRule).filter(AlertRule.id == rule_id, AlertRule.user_id == user_id).first()
        if rule:
            db.expunge(rule)
    finally:
        db.close()
    if not rule:
        return None
    pairs = _parse_json(rule.pairs_json, [])
    ok, msg = decrement_quota(user_id, len(pairs))
    if not ok:
        raise QuotaError(f"Check now uses one prediction per pair ({len(pairs)}). {msg}")
    cfg = _analysis_settings(user_id)
    directions = _parse_json(rule.allowed_directions_json, list(DIRECTIONS))
    out, failed = [], 0
    for pair in pairs:
        try:
            result = _analyze(pair, user_id, cfg)
        except Exception as exc:
            failed += 1
            out.append({"symbol": pair, "error": f"Analysis failed (prediction refunded): {str(exc)[:160]}"})
            continue
        d = result.get("decision") or {}
        action = d.get("action") or "NO_TRADE"
        conf = float(d.get("confidence") or 0)
        if action not in directions:
            why = "Not a BUY/SELL signal right now" if action not in DIRECTIONS else "Direction not in this rule"
        elif conf < (rule.min_confidence or 0):
            why = f"Confidence {conf:.0%} is below {rule.min_confidence:.0%}"
        elif _recent_duplicate(rule.id, signal_key(pair, action, cfg["style"])):
            why = f"Already alerted in the last {DEDUPE_HOURS}h"
        else:
            why = None
        out.append({
            "symbol": pair, "interval": result.get("interval"), "action": action, "confidence": round(conf, 3),
            "entry": d.get("entry"), "stop_loss": d.get("stop_loss") or d.get("invalidation_price"),
            "take_profit": d.get("take_profit") or d.get("target_liquidity"),
            "would_alert": why is None, "reason": why or "Matches: you'll be alerted on the next scan",
        })
    if failed:
        increment_quota(user_id, failed)
    from services.user_access import remaining_quota
    return {"results": out, "trading_style": cfg["style"], "predictions_used": len(pairs) - failed,
            "signals_remaining": remaining_quota(user_id)}
