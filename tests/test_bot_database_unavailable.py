# tests/test_bot_database_unavailable.py
"""Bot behaviour when the database host is unreachable (e.g. Aiven service powered off)."""
import asyncio
from types import SimpleNamespace

from sqlalchemy.exc import OperationalError


WINDOWS_DNS_ERROR = (
    "(2003, \"Can't connect to MySQL server on 'db.example.aivencloud.com' "
    "([Errno 11001] getaddrinfo failed)\")"
)


def test_startup_hint_recognises_windows_dns_failure(monkeypatch):
    import utils.config as cfg
    monkeypatch.setattr(cfg, "DATABASE_URL", "mysql+pymysql://u:p@db.example.aivencloud.com:3306/x")
    from run import _database_startup_hint

    hint = _database_startup_hint(Exception(WINDOWS_DNS_ERROR))
    assert "db.example.aivencloud.com" in hint
    assert "does not resolve" in hint


def test_bot_refuses_to_start_when_database_unreachable(monkeypatch):
    import run

    class BrokenEngine:
        def connect(self):
            raise OperationalError("SELECT 1", {}, Exception(WINDOWS_DNS_ERROR))

    monkeypatch.setattr("db.session.engine", BrokenEngine())
    called = []
    monkeypatch.setattr(run, "init_database", lambda: called.append(True))
    assert run.database_ready_for_bot() is False
    assert called == []


def test_bot_starts_when_database_reachable(monkeypatch):
    import run

    called = []
    monkeypatch.setattr(run, "init_database", lambda: called.append(True) or True)
    assert run.database_ready_for_bot() is True
    assert called == [True]


def test_handler_replies_instead_of_traceback_on_database_error(monkeypatch):
    import bot

    replies = []

    async def fake_safe_reply(message, text, **kwargs):
        replies.append(text)

    monkeypatch.setattr(bot, "safe_reply", fake_safe_reply)
    update = SimpleNamespace(effective_message=object())
    context = SimpleNamespace(error=OperationalError("SELECT 1", {}, Exception(WINDOWS_DNS_ERROR)))

    asyncio.run(bot._on_error(update, context))

    assert len(replies) == 1
    assert "database offline" in replies[0]


def test_allowlist_open_when_empty_and_restrictive_when_set():
    from bot import is_user_allowed

    assert is_user_allowed(123, frozenset()) is True
    assert is_user_allowed(123, frozenset({123, 456})) is True
    assert is_user_allowed(789, frozenset({123, 456})) is False
    assert is_user_allowed(None, frozenset({123})) is False


def test_allowlist_gate_blocks_and_replies(monkeypatch):
    import pytest
    from telegram.ext import ApplicationHandlerStop
    import bot

    monkeypatch.setattr(bot, "TELEGRAM_ALLOWED_USER_IDS", frozenset({1}))
    replies = []

    async def fake_safe_reply(message, text, **kwargs):
        replies.append(text)

    monkeypatch.setattr(bot, "safe_reply", fake_safe_reply)
    stranger = SimpleNamespace(effective_user=SimpleNamespace(id=2), effective_message=object())
    with pytest.raises(ApplicationHandlerStop):
        asyncio.run(bot._allowlist_gate(stranger, SimpleNamespace()))
    assert replies and "private" in replies[0]

    owner = SimpleNamespace(effective_user=SimpleNamespace(id=1), effective_message=object())
    asyncio.run(bot._allowlist_gate(owner, SimpleNamespace()))  # no exception
