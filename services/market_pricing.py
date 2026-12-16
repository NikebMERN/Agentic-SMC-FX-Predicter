# services/market_pricing.py
"""Live bid/ask snapshots from OANDA pricing (spread, tradeable flag).

One HTTP session is reused (OANDA allows 2 new connections/s, 120 requests/s per IP).
Results are cached briefly so page loads and scans do not hammer the API.
When OANDA is not configured or fails, callers get an empty result and must treat
spread as unknown — never as zero.
"""
from __future__ import annotations

import os
import threading
import time

import requests

from utils.logger import get_logger

log = get_logger("services.market_pricing")

PRICE_TTL_SECONDS = float(os.getenv("PRICING_CACHE_SECONDS", "30"))
INSTRUMENTS_TTL_SECONDS = 24 * 3600
_HOSTS = {
    "practice": "https://api-fxpractice.oanda.com",
    "live": "https://api-fxtrade.oanda.com",
}

_session = requests.Session()
_lock = threading.Lock()
_account_id: str | None = None
_instruments: tuple[float, set[str]] | None = None
_prices: dict[str, tuple[float, dict]] = {}
_last_error: str | None = None


def _config() -> tuple[str | None, str]:
    from utils.config import OANDA_API_KEY, OANDA_ENV
    return OANDA_API_KEY, _HOSTS.get((OANDA_ENV or "practice").lower(), _HOSTS["practice"])


def last_error() -> str | None:
    return _last_error


def _get(path: str, **params) -> dict:
    token, host = _config()
    r = _session.get(
        f"{host}{path}",
        headers={"Authorization": f"Bearer {token}", "Accept-Encoding": "gzip"},
        params=params,
        timeout=10,
    )
    r.raise_for_status()
    return r.json()


def _account() -> str | None:
    global _account_id
    if _account_id:
        return _account_id
    _account_id = os.getenv("OANDA_ACCOUNT_ID") or None
    if not _account_id:
        accounts = _get("/v3/accounts").get("accounts") or []
        _account_id = accounts[0]["id"] if accounts else None
    return _account_id


def _tradeable_instruments(account: str) -> set[str]:
    global _instruments
    now = time.time()
    if _instruments and now - _instruments[0] < INSTRUMENTS_TTL_SECONDS:
        return _instruments[1]
    names = {i["name"] for i in _get(f"/v3/accounts/{account}/instruments").get("instruments", [])}
    _instruments = (now, names)
    return names


_candles_ok: dict[str, tuple[float, bool]] = {}
CANDLES_TTL_SECONDS = 24 * 3600


def _candles_available(symbol: str) -> bool:
    """True when OANDA serves price candles for the symbol (one tiny request, cached a
    day). Only a definite "invalid instrument" answer counts as unavailable."""
    now = time.time()
    hit = _candles_ok.get(symbol)
    if hit and now - hit[0] < CANDLES_TTL_SECONDS:
        return hit[1]
    token, host = _config()
    try:
        r = _session.get(
            f"{host}/v3/instruments/{_instrument(symbol)}/candles",
            headers={"Authorization": f"Bearer {token}"},
            params={"granularity": "H1", "count": 1, "price": "M"},
            timeout=10,
        )
    except Exception:
        return True  # network trouble is not proof the pair is unsupported
    ok = not (r.status_code in (400, 404) and "instrument" in r.text.lower())
    _candles_ok[symbol] = (now, ok)
    return ok


def offered_symbols(symbols: list[str]) -> set[str] | None:
    """The subset of symbols OANDA can supply price data for, or None when that is
    unknown (OANDA not configured or unreachable) so callers do not drop pairs blindly.

    Pairs the account trades are accepted from the instrument list; anything else
    (e.g. XAUUSD on accounts that cannot trade metals, which still have candles) is
    checked with one cached candle request."""
    token, _ = _config()
    if not token:
        return None
    try:
        account = _account()
        offered = _tradeable_instruments(account) if account else set()
    except Exception as exc:
        log.warning("OANDA instrument list unavailable: %s", exc)
        return None
    out = set()
    for s in symbols:
        if _instrument(s) in offered or _candles_available(s.upper()):
            out.add(s.upper())
    return out


def _instrument(symbol: str) -> str:
    s = symbol.upper().replace("/", "").replace("_", "")
    return f"{s[:3]}_{s[3:]}"


