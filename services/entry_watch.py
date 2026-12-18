# services/entry_watch.py
"""Entry watches: "tell me when I can enter this trade".

The user picks one of their BUY/SELL signals. Every minute (outcome monitor) the live
price is compared with the signal's entry zone (entry +/- a quarter of the stop
distance, never near the stop, as in entry_timing.ideal_entry). When price is inside
the zone the user gets a Telegram message (and a website notification): ENTER NOW.

Predictions: one, spent when the watch is created. Refunded if the setup ends without
ever becoming enterable (stop or target reached first, signal expired) or the user
cancels it before it fires."""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import update

from db.models import EntryWatch, PredictionReview, UserFeedback
from db.session import SessionLocal
from services.entry_timing import EXPIRED_FACTOR, FRESH_MINUTES, _digits, _live_price, _side, ideal_entry
from utils.logger import get_logger

log = get_logger("services.entry_watch")
MAX_ACTIVE = 10


class WatchError(Exception):
    """Plain-language reason a watch can't be created (status 400, or 429 for quota)."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _expires(r: PredictionReview) -> datetime:
    style = (r.trading_style or r.horizon or "intraday").lower()
    return (r.predicted_at or datetime.utcnow()) + timedelta(minutes=FRESH_MINUTES.get(style, 60) * EXPIRED_FACTOR)


def _usable(r: PredictionReview, now: datetime) -> str | None:
    """Why this signal can't be watched, or None."""
    if not _side(r.predicted_action):
        return "Only BUY or SELL signals have an entry to wait for."
    if not (r.entry_price and r.invalidation_price and r.target_price):
        return "This signal has no entry, stop loss and take profit."
    if r.status not in (None, "pending"):
        return "This signal is already finished."
    if _expires(r) <= now:
        return "This signal has expired. Run a fresh analysis."
    return None


def candidates(user_id: int, now: datetime | None = None) -> list[dict]:
    """The user's live BUY/SELL signals that can be watched (newest first)."""
    now = now or datetime.utcnow()
    db = SessionLocal()
    try:
        rows = (db.query(PredictionReview)
                .filter(PredictionReview.user_id == user_id, PredictionReview.is_shadow.is_(False),
                        PredictionReview.predicted_at >= now - timedelta(days=4))
                .order_by(PredictionReview.predicted_at.desc()).limit(200).all())
        watched = {w for (w,) in db.query(EntryWatch.review_id).filter(
            EntryWatch.user_id == user_id, EntryWatch.status == "watching")}
        fb = {f.prediction_id: f.trade_entry for f in db.query(UserFeedback).filter(
            UserFeedback.user_id == user_id, UserFeedback.prediction_id.in_([r.id for r in rows] or [0]))}
        out = []
        for r in rows:
            if _usable(r, now) or fb.get(r.id) == "REJECTED":
                continue
            nd = _digits(r.symbol)
            out.append({
                "review_id": r.id, "symbol": r.symbol, "side": _side(r.predicted_action),
                "confidence": round(float(r.final_confidence or r.predicted_confidence or 0), 3),
                "entry": round(r.entry_price, nd), "stop_loss": round(r.invalidation_price, nd),
                "take_profit": round(r.target_price, nd), "style": r.trading_style or r.horizon,
                "predicted_at": r.predicted_at.isoformat() if r.predicted_at else None,
                "expires_at": _expires(r).isoformat(), "entered": fb.get(r.id) == "ENTERED",
                "watching": r.id in watched,
            })
        return out
    finally:
        db.close()


def _serialize(w: EntryWatch) -> dict:
    nd = _digits(w.symbol)
    return {
        "id": w.id, "review_id": w.review_id, "symbol": w.symbol, "side": w.side,
        "entry": round(w.entry_price, nd), "stop_loss": round(w.stop_loss, nd),
        "take_profit": round(w.take_profit, nd), "zone": [round(w.zone_low, nd), round(w.zone_high, nd)],
        "status": w.status, "reason": w.status_reason, "refunded": not w.charged and w.status != "notified",
        "last_price": w.last_price,
        "last_checked_at": w.last_checked_at.isoformat() if w.last_checked_at else None,
        "notified_at": w.notified_at.isoformat() if w.notified_at else None,
        "expires_at": w.expires_at.isoformat() if w.expires_at else None,
        "created_at": w.created_at.isoformat() if w.created_at else None,
    }


