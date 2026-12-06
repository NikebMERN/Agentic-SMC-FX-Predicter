# tests/test_risk_service.py
from services.risk import REASON_ACCOUNT_TOO_SMALL, size_trade


def test_size_trade_floors_lots_and_returns_envelope():
    sized = size_trade(
        symbol="EURUSD",
        entry=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        balance=10_000,
        risk_pct=1.0,
        leverage=100,
    )
    assert sized["action"] == "OK"
    assert sized["lots"] >= 0.01
    assert sized["lots"] == round(sized["lots"], 2)
    assert sized["risk_$"] > 0
    assert sized["potential_profit_$"] > 0
    assert sized["margin_required"] > 0
    assert sized["expected_hold_time"] > 0


def test_size_trade_rejects_tiny_account_wide_sl():
    # 0.01 lot on a 100-pip SL is ~$10 risk; 0.5% of $50 = $0.25 → >2× → NO_TRADE
    sized = size_trade(
        symbol="EURUSD",
        entry=1.1000,
        stop_loss=1.0900,
        take_profit=1.1200,
        balance=50,
        risk_pct=0.5,
        leverage=50,
    )
    assert sized["action"] == "NO_TRADE"
    assert sized["reason"] == REASON_ACCOUNT_TOO_SMALL


def test_size_trade_jpy_pair():
    sized = size_trade(
        symbol="USDJPY",
        entry=150.00,
        stop_loss=149.50,
        take_profit=151.00,
        balance=5000,
        risk_pct=1.0,
    )
    assert sized["action"] in ("OK", "NO_TRADE")
    if sized["action"] == "OK":
        assert sized["sl_pips"] == 50.0


def test_daily_loss_kill_switch():
    sized = size_trade(
        symbol="EURUSD",
        entry=1.1,
        stop_loss=1.095,
        take_profit=1.11,
        balance=1000,
        risk_pct=1.0,
        realized_pnl_today=-40,  # 4% > 3% daily limit
    )
    assert sized["action"] == "NO_TRADE"
    assert "daily loss" in sized["reason"]


def test_app_risk_lot_size_uses_service():
    from app import risk_lot_size
    lots = risk_lot_size(10000, 0.01, 1.1, 1.095, "EURUSD", take_profit=1.11)
    assert lots >= 0.01
    tiny = risk_lot_size(50, 0.005, 1.1, 1.09, "EURUSD", take_profit=1.12)
    assert tiny == 0.0
