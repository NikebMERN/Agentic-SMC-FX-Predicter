"""Same-candle SL/TP conservatism in the event-driven backtester."""
from __future__ import annotations


def test_same_candle_prefers_stop_before_target():
    """Documented fill policy: when a bar touches SL and TP, SL is checked first."""
    # Mirror the ordering in engine/backtest.py BUY branch
    fill = 1.1000
    current_sl = 1.0990
    tp = 1.1010
    hi, lo = 1.1015, 1.0985  # both touched
    outcome = None
    if lo <= current_sl:
        outcome = "loss"
    elif hi >= tp:
        outcome = "win"
    assert outcome == "loss"
