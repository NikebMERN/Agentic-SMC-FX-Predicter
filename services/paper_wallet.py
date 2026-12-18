# services/paper_wallet.py
"""Paper wallet: size each trade the user says they ENTERED from their balance and risk,
then move the account balance by the real result when price hits the stop or the target.

Flow
- User marks a signal ENTERED (website or Telegram) -> open_position(): the lot size,
  risk in $ and reward in $ are calculated from the account balance and risk % at that
  moment and frozen on a WalletPosition row.
- Every outcome-monitor cycle -> check_open_positions(): candles since entry are checked;
  stop hit first = loss of the risk amount, target hit = gain of the reward amount (a
  candle that touches both counts as the stop, the cautious reading).
- If price has hit neither, the user's own report settles it: SUCCESSFUL = target,
  FAILED = stop, DID_NOT_TAKE = cancelled with no balance change.
- Each settlement updates Account.balance once (the position row is the ledger) and
  tells the user on the website and Telegram.
Paper only: nothing here sends an order to a broker."""
from __future__ import annotations

import os
from datetime import datetime, timedelta

from db.models import Account, PredictionReview, WalletPosition
from db.session import SessionLocal
from utils.logger import get_logger

log = get_logger("services.paper_wallet")

CHECK_MINUTES = float(os.getenv("WALLET_CHECK_MINUTES", "2"))
BUY_ACTIONS = {"BUY", "BUY_BIAS", "STRONG_BUY"}
SELL_ACTIONS = {"SELL", "SELL_BIAS", "STRONG_SELL"}


def _side(action: str | None) -> str | None:
    a = str(action or "").upper()
    if a in BUY_ACTIONS or a.startswith("BUY"):
        return "BUY"
    if a in SELL_ACTIONS or a.startswith("SELL"):
        return "SELL"
    return None


def _default_account(db, user_id: int) -> Account | None:
    acct = db.query(Account).filter(Account.user_id == user_id, Account.is_default.is_(True)).first()
    return acct or db.query(Account).filter(Account.user_id == user_id).order_by(Account.id).first()


def serialize(p: WalletPosition) -> dict:
    return {
        "id": p.id, "prediction_id": p.prediction_id, "symbol": p.symbol, "side": p.side,
        "entry": p.entry_price, "stop_loss": p.stop_loss, "take_profit": p.take_profit,
        "lot_size": p.lot_size, "risk_amount": p.risk_amount, "reward_amount": p.reward_amount,
        "risk_pct": p.risk_pct, "balance_at_entry": p.balance_at_entry,
        "levels_source": p.levels_source or "ai",
        "status": p.status, "close_reason": p.close_reason, "pnl": p.pnl,
        "balance_before": p.balance_before, "balance_after": p.balance_after,
        "opened_at": p.opened_at.isoformat() if p.opened_at else None,
        "closed_at": p.closed_at.isoformat() if p.closed_at else None,
    }


class EntryError(ValueError):
    """Invalid entry details; the message is safe to show the user."""


def _pip_value_usd(symbol: str, entry: float) -> tuple[float, float]:
    """(pip size, USD value of one pip for one standard lot)."""
    from engine.risk_calc import _quote_usd_rate, contract_size_for, pip_size_for

    pip = pip_size_for(symbol)
    rate, _ = _quote_usd_rate(symbol[3:])
    value = pip * contract_size_for(symbol) * (rate if rate else (1.0 / entry if symbol.startswith("USD") else 1.0))
    return pip, value


def entry_plan(user_id: int, prediction_id: int) -> dict | None:
    """What the "I entered" form needs: the signal's levels and our lot for the user's balance."""
    from engine.risk_calc import pip_calculator
    from services.shared_profile import get_trading_profile

    db = SessionLocal()
    try:
        review = db.query(PredictionReview).filter(
            PredictionReview.id == prediction_id, PredictionReview.user_id == user_id
        ).first()
        if not review:
            return None
        symbol = review.symbol.upper()
        side = _side(review.predicted_action)
        entry, stop, target = review.entry_price, review.invalidation_price, review.target_price
        tracked = db.query(WalletPosition.id).filter(WalletPosition.prediction_id == prediction_id).first()
    finally:
        db.close()
    profile = get_trading_profile(user_id)
    out = {
        "prediction_id": prediction_id, "symbol": symbol, "side": side,
        "entry": entry, "stop_loss": stop, "take_profit": target,
        "balance": profile.get("balance"), "risk_pct": profile.get("risk_pct"),
        "already_tracked": bool(tracked), "suggested": None,
    }
    if side and entry and stop and target:
        pip, pip_value = _pip_value_usd(symbol, float(entry))
        out.update({"pip_size": pip, "pip_value_per_lot_usd": round(pip_value, 4)})
        if profile.get("balance"):
            try:
                calc = pip_calculator(symbol, entry, stop, target, balance=profile["balance"],
                                      risk_pct=profile["risk_pct"])
                out["suggested"] = {k: calc[k] for k in ("lot_size", "risk_amount", "reward_amount", "sl_pips", "tp_pips", "warning")}
            except ValueError:
                pass
    return out


