# services/execution_guard.py
"""Safety gates for paper vs live execution."""
from __future__ import annotations

from utils import config
from utils.logger import get_logger

log = get_logger("services.execution_guard")


def live_trading_enabled() -> bool:
    return bool(getattr(config, "LIVE_TRADING", False))


def auto_open_trades_enabled() -> bool:
    return bool(getattr(config, "AUTO_OPEN_TRADES", False))


def paper_mode() -> bool:
    return not live_trading_enabled() or bool(getattr(config, "PAPER_TRADING", True))


def assert_can_submit_broker_order(context: str = "") -> dict:
    """Refuse broker-bound live submits unless LIVE_TRADING is explicitly true."""
    if live_trading_enabled():
        log.warning("LIVE_TRADING enabled for %s — ensure practice/live OANDA env is intentional", context)
        return {"allowed": True, "mode": "live", "reason": None}
    reason = "LIVE_TRADING is false — broker order submit blocked (paper/practice default)"
    log.info("%s: %s", context or "execution", reason)
    return {"allowed": False, "mode": "paper", "reason": reason}


def log_decision(symbol: str, decision: dict, *, source: str = "pipeline") -> None:
    """Structured decision log with reasoning / vetoes for audit."""
    action = decision.get("action")
    conf = decision.get("confidence")
    reasons = decision.get("reasoning") or []
    vetoes = decision.get("vetoes") or decision.get("no_trade_reasons") or []
    log.info(
        "decision source=%s symbol=%s action=%s conf=%s reasons=%s vetoes=%s "
        "entry=%s sl=%s tp=%s rr=%s",
        source,
        symbol,
        action,
        conf,
        reasons[:6],
        vetoes[:6],
        decision.get("entry"),
        decision.get("stop_loss"),
        decision.get("take_profit"),
        decision.get("risk_reward"),
    )
