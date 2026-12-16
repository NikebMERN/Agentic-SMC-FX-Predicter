# services/entry_timing.py
"""Is it still a good time to enter this signal? Checked when the user presses Accept.

Never blocks the user: it returns plain-language warnings, and the page asks them to
confirm "Enter anyway". Levels:
- "ok"    : nothing found, a fine time to enter.
- "warn"  : enter with care (signal getting old, price moved part of the way, market thin).
- "late"  : do not enter (stop or target already reached, setup not confirmed,
            market closed, signal expired)."""
from __future__ import annotations

from datetime import datetime, timezone

from db.models import ConfirmationWatch, PredictionReview
from db.session import SessionLocal
from utils.logger import get_logger

log = get_logger("services.entry_timing")

# How long a signal stays fresh enough to enter, by style (minutes).
FRESH_MINUTES = {"scalping": 15, "intraday": 60, "swing": 24 * 60}
EXPIRED_FACTOR = 3  # older than 3x fresh = expired


def _side(action: str) -> str | None:
    a = str(action or "").upper()
    if a.startswith("BUY") or a == "STRONG_BUY":
        return "BUY"
    if a.startswith("SELL") or a == "STRONG_SELL":
        return "SELL"
    return None


def _live_price(symbol: str) -> float | None:
    try:
        from services.live_candles import latest
        candles = latest(symbol, "1min", count=2).get("candles") or []
        return float(candles[-1]["close"]) if candles else None
    except Exception as exc:
        log.debug("live price unavailable for %s: %s", symbol, exc)
        return None


def assess(*, action: str, entry: float | None, stop: float | None, target: float | None,
           symbol: str, predicted_at: datetime | None, style: str = "intraday",
           price: float | None = None, now: datetime | None = None,
           confirmation: dict | None = None) -> dict:
    now = now or datetime.utcnow()
    reasons: list[str] = []
    level = "ok"

    def bump(new: str):
        nonlocal level
        order = {"ok": 0, "warn": 1, "late": 2}
        if order[new] > order[level]:
            level = new

    side = _side(action)
    if not side:
        if str(action).upper() == "WAIT_FOR_CONFIRMATION":
            if confirmation and confirmation.get("status") == "confirmed":
                reasons.append(
                    f"This WAIT setup has confirmed as {confirmation.get('confirmed_action')}. "
                    "Open the confirmed trade and enter from there, with its levels."
                )
            else:
                reasons.append("This setup has NOT confirmed yet. Wait for the READY TO ENTER alert.")
        else:
            reasons.append("This is not a trade signal (no trade).")
        bump("late")
        return {"level": level, "reasons": reasons, "price": price, "side": None, "ideal_entry": None,
                "ideal_note": "No entry yet: the ideal entry comes with the confirmed trade."}

    try:
        from services.pair_ranking import market_closed
        if market_closed(now.replace(tzinfo=timezone.utc)):
            reasons.append("The market is closed (weekend). Wait for the Sunday open.")
            bump("late")
    except Exception:
        pass

    fresh = FRESH_MINUTES.get(str(style or "intraday").lower(), 60)
    if predicted_at:
        age = (now - predicted_at).total_seconds() / 60
        if age > fresh * EXPIRED_FACTOR:
            reasons.append(f"The signal is {age:.0f} minutes old; it has expired. Run a fresh analysis.")
            bump("late")
        elif age > fresh:
            reasons.append(f"The signal is {age:.0f} minutes old (fresh for about {fresh}). Check it again first.")
            bump("warn")

    if price is None:
        price = _live_price(symbol)
    if price is not None and entry and stop and target:
        risk = abs(entry - stop)
        reward = abs(target - entry)
        moved = (price - entry) if side == "BUY" else (entry - price)  # + = in the trade's favour
        if (side == "BUY" and price <= stop) or (side == "SELL" and price >= stop):
            reasons.append(f"Price {price} is already past the stop loss {stop}. The setup has failed.")
            bump("late")
        elif (side == "BUY" and price >= target) or (side == "SELL" and price <= target):
            reasons.append(f"Price {price} already reached the take profit {target}. The move is done.")
            bump("late")
        elif reward > 0 and moved >= 0.5 * reward:
            reasons.append(
                f"Price already moved {moved / reward:.0%} of the way to the target. "
                "Entering now risks the full stop for a smaller reward."
            )
            bump("warn")
        elif risk > 0 and -moved >= 0.5 * risk:
            reasons.append(
                f"Price is {-moved / risk:.0%} of the way to the stop loss. "
                "The setup is weakening."
            )
            bump("warn")
        elif risk > 0 and moved > 0.25 * risk:
            reasons.append("Price has moved away from the entry. Consider a limit order at the entry price.")
            bump("warn")
    elif price is None:
        reasons.append("Live price unavailable: check the chart yourself before entering.")
        bump("warn")

    if level == "ok":
        reasons.append("Price is near the entry and the signal is fresh. Good time to enter.")
    finished = any(k in r for r in reasons for k in ("past the stop", "reached the take profit", "has expired"))
    ideal = None if finished else ideal_entry(side, entry, stop, target, price, symbol)
    return {"level": level, "reasons": reasons, "price": price, "side": side, "ideal_entry": ideal,
            "ideal_note": "No ideal entry: this setup is finished. Run a fresh analysis for a new one."
            if finished else None}