def _own_levels(side: str, symbol: str, details: dict, review) -> dict:
    """Validate the user's own entry, stop, target and lot."""
    def num(key, default=None):
        raw = details.get(key, default)
        if raw in (None, ""):
            return None
        try:
            v = float(raw)
        except (TypeError, ValueError):
            raise EntryError(f"{key.replace('_', ' ').capitalize()} must be a number") from None
        if v <= 0:
            raise EntryError(f"{key.replace('_', ' ').capitalize()} must be positive")
        return v

    entry = num("entry", review.entry_price)
    stop, target, lot = num("stop_loss"), num("take_profit"), num("lot_size")
    if not entry or not stop or not target or not lot:
        raise EntryError("Enter your entry price, stop loss, take profit and lot size")
    if side == "BUY" and not stop < entry < target:
        raise EntryError("For a BUY the stop loss must be below the entry and the take profit above it")
    if side == "SELL" and not target < entry < stop:
        raise EntryError("For a SELL the stop loss must be above the entry and the take profit below it")
    if not 0.01 <= lot <= 100:
        raise EntryError("Lot size must be between 0.01 and 100")
    if abs(entry - (review.entry_price or entry)) / entry > 0.2:
        raise EntryError("That entry price is far from this signal's price; check it")
    pip, pip_value = _pip_value_usd(symbol, entry)
    lot = round(lot, 2)
    return {
        "entry": entry, "stop": stop, "target": target, "lot": lot,
        "risk": round(lot * abs(entry - stop) / pip * pip_value, 2),
        "reward": round(lot * abs(target - entry) / pip * pip_value, 2),
    }


def validate_entry(user_id: int, prediction_id: int, details: dict | None) -> None:
    """Raise EntryError if the "I entered" details are invalid (writes nothing)."""
    details = details or {}
    if details.get("balance") not in (None, ""):
        try:
            b = float(details["balance"])
        except (TypeError, ValueError):
            raise EntryError("Wallet size must be a number") from None
        if not 1 <= b <= 100_000_000:
            raise EntryError("Wallet size must be between $1 and $100,000,000")
    levels = str(details.get("levels") or "ai").lower()
    if levels not in ("ai", "own"):
        raise EntryError("levels must be 'ai' or 'own'")
    if levels == "own":
        db = SessionLocal()
        try:
            review = db.query(PredictionReview).filter(
                PredictionReview.id == prediction_id, PredictionReview.user_id == user_id
            ).first()
            if not review:
                return
            side = _side(review.predicted_action)
            if side:
                _own_levels(side, review.symbol.upper(), details, review)
        finally:
            db.close()


