# services/day_limits.py
"""Per-day trade limits for the intraday profile."""
from __future__ import annotations

from datetime import datetime, timezone

from utils.logger import get_logger

log = get_logger("services.day_limits")


def _day_bounds_utc(now: datetime | None = None) -> tuple[datetime, datetime]:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    end = start.replace(hour=23, minute=59, second=59, microsecond=999999)
    return start, end


def check_day_limits(
    symbol: str,
    *,
    user_id: int | None = None,
    account_id: int | None = None,
    now: datetime | None = None,
    profile=None,
) -> dict:
    """Return whether a new entry is allowed under day/pair/streak limits.

    Uses local Trade rows when DB is available; fails open (allow) on DB errors
    so signal generation still works in read-only / test contexts without trades.
    """
    from config.trade_profile import get_profile

    profile = profile or get_profile()
    symbol = (symbol or "").upper()
    start, _ = _day_bounds_utc(now)
    start_naive = start.replace(tzinfo=None)

    result = {
        "allowed": True,
        "reason": None,
        "trades_today": 0,
        "open_for_pair": 0,
        "consecutive_losses": 0,
    }

    try:
        from db.models import Trade
        from db.session import SessionLocal
    except Exception:
        return result

    db = SessionLocal()
    try:
        q = db.query(Trade).filter(Trade.opened_at >= start_naive)
        if user_id is not None:
            q = q.filter(Trade.user_id == user_id)
        if account_id is not None:
            q = q.filter(Trade.account_id == account_id)

        todays = q.order_by(Trade.opened_at.asc()).all()
        result["trades_today"] = len(todays)
        from services.risk_controls import get_control
        max_trades = int(get_control("max_trades_per_day"))
        if len(todays) >= max_trades:
            result["allowed"] = False
            result["reason"] = f"Max {max_trades} trades/day reached"
            return result

        open_pair = [
            t for t in todays
            if t.symbol.upper() == symbol and (t.status or "").upper() == "OPEN"
        ]
        # Also count any still-open trades from prior days for this pair
        open_q = db.query(Trade).filter(
            Trade.symbol == symbol,
            Trade.status == "OPEN",
        )
        if user_id is not None:
            open_q = open_q.filter(Trade.user_id == user_id)
        if account_id is not None:
            open_q = open_q.filter(Trade.account_id == account_id)
        open_count = open_q.count()
        result["open_for_pair"] = open_count
        if open_count >= profile.max_open_per_pair:
            result["allowed"] = False
            result["reason"] = f"Max {profile.max_open_per_pair} open trade(s) for {symbol}"
            return result

        # Global concurrent open trades (all pairs)
        open_all_q = db.query(Trade).filter(Trade.status == "OPEN")
        if user_id is not None:
            open_all_q = open_all_q.filter(Trade.user_id == user_id)
        if account_id is not None:
            open_all_q = open_all_q.filter(Trade.account_id == account_id)
        open_all = open_all_q.count()
        result["open_total"] = open_all
        max_concurrent = int(getattr(profile, "max_concurrent_trades", 2) or 2)
        # Prefer declarative config.yaml when present
        try:
            from core.config_loader import section
            max_concurrent = int(section("risk").get("max_concurrent_trades", max_concurrent))
        except Exception:
            pass
        if open_all >= max_concurrent:
            result["allowed"] = False
            result["reason"] = f"Max {max_concurrent} concurrent open trade(s) reached"
            return result

        # Consecutive losses today (most recent streak at end of day sequence)
        streak = 0
        for trade in reversed(todays):
            if (trade.status or "").upper() != "CLOSED":
                continue
            pnl = trade.pnl
            if pnl is None:
                break
            if pnl < 0:
                streak += 1
            else:
                break
        result["consecutive_losses"] = streak
        stop_after = int(getattr(profile, "max_consecutive_losses", 2) or 2)
        try:
            from core.config_loader import section
            stop_after = int(section("risk").get("stop_after_losses", stop_after))
        except Exception:
            pass
        if streak >= stop_after:
            result["allowed"] = False
            result["reason"] = (
                f"No re-entry after {stop_after} consecutive losses today"
            )
            return result

        return result
    except Exception as exc:
        log.debug("day_limits check failed open: %s", exc)
        return result
    finally:
        db.close()