def list_watches(user_id: int, limit: int = 30) -> list[dict]:
    db = SessionLocal()
    try:
        rows = (db.query(EntryWatch).filter(EntryWatch.user_id == user_id)
                .order_by(EntryWatch.id.desc()).limit(limit).all())
        return [_serialize(w) for w in rows]
    finally:
        db.close()


def create_watch(user_id: int, review_id: int) -> dict:
    from services.user_access import decrement_quota, increment_quota

    now = datetime.utcnow()
    db = SessionLocal()
    try:
        r = db.query(PredictionReview).filter(PredictionReview.id == review_id,
                                              PredictionReview.user_id == user_id).first()
        if not r:
            raise WatchError("Signal not found.", 404)
        why = _usable(r, now)
        if why:
            raise WatchError(why)
        if db.query(EntryWatch).filter(EntryWatch.review_id == review_id,
                                       EntryWatch.status == "watching").first():
            raise WatchError("You are already watching this signal.")
        if db.query(EntryWatch).filter(EntryWatch.user_id == user_id,
                                       EntryWatch.status == "watching").count() >= MAX_ACTIVE:
            raise WatchError(f"You can watch up to {MAX_ACTIVE} signals at once. Cancel one first.")
        side = _side(r.predicted_action)
        plan = ideal_entry(side, r.entry_price, r.invalidation_price, r.target_price, None, r.symbol)
        if not plan:
            raise WatchError("This signal's levels don't make a valid trade.")
        ok, msg = decrement_quota(user_id)
        if not ok:
            raise WatchError(msg, 429)
        try:
            w = EntryWatch(user_id=user_id, review_id=r.id, symbol=r.symbol, side=side,
                           entry_price=r.entry_price, stop_loss=r.invalidation_price,
                           take_profit=r.target_price, zone_low=plan["zone"][0], zone_high=plan["zone"][1],
                           expires_at=_expires(r), status="watching", charged=True)
            db.add(w)
            db.commit()
            wid = w.id
        except Exception:
            db.rollback()
            increment_quota(user_id)
            raise
    finally:
        db.close()
    try:
        check_watches(only_id=wid)  # tell them at once if price is already in the zone
    except Exception as exc:
        log.warning("first entry check failed for watch %s: %s", wid, exc)
    db = SessionLocal()
    try:
        return _serialize(db.get(EntryWatch, wid))
    finally:
        db.close()


def _finish(db, w: EntryWatch, status: str, reason: str, *, refund: bool) -> bool:
    """Move a watching row to its final status exactly once (safe if two scans race)."""
    from services.user_access import increment_quota

    was_charged = bool(w.charged)  # read before the update syncs the row
    values = {"status": status, "status_reason": reason[:255], "updated_at": datetime.utcnow()}
    if refund:
        values["charged"] = False
    if status == "notified":
        values["notified_at"] = datetime.utcnow()
    done = db.execute(update(EntryWatch).where(EntryWatch.id == w.id, EntryWatch.status == "watching")
                      .values(**values)).rowcount == 1
    db.commit()
    if done and refund and was_charged:
        increment_quota(w.user_id)
    return done


def cancel_watch(user_id: int, watch_id: int) -> bool | None:
    db = SessionLocal()
    try:
        w = db.query(EntryWatch).filter(EntryWatch.id == watch_id, EntryWatch.user_id == user_id).first()
        if not w:
            return None
        if w.status != "watching":
            return False
        return _finish(db, w, "cancelled", "Cancelled by you; prediction refunded.", refund=True)
    finally:
        db.close()


