# services/trade_service.py
from db.session import SessionLocal
from db.models import Trade, Account
from datetime import datetime
from engine.data import get_latest_price

OUTCOME_WIN = 10
OUTCOME_LOSS = -5
OUTCOME_NEUTRAL = 0

def pip_value_per_lot(symbol: str, entry: float | None = None) -> float:
    """USD pip value per standard lot (JPY + cross conversion via cached rates)."""
    from services.risk import pip_value_per_lot_usd
    value, _approx = pip_value_per_lot_usd(symbol, entry)
    return float(value)

def open_trade(user_id: int, account_id: int, symbol: str, side: str, entry_price: float,
               stop_loss: float, take_profit: float | None, lot_size: float, confidence: float):
    from services.execution_guard import assert_can_submit_broker_order, log_decision

    # Local DB journal only. Broker routing is blocked unless LIVE_TRADING=true
    # (no broker adapter is wired yet — this guard documents the safety boundary).
    broker = assert_can_submit_broker_order(f"open_trade {symbol}")

    log_decision(
        symbol,
        {
            "action": side,
            "confidence": confidence,
            "entry": entry_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "reasoning": [
                f"open_trade lots={lot_size} mode={broker['mode']}",
                broker.get("reason") or "live broker submit permitted",
            ],
            "vetoes": [],
        },
        source="trade_service",
    )

    db = SessionLocal()
    try:
        trade = Trade(
            user_id=user_id,
            account_id=account_id,
            symbol=symbol,
            side=side.upper(),
            status='OPEN',
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            lot_size=lot_size,
            confidence=confidence
        )
        db.add(trade)
        db.commit()
        db.refresh(trade)
        return trade
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

def close_trade(trade_id: int, manual_close: bool = False):
    """
    Close a trade based on latest market data or user manual action.
    Scenarios:
    1. TP hit -> WIN
    2. SL hit -> LOSS
    3. Manual close -> calculate based on current price
    """
    db = SessionLocal()
    try:
        trade = db.query(Trade).filter(Trade.id == trade_id).first()
        if not trade:
            return None

        # Fetch latest market price for the symbol
        latest_price = get_latest_price(trade.symbol)
        if latest_price is None:
            latest_price = trade.entry_price  # fallback to entry price

        # Determine exit price based on scenario
        exit_price = None
        if not manual_close:
            # Check TP
            if trade.take_profit and (
                (trade.side.upper() == "BUY" and latest_price >= trade.take_profit) or
                (trade.side.upper() == "SELL" and latest_price <= trade.take_profit)
            ):
                exit_price = trade.take_profit
            # Check SL
            elif trade.stop_loss and (
                (trade.side.upper() == "BUY" and latest_price <= trade.stop_loss) or
                (trade.side.upper() == "SELL" and latest_price >= trade.stop_loss)
            ):
                exit_price = trade.stop_loss

        # Manual close or no TP/SL hit yet
        if exit_price is None:
            exit_price = latest_price

        # Calculate PnL
        pip_size = 0.01 if trade.symbol.upper().endswith("JPY") else 0.0001
        pip_val = pip_value_per_lot(trade.symbol, trade.entry_price)
        if trade.side.upper() == "BUY":
            pips = (exit_price - trade.entry_price) / pip_size
        else:
            pips = (trade.entry_price - exit_price) / pip_size
        pnl = pips * pip_val * trade.lot_size

        # Update trade
        trade.closed_at = datetime.utcnow()
        trade.status = "CLOSED"
        trade.pnl = round(pnl, 4)
        if pnl > 0:
            trade.outcome_score = OUTCOME_WIN
        elif pnl < 0:
            trade.outcome_score = OUTCOME_LOSS
        else:
            trade.outcome_score = OUTCOME_NEUTRAL

        # Update account balance
        acct = db.query(Account).filter(Account.id == trade.account_id).first()
        if acct:
            acct.balance = (acct.balance or 0) + pnl

        db.commit()
        db.refresh(trade)
        try:
            from services.feedback_service import record_trade_outcome
            record_trade_outcome(trade, None)
        except Exception:
            pass
        return trade

    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

def get_trades(user_id: int):
    """Return list of trades for a user (optionally filter by account)."""
    db = SessionLocal()
    try:
        trades = db.query(Trade).filter_by(user_id=user_id).all()
        return trades
    finally:
        db.close()

def get_trade_by_id(trade_id: int):
    db = SessionLocal()
    try:
        trade = db.query(Trade).filter(Trade.id == trade_id).first()
        return trade
    finally:
        db.close()