def open_position(user_id: int, prediction_id: int, details: dict | None = None) -> tuple[dict | None, str]:
    """Size and record the trade. Returns (position, message); position None when skipped.

    details (optional, from the "I entered" form):
      balance      - the wallet size to use; saved as the user's balance
      levels       - "ai" (our lot, stop and target) or "own"
      lot_size, entry, stop_loss, take_profit - required for "own"
    Raises EntryError for invalid details.
    """
    from engine.risk_calc import pip_calculator

    details = details or {}
    if details.get("balance") not in (None, ""):
        try:
            new_balance = float(details["balance"])
        except (TypeError, ValueError):
            raise EntryError("Wallet size must be a number") from None
        if not 1 <= new_balance <= 100_000_000:
            raise EntryError("Wallet size must be between $1 and $100,000,000")
    else:
        new_balance = None
    own = str(details.get("levels") or "ai").lower() == "own"

    db = SessionLocal()
    try:
        existing = db.query(WalletPosition).filter(WalletPosition.prediction_id == prediction_id).first()
        if existing:
            return serialize(existing), "Already tracked in your wallet"
        review = db.query(PredictionReview).filter(
            PredictionReview.id == prediction_id, PredictionReview.user_id == user_id
        ).first()
        if not review:
            return None, "Signal not found"
        side = _side(review.predicted_action)
        entry, stop, target = review.entry_price, review.invalidation_price, review.target_price
        if not side:
            return None, "Not tracked in the wallet: this signal has no BUY/SELL direction"
        if own:
            mine = _own_levels(side, review.symbol.upper(), details, review)
            entry, stop, target = mine["entry"], mine["stop"], mine["target"]
        elif not entry or not stop or not target:
            return None, "Not tracked in the wallet: this signal has no entry, stop and target"
        if new_balance is not None:
            from services.shared_profile import set_balance
            set_balance(user_id, new_balance)
            db.expire_all()
        acct = _default_account(db, user_id)
        balance = float(acct.balance or 0) if acct else 0.0
        if not acct or balance <= 0:
            return None, "Not tracked in the wallet: set your account balance in Settings first"
        if own:
            lot, risk, reward = mine["lot"], mine["risk"], mine["reward"]
            risk_pct = round(risk / balance * 100, 4)
        else:
            risk_pct = round(float(acct.base_risk_pct or 0.01) * 100, 4)
            calc = pip_calculator(review.symbol, entry, stop, target, balance=balance, risk_pct=risk_pct)
            lot, risk, reward = calc["lot_size"], calc["risk_amount"], calc["reward_amount"]
        pos = WalletPosition(
            user_id=user_id, account_id=acct.id, prediction_id=prediction_id,
            symbol=review.symbol.upper(), side=side, entry_price=float(entry),
            stop_loss=float(stop), take_profit=float(target),
            lot_size=lot, risk_amount=risk, reward_amount=reward, risk_pct=risk_pct,
            levels_source="own" if own else "ai",
            balance_at_entry=round(balance, 2), status="open", opened_at=datetime.utcnow(),
        )
        db.add(pos)
        db.commit()
        db.refresh(pos)
        log.info("Wallet position #%s user %s %s %s %.2f lots", pos.id, user_id, pos.side, pos.symbol, pos.lot_size)
        return serialize(pos), (
            f"Wallet: {pos.lot_size} lots, risking ${pos.risk_amount:,.2f} to make ${pos.reward_amount:,.2f}"
        )
    except EntryError:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        log.exception("open_position failed for review %s", prediction_id)
        return None, "Could not record the trade in your wallet"
    finally:
        db.close()


def _notify(pos: dict) -> None:
    won = pos["status"] == "won"
    sign = "+" if (pos["pnl"] or 0) >= 0 else "-"
    title = f"Wallet updated - {pos['symbol']} {pos['side']} {'TARGET HIT' if won else 'STOP HIT'}"
    body = (
        f"{title}\n{pos['lot_size']} lots: {sign}${abs(pos['pnl'] or 0):,.2f}\n"
        f"Balance: ${pos['balance_before']:,.2f} -> ${pos['balance_after']:,.2f}\n"
        f"({pos['close_reason']})"
    )
    try:
        from services.notification_service import create_notification
        create_notification(pos["user_id"], kind="wallet_update", title=title, body=body,
                            link="/feedback", meta=pos)
    except Exception:
        log.exception("wallet website notification failed")
    try:
        from services.notifier import notify_user
        notify_user(pos["user_id"], body)
    except Exception:
        log.exception("wallet telegram notification failed")


def settle(position_id: int, *, won: bool | None, reason: str) -> dict | None:
    """Close a position once. won=None cancels it (no balance change)."""
    db = SessionLocal()
    try:
        pos = db.query(WalletPosition).filter(WalletPosition.id == position_id).with_for_update().first()
        if not pos or pos.status != "open":
            return None
        now = datetime.utcnow()
        pos.closed_at, pos.close_reason = now, reason
        if won is None:
            pos.status, pos.pnl = "cancelled", 0.0
            db.commit()
            return serialize(pos)
        pnl = float(pos.reward_amount if won else -pos.risk_amount)
        acct = db.query(Account).filter(Account.id == pos.account_id).with_for_update().first()
        before = float(acct.balance or 0) if acct else float(pos.balance_at_entry or 0)
        after = round(before + pnl, 2)
        if acct:
            acct.balance = after
        pos.status, pos.pnl = ("won" if won else "lost"), round(pnl, 2)
        pos.balance_before, pos.balance_after = round(before, 2), after
        db.commit()
        out = serialize(pos) | {"user_id": pos.user_id}
        log.info("Wallet position #%s %s pnl=%.2f balance %.2f -> %.2f", pos.id, pos.status, pnl, before, after)
    except Exception:
        db.rollback()
        log.exception("settle failed for wallet position %s", position_id)
        return None
    finally:
        db.close()
    _notify(out)
    return out