def _message(w: EntryWatch, price: float) -> str:
    nd = _digits(w.symbol)
    risk = abs(price - w.stop_loss)
    rr = abs(w.take_profit - price) / risk if risk else 0
    return (
        f"\U0001F7E2 ENTER NOW - {w.symbol} {w.side}\n"
        f"Price {round(price, nd)} is inside your entry zone "
        f"{round(w.zone_low, nd)} - {round(w.zone_high, nd)}.\n\n"
        f"Entry: {round(w.entry_price, nd)} (now {round(price, nd)})\n"
        f"Stop Loss: {round(w.stop_loss, nd)}\nTake Profit: {round(w.take_profit, nd)}\n"
        f"Risk Reward at this price: 1:{rr:.2f}\n\n"
        "Check the chart before entering. Paper results, not financial advice."
    )


def _tell(w: EntryWatch, title: str, body: str) -> None:
    from services.notification_service import create_notification
    from services.notifier import notify_user
    try:
        create_notification(w.user_id, kind="entry_watch", title=title, body=body, link="/alerts",
                            meta={"entry_watch_id": w.id, "review_id": w.review_id})
    except Exception as exc:
        log.warning("entry watch website notification failed (%s): %s", w.id, exc)
    try:
        if not notify_user(w.user_id, body):
            log.info("entry watch %s: Telegram not linked or delivery failed", w.id)
    except Exception as exc:
        log.warning("entry watch Telegram failed (%s): %s", w.id, exc)


def check_watches(*, now: datetime | None = None, only_id: int | None = None, prices: dict | None = None) -> int:
    """Check active watches; returns how many ENTER NOW messages were sent."""
    now = now or datetime.utcnow()
    db = SessionLocal()
    sent = 0
    try:
        q = db.query(EntryWatch).filter(EntryWatch.status == "watching")
        if only_id:
            q = q.filter(EntryWatch.id == only_id)
        rows = q.order_by(EntryWatch.id).limit(500).all()
        cache: dict[str, float | None] = dict(prices or {})
        for w in rows:
            if w.expires_at <= now:
                if _finish(db, w, "expired", "The signal expired before price reached the entry zone; "
                                             "prediction refunded.", refund=True):
                    _tell(w, f"\u231B Entry watch expired - {w.symbol} {w.side}",
                          f"{w.symbol} {w.side}: price never reached the entry zone before the signal "
                          "expired. Your prediction was refunded. Run a fresh analysis for a new setup.")
                continue
            if w.symbol not in cache:
                cache[w.symbol] = _live_price(w.symbol)
            price = cache[w.symbol]
            if price is None:
                continue
            w.last_price, w.last_checked_at = price, now
            db.commit()
            buy = w.side == "BUY"
            if (buy and price <= w.stop_loss) or (not buy and price >= w.stop_loss):
                if _finish(db, w, "invalidated", f"Price {price} reached the stop loss first; prediction refunded.",
                           refund=True):
                    _tell(w, f"\u274C Setup failed - {w.symbol} {w.side}",
                          f"{w.symbol} {w.side}: price {price} hit the stop loss {w.stop_loss} before giving an "
                          "entry. Don't enter. Your prediction was refunded.")
            elif (buy and price >= w.take_profit) or (not buy and price <= w.take_profit):
                if _finish(db, w, "invalidated", f"Price {price} reached the take profit without an entry; "
                                                 "prediction refunded.", refund=True):
                    _tell(w, f"\u23ED Move done - {w.symbol} {w.side}",
                          f"{w.symbol} {w.side}: price {price} reached the take profit {w.take_profit} without "
                          "coming back to the entry zone. Don't chase it. Your prediction was refunded.")
            elif w.zone_low <= price <= w.zone_high:
                if _finish(db, w, "notified", f"Price {price} entered the zone.", refund=False):
                    body = _message(w, price)
                    _tell(w, f"\U0001F7E2 ENTER NOW - {w.symbol} {w.side}", body)
                    sent += 1
        return sent
    finally:
        db.close()
