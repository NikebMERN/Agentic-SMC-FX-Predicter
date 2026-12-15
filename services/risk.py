# services/risk.py
"""Account-aware lot sizing and risk kill switches for small accounts."""
from __future__ import annotations

import math
from datetime import datetime, timezone

from config.trade_profile import get_profile
from engine.risk_calc import (
    MAX_LOT,
    MIN_LOT,
    STANDARD_LOT,
    contract_size_for,
    pip_calculator,
    pip_size_for,
)
from utils.logger import get_logger

log = get_logger("services.risk")

REASON_ACCOUNT_TOO_SMALL = "account too small for this SL"
REASON_DAILY_LOSS = "daily loss limit reached"
REASON_MAX_DRAWDOWN = "max drawdown kill switch"
REASON_MARGIN = "insufficient margin for this position"
REASON_ZERO_BALANCE = "balance must be positive"
REASON_DAY_LIMIT = "day / concurrent / loss streak limit"
REASON_MAX_LOT = "lot size exceeds hard max lot cap"


def pip_value_per_lot_usd(symbol: str, entry: float | None = None) -> tuple[float, bool]:
    """USD pip value of one standard lot (handles JPY and crosses)."""
    from engine.risk_calc import _quote_usd_rate

    symbol = symbol.upper()
    pip = pip_size_for(symbol)
    contract = contract_size_for(symbol)
    pip_value_quote = pip * contract
    quote = symbol[3:6] if len(symbol) >= 6 and symbol not in {"XAUUSD", "GOLD"} else "USD"
    if symbol in {"XAUUSD", "GOLD"}:
        return pip_value_quote, False
    rate, approximate = _quote_usd_rate(quote)
    if rate is None:
        if symbol.startswith("USD") and entry:
            return pip_value_quote / float(entry), True
        return pip_value_quote, True
    return pip_value_quote * rate, approximate


def _floor_lot(exact: float, step: float = 0.01) -> float:
    if exact <= 0:
        return 0.0
    return math.floor(exact / step + 1e-9) * step


