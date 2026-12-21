# tests/test_bot_conflict.py
"""Two copies of the bot: quiet during a deploy, one clear error when it lasts."""
import asyncio
import logging

import pytest
from telegram.error import Conflict

import bot

OTHER = "terminated by other getUpdates request; make sure that only one bot instance is running"


@pytest.fixture
def conflict(monkeypatch):
    clock, cleared, lines = {"now": 1000.0}, [], []

    async def clear(b):
        cleared.append(b)

    monkeypatch.setattr(bot, "_clear_webhook_for_polling", clear)
    monkeypatch.setattr(bot.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(bot, "_conflict", {"since": 0.0, "last": 0.0, "reported": False})
    for level in ("info", "warning", "error"):
        monkeypatch.setattr(bot.log, level, lambda *a, _l=level, **k: lines.append(_l))

    def hit(at, text=OTHER):
        clock["now"] = 1000.0 + at
        asyncio.run(bot._on_conflict(Conflict(text), "bot"))

    return hit, lines, cleared


def test_deploy_overlap_is_one_info_line(conflict):
    hit, lines, cleared = conflict
    for t in range(0, 120, 10):
        hit(t)
    # Clearing the webhook would also throw away messages users sent meanwhile.
    assert lines == ["info"] and not cleared


def test_lasting_conflict_is_reported_once_and_again_after_recovery(conflict):
    hit, lines, _ = conflict
    for t in range(0, 900, 30):
        hit(t)
    assert lines == ["info", "error"]
    for t in range(5000, 5400, 30):
        hit(t)
    assert lines == ["info", "error"] * 2


def test_webhook_conflict_removes_the_webhook(conflict):
    hit, _, cleared = conflict
    hit(0, "can't use getUpdates method while webhook is active; use deleteWebhook to delete the webhook first")
    assert cleared == ["bot"]


def test_library_conflict_lines_are_hidden():
    import telegram.ext._updater as updater
    make = lambda text: updater._LOGGER.makeRecord("x", logging.ERROR, "f", 1, text, (), None)  # noqa: E731
    assert not updater._LOGGER.filter(make(f"Error while getting Updates: Conflict: {OTHER}"))
    assert updater._LOGGER.filter(make("Error while getting Updates: Bad Gateway"))