def get_live_prices(symbols: list[str]) -> dict[str, dict]:
    """{symbol: {bid, ask, mid, spread_pips, spread_bps, tradeable, time}} for symbols OANDA quotes.

    Symbols OANDA does not offer are simply absent. Returns {} when OANDA is not
    configured or the request fails (see last_error()).
    """
    global _last_error
    token, _ = _config()
    if not token or not symbols:
        return {}
    from engine.risk_calc import pip_size_for

    now = time.time()
    out: dict[str, dict] = {}
    missing: list[str] = []
    with _lock:
        for s in symbols:
            hit = _prices.get(s.upper())
            if hit and now - hit[0] < PRICE_TTL_SECONDS:
                out[s.upper()] = hit[1]
            else:
                missing.append(s.upper())
    if not missing:
        return out
    try:
        account = _account()
        if not account:
            raise RuntimeError("no OANDA account found for this token")
        offered = _tradeable_instruments(account)
        wanted = [_instrument(s) for s in missing if _instrument(s) in offered]
        fetched: dict[str, dict] = {}
        for i in range(0, len(wanted), 50):
            chunk = wanted[i:i + 50]
            data = _get(f"/v3/accounts/{account}/pricing", instruments=",".join(chunk))
            for p in data.get("prices", []):
                bid = float(p["bids"][0]["price"]) if p.get("bids") else None
                ask = float(p["asks"][0]["price"]) if p.get("asks") else None
                if bid is None or ask is None:
                    continue
                sym = p["instrument"].replace("_", "")
                mid = (bid + ask) / 2.0
                fetched[sym] = {
                    "bid": bid,
                    "ask": ask,
                    "mid": mid,
                    "spread_pips": round((ask - bid) / pip_size_for(sym), 2),
                    "spread_bps": round((ask - bid) / mid * 1e4, 3) if mid else None,
                    "tradeable": bool(p.get("tradeable", True)),
                    "time": p.get("time"),
                }
        with _lock:
            for sym, row in fetched.items():
                _prices[sym] = (now, row)
        out.update(fetched)
        _record_spreads(fetched)
        _last_error = None
    except Exception as exc:
        _last_error = f"OANDA pricing unavailable: {exc}"
        log.warning(_last_error)
        try:
            from services.ops_alerts import alert_admins
            alert_admins("feed:oanda_pricing", "Live pricing feed failing", _last_error[:300])
        except Exception:
            pass
    return out


def get_live_spread_pips(symbol: str) -> float | None:
    row = get_live_prices([symbol]).get(symbol.upper())
    return row["spread_pips"] if row else None


# --- spread history (feeds backtest costs) ---------------------------------
SPREAD_LOG_DIR = os.getenv("SPREAD_LOG_DIR") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "spreads",
)
SPREAD_LOG_MIN_INTERVAL = 300  # seconds between samples per symbol
_last_logged: dict[str, float] = {}


def _record_spreads(rows: dict[str, dict]) -> None:
    """Append one (utc_time, spread_pips) sample per symbol at most every 5 minutes."""
    now = time.time()
    try:
        os.makedirs(SPREAD_LOG_DIR, exist_ok=True)
        for sym, row in rows.items():
            if not row.get("tradeable") or row.get("spread_pips") is None:
                continue
            if now - _last_logged.get(sym, 0) < SPREAD_LOG_MIN_INTERVAL:
                continue
            _last_logged[sym] = now
            with open(os.path.join(SPREAD_LOG_DIR, f"{sym}.csv"), "a", encoding="utf-8") as fh:
                fh.write(f"{row.get('time') or now},{row['spread_pips']}\n")
    except OSError as exc:
        log.debug("spread log write failed: %s", exc)


def recorded_spread_pips(symbol: str, min_samples: int = 20) -> dict | None:
    """Median/p90 of recorded live spreads for backtests, or None if too few samples."""
    path = os.path.join(SPREAD_LOG_DIR, f"{symbol.upper()}.csv")
    if not os.path.exists(path):
        return None
    values = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                values.append(float(line.rsplit(",", 1)[1]))
            except (IndexError, ValueError):
                continue
    if len(values) < min_samples:
        return None
    values.sort()
    return {
        "median": values[len(values) // 2],
        "p90": values[int(len(values) * 0.9) - 1],
        "samples": len(values),
    }
