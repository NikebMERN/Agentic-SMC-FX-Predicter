"""HTTP client for thin Telegram/CLI consumers of the Flask core API."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from utils.logger import get_logger

log = get_logger("services.core_api_client")


def api_base_url() -> str:
    return (
        os.getenv("CORE_API_BASE_URL")
        or os.getenv("API_PUBLIC_URL")
        or os.getenv("PUBLIC_BASE_URL")
        or "http://127.0.0.1:5000"
    ).rstrip("/")


def _request(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    token: str | None = None,
    timeout: float = 90.0,
) -> dict[str, Any]:
    url = f"{api_base_url()}{path}"
    data = None
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    bot_key = os.getenv("TELEGRAM_API_SERVICE_TOKEN") or os.getenv("INTERNAL_API_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    elif bot_key:
        headers["X-Internal-Token"] = bot_key
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        log.warning("API %s %s failed: %s %s", method, path, exc.code, detail[:200])
        raise
    except Exception as exc:
        log.warning("API %s %s error: %s", method, path, exc)
        raise


def analyze_pair(
    pair: str,
    *,
    strategy: str = "both",
    trading_style: str = "intraday",
    fetch: bool = True,
    token: str | None = None,
    balance: float | None = None,
    risk_pct: float | None = None,
    timeframes: dict | None = None,
    min_confidence: float | None = None,
) -> dict:
    """Prefer HTTP API; fall back to in-process pipeline if API unreachable.

    balance / risk_pct (percent points) size the position for the caller's account.
    """
    payload = {
        "pair": pair,
        "symbol": pair,
        "strategy": strategy,
        "trading_style": trading_style,
        "fetch": fetch,
    }
    if balance:
        payload["balance"] = balance
    if risk_pct:
        payload["risk_pct"] = risk_pct
    if timeframes:
        payload["timeframes"] = timeframes
    if min_confidence is not None:
        payload["min_confidence"] = min_confidence
    try:
        return _request("POST", "/analyze", body=payload, token=token)
    except Exception:
        from engine.pipeline import predict_symbol
        from engine.data import normalize_symbol
        return predict_symbol(
            normalize_symbol(pair),
            fetch=fetch,
            strategy_mode=strategy,
            trading_style=trading_style,
            balance=balance,
            risk_pct=risk_pct,
            timeframes=timeframes,
            min_confidence=min_confidence,
        )


def format_waiting_for(result: dict) -> list[str]:
    """Plain-text 'what we are waiting for' block plus the pending-order plan."""
    wait = result.get("waiting_for") or {}
    if not isinstance(wait, dict) or not wait:
        return []
    lines = [f"WAITING FOR ({wait.get('direction', '')}):"]
    for c in (wait.get("conditions") or [])[:5]:
        detail = f": {c['detail']}" if c.get("detail") else ""
        lines.append(f"  - {c.get('label') or c.get('type')}{detail}")
    for r in (wait.get("other_reasons") or [])[:3]:
        lines.append(f"  - {r}")
    plan = wait.get("limit_plan") or {}
    if plan.get("acceptable"):
        lines.append(
            f"Enter now instead: {plan['order']} @ {plan['entry']} SL {plan['stop_loss']} "
            f"TP {plan['take_profit']} (RR {plan['risk_reward']}, valid ~{plan.get('valid_hours', 4)}h)"
        )
    return lines


def format_signal_message(result: dict) -> str:
    """Telegram-oriented signal formatting with setup/confidence/plan/news."""
    from engine.pipeline import format_result_text

    def as_dict(value) -> dict:
        # Web results carry some of these as plain numbers (e.g. signal_v2.confidence = 0.63).
        return value if isinstance(value, dict) else {}

    base = format_result_text(result, markdown=False)
    pred = as_dict(result.get("prediction"))
    signal = as_dict(result.get("signal_v2")) or pred
    setup = as_dict(signal.get("setup")) or as_dict(pred.get("setup"))
    conf = as_dict(signal.get("confidence")) or as_dict(pred.get("confidenceBreakdown"))
    plan = as_dict(signal.get("plan")) or as_dict(pred.get("plan"))
    news = as_dict(signal.get("news")) or as_dict(pred.get("news"))
    lines = [base, ""]
    decision = as_dict(result.get("decision"))
    strict = as_dict(decision.get("strictness"))
    if strict.get("level"):
        lines.append(f"Rules: {strict['level'].replace('_', ' ')} (min confidence {round(strict.get('min_confidence', 0) * 100)}%)")
    if decision.get("relaxed_rules"):
        lines.append("HIGHER RISK - relaxed by your confidence setting: " + "; ".join(decision["relaxed_rules"]))
    lines.extend(format_waiting_for(result))
    if setup and setup.get("found"):
        lines.append(
            f"Setup: {setup.get('name')} ({setup.get('direction')}) "
            f"q={float(setup.get('quality_score') or 0):.2f} "
            f"shape={float(setup.get('shape_similarity') or 0):.2f}"
        )
    if conf:
        lines.append(
            f"Confidence: {conf.get('score')}/100 [{str(conf.get('tier', '')).upper()}] "
            f"(n={conf.get('sample_size', 0)})"
        )
        if conf.get("history_note"):
            lines.append(f"History: {conf.get('history_note')}")
    if plan:
        lines.append(
            f"Plan: entry={plan.get('entry')} SL={plan.get('sl')} "
            f"TP1={plan.get('tp1')} TP2={plan.get('tp2')} "
            f"lot={plan.get('lot_size')} RR={plan.get('rr')}"
        )
    if news.get("risk") == "not_checked":
        lines.append("Fundamentals unavailable: news NOT checked (no news source configured)")
    elif news.get("unavailable"):
        lines.append("Fundamentals unavailable: news source failed, calendar NOT checked")
    elif news.get("risk") and news.get("risk") != "low":
        lines.append(f"News warning: risk={news.get('risk')} items={len(news.get('items') or [])}")
    sentiment = as_dict(signal.get("sentiment"))
    if sentiment.get("note"):
        lines.append(f"Sentiment: {sentiment['note']}")
    lines.append("Not financial advice — probabilistic signals only.")
    return "\n".join(lines)
