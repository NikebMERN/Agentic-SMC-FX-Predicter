# engine/data.py
"""Market data acquisition.

One entry point per symbol: get_data(symbol) fetches the freshest OHLC
series from the provider, persists it as the pair's CSV, and falls back
to the cached CSV whenever the provider is unavailable (rate limit,
network, missing API key). No global state and no config rewriting —
the symbol is a parameter.

Providers (DATA_PROVIDER env: auto | oanda | alphavantage):
  - OANDA v20 (preferred): real broker mid-price candles, up to 5000 per
    request, generous rate limits; needs OANDA_API_KEY (a free practice
    account token works). Timestamps arrive in UTC and are normalised to
    DATA_TZ (New York — the ICT kill-zone clock) so all data sources and
    the existing CSV cache share one clock.
  - Alpha Vantage (fallback): already ships US/Eastern timestamps.
  - Cached CSV (last resort): whatever was fetched previously.
"""
import glob
import os
import sys
import time
import threading

import numpy as np
import pandas as pd
import requests

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from utils.config import (
    ALPHA_VANTAGE_API_KEY,
    DATA_PROVIDER,
    DATA_TZ,
    FETCH_COOLDOWN_MINUTES,
    INTERVAL,
    OANDA_API_KEY,
    OANDA_ENV,
)
from services import feed_guard
from utils.logger import get_logger

log = get_logger("engine.data")

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DATA_DIR = os.path.join(PROJECT_ROOT, "data")
BASE_URL = "https://www.alphavantage.co/query"
REQUEST_TIMEOUT = 30
PROVIDER_RETRIES = int(os.getenv("DATA_PROVIDER_RETRIES", "3"))
_diagnostics = threading.local()
_provider_health: dict[str, dict] = {}
_health_lock = threading.Lock()

OANDA_HOSTS = {
    "practice": "https://api-fxpractice.oanda.com",
    "live": "https://api-fxtrade.oanda.com",
}
OANDA_GRANULARITY = {
    "1min": "M1",
    "5min": "M5",
    "15min": "M15",
    "30min": "M30",
    "60min": "H1",
    "240min": "H4",
    "daily": "D",
    "day": "D",
}

# LTF -> HTF mapping for bias context (intraday: M5→M15, M1→M5)
HTF_INTERVAL_MAP = {
    "1min": "5min",
    "5min": "15min",
    "15min": "60min",
    "30min": "60min",
    "60min": "240min",
    "240min": "daily",
    "daily": "daily",
    "day": "daily",
}


def htf_interval(interval: str) -> str | None:
    """Return the higher timeframe for bias context, or None."""
    key = validate_interval(interval) if interval else INTERVAL
    return HTF_INTERVAL_MAP.get(key)
OANDA_CANDLE_COUNT = 2000  # engine analyses 1500 bars + label horizon

COLUMN_MAP = {
    "1. open": "Open",
    "2. high": "High",
    "3. low": "Low",
    "4. close": "Close",
    "5. volume": "Volume",
}


class DataUnavailableError(Exception):
    """Raised when neither the provider nor the local cache has data."""


def get_last_data_diagnostics() -> dict:
    return getattr(_diagnostics, "value", {}).copy()


def provider_health() -> dict:
    with _health_lock:
        return {name: state.copy() for name, state in _provider_health.items()}


def _record_provider(provider: str, ok: bool, detail: str, alert: bool = True) -> None:
    with _health_lock:
        state = _provider_health.setdefault(
            provider, {"successes": 0, "failures": 0, "consecutive_failures": 0}
        )
        state["successes" if ok else "failures"] += 1
        state["consecutive_failures"] = 0 if ok else state["consecutive_failures"] + 1
        state["healthy"] = ok
        state["last_detail"] = detail
        state["last_checked_at"] = pd.Timestamp.utcnow().isoformat()
        consecutive = state["consecutive_failures"]
    if not ok and alert:
        try:
            from services.ops_alerts import feed_failure
            feed_failure(provider, consecutive, detail)
        except Exception as exc:
            log.debug("feed alert skipped: %s", exc)


