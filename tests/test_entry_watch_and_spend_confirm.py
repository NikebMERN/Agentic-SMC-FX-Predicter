"""Entry watches (Telegram when a chosen signal becomes enterable, 1 prediction) and the
Telegram bot's "Are you sure?" step before anything that uses a prediction."""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from db.models import EntryWatch, User
from db.session import SessionLocal
from services.user_access import remaining_quota
from tests.helpers import auth, register_and_login
from tests.test_paper_wallet import _review


def _user(client, admin_token, name, quota=5):
    body = register_and_login(client, admin_token, username=name, email=f"{name}@test.local", password="Passw0rd!xyz")
    db = SessionLocal()
    try:
        db.query(User).filter(User.id == body["user_id"]).update({"signals_remaining": quota})
        db.commit()
    finally:
        db.close()
    return body["user_id"], body["token"]


def _status(wid):
    db = SessionLocal()
    try:
        return db.get(EntryWatch, wid).status
    finally:
        db.close()


def _watch(client, h, rid, price=None):
    # price far from the zone at creation, so the first check doesn't fire
    with patch("services.entry_watch._live_price", return_value=price):
        return client.post("/api/entry-watches", headers=h, json={"review_id": rid})


# ---------------- entry watches ----------------

def test_watch_costs_one_and_sends_enter_now_inside_the_zone(client, admin_token):
    from services.entry_watch import check_watches

    uid, token = _user(client, admin_token, "ewzone")
    h = auth(token)
    rid = _review(uid)  # BUY 1.1000, SL 1.0950, TP 1.1100 -> zone 1.09875-1.10125
    listed = client.get("/api/entry-watches", headers=h).get_json()
    assert [c["review_id"] for c in listed["candidates"]] == [rid]

    res = _watch(client, h, rid, price=1.1060)
    assert res.status_code == 201, res.get_json()
    w = res.get_json()["watch"]
    assert w["status"] == "watching" and w["zone"] == [1.09875, 1.10125]
    assert remaining_quota(uid) == 4

    sent = []
    with patch("services.notifier.notify_user", side_effect=lambda u, t: sent.append(t) or True):
        assert check_watches(prices={"EURUSD": 1.1050}) == 0  # still above the zone
        assert check_watches(prices={"EURUSD": 1.1005}) == 1
        assert check_watches(prices={"EURUSD": 1.1005}) == 0  # only once
    assert len(sent) == 1 and "ENTER NOW - EURUSD BUY" in sent[0]
    assert _status(w["id"]) == "notified" and remaining_quota(uid) == 4  # kept: it did its job
    notes = client.get("/notifications", headers=h).get_json()
    assert any("ENTER NOW" in (n.get("title") or "") for n in notes.get("notifications", notes if isinstance(notes, list) else []))


def test_watch_refunds_when_stop_or_target_comes_first_or_it_expires(client, admin_token):
    from services.entry_watch import check_watches

    uid, token = _user(client, admin_token, "ewrefund")
    h = auth(token)
    stop_w = _watch(client, h, _review(uid), price=1.1060).get_json()["watch"]["id"]
    target_w = _watch(client, h, _review(uid), price=1.1060).get_json()["watch"]["id"]
    assert remaining_quota(uid) == 3
    with patch("services.notifier.notify_user", return_value=True):
        check_watches(only_id=stop_w, prices={"EURUSD": 1.0940})
        check_watches(only_id=target_w, prices={"EURUSD": 1.1110})
        assert _status(stop_w) == "invalidated" and _status(target_w) == "invalidated"
        assert remaining_quota(uid) == 5

        exp_w = _watch(client, h, _review(uid), price=1.1060).get_json()["watch"]["id"]
        assert remaining_quota(uid) == 4
        check_watches(now=datetime.utcnow() + timedelta(days=1), prices={"EURUSD": 1.1005})
    assert _status(exp_w) == "expired" and remaining_quota(uid) == 5
    body = client.get("/api/entry-watches", headers=h).get_json()
    assert all(w["refunded"] for w in body["watches"])


