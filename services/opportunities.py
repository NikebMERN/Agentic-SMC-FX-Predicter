# services/opportunities.py
""""Best to trade now": rank tradeable pairs, analyse the top ones, sort by how
soon they can be entered.

Buckets
  enter_now   BUY/SELL signal that passed every gate: enter at market.
  pending     WAIT_FOR_CONFIRMATION with an acceptable limit plan: the user can
              place a pending order now; it only fills if price returns to the zone.
  watch       WAIT without a usable limit plan: alert when it confirms.
  skip        NO_TRADE (reason shown).

The scan never relaxes a gate. It reuses the same predict_symbol pipeline as a
single analysis and caches results briefly so many users can scan cheaply.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from utils.logger import get_logger

log = get_logger("services.opportunities")

SCAN_PAIRS = 8
CACHE_SECONDS = 180
WORKERS = 3
BUCKET_ORDER = {"enter_now": 0, "pending": 1, "watch": 2, "skip": 3, "error": 4}

_cache: dict[tuple, tuple[float, dict]] = {}
_lock = threading.Lock()

# Background scan jobs. A full scan can take longer than an HTTP request may stay
# open (gunicorn timeout), so the API starts a job and the page polls it. State is a
# small JSON file so every gunicorn worker process sees the same job.
JOB_DIR = os.getenv("SCAN_JOB_DIR") or os.path.join(tempfile.gettempdir(), "smc_scan_jobs")
JOB_STALE_SECONDS = 300


def _job_path(key: tuple) -> str:
    os.makedirs(JOB_DIR, exist_ok=True)
    return os.path.join(JOB_DIR, hashlib.sha1(repr(key).encode()).hexdigest() + ".json")


def _write_job(path: str, state: dict) -> None:
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({**state, "updated_at": time.time()}, fh, default=str)
    os.replace(tmp, path)


def job_key(style: str, strategy: str, min_confidence: float | None, limit: int = SCAN_PAIRS) -> tuple:
    from engine.trading_style import normalize_trading_style
    conf = round(float(min_confidence)) if min_confidence is not None else None
    return (normalize_trading_style(style), strategy, limit, conf)


def job_status(key: tuple) -> dict | None:
    """Current job for these settings: running, done (fresh), error, or None."""
    try:
        with open(_job_path(key), encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        return None
    age = time.time() - float(state.get("updated_at") or 0)
    if state.get("status") == "running" and age > JOB_STALE_SECONDS:
        return None  # the worker died mid-scan
    if state.get("status") == "done" and age > CACHE_SECONDS:
        return None  # results too old to act on
    return state


def start_scan_job(style: str, strategy: str, *, balance=None, risk_pct=None,
                   min_confidence: float | None = None, on_failure=None) -> dict:
    key = job_key(style, strategy, min_confidence)
    path = _job_path(key)
    state = {"status": "running", "done": 0, "total": SCAN_PAIRS, "started_at": time.time()}
    _write_job(path, state)

    def progress(done: int, total: int) -> None:
        _write_job(path, {**state, "done": done, "total": total})

    def work() -> None:
        try:
            result = scan(style, strategy, balance=balance, risk_pct=risk_pct,
                          min_confidence=min_confidence, progress=progress)
            _write_job(path, {"status": "done", "result": result})
        except Exception as exc:  # pragma: no cover - logged and refunded
            log.exception("background scan failed")
            _write_job(path, {"status": "error", "error": "Scan failed, quota refunded. Try again shortly."})
            if on_failure:
                try:
                    on_failure()
                except Exception:
                    log.exception("scan refund failed: %s", exc)

    threading.Thread(target=work, name="opportunity-scan", daemon=True).start()
    return state


def _classify(result: dict) -> dict:
    d = result.get("decision") or {}
    action = str(d.get("action") or "NO_TRADE").upper()
    wait = result.get("waiting_for") or {}
    plan = wait.get("limit_plan") or {}
    conf = float(d.get("confidence") or 0)
    row = {
        "symbol": result.get("symbol"),
        "action": action,
        "direction": d.get("direction"),
        "confidence": round(conf, 3),
        "entry": d.get("entry"),
        "stop_loss": d.get("stop_loss"),
        "take_profit": d.get("take_profit"),
        "risk_reward": d.get("risk_reward"),
        "timeframes": (result.get("mtf") or {}).get("timeframes_used"),
        "spread_pips": result.get("live_spread_pips"),
        "setup": ((result.get("signal_v2") or {}).get("setup") or {}).get("name"),
        "reasons": (d.get("reasoning") or [])[:3],
        "blockers": [str(r).replace("VETO: ", "") for r in (d.get("no_trade_reasons") or [])][:3],
    }
    if action.startswith(("BUY", "SELL")):
        row.update(bucket="enter_now", how="Enter at market now", rank=conf)
    elif action == "WAIT_FOR_CONFIRMATION" and plan.get("acceptable"):
        row.update(bucket="pending", how=f"Place a {plan['order']} now", limit_plan=plan,
                   waiting_for=wait.get("summary"), rank=conf * min(plan.get("risk_reward") or 0, 4) / 4)
    elif action == "WAIT_FOR_CONFIRMATION":
        row.update(bucket="watch", how="Wait for confirmation (you'll be alerted)",
                   waiting_for=wait.get("summary"), rank=conf * 0.5)
    else:
        row.update(bucket="skip", how="No trade", rank=0.0)
    return row


def scanning_blocked() -> str | None:
    """Admin kill switch message, or None when scanning is allowed."""
    from utils import settings
    if str(settings.get("predictions_enabled", "true")).strip().lower() in {"0", "false", "no", "off"}:
        return "Predictions are temporarily disabled by the administrator."
    return None


def _disabled_pairs() -> set[str]:
    from utils import settings
    return {p.strip().upper() for p in (settings.get("disabled_pairs", "") or "").split(",") if p.strip()}


def scan(style: str = "intraday", strategy: str = "both", *, balance: float | None = None,
         risk_pct: float | None = None, limit: int = SCAN_PAIRS, fetch: bool = True,
         min_confidence: float | None = None, progress=None) -> dict:
    from engine.trading_style import normalize_trading_style
    from services.pair_ranking import rank_pairs
    from utils.settings import get_supported_pairs

    style = normalize_trading_style(style)
    conf_key = round(float(min_confidence)) if min_confidence is not None else None
    key = (style, strategy, limit, conf_key)
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_SECONDS:
            return {**hit[1], "cached": True}

    blocked = scanning_blocked()
    if blocked:
        return {"market_closed": False, "opportunities": [], "scanned": [], "best": None, "message": blocked,
                "generated_at": datetime.now(timezone.utc).isoformat()}
    disabled = _disabled_pairs()
    ranking = rank_pairs([p for p in get_supported_pairs() if p.upper() not in disabled], "tradeable")
    if ranking.get("market_closed"):
        out = {"market_closed": True, "opportunities": [], "scanned": [],
               "generated_at": datetime.now(timezone.utc).isoformat(),
               "message": "FX market is closed (Fri 17:00 - Sun 17:00 New York). Nothing can be entered now."}
        return out
    details = {r["symbol"]: r for r in ranking.get("details") or []}
    ranked = [p for p in ranking["pairs"] if (details.get(p) or {}).get("score", 0) > 0]
    # Skip pairs the data provider cannot serve (e.g. USDBRL on OANDA): they only burn
    # retries and time. Unknown availability keeps every pair.
    try:
        from services.market_pricing import offered_symbols
        offered = offered_symbols(ranked[: limit * 3])
    except Exception:
        offered = None
    if offered is not None:
        ranked = [p for p in ranked if p.upper() in offered]
    candidates = ranked[:limit]

    from engine.pipeline import predict_symbol

    def run(sym):
        return predict_symbol(sym, fetch=fetch, strategy_mode=strategy, trading_style=style,
                              balance=balance, risk_pct=risk_pct, min_confidence=min_confidence)

    rows = []
    if progress:
        progress(0, len(candidates))
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(run, s): s for s in candidates}
        for fut in as_completed(futures):
            sym = futures[fut]
            if progress:
                progress(len(rows) + 1, len(candidates))
            try:
                row = _classify(fut.result())
                row["tradeability"] = (details.get(sym) or {}).get("score")
                rows.append(row)
            except Exception as exc:
                log.warning("scan failed for %s: %s", sym, exc)
                rows.append({"symbol": sym, "bucket": "error", "how": "Analysis failed", "error": str(exc)[:160], "rank": 0})
    rows.sort(key=lambda r: (BUCKET_ORDER.get(r["bucket"], 9), -float(r.get("rank") or 0)))
    best = next((r for r in rows if r["bucket"] in ("enter_now", "pending")), None)
    out = {
        "market_closed": False,
        "style": style,
        "strategy": strategy,
        "best": best,
        "opportunities": rows,
        "scanned": candidates,
        "open_sessions": ranking.get("open_sessions"),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "message": (
            f"Best now: {best['symbol']} — {best['how']}" if best
            else "Nothing is enterable right now without breaking a rule. Watch list below; you'll be alerted on confirmation."
        ),
    }
    with _lock:
        _cache[key] = (now, out)
    return out