def _validate_provider_frame(df: pd.DataFrame, interval: str) -> list[str]:
    required = {"Open", "High", "Low", "Close", "Volume"}
    if df.empty or not required.issubset(df.columns):
        raise LookupError("provider returned an empty or malformed candle set")
    if df.index.has_duplicates:
        raise LookupError("provider returned duplicate candle timestamps")
    if not df.index.is_monotonic_increasing:
        raise LookupError("provider returned unsorted candles")
    if not isinstance(df.index, pd.DatetimeIndex) or df.index.isna().any():
        raise LookupError("provider returned invalid candle timestamps")
    numeric = df[["Open", "High", "Low", "Close"]]
    values = numeric.to_numpy(dtype=float)
    if not np.isfinite(values).all() or (values <= 0).any():
        raise LookupError("provider returned missing or non-positive OHLC prices")
    if (df["High"] < df[["Open", "Close", "Low"]].max(axis=1)).any():
        raise LookupError("provider returned invalid candle highs")
    if (df["Low"] > df[["Open", "Close", "High"]].min(axis=1)).any():
        raise LookupError("provider returned invalid candle lows")
    minutes = {"1min": 1, "5min": 5, "15min": 15, "30min": 30, "60min": 60, "240min": 240}
    warnings = []
    expected = minutes.get(interval)
    if expected and len(df) > 2:
        gaps = df.index.to_series().diff().dt.total_seconds().div(60)
        missing = int((gaps > expected * 3).sum())
        if missing:
            warnings.append(f"{missing} significant candle gap(s) detected")
    returns = df["Close"].pct_change().abs().dropna()
    if len(returns) >= 20:
        median = float(returns.median())
        mad = float((returns - median).abs().median())
        threshold = max(0.05, median + 12 * max(mad, 1e-9))
        abnormal = int((returns > threshold).sum())
        if abnormal:
            warnings.append(f"{abnormal} abnormal price movement(s) detected")
    return warnings


RESAMPLE_FALLBACKS = {
    "15min": (("5min", "15min"), ("1min", "15min")),
    "30min": (("15min", "30min"), ("5min", "30min")),
    "60min": (("30min", "60min"), ("15min", "60min")),
    "240min": (("60min", "240min"),),
    "daily": (("240min", "1D"), ("60min", "1D")),
    "day": (("240min", "1D"), ("60min", "1D")),
}

# When only a coarser cache exists (common in tests / cache-only), reuse it as a
# stand-in for finer intraday frames rather than failing the whole stack.
COARSE_CACHE_FALLBACKS = {
    "1min": ("5min", "15min", "30min", "60min"),
    "5min": ("15min", "30min", "60min"),
    "15min": ("30min", "60min"),
    "30min": ("60min",),
}


def _resample_cached(symbol: str, interval: str) -> tuple[pd.DataFrame, str] | None:
    for source_interval, rule in RESAMPLE_FALLBACKS.get(interval, ()):
        source = load_cached(symbol, source_interval)
        if source is None or source.empty:
            continue
        frame = source.resample(rule).agg({
            "Open": "first", "High": "max", "Low": "min",
            "Close": "last", "Volume": "sum",
        }).dropna(subset=["Open", "High", "Low", "Close"])
        if len(frame) >= 20:
            return frame, source_interval
    return None


def csv_path(symbol: str, interval: str = INTERVAL) -> str:
    return os.path.join(DATA_DIR, f"{symbol.upper()}_{interval}.csv")


def supported_intervals() -> list[str]:
    return list(OANDA_GRANULARITY.keys())


def validate_interval(interval: str) -> str:
    """Return normalised interval or raise ValueError."""
    key = (interval or "").strip().lower()
    if key not in OANDA_GRANULARITY:
        raise ValueError(
            f"Invalid interval {interval!r} (supported: {', '.join(supported_intervals())})"
        )
    return key