def size_trade(
    *,
    symbol: str,
    entry: float,
    stop_loss: float,
    take_profit: float | None = None,
    balance: float,
    equity: float | None = None,
    risk_pct: float | None = None,
    account_currency: str = "USD",
    leverage: int | None = None,
    peak_equity: float | None = None,
    realized_pnl_today: float = 0.0,
    profile_name: str | None = None,
    user_id: int | None = None,
    account_id: int | None = None,
) -> dict:
    """Compute lot size and risk envelope for one setup.

    Returns action NO_TRADE with reason when the account cannot safely take the trade.
    Per-day trade limits are only applied when user_id or account_id is given: they
    count that user's own trades, never other users' (or a backtest's) trades.
    """
    profile = get_profile(profile_name)
    equity = float(equity if equity is not None else balance)
    balance = float(balance)
    if balance <= 0 or equity <= 0:
        return _no_trade(REASON_ZERO_BALANCE, balance=balance, equity=equity, risk_pct=0.0)
    risk_pct = float(risk_pct if risk_pct is not None else profile.risk_pct)
    # Accept either 0.75 or 0.0075-style inputs: values <= 1 treated as percent points
    # when > 0.05 would be absurd as a fraction — keep consistent with pip_calculator (percent).
    if risk_pct <= 0:
        risk_pct = profile.risk_pct
    max_risk = float(getattr(profile, "max_risk_pct", 1.0) or 1.0)
    try:
        from core.config_loader import section
        max_risk = float(section("risk").get("max_risk_pct", max_risk))
    except Exception:
        pass
    try:
        from services.risk_controls import get_control
        max_risk = get_control("max_risk_pct")  # admin "Risk controls" page is authoritative
    except Exception:
        pass
    risk_pct = min(risk_pct, max_risk)
    leverage = int(leverage or profile.default_leverage)
    peak_equity = float(peak_equity if peak_equity is not None else max(equity, balance))
    take_profit = float(take_profit) if take_profit is not None else (
        float(entry) + (float(entry) - float(stop_loss)) * profile.min_risk_reward
        if float(entry) > float(stop_loss)
        else float(entry) - (float(stop_loss) - float(entry)) * profile.min_risk_reward
    )

    # Day / concurrent / streak limits for this user's own trades (hard-enforced in code)
    if user_id is not None or account_id is not None:
        try:
            from services.day_limits import check_day_limits
            day = check_day_limits(
                symbol, user_id=user_id, account_id=account_id, profile=profile,
            )
            if not day.get("allowed", True):
                return _no_trade(
                    day.get("reason") or REASON_DAY_LIMIT,
                    balance=balance,
                    equity=equity,
                    risk_pct=risk_pct,
                )
        except Exception as exc:
            log.warning("day_limits check failed in size_trade: %s", exc)

    # Daily loss / drawdown kill switches
    if balance > 0 and realized_pnl_today < 0:
        loss_pct = abs(realized_pnl_today) / balance * 100.0
        try:
            from services.risk_controls import get_control
            daily_limit = get_control("daily_loss_limit_pct")
        except Exception:
            daily_limit = profile.daily_loss_limit_pct
        if loss_pct >= daily_limit:
            return _no_trade(REASON_DAILY_LOSS, balance=balance, equity=equity, risk_pct=risk_pct)

    if peak_equity > 0:
        dd_pct = (peak_equity - equity) / peak_equity * 100.0
        if dd_pct >= profile.max_drawdown_pct:
            return _no_trade(REASON_MAX_DRAWDOWN, balance=balance, equity=equity, risk_pct=risk_pct)

    calc = pip_calculator(
        symbol,
        float(entry),
        float(stop_loss),
        float(take_profit),
        balance=balance,
        risk_pct=risk_pct,
    )
    sl_pips = calc["sl_pips"]
    pip_val = calc["pip_value_per_lot_usd"]
    requested_risk = calc["requested_risk_amount"]
    min_lot = profile.min_lot
    step = profile.lot_step
    hard_max_lot = float(getattr(profile, "max_lot", MAX_LOT) or MAX_LOT)

    exact_lot = requested_risk / (sl_pips * pip_val) if sl_pips > 0 and pip_val > 0 else 0.0
    lot = _floor_lot(exact_lot, step)
    if lot > hard_max_lot:
        lot = _floor_lot(hard_max_lot, step)
        if lot <= 0:
            return _no_trade(REASON_MAX_LOT, balance=balance, equity=equity, risk_pct=risk_pct)

    if lot < min_lot:
        min_risk = min_lot * sl_pips * pip_val
        if min_risk > requested_risk * profile.max_risk_multiple_of_requested:
            return _no_trade(
                REASON_ACCOUNT_TOO_SMALL,
                balance=balance,
                equity=equity,
                risk_pct=risk_pct,
                sl_pips=sl_pips,
                pip_value=pip_val,
                min_risk=min_risk,
                requested_risk=requested_risk,
            )
        # Still force min lot but flag overshoot within 2× band
        lot = min_lot
        calc["risk_exceeds_requested"] = min_risk > requested_risk + 0.005
        calc["warning"] = (
            f"Broker minimum {min_lot} lots risks ${min_risk:.2f} "
            f"vs requested ${requested_risk:.2f}"
        )

    contract = contract_size_for(symbol)
    notional = lot * contract * float(entry)
    margin_required = notional / max(leverage, 1)
    if margin_required > equity * 0.95:
        return _no_trade(
            REASON_MARGIN,
            balance=balance,
            equity=equity,
            risk_pct=risk_pct,
            lots=lot,
            margin_required=margin_required,
        )

    actual_risk = lot * sl_pips * pip_val
    reward = lot * calc["tp_pips"] * pip_val

    return {
        "action": "OK",
        "reason": None,
        "symbol": symbol.upper(),
        "account_currency": account_currency.upper(),
        "lots": round(lot, 2),
        "lot_size": round(lot, 2),
        "risk_$": round(actual_risk, 2),
        "risk_amount": round(actual_risk, 2),
        "potential_profit_$": round(reward, 2),
        "reward_amount": round(reward, 2),
        "margin_required": round(margin_required, 2),
        "expected_hold_time": profile.expected_hold_hours,
        "expected_hold_time_hours": profile.expected_hold_hours,
        "sl_pips": sl_pips,
        "tp_pips": calc["tp_pips"],
        "pip_value_per_lot_usd": pip_val,
        "risk_pct": risk_pct,
        "balance": round(balance, 2),
        "equity": round(equity, 2),
        "leverage": leverage,
        "risk_reward": calc["risk_reward"],
        "risk_exceeds_requested": bool(calc.get("risk_exceeds_requested")),
        "warning": calc.get("warning"),
        "approximate": calc.get("approximate", False),
    }


