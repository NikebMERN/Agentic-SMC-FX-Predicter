# tests/test_execution_guard.py
from services.execution_guard import (
    assert_can_submit_broker_order,
    auto_open_trades_enabled,
    live_trading_enabled,
    paper_mode,
)


def test_defaults_are_paper_safe():
    assert live_trading_enabled() is False
    assert paper_mode() is True
    assert auto_open_trades_enabled() is False
    gate = assert_can_submit_broker_order("test")
    assert gate["allowed"] is False
    assert gate["mode"] == "paper"


def test_live_flag_can_be_enabled(monkeypatch):
    import utils.config as cfg
    monkeypatch.setattr(cfg, "LIVE_TRADING", True)
    monkeypatch.setattr(cfg, "PAPER_TRADING", False)
    assert live_trading_enabled() is True
    gate = assert_can_submit_broker_order("test-live")
    assert gate["allowed"] is True
    assert gate["mode"] == "live"
