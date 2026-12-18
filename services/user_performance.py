# services/user_performance.py
"""Per-user performance: R-multiple equity curve, win rate over time, breakdowns.

Only real, verified outcomes are used (SignalOutcome from the market, or the
review's was_correct flag). Open / unverified signals are counted separately
and never guessed.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from db.session import SessionLocal

WIN = {"TP", "TP_BEFORE_SL", "WIN"}
LOSS = {"SL", "SL_BEFORE_TP", "LOSS"}


def _r_for(review, outcome) -> tuple[str, float] | None:
    """('win'|'loss'|'flat', R) for one verified signal, or None if not verified yet."""
    planned = float(review.risk_reward_planned or 0) or None
    if outcome is not None:
        name = str(outcome.outcome or "").upper()
        if outcome.r_multiple is not None:
            r = float(outcome.r_multiple)
            return ("win" if r > 0 else "loss" if r < 0 else "flat"), r
        if name in WIN:
            return "win", planned or 1.0
        if name in LOSS:
            return "loss", -1.0
        if name in ("EXPIRED", "TIME_OUT", "NEUTRAL"):
            return "flat", 0.0
    if review.was_correct is True:
        return "win", float(review.risk_reward_achieved or planned or 1.0)
    if review.was_correct is False:
        return "loss", -1.0
    return None


def user_performance(user_id: int | None, days: int = 90, entered_only: bool = False) -> dict:
    """user_id=None aggregates every user (admin view; R only, no dollars)."""
    from db.models import PredictionReview, SignalOutcome, UserFeedback
    from services.shared_profile import get_trading_profile as get_profile

    since = datetime.utcnow() - timedelta(days=days)
    db = SessionLocal()
    try:
        q = (
            db.query(PredictionReview, SignalOutcome, UserFeedback)
            .outerjoin(SignalOutcome, SignalOutcome.prediction_id == PredictionReview.id)
            .outerjoin(UserFeedback, (UserFeedback.prediction_id == PredictionReview.id)
                       & (UserFeedback.user_id == PredictionReview.user_id))
            .filter(PredictionReview.created_at >= since)
            .filter(PredictionReview.is_shadow.is_(False))
            .filter(PredictionReview.predicted_action.in_(["BUY_BIAS", "SELL_BIAS", "BUY", "SELL"]))
            .order_by(PredictionReview.created_at.asc())
        )
        if user_id is not None:
            q = q.filter(PredictionReview.user_id == user_id)
        rows = q.all()
    finally:
        db.close()

    try:
        if user_id is None:
            raise LookupError("platform view")
        profile = get_profile(user_id)
        risk_usd = float(profile.get("balance") or 0) * float(profile.get("risk_pct") or 1) / 100.0
    except Exception:
        risk_usd = 0.0

    equity, by_pair, by_style, by_day = [], defaultdict(lambda: [0, 0, 0.0]), defaultdict(lambda: [0, 0, 0.0]), defaultdict(float)
    cum = peak = max_dd = 0.0
    wins = losses = flats = pending = entered = 0
    recent: list[int] = []
    streak = best_streak = worst_streak = 0
    for review, outcome, fb in rows:
        took = bool(fb and str(fb.trade_entry or "").upper() == "ENTERED")
        entered += int(took)
        if entered_only and not took:
            continue
        res = _r_for(review, outcome)
        if res is None:
            pending += 1
            continue
        kind, r = res
        r = round(r, 3)
        wins += kind == "win"
        losses += kind == "loss"
        flats += kind == "flat"
        cum += r
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
        if kind != "flat":
            recent.append(1 if kind == "win" else 0)
            streak = (streak + 1 if streak >= 0 else 1) if kind == "win" else (streak - 1 if streak <= 0 else -1)
            best_streak, worst_streak = max(best_streak, streak), min(worst_streak, streak)
        window = recent[-10:]
        ts = review.created_at
        equity.append({
            "time": ts.isoformat() + "Z",
            "symbol": review.symbol,
            "action": review.predicted_action,
            "r": r,
            "cum_r": round(cum, 3),
            "cum_usd": round(cum * risk_usd, 2) if risk_usd else None,
            "rolling_win_rate": round(sum(window) / len(window), 3) if window else None,
            "entered": took,
        })
        for bucket, key in ((by_pair, review.symbol), (by_style, review.trading_style or "intraday")):
            bucket[key][0] += kind == "win"
            bucket[key][1] += kind == "loss"
            bucket[key][2] += r
        by_day[ts.date().isoformat()] += r

    decided = wins + losses
    gross_win = sum(p["r"] for p in equity if p["r"] > 0)
    gross_loss = -sum(p["r"] for p in equity if p["r"] < 0)

    def table(d):
        out = [{"key": k, "wins": v[0], "losses": v[1], "r": round(v[2], 2),
                "win_rate": round(v[0] / (v[0] + v[1]), 3) if v[0] + v[1] else None} for k, v in d.items()]
        return sorted(out, key=lambda x: -x["r"])

    return {
        "days": days,
        "entered_only": entered_only,
        "risk_per_trade_usd": round(risk_usd, 2) if risk_usd else None,
        "summary": {
            "signals": len(rows),
            "verified": wins + losses + flats,
            "pending": pending,
            "entered": entered,
            "wins": wins,
            "losses": losses,
            "flat": flats,
            "win_rate": round(wins / decided, 3) if decided else None,
            "total_r": round(cum, 2),
            "total_usd": round(cum * risk_usd, 2) if risk_usd else None,
            "avg_r": round(cum / len(equity), 3) if equity else None,
            "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else None,
            "max_drawdown_r": round(max_dd, 2),
            "best_streak": best_streak,
            "worst_streak": -worst_streak,
            "enough_data": decided >= 20,
        },
        "equity": equity,
        "daily": [{"date": k, "r": round(v, 2)} for k, v in sorted(by_day.items())],
        "by_pair": table(by_pair),
        "by_style": table(by_style),
    }


def trade_performance(user_id: int, days: int = 90) -> dict:
    """Performance of the trades the user actually took (paper-wallet positions).

    Closed positions settled at the stop or target carry real P&L in dollars and the
    risk taken, so R = pnl / risk_amount. Open positions are listed, not scored.
    """
    from db.models import WalletPosition
    from services.paper_wallet import serialize

    since = datetime.utcnow() - timedelta(days=days)
    db = SessionLocal()
    try:
        rows = (
            db.query(WalletPosition)
            .filter(WalletPosition.user_id == user_id, WalletPosition.opened_at >= since)
            .order_by(WalletPosition.opened_at.asc(), WalletPosition.id.asc())
            .all()
        )
        trades = [serialize(p) for p in rows]
    finally:
        db.close()

    closed = sorted(
        (t for t in trades if t["status"] in ("won", "lost")),
        key=lambda t: (t["closed_at"] or t["opened_at"] or "", t["id"]),
    )
    open_ = [t for t in trades if t["status"] == "open"]

    equity, by_pair, by_side, by_day = [], defaultdict(lambda: [0, 0, 0.0]), defaultdict(lambda: [0, 0, 0.0]), defaultdict(float)
    cum = cum_r = peak = max_dd = 0.0
    peak_balance = None
    max_dd_pct = 0.0
    wins = losses = 0
    streak = best_streak = worst_streak = 0
    gross_win = gross_loss = 0.0
    win_amounts, loss_amounts = [], []
    for t in closed:
        pnl = float(t["pnl"] or 0)
        risk = float(t["risk_amount"] or 0)
        r = round(pnl / risk, 3) if risk else 0.0
        won = t["status"] == "won"
        wins += won
        losses += not won
        cum += pnl
        cum_r += r
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
        balance = t["balance_after"]
        if balance is not None:
            peak_balance = balance if peak_balance is None else max(peak_balance, balance)
            if peak_balance:
                max_dd_pct = max(max_dd_pct, (peak_balance - balance) / peak_balance * 100)
        if pnl > 0:
            gross_win += pnl
            win_amounts.append(pnl)
        elif pnl < 0:
            gross_loss += -pnl
            loss_amounts.append(pnl)
        streak = (streak + 1 if streak >= 0 else 1) if won else (streak - 1 if streak <= 0 else -1)
        best_streak, worst_streak = max(best_streak, streak), min(worst_streak, streak)
        when = t["closed_at"] or t["opened_at"]
        equity.append({
            "time": when + "Z" if when and not when.endswith("Z") else when,
            "id": t["id"],
            "symbol": t["symbol"],
            "side": t["side"],
            "pnl": round(pnl, 2),
            "r": r,
            "cum_pnl": round(cum, 2),
            "cum_r": round(cum_r, 3),
            "balance": balance,
        })
        for bucket, key in ((by_pair, t["symbol"]), (by_side, t["side"])):
            bucket[key][0] += won
            bucket[key][1] += not won
            bucket[key][2] += pnl
        if when:
            by_day[when[:10]] += pnl

    decided = wins + losses

    def table(d):
        out = [{"key": k, "wins": v[0], "losses": v[1], "pnl": round(v[2], 2),
                "win_rate": round(v[0] / (v[0] + v[1]), 3) if v[0] + v[1] else None} for k, v in d.items()]
        return sorted(out, key=lambda x: -x["pnl"])

    try:
        from services.paper_wallet import wallet_summary
        current_balance = wallet_summary(user_id, limit=1).get("balance")
    except Exception:
        current_balance = None

    return {
        "days": days,
        "summary": {
            "trades": len(trades),
            "closed": decided,
            "open": len(open_),
            "wins": wins,
            "losses": losses,
            "win_rate": round(wins / decided, 3) if decided else None,
            "net_pnl": round(cum, 2),
            "net_r": round(cum_r, 2),
            "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else None,
            "avg_win": round(sum(win_amounts) / len(win_amounts), 2) if win_amounts else None,
            "avg_loss": round(sum(loss_amounts) / len(loss_amounts), 2) if loss_amounts else None,
            "expectancy": round(cum / decided, 2) if decided else None,
            "max_drawdown": round(max_dd, 2),
            "max_drawdown_pct": round(max_dd_pct, 2),
            "best_streak": best_streak,
            "worst_streak": -worst_streak,
            "balance": current_balance,
            "open_risk": round(sum(float(t["risk_amount"] or 0) for t in open_), 2),
            "enough_data": decided >= 20,
        },
        "equity": equity,
        "daily": [{"date": k, "pnl": round(v, 2)} for k, v in sorted(by_day.items())],
        "by_pair": table(by_pair),
        "by_side": table(by_side),
        "open_trades": list(reversed(open_)),
        "recent_trades": list(reversed(closed))[:50],
    }