def test_cancel_refunds_and_rules_are_enforced(client, admin_token):
    uid, token = _user(client, admin_token, "ewrules", quota=1)
    other, other_token = _user(client, admin_token, "ewother")
    h = auth(token)
    rid = _review(uid)

    assert _watch(client, auth(other_token), rid).status_code == 404  # not their signal
    wait = _review(uid, action="WAIT_FOR_CONFIRMATION")
    assert _watch(client, h, wait).status_code == 400
    old = _review(uid, at=datetime.utcnow() - timedelta(days=1))
    assert "expired" in _watch(client, h, old).get_json()["error"]

    wid = _watch(client, h, rid, price=1.1060).get_json()["watch"]["id"]
    assert remaining_quota(uid) == 0
    assert _watch(client, h, rid).status_code == 400  # already watching
    assert _watch(client, h, _review(uid)).status_code == 429  # no predictions left, nothing saved

    assert client.delete(f"/api/entry-watches/{wid}", headers=auth(other_token)).status_code == 404
    res = client.delete(f"/api/entry-watches/{wid}", headers=h)
    assert res.status_code == 200 and res.get_json()["signals_remaining"] == 1
    assert client.delete(f"/api/entry-watches/{wid}", headers=h).status_code == 409  # no double refund
    assert remaining_quota(uid) == 1


def test_watch_fires_at_once_when_price_already_in_zone(client, admin_token):
    uid, token = _user(client, admin_token, "ewnow")
    with patch("services.notifier.notify_user", return_value=True) as tg:
        res = _watch(client, auth(token), _review(uid), price=1.1001)
    assert res.get_json()["watch"]["status"] == "notified" and tg.called


# ---------------- Telegram: ask before spending ----------------

class _Msg:
    def __init__(self, chat_id=777, message_id=1):
        self.chat_id, self.message_id = chat_id, message_id
        self.replies, self.edits = [], []

    async def reply_text(self, text, **kw):
        self.replies.append((text, kw))
        return self

    async def edit_text(self, text, **kw):
        self.edits.append((text, kw))
        return self


def _buttons(kw):
    markup = kw.get("reply_markup")
    return [b.callback_data for row in markup.inline_keyboard for b in row] if markup else []


def test_bot_asks_before_signal_and_best(initialized_db):
    import bot
    from bot import get_or_register_telegram_user

    user = get_or_register_telegram_user("777", "tguser", "Tg")
    msg = _Msg()
    update = SimpleNamespace(message=msg, effective_user=SimpleNamespace(username="tguser", first_name="Tg"),
                             effective_chat=SimpleNamespace(id=777))
    with patch.object(bot, "_run_prediction", new=AsyncMock()) as run:
        asyncio.run(bot.predict_command(update, SimpleNamespace(args=["eurusd"])))
        assert not run.called  # nothing spent yet
    text, kw = msg.replies[-1]
    assert "Analyze EURUSD uses 1 prediction" in text and "Are you sure?" in text
    assert _buttons(kw) == ["go:predict:EURUSD", "go:cancel"]

    asyncio.run(bot.scan_command(update, SimpleNamespace(args=[])))
    assert _buttons(msg.replies[-1][1]) == ["go:best", "go:cancel"]
    assert remaining_quota(user.id) == user.signals_remaining


def test_bot_yes_runs_once_and_cancel_spends_nothing(initialized_db):
    import bot

    def tap(data, mid):
        query = SimpleNamespace(data=data, message=_Msg(message_id=mid), answer=AsyncMock(),
                                from_user=SimpleNamespace(username="tguser", first_name="Tg"))
        return SimpleNamespace(callback_query=query, effective_chat=SimpleNamespace(id=777),
                               effective_user=query.from_user), query

    ctx = SimpleNamespace(bot_data={})
    with patch.object(bot, "_run_prediction", new=AsyncMock()) as run:
        upd, _ = tap("go:predict:EURUSD", 10)
        asyncio.run(bot.handle_spend_answer(upd, ctx))
        asyncio.run(bot.handle_spend_answer(upd, ctx))  # double tap on the same message
        assert run.await_count == 1 and run.await_args.args[0] == "EURUSD"

        upd, q = tap("go:cancel", 11)
        asyncio.run(bot.handle_spend_answer(upd, ctx))
        assert "No prediction was used" in q.message.edits[-1][0] and run.await_count == 1


def test_bot_with_no_predictions_left_shows_no_yes_button(initialized_db):
    import bot
    from bot import get_or_register_telegram_user

    user = get_or_register_telegram_user("778", "broke", "B")
    db = SessionLocal()
    try:
        db.query(User).filter(User.id == user.id).update({"signals_remaining": 0})
        db.commit()
    finally:
        db.close()
    msg = _Msg(chat_id=778)
    asyncio.run(bot._ask_spend(user.id, "Analyze EURUSD", "go:predict:EURUSD", reply=msg))
    text, kw = msg.replies[-1]
    assert "quota exhausted" in text.lower() and _buttons(kw) == []
