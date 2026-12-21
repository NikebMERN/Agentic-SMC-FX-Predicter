# bot.py
"""Telegram bot: pick a pair, run full pipeline, per-user delivery via /link."""
import asyncio
import logging
import math
import time

from telegram import Bot, Update, InlineKeyboardButton, InlineKeyboardMarkup  # type: ignore
from telegram.error import Conflict, NetworkError, RetryAfter, TimedOut  # type: ignore
from telegram.ext import (  # type: ignore
    ApplicationBuilder,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    TypeHandler,
)

from services.user_access import decrement_quota, increment_quota, can_use_predictions, DEFAULT_SIGNALS_QUOTA
from engine.data import normalize_symbol
from engine.risk_calc import calculate_lot_from_market
from services.core_api_client import analyze_pair, format_signal_message
from services.prediction_record import record_prediction_from_result
from services.telegram_link import get_user_by_chat, get_or_register_telegram_user, redeem_link_code, unlink_user
from services.user_feedback_service import submit_feedback
from utils.compliance import DISCLAIMER
from utils.config import TELEGRAM_ALLOWED_USER_IDS, TELEGRAM_BOT_TOKEN
from utils.logger import get_logger
from utils import settings as runtime_settings
from utils.settings import get_supported_pairs
from utils.telegram_http import build_httpx_request, build_httpx_request_for_updates

log = get_logger("bot")

_SEND_RETRIES = 3

# Per-chat thin-client preferences (balance/risk/target/pause/confidence)
_CHAT_PREFS: dict[str, dict] = {}


def _analysis_prefs(user_id: int | None) -> dict:
    """predict kwargs from the account's saved preferences (defaults when unknown)."""
    from services.shared_profile import PREFERENCE_DEFAULTS, analysis_kwargs
    if user_id:
        try:
            return analysis_kwargs(user_id)
        except Exception as exc:
            log.warning("preferences unavailable for user %s: %s", user_id, exc)
    return {"strategy_mode": PREFERENCE_DEFAULTS["strategy"], "trading_style": PREFERENCE_DEFAULTS["trading_style"],
            "timeframes": None, "min_confidence": PREFERENCE_DEFAULTS["min_confidence"]}


def _prefs(chat_id: str) -> dict:
    return _CHAT_PREFS.setdefault(
        str(chat_id),
        {
            "balance": 1000.0,
            "risk_pct": 0.5,
            "daily_target_pct": 2.0,
            "paused": False,
            "min_confidence": 50.0,
        },
    )


async def _send_with_retry(coro_factory, *, label: str = "message"):
    """Retry Telegram sends on transient network/timeouts."""
    last_exc = None
    for attempt in range(_SEND_RETRIES):
        try:
            return await coro_factory()
        except RetryAfter as exc:
            wait = float(exc.retry_after) + 1.0
            log.warning("Telegram rate limit on %s — waiting %.0fs", label, wait)
            await asyncio.sleep(wait)
            last_exc = exc
        except (TimedOut, NetworkError) as exc:
            last_exc = exc
            if attempt + 1 >= _SEND_RETRIES:
                break
            delay = 2 ** attempt
            log.warning("Telegram %s timeout (attempt %d/%d): %s", label, attempt + 1, _SEND_RETRIES, exc)
            await asyncio.sleep(delay)
    log.warning("Telegram could not deliver %s after %d attempts: %s", label, _SEND_RETRIES, last_exc)
    return None


async def safe_reply(message, text: str, **kwargs):
    return await _send_with_retry(lambda: message.reply_text(text, **kwargs), label="reply")


async def safe_edit(message, text: str, **kwargs):
    return await _send_with_retry(lambda: message.edit_text(text, **kwargs), label="edit")


def _ranked_pairs(sort: str = "tradeable", *, live: bool = False) -> dict:
    """Pairs in the same order as the web app. live=False skips the OANDA price call
    (session-based ranking only) so it is safe inside async handlers."""
    from services.pair_ranking import rank_pairs
    return rank_pairs(get_supported_pairs(), sort, live_prices=None if live else {})