def first_hit(candles, side: str, stop: float, target: float) -> str | None:
    """'stop' or 'target' for the first candle that reaches one; the stop wins a tie."""
    for _, row in candles.iterrows():
        high, low = float(row["High"]), float(row["Low"])
        if side == "BUY":
            if low <= stop:
                return "stop"
            if high >= target:
                return "target"
        else:
            if high >= stop:
                return "stop"
            if low <= target:
                return "target"
    return None


def apply_user_report(user_id: int, prediction_id: int, report: str) -> dict | None:
    """The user's outcome report settles a position the market has not settled yet."""
    db = SessionLocal()
    try:
        pos = db.query(WalletPosition).filter(
            WalletPosition.prediction_id == prediction_id, WalletPosition.user_id == user_id,
            WalletPosition.status == "open",
        ).first()
        pid = pos.id if pos else None
    finally:
        db.close()
    if not pid:
        return None
    if check_position(pid):  # the market decides first when it already has
        return None
    report = str(report or "").upper()
    if report == "SUCCESSFUL":
        return settle(pid, won=True, reason="you reported the trade as successful")
    if report == "FAILED":
        return settle(pid, won=False, reason="you reported the trade as failed")
    if report == "DID_NOT_TAKE":
        return settle(pid, won=None, reason="you reported you did not take it")
    return None


def check_position(position_id: int) -> dict | None:
    from engine.data import get_data, utc_to_data_clock

    db = SessionLocal()
    try:
        pos = db.query(WalletPosition).filter(WalletPosition.id == position_id).first()
        if not pos or pos.status != "open":
            return None
        snap = (pos.symbol, pos.side, pos.stop_loss, pos.take_profit, pos.opened_at)
        pos.last_checked_at = datetime.utcnow()
        db.commit()
    finally:
        db.close()
    symbol, side, stop, target, opened_at = snap
    df, _ = get_data(symbol, "5min", fetch=True)
    window = df[df.index > utc_to_data_clock(opened_at).floor("5min")]
    hit = first_hit(window, side, stop, target) if not window.empty else None
    if hit == "target":
        return settle(position_id, won=True, reason="price reached the take profit")
    if hit == "stop":
        return settle(position_id, won=False, reason="price reached the stop loss")
    return None


def check_open_positions() -> int:
    cutoff = datetime.utcnow() - timedelta(minutes=CHECK_MINUTES)
    db = SessionLocal()
    try:
        ids = [p.id for p in db.query(WalletPosition).filter(WalletPosition.status == "open").all()
               if not p.last_checked_at or p.last_checked_at <= cutoff]
    finally:
        db.close()
    settled = 0
    for pid in ids:
        try:
            if check_position(pid):
                settled += 1
        except Exception as exc:
            log.warning("wallet check failed for position %s: %s", pid, exc)
    return settled


def wallet_summary(user_id: int, limit: int = 50) -> dict:
    db = SessionLocal()
    try:
        acct = _default_account(db, user_id)
        rows = (db.query(WalletPosition).filter(WalletPosition.user_id == user_id)
                .order_by(WalletPosition.id.desc()).limit(limit).all())
        positions = [serialize(p) for p in rows]
    finally:
        db.close()
    closed = [p for p in positions if p["status"] in ("won", "lost")]
    return {
        "balance": round(float(acct.balance), 2) if acct and acct.balance is not None else None,
        "risk_pct": round(float(acct.base_risk_pct or 0) * 100, 4) if acct else None,
        "open": [p for p in positions if p["status"] == "open"],
        "positions": positions,
        "realized_pnl": round(sum(p["pnl"] or 0 for p in closed), 2),
        "wins": sum(1 for p in closed if p["status"] == "won"),
        "losses": sum(1 for p in closed if p["status"] == "lost"),
    }