def _digits(symbol: str) -> int:
    s = symbol.upper()
    if s.startswith("XAU"):
        return 2
    return 3 if s.endswith("JPY") else 5


def ideal_entry(side: str, entry: float | None, stop: float | None, target: float | None,
                price: float | None, symbol: str) -> dict | None:
    """Best place to get in: the planned entry (a quarter of the stop distance either side
    is still fine). Says which order to use from where price is now, and the reward:risk at
    the ideal entry versus entering at the current price."""
    if not side or not entry or not stop or not target:
        return None
    nd = _digits(symbol)
    risk = abs(entry - stop)
    if risk <= 0:
        return None
    zone_lo, zone_hi = sorted((entry - 0.25 * risk, entry + 0.25 * risk))
    # never let the zone cross the stop
    if side == "BUY":
        zone_lo = max(zone_lo, stop + 0.5 * risk)
    else:
        zone_hi = min(zone_hi, stop - 0.5 * risk)

    def rr(at: float) -> float | None:
        r = abs(at - stop)
        return round(abs(target - at) / r, 2) if r > 0 else None

    best = entry
    if price is None:
        order, how = f"{side} LIMIT", "Place a limit order at the ideal entry."
    elif zone_lo <= price <= zone_hi:
        order, how = f"{side} at market", "Price is inside the ideal zone now: entering at market is fine."
        best = price
    elif (side == "BUY" and price > zone_hi) or (side == "SELL" and price < zone_lo):
        order = f"{side} LIMIT"
        how = (f"Price has run {'up' if side == 'BUY' else 'down'} past the zone. Do not chase: place a "
               f"{side} LIMIT at {round(entry, nd)} and let price come back to you. Cancel it if price "
               f"reaches the target {round(target, nd)} first.")
    else:
        order = f"{side} STOP"
        how = (f"Price is below the zone and moving against the idea. Wait for it to turn: a {side} STOP at "
               f"{round(zone_lo if side == 'BUY' else zone_hi, nd)} enters only once price moves back your way."
               if side == "BUY" else
               f"Price is above the zone and moving against the idea. Wait for it to turn: a {side} STOP at "
               f"{round(zone_hi, nd)} enters only once price moves back your way.")
        best = zone_lo if side == "BUY" else zone_hi
    return {
        "price": round(best, nd),
        "order": order,
        "zone": [round(zone_lo, nd), round(zone_hi, nd)],
        "stop_loss": round(stop, nd),
        "take_profit": round(target, nd),
        "rr_ideal": rr(best),
        "rr_now": rr(price) if price is not None and (
            (side == "BUY" and stop < price < target) or (side == "SELL" and target < price < stop)) else None,
        "how": how,
    }


def confirmation_for_reviews(review_ids: list[int]) -> dict[int, dict]:
    """Latest confirmation watch per WAIT review: {review_id: {...}}."""
    if not review_ids:
        return {}
    db = SessionLocal()
    try:
        rows = (db.query(ConfirmationWatch)
                .filter(ConfirmationWatch.source_review_id.in_(review_ids))
                .order_by(ConfirmationWatch.id).all())
        now = datetime.utcnow()
        out: dict[int, dict] = {}
        for w in rows:
            status = w.status
            if status == "watching" and w.expires_at and w.expires_at <= now:
                status = "expired"
            out[w.source_review_id] = {
                "watch_id": w.id, "status": status, "confirmed_action": w.confirmed_action,
                "confirmed_at": (w.notified_at or w.updated_at).isoformat()
                if status == "confirmed" and (w.notified_at or w.updated_at) else None,
                "link": f"/confirm/{w.id}",
            }
        return out
    finally:
        db.close()


def check_review(user_id: int, review_id: int) -> dict | None:
    db = SessionLocal()
    try:
        r = db.query(PredictionReview).filter(
            PredictionReview.id == review_id, PredictionReview.user_id == user_id
        ).first()
        if not r:
            return None
        snap = dict(action=r.predicted_action, entry=r.entry_price, stop=r.invalidation_price,
                    target=r.target_price, symbol=r.symbol, predicted_at=r.predicted_at,
                    style=r.trading_style or r.horizon or "intraday")
    finally:
        db.close()
    return assess(**snap, confirmation=confirmation_for_reviews([review_id]).get(review_id))