def _pair_keyboard(pairs: list[str] | None = None) -> InlineKeyboardMarkup:
    rows, row = [], []
    for pair in pairs or _ranked_pairs()["pairs"]:
        row.append(InlineKeyboardButton(pair, callback_data=f"predict:{pair}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(rows)


def _check_kill_switch(symbol: str) -> tuple[bool, str]:
    enabled = runtime_settings.get("predictions_enabled", "true")
    if str(enabled).strip().lower() in {"0", "false", "no", "off"}:
        return False, "Predictions are temporarily disabled by the administrator."
    disabled_raw = runtime_settings.get("disabled_pairs", "") or ""
    disabled = {p.strip().upper() for p in disabled_raw.split(",") if p.strip()}
    if symbol.upper() in disabled:
        return False, f"Predictions are disabled for {symbol.upper()}."
    return True, ""


def _check_user_access(user_id: int) -> tuple[bool, str]:
    from services.user_access import get_user
    user = get_user(user_id)
    return can_use_predictions(user)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = str(update.effective_chat.id)
    tg = update.effective_user
    user = await asyncio.to_thread(
        get_or_register_telegram_user,
        chat_id,
        tg.username if tg else None,
        tg.first_name if tg else None,
    )
    status = getattr(user, "status", "active")
    if status == "banned" or not user.is_active:
        welcome = "Your account is suspended. Contact support."
    else:
        welcome = (
            f"Welcome, {user.username}!\n"
            f"Free trial quota: {user.signals_remaining}/{DEFAULT_SIGNALS_QUOTA} "
            f"(shared with the web app when linked)\n\n"
            "Pick a pair below or use /predict EURUSD.\n"
            "After 2 hours you'll be asked for feedback on each prediction."
        )
    text = (
        "SmartFlow AI — SMC/ICT signal engine.\n\n"
        + welcome
        + f"\n\n{DISCLAIMER}\n\n"
        "Trade: /best (what to enter now), /signal EURUSD, /pairs, /lot\n"
        "Settings: /settings, /strategy, /style, /tf, /confidence, /setbalance, /setrisk, /target\n"
        "Account: /wallet, /stats, /history, /request, /pause, /feedback, /news, /link CODE, /unlink"
    )
    sent = await safe_reply(update.message, text, reply_markup=_pair_keyboard())
    if sent is None:
        log.error("Could not deliver /start welcome to chat %s (Telegram API unreachable)", chat_id)


async def link_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await safe_reply(
            update.message,
            "Usage: /link 123456\nGet a code from POST /telegram/link-code (authenticated).",
        )
        return
    code = context.args[0].strip().zfill(6) if context.args[0].strip().isdigit() else context.args[0].strip()
    chat_id = str(update.effective_chat.id)
    result = redeem_link_code(chat_id, code)
    if result.get("error"):
        await safe_reply(update.message, f"Link failed: {result['error']}")
    else:
        await safe_reply(
            update.message,
            "Account linked. Predictions share the same free-trial quota as the web app.",
        )


async def unlink_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = str(update.effective_chat.id)
    user = get_user_by_chat(chat_id)
    if not user:
        await safe_reply(update.message, "No linked account.")
        return
    unlink_user(user.id)
    await safe_reply(update.message, "Telegram unlinked.")


async def feedback_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Usage: /feedback <review_id> SUCCESSFUL|FAILED|DID_NOT_TAKE"""
    chat_id = str(update.effective_chat.id)
    user = get_user_by_chat(chat_id)
    if not user:
        tg = update.effective_user
        user = await asyncio.to_thread(
            get_or_register_telegram_user,
            chat_id,
            tg.username if tg else None,
            tg.first_name if tg else None,
        )
    if len(context.args) < 2:
        from services.prediction_review import list_reviews
        reviews = await asyncio.to_thread(
            lambda: list_reviews(user_id=user.id, limit=10)
        )
        pending = [r for r in reviews if r.get("can_record_outcome")]
        if not pending:
            await safe_reply(update.message, "No predictions waiting for outcome feedback.")
            return
        lines = ["Rate your trade: /feedback ID SUCCESSFUL|FAILED|DID_NOT_TAKE"]
        for r in pending[:5]:
            lines.append(f"  #{r['id']} {r['symbol']} {r['predicted_action']}")
        await safe_reply(update.message, "\n".join(lines))
        return

    try:
        review_id = int(context.args[0])
    except ValueError:
        await safe_reply(update.message, "Usage: /feedback <review_id> SUCCESSFUL|FAILED|DID_NOT_TAKE")
        return
    fb = context.args[1].upper()
    forced = len(context.args) > 2 and context.args[2].lower() in ("anyway", "force", "yes")
    if fb == "ENTERED" and not forced:
        from services.entry_timing import check_review
        check = await asyncio.to_thread(check_review, user.id, review_id)
        if check and check["level"] != "ok":
            head = "DO NOT ENTER NOW" if check["level"] == "late" else "CAREFUL - CHECK BEFORE ENTERING"
            await safe_reply(
                update.message,
                f"{head}\n" + "\n".join(f"- {r}" for r in check["reasons"])
                + _ideal_entry_text(check)
                + f"\n\nIf you already entered, send: /feedback {review_id} ENTERED anyway",
            )
            return
    ok, msg, _ = await asyncio.to_thread(submit_feedback, user.id, review_id, fb)
    await safe_reply(update.message, msg if ok else f"Could not save feedback: {msg}")


async def _run_prediction(
    symbol: str,
    send_status,
    send_result,
    user_id: int | None = None,
    chat_id: str | None = None,
):
    try:
        symbol = normalize_symbol(symbol)
    except ValueError as exc:
        await send_result(f"Error: {exc}")
        return

    prefs = _prefs(chat_id or "default")
    if prefs.get("paused"):
        await send_result("Trading paused. Use /pause off to resume.")
        return

    ks_ok, ks_msg = await asyncio.to_thread(_check_kill_switch, symbol)
    if not ks_ok:
        await send_result(ks_msg)
        return

    quota_msg = ""
    if user_id:
        ok, quota_msg = await asyncio.to_thread(_check_user_access, user_id)
        if not ok:
            await send_result(quota_msg)
            return
        ok, quota_msg = await asyncio.to_thread(decrement_quota, user_id)
        if not ok:
            await send_result(quota_msg)
            return

    await send_status(
        f"Analyzing {symbol} via core API...\n"
        "1. Pulling candles\n"
        "2. Named SMC/ICT setups\n"
        "3. Confidence + risk plan\n"
        "4. News filter\n\n"
        "This takes a moment."
    )
    balance, risk_pct = prefs.get("balance"), prefs.get("risk_pct")
    analysis = _analysis_prefs(user_id)
    if user_id:
        # Same wallet and risk as the user's web account
        from services.shared_profile import get_trading_profile
        profile = await asyncio.to_thread(get_trading_profile, user_id)
        balance = profile["balance"] or balance
        risk_pct = profile["risk_pct"] or risk_pct
    try:
        # Strategy, style, timeframe breakdown and confidence level are the user's saved
        # preferences (same as the website); the engine applies the strictness itself.
        result = await asyncio.to_thread(
            analyze_pair, symbol, balance=balance, risk_pct=risk_pct,
            strategy=analysis["strategy_mode"], trading_style=analysis["trading_style"],
            timeframes=analysis["timeframes"], min_confidence=analysis["min_confidence"],
        )
        review = await asyncio.to_thread(
            record_prediction_from_result,
            user_id=user_id,
            result=result,
            horizon=analysis["trading_style"],
            source="telegram",
        )
        text = format_signal_message(result)
        action = (result.get("decision") or {}).get("action", "")
        if action == "WAIT_FOR_CONFIRMATION":
            text += (
                "\n\nWe'll notify you when this setup confirms so you can enter the trade."
            )
        if user_id and quota_msg:
            text += f"\n\n({quota_msg})"
        if review and action not in ("NO_TRADE", "WAIT_FOR_CONFIRMATION"):
            text += f"\n\nFeedback due in ~2 hours (review #{review.id}). Use /feedback when ready."
        text += f"\n\n{DISCLAIMER}"
        await send_result(text)
    except Exception as exc:
        if user_id:
            await asyncio.to_thread(increment_quota, user_id)
        log.exception("Bot prediction failed for %s", symbol)
        await send_result(f"Prediction failed for {symbol}: {exc}")


def _left(user_id: int) -> int:
    from services.user_access import remaining_quota
    return remaining_quota(user_id)


def _spend_keyboard(yes_data: str, cost: int = 1) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(f"\u2705 Yes, use {cost}", callback_data=yes_data),
        InlineKeyboardButton("Cancel", callback_data="go:cancel"),
    ]])


async def _ask_spend(user_id: int, what: str, yes_data: str, *, reply=None, edit=None) -> None:
    """Every action that uses a prediction asks first ("Are you sure?")."""
    ok, msg = await asyncio.to_thread(_check_user_access, user_id)
    text = msg if not ok else (
        f"{what} uses 1 prediction. You have {await asyncio.to_thread(_left, user_id)} left.\nAre you sure?"
    )
    markup = _spend_keyboard(yes_data) if ok else None
    if edit is not None and await safe_edit(edit, text, reply_markup=markup) is not None:
        return
    await safe_reply(reply or edit, text, reply_markup=markup)


async def handle_pair_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Pair button: ask before spending."""
    query = update.callback_query
    await query.answer()
    symbol = query.data.split(":", 1)[-1]
    tg = query.from_user
    user = await asyncio.to_thread(
        get_or_register_telegram_user, str(query.message.chat_id),
        tg.username if tg else None, tg.first_name if tg else None,
    )
    await _ask_spend(user.id, f"Analyze {symbol}", f"go:predict:{symbol}", edit=query.message)


async def handle_spend_answer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Yes / Cancel on an "Are you sure?" message. Each message is answered once, so a
    double tap can't spend twice."""
    query = update.callback_query
    await query.answer()
    key = (query.message.chat_id, query.message.message_id)
    done = context.bot_data.setdefault("spend_answered", set())
    if key in done:
        return
    done.add(key)
    if len(done) > 5000:
        done.clear()
        done.add(key)
    parts = query.data.split(":")
    if parts[1] == "cancel":
        await safe_edit(query.message, "Cancelled. No prediction was used.")
        return
    if parts[1] == "best":
        await safe_edit(query.message, "Starting the scan...")
        await _run_best(update, query.message)
        return
    if parts[1] == "predict" and len(parts) > 2:
        await _predict_from_query(query, parts[2])


async def _predict_from_query(query, symbol: str):
    tg = query.from_user
    user = await asyncio.to_thread(
        get_or_register_telegram_user,
        str(query.message.chat_id),
        tg.username if tg else None,
        tg.first_name if tg else None,
    )

    async def send_status(text):
        if await safe_edit(query.message, text) is None:
            await safe_reply(query.message, text)

    async def send_result(text):
        try:
            if await safe_edit(query.message, text, parse_mode="Markdown") is None:
                await safe_reply(query.message, text, parse_mode="Markdown")
        except Exception:
            await safe_reply(query.message, text)

    await _run_prediction(
        symbol, send_status, send_result, user.id, chat_id=str(query.message.chat_id),
    )


async def predict_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await safe_reply(update.message, "Usage: /signal EURUSD (or /predict)", reply_markup=_pair_keyboard())
        return
    tg = update.effective_user
    chat_id = str(update.effective_chat.id)
    user = await asyncio.to_thread(
        get_or_register_telegram_user,
        chat_id,
        tg.username if tg else None,
        tg.first_name if tg else None,
    )
    try:
        symbol = normalize_symbol(context.args[0])
    except ValueError as exc:
        await safe_reply(update.message, f"Error: {exc}")
        return
    await _ask_spend(user.id, f"Analyze {symbol}", f"go:predict:{symbol}", reply=update.message)


async def signal_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Alias for /predict — primary thin-client signal command."""
    await predict_command(update, context)


async def scan_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/best (and /scan): asks first, then scans with the user's saved settings."""
    user = await _chat_user(update)
    await _ask_spend(user.id, "Finding the best trade now (scans every pair once)", "go:best",
                     reply=update.message)


async def _run_best(update: Update, message):
    prefs = _prefs(str(update.effective_chat.id))
    if prefs.get("paused"):
        await safe_reply(message, "Paused. /pause off to resume.")
        return
    from services.opportunities import scanning_blocked
    blocked = await asyncio.to_thread(scanning_blocked)
    if blocked:
        await safe_reply(message, blocked)
        return
    user = await _chat_user(update)
    ok, msg = await asyncio.to_thread(_check_user_access, user.id)
    if not ok:
        await safe_reply(message, msg)
        return
    ok, quota_msg = await asyncio.to_thread(decrement_quota, user.id)
    if not ok:
        await safe_reply(message, quota_msg)
        return
    from services.opportunities import scan
    from services.shared_profile import get_preferences, get_trading_profile
    p = await asyncio.to_thread(get_preferences, user.id)
    profile = await asyncio.to_thread(get_trading_profile, user.id)
    await safe_reply(
        message,
        f"Scanning the most tradeable pairs ({p['strategy'].upper()}, {p['trading_style']}, "
        f"min confidence {p['min_confidence']}%)... this takes about a minute.",
    )
    try:
        out = await asyncio.to_thread(
            scan, p["trading_style"], p["strategy"], balance=profile["balance"],
            risk_pct=profile["risk_pct"], min_confidence=float(p["min_confidence"]),
        )
    except Exception as exc:
        await asyncio.to_thread(increment_quota, user.id)
        log.exception("Telegram scan failed")
        await safe_reply(message, f"Scan failed: {exc}")
        return
    lines = [out.get("message") or "Scan complete.", ""]
    for o in out.get("opportunities") or []:
        bucket = o.get("bucket")
        if bucket == "enter_now":
            lines.append(f"ENTER NOW {o['symbol']} {o['action'].replace('_BIAS', '')} @ {o['entry']} "
                         f"SL {o['stop_loss']} TP {o['take_profit']} RR {o.get('risk_reward')} "
                         f"({round(o['confidence'] * 100)}%)")
        elif bucket == "pending":
            pl = o["limit_plan"]
            lines.append(f"PLACE {pl['order']} {o['symbol']} @ {pl['entry']} SL {pl['stop_loss']} "
                         f"TP {pl['take_profit']} RR {pl['risk_reward']} (valid ~{pl.get('valid_hours', 4)}h)")
        elif bucket == "watch":
            lines.append(f"WATCH {o['symbol']}: {o.get('waiting_for') or 'waiting for confirmation'}")
        elif bucket == "skip":
            reason = (o.get("blockers") or ["no setup"])[0]
            lines.append(f"skip {o['symbol']}: {reason}")
        else:
            lines.append(f"{o['symbol']}: analysis failed")
    lines.append(f"\n({quota_msg})\n/signal PAIR for the full analysis.\n{DISCLAIMER}")
    await safe_reply(message, "\n".join(lines))


async def _chat_user(update: Update):
    """The platform account behind this chat (registers one on first use)."""
    tg = update.effective_user
    return await asyncio.to_thread(
        get_or_register_telegram_user,
        str(update.effective_chat.id),
        tg.username if tg else None,
        tg.first_name if tg else None,
    )


async def setbalance_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await safe_reply(update.message, "Usage: /setbalance 1000")
        return
    try:
        bal = float(context.args[0].replace(",", ""))
        if bal <= 0:
            raise ValueError("positive required")
    except ValueError:
        await safe_reply(update.message, "Balance must be a positive number.")
        return
    _prefs(str(update.effective_chat.id))["balance"] = bal
    from services.shared_profile import set_balance
    user = await _chat_user(update)
    await asyncio.to_thread(set_balance, user.id, bal)
    await safe_reply(update.message, f"Balance set to ${bal:.2f} (also used by the web app).")


async def setrisk_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await safe_reply(update.message, "Usage: /setrisk 0.5  (percent of balance)")
        return
    try:
        risk = float(str(context.args[0]).removesuffix("%"))
        if not 0 < risk <= 5:
            raise ValueError("range")
    except ValueError:
        await safe_reply(update.message, "Risk must be between 0 and 5 (%).")
        return
    _prefs(str(update.effective_chat.id))["risk_pct"] = risk
    from services.shared_profile import set_risk_pct
    user = await _chat_user(update)
    await asyncio.to_thread(set_risk_pct, user.id, risk)
    await safe_reply(update.message, f"Risk per trade set to {risk}% (also used by the web app).")


async def target_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await safe_reply(update.message, "Usage: /target 2  (daily profit %)")
        return
    try:
        tgt = float(str(context.args[0]).removesuffix("%"))
        if not 0 < tgt <= 20:
            raise ValueError("range")
    except ValueError:
        await safe_reply(update.message, "Target must be between 0 and 20 (%).")
        return
    _prefs(str(update.effective_chat.id))["daily_target_pct"] = tgt
    if await _save_pref(update, {"daily_target_pct": tgt}) is not None:
        await safe_reply(update.message, f"Daily profit target set to {tgt}% (web and Telegram)")


async def _save_pref(update: Update, patch: dict) -> dict | None:
    """Validate + save a preference for this chat's account; replies with the error."""
    from services.shared_profile import set_preferences
    user = await _chat_user(update)
    try:
        return await asyncio.to_thread(set_preferences, user.id, patch)
    except (TypeError, ValueError) as exc:
        await safe_reply(update.message, f"Not saved: {exc}")
        return None


def _settings_text(p: dict) -> str:
    from engine.strictness import describe, for_confidence
    tfs = p.get("timeframes") if p.get("timeframe_mode") == "custom" else None
    strict = for_confidence(p["min_confidence"])
    return (
        "Your analysis settings (shared with the website):\n"
        f"Strategy: {STRATEGY_LABELS.get(p['strategy'], p['strategy'])}\n"
        f"Style: {STYLE_LABELS.get(p['trading_style'], p['trading_style'])}\n"
        f"Timeframes: {' > '.join(tfs[k] for k in ('bias', 'structure', 'entry', 'execution')) if tfs else 'auto (by style)'}\n"
        f"Min confidence: {p['min_confidence']}%\n  {describe(strict)}\n"
        f"Daily target: {p['daily_target_pct']}% | Max daily loss: {p['max_daily_loss_pct']}%\n\n"
        "Change: /strategy smc|ict|both  /style scalp|intraday|daily  /tf auto | /tf 4h 1h 15m 5m  /confidence 40-90"
    )


STRATEGY_LABELS = {"both": "SMC + ICT", "smc": "SMC only", "ict": "ICT only"}
STYLE_LABELS = {"scalping": "Scalp", "intraday": "Intraday", "swing": "Daily / swing"}


async def settings_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from services.shared_profile import get_preferences
    user = await _chat_user(update)
    p = await asyncio.to_thread(get_preferences, user.id)
    await safe_reply(update.message, _settings_text(p))


async def strategy_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await safe_reply(update.message, "Usage: /strategy smc | ict | both")
        return
    p = await _save_pref(update, {"strategy": context.args[0].lower()})
    if p:
        await safe_reply(update.message, f"Strategy set to {STRATEGY_LABELS[p['strategy']]}.")


async def style_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await safe_reply(update.message, "Usage: /style scalp | intraday | daily")
        return
    p = await _save_pref(update, {"trading_style": context.args[0].lower()})
    if p:
        await safe_reply(update.message, f"Trading style set to {STYLE_LABELS.get(p['trading_style'], p['trading_style'])}.")


async def tf_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = [a.lower() for a in (context.args or [])]
    if args == ["auto"]:
        p = await _save_pref(update, {"timeframe_mode": "auto", "timeframes": None})
        if p:
            await safe_reply(update.message, "Timeframes: automatic, chosen by your trading style.")
        return
    if len(args) != 4:
        await safe_reply(
            update.message,
            "Usage: /tf BIAS STRUCTURE ENTRY EXECUTION, highest first.\n"
            "Example: /tf 4h 1h 15m 5m   or   /tf auto\nTimeframes: daily 4h 1h 30m 15m 5m 1m",
        )
        return
    tfs = dict(zip(("bias", "structure", "entry", "execution"), args))
    try:
        from engine.trading_style import normalize_breakdown
        tfs = normalize_breakdown(tfs)
    except (TypeError, ValueError) as exc:
        await safe_reply(update.message, f"Not saved: {exc}")
        return
    p = await _save_pref(update, {"timeframe_mode": "custom", "timeframes": tfs})
    if p:
        await safe_reply(update.message, "Custom breakdown saved: " + " > ".join(args))


async def confidence_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from engine.strictness import describe, for_confidence
    if not context.args:
        await safe_reply(
            update.message,
            "Usage: /confidence 55\nLower = more (riskier) trades, higher = stricter rules.\n"
            "35-44 very aggressive, 45-54 aggressive, 55-69 standard, 70-90 strict.",
        )
        return
    try:
        value = float(str(context.args[0]).removesuffix("%"))
    except ValueError:
        await safe_reply(update.message, "Send a number, e.g. /confidence 60")
        return
    p = await _save_pref(update, {"min_confidence": value})
    if p:
        await safe_reply(update.message, describe(for_confidence(p["min_confidence"])))


async def news_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    symbol = context.args[0] if context.args else "EURUSD"
    try:
        from core.news.risk import evaluate_news
        assessment = await asyncio.to_thread(evaluate_news, normalize_symbol(symbol), None)
        lines = [f"News for {symbol}: risk={assessment.risk}"]
        for item in (assessment.items or [])[:8]:
            lines.append(f"• {item.get('title')} ({item.get('impact')})")
        if len(lines) == 1:
            lines.append("No upcoming calendar items from configured provider.")
        await safe_reply(update.message, "\n".join(lines))
    except Exception as exc:
        await safe_reply(update.message, f"News lookup failed: {exc}")


def _ideal_entry_text(check: dict) -> str:
    ideal = check.get("ideal_entry")
    if not ideal:
        return f"\n\n{check['ideal_note']}" if check.get("ideal_note") else ""
    rr_now = f", 1:{ideal['rr_now']} at the current price" if ideal.get("rr_now") is not None else ""
    return (
        f"\n\nIDEAL ENTRY: {ideal['order']} @ {ideal['price']} "
        f"(good zone {ideal['zone'][0]} - {ideal['zone'][1]})\n"
        f"SL {ideal['stop_loss']}  TP {ideal['take_profit']}  R:R 1:{ideal['rr_ideal']} at ideal{rr_now}\n"
        f"{ideal['how']}"
    )


async def wallet_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Paper wallet: balance, open trades and the last results (same data as the web)."""
    from services.paper_wallet import wallet_summary

    user = await _chat_user(update)
    if not user:
        return
    w = await asyncio.to_thread(wallet_summary, user.id, 10)

    def money(v):
        return "n/a" if v is None else f"${v:,.2f}"

    lines = [
        "Paper wallet: " + (money(w["balance"]) if w["balance"] is not None else "balance not set - /setbalance 1000"),
        f"Risk per trade: {w['risk_pct']}%" if w["risk_pct"] is not None else "",
        f"Realized P&L: {money(w['realized_pnl'])} ({w['wins']} won / {w['losses']} lost)",
    ]
    if w["open"]:
        lines.append("\nOpen:")
        lines += [
            f"- {p['symbol']} {p['side']} {p['lot_size']} lots: risk {money(p['risk_amount'])}"
            f" -> reward {money(p['reward_amount'])}"
            for p in w["open"]
        ]
    done = [p for p in w["positions"] if p["status"] in ("won", "lost")][:5]
    if done:
        lines.append("\nLast results:")
        lines += [
            f"- {p['symbol']} {p['side']} {'target' if p['status'] == 'won' else 'stop'}: "
            f"{'+' if p['pnl'] > 0 else ''}{money(p['pnl'])} -> balance {money(p['balance_after'])}"
            for p in done
        ]
    lines.append("\nMark a signal as entered to size it from your balance; the balance updates at the stop or target.")
    await safe_reply(update.message, "\n".join(x for x in lines if x))


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from services.shared_profile import get_preferences, get_trading_profile, user_stats

    prefs = _prefs(str(update.effective_chat.id))
    user = await _chat_user(update)
    profile = await asyncio.to_thread(get_trading_profile, user.id)
    saved = await asyncio.to_thread(get_preferences, user.id)
    stats = await asyncio.to_thread(user_stats, user.id, 30)
    balance = profile["balance"]
    win_rate = f"{stats['win_rate']}%" if stats["win_rate"] is not None else "n/a (no resolved trades yet)"
    await safe_reply(
        update.message,
        "Your account (shared with the web app):\n"
        f"Balance: {'$' + format(balance, ',.2f') if balance else 'not set - /setbalance 1000'}\n"
        f"Risk per trade: {profile['risk_pct']}%\n"
        f"Daily target: {saved['daily_target_pct']}% | Min confidence: {saved['min_confidence']}%\n"
        f"Paused: {prefs['paused']}\n\n"
        f"Last 30 days: {stats['analyses']} analyses, {stats['trade_signals']} trade signals\n"
        f"Resolved: {stats['resolved']} (wins {stats['wins']}, losses {stats['losses']})\n"
        f"Win rate: {win_rate} | Avg R: {stats['avg_r'] if stats['avg_r'] is not None else 'n/a'}\n\n"
        "Results are measured against the market (TP/SL or the 4h exit), not self-reported.\n"
        "/history shows your latest signals.",
    )


async def request_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/request [amount] [reason]  - ask an admin for more predictions."""
    from services.quota_requests import MAX_REQUEST_AMOUNT, QuotaRequestError, create_request, list_for_user

    user = await _chat_user(update)
    if not context.args:
        rows = await asyncio.to_thread(list_for_user, user.id, 5)
        lines = [
            f"You have {user.signals_remaining} predictions left.",
            f"Ask for more: /request 20 optional reason (max {MAX_REQUEST_AMOUNT}).",
        ]
        for r in rows:
            granted = f" +{r['granted_amount']}" if r["granted_amount"] else ""
            lines.append(f"#{r['id']} asked {r['requested_amount']}: {r['status']}{granted}")
        await safe_reply(update.message, "\n".join(lines))
        return
    reason = " ".join(context.args[1:]) or None
    try:
        row = await asyncio.to_thread(create_request, user.id, context.args[0], reason, "telegram")
    except QuotaRequestError as exc:
        await safe_reply(update.message, f"Could not send request: {exc}")
        return
    await safe_reply(
        update.message,
        f"Request #{row['id']} for {row['requested_amount']} predictions sent. "
        "You'll get a message here when an admin decides.",
    )


async def history_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from services.shared_profile import user_history

    user = await _chat_user(update)
    rows = await asyncio.to_thread(user_history, user.id, 10)
    if not rows:
        await safe_reply(update.message, "No signals yet. Try /pairs to pick a pair.")
        return
    lines = ["Your last signals (web + Telegram):"]
    for r in rows:
        when = (r["when"] or "")[:16].replace("T", " ")
        conf = f"{float(r['confidence']) * 100:.0f}%" if r["confidence"] is not None and r["confidence"] <= 1 else (r["confidence"] or "-")
        outcome = r["outcome"] or ("pending" if r["status"] in ("pending", "awaiting_feedback") else r["status"])
        r_txt = f" ({r['r_multiple']:+.2f}R)" if r["r_multiple"] is not None else ""
        lines.append(f"#{r['id']} {when} {r['symbol']} {r['action']} conf {conf} -> {outcome}{r_txt}")
    await safe_reply(update.message, "\n".join(lines))


async def pause_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    prefs = _prefs(str(update.effective_chat.id))
    arg = (context.args[0].lower() if context.args else "")
    if arg in {"off", "0", "false", "resume"}:
        prefs["paused"] = False
        await safe_reply(update.message, "Resumed — signals enabled.")
    elif arg in {"on", "1", "true"} or not arg:
        prefs["paused"] = True
        await safe_reply(update.message, "Paused — use /pause off to resume.")
    else:
        await safe_reply(update.message, "Usage: /pause [on|off]")


async def pairs_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from services.pair_ranking import SORT_METHODS
    sort = (context.args[0].lower() if getattr(context, "args", None) else "tradeable")
    if sort not in SORT_METHODS:
        await safe_reply(
            update.message,
            "Sort options: " + ", ".join(f"/pairs {k} ({v})" for k, v in SORT_METHODS.items()),
        )
        return
    ranked = await asyncio.to_thread(_ranked_pairs, sort, live=True)
    header = f"Pairs - {SORT_METHODS[sort]}"
    if ranked.get("market_closed"):
        header += "\nMarket is closed (weekend)."
    elif sort == "tradeable" and ranked["details"]:
        top = ranked["details"][0]
        header += f"\nTop now: {top['symbol']} ({top['score']}/100: {'; '.join(top['reasons'][:2])})"
    header += "\nOther orders: /pairs alphabetic | majors | spread | volatility | popular"
    await safe_reply(update.message, header, reply_markup=_pair_keyboard(ranked["pairs"]))


def parse_lot_command_args(args) -> tuple[str, float, float]:
    if len(args) != 3:
        raise ValueError("Usage: /lot EURUSD 1000 1%")
    symbol_raw, balance_raw, risk_raw = args
    symbol = normalize_symbol(symbol_raw)
    supported = {normalize_symbol(pair) for pair in get_supported_pairs()}
    supported.add("XAUUSD")
    if symbol not in supported:
        raise ValueError(f"Unsupported symbol: {symbol}")
    try:
        balance = float(str(balance_raw).replace(",", "").strip())
        risk_pct = float(str(risk_raw).strip().removesuffix("%"))
    except ValueError as exc:
        raise ValueError("Balance and risk must be numbers, for example /lot EURUSD 1000 1%") from exc
    if not math.isfinite(balance) or balance <= 0:
        raise ValueError("Balance must be a positive number")
    if not math.isfinite(risk_pct) or not 0 < risk_pct <= 10:
        raise ValueError("Risk percentage must be greater than 0% and no more than 10%")
    return symbol, balance, risk_pct


async def lot_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        symbol, balance, risk_pct = parse_lot_command_args(context.args)
        result = await asyncio.to_thread(
            calculate_lot_from_market, symbol, balance, risk_pct
        )
    except (ValueError, TypeError) as exc:
        await safe_reply(update.message, f"Lot calculation failed: {exc}")
        return
    except Exception as exc:
        log.exception("Telegram lot calculation failed for %s", context.args[:1])
        await safe_reply(update.message, "Lot calculation is temporarily unavailable. Please try again.")
        return
    await safe_reply(
        update.message,
        f"Risk sizing - {result['symbol']}\n\n"
        f"Balance: ${result['balance']:.2f}\n"
        f"Risk: {result['risk_pct']:.2f}% (${result['requested_risk_amount']:.2f})\n"
        f"Entry: {result['entry']}\n"
        f"Stop Loss: {result['stop_loss']} ({result['sl_pips']} pips, {result['stop_method']})\n"
        f"Pip value: ${result['pip_value_per_lot_usd']:.2f}/lot\n"
        f"Recommended lot size: {result['lot_size']:.2f}\n"
        f"Position size: {result['position_size']:.2f} units\n"
        f"Data source: {result['data_source']}"
    )


async def _clear_webhook_for_polling(bot: Bot) -> bool:
    """Drop any webhook so long-polling (getUpdates) is allowed."""
    from utils.telegram_http import is_telegram_network_error

    try:
        deleted = await bot.delete_webhook(drop_pending_updates=True)
        if deleted:
            log.info("Removed active Telegram webhook — switching to long polling.")
        return bool(deleted)
    except Exception as exc:
        if is_telegram_network_error(exc):
            log.warning("Could not clear Telegram webhook (network): %s", exc)
        else:
            log.warning("Could not clear Telegram webhook: %s", exc)
        return False


# During a deploy the old server keeps polling until the new one is healthy and it has shut
# down, so Telegram reports a conflict for a minute or two. Polling recovers by itself.
CONFLICT_GRACE_SECONDS = 300
_conflict = {"since": 0.0, "last": 0.0, "reported": False}


class _HideConflicts(logging.Filter):
    """The library logs every conflict as an error; _on_conflict reports them once."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "Conflict: terminated by other getUpdates" not in record.getMessage()


for _name in ("telegram.ext.Updater", "telegram.ext._updater"):
    logging.getLogger(_name).addFilter(_HideConflicts())


async def _on_conflict(err: Conflict, bot: Bot) -> None:
    if "webhook" in str(err).lower():
        log.warning("A Telegram webhook blocks polling; removing it.")
        await _clear_webhook_for_polling(bot)
        return
    now = time.monotonic()
    if not _conflict["last"] or now - _conflict["last"] > CONFLICT_GRACE_SECONDS:
        _conflict.update(since=now, reported=False)
        log.info("Another copy of the Telegram bot is still polling. Normal for a few minutes "
                 "after a deploy, while the old server shuts down.")
    _conflict["last"] = now
    if not _conflict["reported"] and now - _conflict["since"] >= CONFLICT_GRACE_SECONDS:
        _conflict["reported"] = True
        log.error(
            "Another copy of this Telegram bot has been running for over %d minutes with the same "
            "token, so messages are split between the two. Stop the other copy: an old Render "
            "service, or a computer running the bot.", CONFLICT_GRACE_SECONDS // 60,
        )


async def _post_init(application):
    await _clear_webhook_for_polling(application.bot)


async def _on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    err = context.error
    if isinstance(err, Conflict):
        await _on_conflict(err, context.application.bot)
        return
    if isinstance(err, (TimedOut, NetworkError)):
        log.warning("Telegram network error (transient): %s", err)
        return
    from sqlalchemy.exc import OperationalError as DatabaseOperationalError
    if isinstance(err, DatabaseOperationalError):
        log.error("Database unavailable while handling a Telegram update: %s", getattr(err, "orig", err))
        message = getattr(update, "effective_message", None)
        if message is not None:
            await safe_reply(
                message,
                "SmartFlow is temporarily unavailable (database offline). Please try again later.",
            )
        return
    log.exception("Telegram bot handler error", exc_info=err)


def is_user_allowed(user_id: int | None, allowed: frozenset[int] | None = None) -> bool:
    """TELEGRAM_ALLOWED_USER_IDS gate; an empty list leaves the bot open."""
    allowed = TELEGRAM_ALLOWED_USER_IDS if allowed is None else allowed
    if not allowed:
        return True
    return user_id is not None and int(user_id) in allowed


async def _allowlist_gate(update: object, context: ContextTypes.DEFAULT_TYPE):
    """Runs before every handler; stops updates from users not on the allowlist."""
    user = getattr(update, "effective_user", None)
    if is_user_allowed(getattr(user, "id", None)):
        return
    log.warning("Telegram update from non-allowed user id=%s ignored", getattr(user, "id", None))
    message = getattr(update, "effective_message", None)
    if message is not None:
        await safe_reply(message, "This bot is private. Ask the owner to add your Telegram user ID.")
    raise ApplicationHandlerStop


def build_application():
    request = build_httpx_request()
    updates_request = build_httpx_request_for_updates()
    application = (
        ApplicationBuilder()
        .token(TELEGRAM_BOT_TOKEN)
        .request(request)
        .get_updates_request(updates_request)
        .post_init(_post_init)
        .build()
    )
    application.add_handler(TypeHandler(Update, _allowlist_gate), group=-1)
    if not TELEGRAM_ALLOWED_USER_IDS:
        log.warning("TELEGRAM_ALLOWED_USER_IDS is empty - the bot answers anyone who finds it.")
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("predict", predict_command))
    application.add_handler(CommandHandler("signal", signal_command))
    application.add_handler(CommandHandler("scan", scan_command))
    application.add_handler(CommandHandler("best", scan_command))
    application.add_handler(CommandHandler("settings", settings_command))
    application.add_handler(CommandHandler("strategy", strategy_command))
    application.add_handler(CommandHandler("style", style_command))
    application.add_handler(CommandHandler("tf", tf_command))
    application.add_handler(CommandHandler("confidence", confidence_command))
    application.add_handler(CommandHandler("setbalance", setbalance_command))
    application.add_handler(CommandHandler("setrisk", setrisk_command))
    application.add_handler(CommandHandler("target", target_command))
    application.add_handler(CommandHandler("news", news_command))
    application.add_handler(CommandHandler("stats", stats_command))
    application.add_handler(CommandHandler("wallet", wallet_command))
    application.add_handler(CommandHandler("history", history_command))
    application.add_handler(CommandHandler("request", request_command))
    application.add_handler(CommandHandler("pause", pause_command))
    application.add_handler(CommandHandler("pairs", pairs_command))
    application.add_handler(CommandHandler("link", link_command))
    application.add_handler(CommandHandler("unlink", unlink_command))
    application.add_handler(CommandHandler("feedback", feedback_command))
    application.add_handler(CommandHandler("lot", lot_command))
    application.add_handler(CallbackQueryHandler(handle_pair_selection, pattern=r"^predict:"))
    application.add_handler(CallbackQueryHandler(handle_spend_answer, pattern=r"^go:"))
    application.add_error_handler(_on_error)
    return application


def _prepare_event_loop(in_thread: bool) -> asyncio.AbstractEventLoop:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    return loop


async def _bootstrap_polling():
    """Delete webhook before Application.run_polling (belt-and-suspenders)."""
    request = build_httpx_request()
    bot = Bot(TELEGRAM_BOT_TOKEN, request=request)
    await bot.initialize()
    try:
        await _clear_webhook_for_polling(bot)
    finally:
        await bot.shutdown()


def run_bot(in_thread: bool = False) -> bool:
    """Start polling. Returns True if polling ran; False if network unavailable."""
    if not TELEGRAM_BOT_TOKEN:
        log.warning("TELEGRAM_BOT_TOKEN not set - bot disabled.")
        return False

    from utils.telegram_http import is_telegram_network_error, telegram_api_reachable

    if not telegram_api_reachable():
        log.warning(
            "Telegram API unreachable — skipping bot start. "
            "Use TELEGRAM_PROXY_URL if blocked, or TELEGRAM_BOT_ENABLED=false to disable."
        )
        return False

    loop = _prepare_event_loop(in_thread)
    try:
        loop.run_until_complete(_bootstrap_polling())
    except Exception as exc:
        if is_telegram_network_error(exc):
            log.warning("Telegram bootstrap failed (network): %s", exc)
            return False
        raise

    application = build_application()
    log.info("Telegram bot polling started.")
    try:
        if in_thread:
            application.run_polling(
                stop_signals=None,
                drop_pending_updates=True,
                close_loop=False,
            )
        else:
            application.run_polling(drop_pending_updates=True)
        return True
    except Exception as exc:
        if is_telegram_network_error(exc):
            log.warning("Telegram polling stopped (network): %s", exc)
            return False
        raise


if __name__ == "__main__":
    run_bot()
