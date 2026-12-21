# services/feed_guard.py
"""Circuit breaker for market data providers.

A rejected API key (or an endpoint outside the plan) does not fix itself in a few
seconds, so retrying every pair and timeframe only floods the provider, the log and the
admins. block() pauses a provider; once the pause ends the next request goes through as
a probe, and either clears the block or renews it.
"""
from __future__ import annotations

import os
import threading
import time

from utils.logger import get_logger

log = get_logger("services.feed_guard")

AUTH_RETRY_SECONDS = int(os.getenv("FEED_AUTH_RETRY_SECONDS", "600"))
PLAN_RETRY_SECONDS = int(os.getenv("FEED_PLAN_RETRY_SECONDS", "21600"))

OANDA_KEY_REJECTED = (
    "OANDA rejected the API key (HTTP 401: Insufficient authorization). The key was revoked, "
    "replaced, or belongs to another environment"
)

_blocks: dict[str, tuple[float, str]] = {}
_lock = threading.Lock()


class ProviderBlocked(LookupError):
    """The provider refuses us for a reason a quick retry cannot fix."""


def blocked_reason(provider: str) -> str | None:
    """Why the provider is paused right now, or None when requests may go out."""
    with _lock:
        hit = _blocks.get(provider)
    return hit[1] if hit and time.time() < hit[0] else None


def last_block_reason(provider: str) -> str | None:
    """Like blocked_reason, but still set while a probe has not succeeded yet."""
    with _lock:
        hit = _blocks.get(provider)
    return hit[1] if hit else None


def block(provider: str, reason: str, seconds: int) -> None:
    with _lock:
        first = provider not in _blocks
        _blocks[provider] = (time.time() + seconds, reason)
    if first:
        log.error("%s paused, next try in %d min: %s", provider, seconds // 60, reason)


def clear(provider: str) -> None:
    """Call after a successful request. If OANDA had been blocked, the admins are told."""
    if provider not in _blocks:
        return
    with _lock:
        if _blocks.pop(provider, None) is None:
            return
    log.info("%s accepts requests again", provider)
    if provider == "oanda":  # the only provider whose block sends an alert
        from services.ops_alerts import feed_recovered
        feed_recovered(provider)


def oanda_key_rejected() -> ProviderBlocked:
    """Pause OANDA, alert the admins (rate limited) and return the error to raise."""
    from services.ops_alerts import feed_blocked
    from utils.config import OANDA_ENV

    reason = f"{OANDA_KEY_REJECTED} (OANDA_ENV is '{OANDA_ENV}')."
    block("oanda", reason, AUTH_RETRY_SECONDS)
    feed_blocked(
        "oanda", "OANDA API key rejected",
        f"{reason} Live prices, charts and new signals are down until it is replaced. "
        "Create a new token in OANDA (Manage API Access), set OANDA_API_KEY on the server and redeploy.",
    )
    return ProviderBlocked(reason)