def normalize_symbol(symbol: str) -> str:
    """Validate and normalise a pair like 'eur/usd' or 'EUR_USD' -> 'EURUSD'."""
    symbol = (symbol or "").strip().upper().replace("/", "").replace("_", "")
    if len(symbol) != 6 or not symbol.isalpha():
        raise ValueError(f"Invalid currency pair: {symbol!r} (expected e.g. EURUSD)")
    return symbol


def utc_to_data_clock(dt) -> pd.Timestamp:
    """A UTC datetime (naive = UTC, as stored in the database) on the candle clock:
    naive DATA_TZ, the convention every candle frame and CSV cache uses."""
    t = pd.Timestamp(dt)
    if t.tzinfo is None:
        t = t.tz_localize("UTC")
    return t.tz_convert(DATA_TZ).tz_localize(None)


def to_oanda_instrument(symbol: str) -> str:
    """EURUSD -> EUR_USD for OANDA API."""
    s = normalize_symbol(symbol)
    return f"{s[:3]}_{s[3:]}"


def to_display_pair(symbol: str) -> str:
    """EURUSD -> EUR/USD for UI."""
    s = normalize_symbol(symbol)
    return f"{s[:3]}/{s[3:]}"


def from_oanda_instrument(instrument: str) -> str:
    """EUR_USD -> EURUSD."""
    return normalize_symbol(instrument)


def _frame_from_series(series: dict) -> pd.DataFrame:
    df = pd.DataFrame.from_dict(series, orient="index")
    df = df.rename(columns=COLUMN_MAP)
    if "Volume" not in df.columns:  # FX endpoints carry no volume
        df["Volume"] = 0.0
    df.index = pd.to_datetime(df.index)
    df.index.name = "Timestamp"
    df = df[["Open", "High", "Low", "Close", "Volume"]].astype(float)
    return df.sort_index()


def _frame_from_oanda(candles: list[dict]) -> pd.DataFrame:
    """OANDA candles -> OHLC frame on the DATA_TZ clock.

    Only completed candles are kept — the still-forming one has no real
    close and would poison close-confirmed structure detection.
    """
    rows, times = [], []
    for c in candles:
        if not c.get("complete", False):
            continue
        mid = c["mid"]
        rows.append({
            "Open": float(mid["o"]),
            "High": float(mid["h"]),
            "Low": float(mid["l"]),
            "Close": float(mid["c"]),
            "Volume": float(c.get("volume", 0)),
        })
        times.append(c["time"])
    if not rows:
        return pd.DataFrame(
            columns=["Open", "High", "Low", "Close", "Volume"],
            index=pd.DatetimeIndex([], name="Timestamp"),
        )
    idx = (
        pd.to_datetime(times, utc=True)
        .tz_convert(DATA_TZ)
        .tz_localize(None)  # naive, same convention as the CSV cache
    )
    df = pd.DataFrame(rows, index=pd.Index(idx, name="Timestamp"))
    return df.sort_index()


def _fetch_oanda(symbol: str, interval: str) -> pd.DataFrame:
    granularity = OANDA_GRANULARITY.get(interval)
    if not granularity:
        raise LookupError(
            f"OANDA has no granularity for interval {interval!r} "
            f"(supported: {', '.join(OANDA_GRANULARITY)})"
        )
    host = OANDA_HOSTS.get(OANDA_ENV, OANDA_HOSTS["practice"])
    instrument = to_oanda_instrument(symbol)
    resp = requests.get(
        f"{host}/v3/instruments/{instrument}/candles",
        params={"granularity": granularity, "count": OANDA_CANDLE_COUNT, "price": "M"},
        headers={"Authorization": f"Bearer {OANDA_API_KEY}"},
        timeout=REQUEST_TIMEOUT,
    )
    if resp.status_code == 401:
        raise feed_guard.oanda_key_rejected()
    if resp.status_code != 200:
        raise LookupError(f"OANDA HTTP {resp.status_code}: {resp.text[:200]}")
    return _frame_from_oanda(resp.json().get("candles", []))