def _no_trade(reason: str, **extra) -> dict:
    payload = {
        "action": "NO_TRADE",
        "reason": reason,
        "lots": 0.0,
        "lot_size": 0.0,
        "risk_$": 0.0,
        "potential_profit_$": 0.0,
        "margin_required": 0.0,
        "expected_hold_time": get_profile().expected_hold_hours,
    }
    payload.update(extra)
    return payload


def calculate_lot_size(account_id: int, action: str, risk_pct: float = 0.01, **kwargs):
    """Backward-compatible wrapper used by older callers."""
    from db.models import Account
    from db.session import SessionLocal

    db = SessionLocal()
    try:
        account = db.query(Account).filter(Account.id == account_id).first()
        balance = float(account.balance) if account and account.balance else 1000.0
        acct_risk = float(account.base_risk_pct) if account and account.base_risk_pct else risk_pct
        # base_risk_pct historically stored as fraction (0.01); convert to percent points
        if acct_risk <= 0.05:
            acct_risk = acct_risk * 100.0
        leverage = int(account.leverage) if account and account.leverage else 100
    finally:
        db.close()

    entry = float(kwargs.get("entry") or 0)
    stop_loss = float(kwargs.get("stop_loss") or 0)
    take_profit = kwargs.get("take_profit")
    symbol = kwargs.get("symbol") or "EURUSD"
    if entry <= 0 or stop_loss <= 0:
        # Legacy signature had no levels — approximate 10-pip SL majors
        pip = pip_size_for(symbol)
        entry = entry or 1.0
        stop_loss = entry - 10 * pip
        take_profit = entry + 15 * pip

    sized = size_trade(
        symbol=symbol,
        entry=entry,
        stop_loss=stop_loss,
        take_profit=take_profit,
        balance=balance,
        risk_pct=acct_risk if risk_pct == 0.01 else (risk_pct * 100 if risk_pct <= 0.05 else risk_pct),
        leverage=leverage,
    )
    return sized["lots"] if sized["action"] == "OK" else 0.0


def account_risk_snapshot(account_id: int) -> dict:
    """Balance, equity proxy, today's realized PnL, peak for kill switches."""
    from db.models import Account, Trade
    from db.session import SessionLocal

    db = SessionLocal()
    try:
        account = db.query(Account).filter(Account.id == account_id).first()
        if not account:
            return {"balance": 1000.0, "equity": 1000.0, "realized_pnl_today": 0.0, "peak_equity": 1000.0, "leverage": 100}
        balance = float(account.balance or 0)
        leverage = int(account.leverage or 100)
        today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
        closed = (
            db.query(Trade)
            .filter(Trade.account_id == account_id, Trade.status == "CLOSED", Trade.closed_at >= today)
            .all()
        )
        realized = sum(float(t.pnl or 0) for t in closed)
        # Peak ≈ max(balance - today's pnl, balance) as a simple proxy
        peak = max(balance - min(0.0, realized), balance)
        return {
            "balance": balance,
            "equity": balance,
            "realized_pnl_today": realized,
            "peak_equity": peak,
            "leverage": leverage,
            "base_risk_pct": float(account.base_risk_pct or 0.01),
        }
    finally:
        db.close()
