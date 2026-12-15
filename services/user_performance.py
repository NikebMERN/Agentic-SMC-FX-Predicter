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