def _alpha_vantage_error(payload: dict) -> Exception:
    """Why Alpha Vantage sent no candles. Plan and daily-limit answers pause it, since
    every further request gets the same answer."""
    info = payload.get("Information") or payload.get("Note") or ""
    # Some of these answers repeat the API key, and this text reaches logs and alerts.
    text = str(info or payload.get("Error Message") or list(payload.keys()))
    if ALPHA_VANTAGE_API_KEY:
        text = text.replace(ALPHA_VANTAGE_API_KEY, "***")
    if not info:
        return LookupError(text)
    seconds = (feed_guard.PLAN_RETRY_SECONDS if "premium endpoint" in text.lower()
               else feed_guard.AUTH_RETRY_SECONDS)
    feed_guard.block("alphavantage", text[:200], seconds)
    return feed_guard.ProviderBlocked(text[:200])


def _fetch_fx_intraday(symbol: str, interval: str) -> pd.DataFrame:
    params = {
        "function": "FX_INTRADAY",
        "from_symbol": symbol[:3],
        "to_symbol": symbol[3:],
        "interval": interval,
        "outputsize": "full",
        "apikey": ALPHA_VANTAGE_API_KEY,
    }
    resp = requests.get(BASE_URL, params=params, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    payload = resp.json()
    key = f"Time Series FX ({interval})"
    if key not in payload:
        raise _alpha_vantage_error(payload)
    return _frame_from_series(payload[key])


def _fetch_ts_intraday(symbol: str, interval: str) -> pd.DataFrame:
    params = {
        "function": "TIME_SERIES_INTRADAY",
        "symbol": symbol,
        "interval": interval,
        "outputsize": "full",
        "apikey": ALPHA_VANTAGE_API_KEY,
    }
    resp = requests.get(BASE_URL, params=params, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    payload = resp.json()
    key = f"Time Series ({interval})"
    if key not in payload:
        raise _alpha_vantage_error(payload)
    return _frame_from_series(payload[key])


def load_cached(symbol: str, interval: str = INTERVAL) -> pd.DataFrame | None:
    """Load the most recent cached CSV for a pair, searching known layouts."""
    symbol = normalize_symbol(symbol)
    candidates = [
        csv_path(symbol, interval),
        os.path.join(DATA_DIR, "1H_DATA_MAJOR_CURRENCIES", f"{symbol}_{interval}.csv"),
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                df = load_ohlc_csv(path)
                if not df.empty:
                    log.info("Loaded cached data for %s from %s (%d candles)", symbol, path, len(df))
                    return df
            except Exception as exc:
                log.warning("Cached file %s unreadable: %s", path, exc)
    return None


def load_ohlc_csv(path: str) -> pd.DataFrame:
    """Read a CSV in any of the historical formats used by this project."""
    df = pd.read_csv(path)
    df = df.rename(columns={"Unnamed: 0": "Timestamp", **COLUMN_MAP})
    if "Timestamp" not in df.columns:
        df = df.rename(columns={df.columns[0]: "Timestamp"})
    df["Timestamp"] = pd.to_datetime(df["Timestamp"])
    df = df.set_index("Timestamp").sort_index()
    if "Volume" not in df.columns:
        df["Volume"] = 0.0
    for col in ["Open", "High", "Low", "Close", "Volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Open", "High", "Low", "Close"])
    return df


def _provider_chain() -> list[tuple[str, callable]]:
    """(label, fetcher) pairs to try, in order, per DATA_PROVIDER config."""
    chain: list[tuple[str, callable]] = []
    if DATA_PROVIDER in ("auto", "oanda") and OANDA_API_KEY:
        chain.append(("oanda", _fetch_oanda))
    if DATA_PROVIDER in ("auto", "alphavantage") and ALPHA_VANTAGE_API_KEY:
        chain.append(("alphavantage", _fetch_fx_intraday))
        chain.append(("alphavantage", _fetch_ts_intraday))
    return chain


def active_provider() -> str:
    """The provider that will serve the next live fetch ('none' if unset)."""
    chain = _provider_chain()
    return chain[0][0] if chain else "none"


def drop_incomplete_last_bar(df: pd.DataFrame, interval: str | None = None) -> pd.DataFrame:
    """Drop a still-forming last candle so MTF/LTF never leaks partial HTF bars.

    Controlled by DataQualityThresholds.use_only_completed_candles (default True).
    Heuristic: if the last bar's open is newer than ~90% of one bar period from now,
    treat it as incomplete and drop it.
    """
    if df is None or df.empty or len(df) < 3:
        return df
    use_completed = True
    try:
        from schemas.threshold_schema import DataQualityThresholds
        use_completed = bool(DataQualityThresholds().use_only_completed_candles)
    except Exception:
        use_completed = True
    if not use_completed:
        return df
    try:
        from datetime import datetime, timezone
        last = df.index[-1]
        now = pd.Timestamp.now(tz=timezone.utc)
        if getattr(last, "tzinfo", None) is None:
            last_utc = pd.Timestamp(last).tz_localize(
                DATA_TZ, ambiguous=False, nonexistent="shift_forward"
            ).tz_convert("UTC")
        else:
            last_utc = pd.Timestamp(last).tz_convert("UTC")
        deltas = df.index.to_series().diff().dropna()
        if deltas.empty:
            return df
        bar_seconds = float(deltas.median().total_seconds())
        age = (now - last_utc).total_seconds()
        # If last bar started less than 90% of a bar ago, it is still forming
        if age < bar_seconds * 0.9:
            return df.iloc[:-1].copy()
    except Exception:
        return df
    return df


def get_data(symbol: str, interval: str = INTERVAL, fetch: bool = True) -> tuple[pd.DataFrame, str]:
    """Return (ohlc_frame, source) for a pair.

    source is the provider name ('oanda' / 'alphavantage') when freshly
    fetched, 'cache' when served from disk. Fetch failures fall back to
    the next provider, then cache, so a rate-limited provider never
    takes the product down.
    """
    symbol = normalize_symbol(symbol)
    interval = validate_interval(interval)
    os.makedirs(DATA_DIR, exist_ok=True)
    diagnostics = {"symbol": symbol, "interval": interval, "attempts": [], "fallback_used": False}
    _diagnostics.value = diagnostics

    # Cooldown: a CSV refreshed moments ago is as good as live and the
    # provider quota (free tier: ~25 requests/day) is precious.
    if fetch and FETCH_COOLDOWN_MINUTES > 0:
        path = csv_path(symbol, interval)
        if os.path.exists(path):
            age_min = (time.time() - os.path.getmtime(path)) / 60
            if age_min < FETCH_COOLDOWN_MINUTES:
                log.info(
                    "%s CSV is %.1f min old (< %d min cooldown) — serving cache",
                    symbol, age_min, FETCH_COOLDOWN_MINUTES,
                )
                fetch = False

    if fetch:
        chain = _provider_chain()
        if not chain:
            log.warning(
                "No data provider configured (set OANDA_API_KEY or "
                "ALPHA_VANTAGE_API_KEY) — using cached data for %s", symbol,
            )
        for provider, fetcher in chain:
            for attempt in range(1, PROVIDER_RETRIES + 1):
                paused = feed_guard.blocked_reason(provider)
                if paused:
                    diagnostics["attempts"].append({"provider": provider, "ok": False, "detail": paused})
                    break
                try:
                    df = fetcher(symbol, interval)
                    feed_guard.clear(provider)
                    if len(df) < 50:
                        raise LookupError(f"provider returned only {len(df)} candles")
                    warnings = _validate_provider_frame(df, interval)
                    df.to_csv(csv_path(symbol, interval))
                    detail = f"{len(df)} candles" + (f"; {'; '.join(warnings)}" if warnings else "")
                    diagnostics["attempts"].append({"provider": provider, "ok": True, "detail": detail})
                    diagnostics["provider"] = provider
                    diagnostics["warnings"] = warnings
                    _record_provider(provider, True, detail)
                    log.info("Fetched %d candles for %s @ %s via %s", len(df), symbol, interval, provider)
                    return drop_incomplete_last_bar(df, interval), provider
                except feed_guard.ProviderBlocked as exc:
                    diagnostics["attempts"].append({"provider": provider, "ok": False, "detail": str(exc)})
                    # The OANDA alert is sent already; a backup that cannot serve is only
                    # worth an alert when it is the main provider.
                    _record_provider(provider, False, str(exc), alert=chain[0][0] == provider != "oanda")
                    break
                except Exception as exc:
                    detail = f"{fetcher.__name__} attempt {attempt}/{PROVIDER_RETRIES}: {exc}"
                    diagnostics["attempts"].append({"provider": provider, "ok": False, "detail": detail})
                    _record_provider(provider, False, detail)
                    log.warning("%s failed for %s: %s", provider, symbol, detail)
                    if attempt < PROVIDER_RETRIES:
                        time.sleep(0.25 * (2 ** (attempt - 1)))

    cached = load_cached(symbol, interval)
    if cached is not None:
        warnings = _validate_provider_frame(cached, interval)
        diagnostics.update({"provider": "cache", "fallback_used": bool(fetch), "warnings": warnings})
        try:
            from services.health_monitor import record_success
            record_success("fetch")
        except Exception:
            pass
        return drop_incomplete_last_bar(cached, interval), "cache"

    resampled = _resample_cached(symbol, interval)
    if resampled is not None:
        cached, source_interval = resampled
        warnings = _validate_provider_frame(cached, interval)
        diagnostics.update({
            "provider": "resampled_cache",
            "fallback_used": True,
            "fallback_from": source_interval,
            "warnings": warnings,
        })
        diagnostics["attempts"].append({
            "provider": "resampled_cache",
            "ok": True,
            "detail": f"{len(cached)} candles resampled from {source_interval}",
        })
        return drop_incomplete_last_bar(cached, interval), "resampled_cache"

    for coarse in COARSE_CACHE_FALLBACKS.get(interval, ()):
        coarse_df = load_cached(symbol, coarse)
        if coarse_df is None or coarse_df.empty or len(coarse_df) < 50:
            continue
        warnings = _validate_provider_frame(coarse_df, coarse)
        warnings = list(warnings) + [f"serving {coarse} cache as stand-in for {interval}"]
        diagnostics.update({
            "provider": "coarse_cache",
            "fallback_used": True,
            "fallback_from": coarse,
            "warnings": warnings,
        })
        diagnostics["attempts"].append({
            "provider": "coarse_cache",
            "ok": True,
            "detail": f"{len(coarse_df)} candles from {coarse} used for {interval}",
        })
        log.info("Using %s cache as stand-in for %s/%s (%d bars)", coarse, symbol, interval, len(coarse_df))
        return drop_incomplete_last_bar(coarse_df, interval), "coarse_cache"

    try:
        from services.health_monitor import record_failure
        record_failure("fetch", f"{symbol}: no cache")
    except Exception:
        pass

    log.error(
        "No live data and no cached CSV for %s @ %s. Provider attempts: %s. Check OANDA_API_KEY, "
        "or place a CSV at %s.", symbol, interval, diagnostics["attempts"], csv_path(symbol, interval),
    )
    # Users see this text on the website and in Telegram.
    raise DataUnavailableError(
        f"Live market data for {symbol} is unavailable right now. Please try again later."
    )


def get_latest_price(symbol: str, interval: str = INTERVAL, refresh: bool = False) -> float | None:
    """Last close for a pair — from cache by default, live when refresh=True."""
    try:
        df, _ = get_data(symbol, interval, fetch=refresh)
        return float(df["Close"].iloc[-1])
    except (DataUnavailableError, ValueError) as exc:
        log.warning("No price available for %s: %s", symbol, exc)
        return None
