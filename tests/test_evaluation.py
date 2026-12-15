# tests/test_evaluation.py
import pandas as pd


def _df(prices):
    return pd.DataFrame({"Open": prices, "High": [p + 0.0002 for p in prices],
                         "Low": [p - 0.0002 for p in prices], "Close": prices})


def test_reverse_baseline_mirrors_trade():
    from engine.evaluation import reverse_baseline
    df = _df([1.1000, 1.1000, 1.1010, 1.1030, 1.1050])
    trade = {"entry_bar": 1, "side": "BUY", "fill": 1.1001, "sl_dist": 0.0010, "tp_dist": 0.0020,
             "r_multiple": 2.0, "outcome": "win", "confidence": 0.7}
    base = reverse_baseline(df, [trade], cost=0.0001, max_hold_bars=3)
    assert base["trades"] == 1 and base["expectancy_r"] == -1.0  # SELL stopped out by the rally


def test_calibration_buckets_and_brier():
    from engine.evaluation import calibration
    trades = [{"confidence": 0.65, "outcome": "win"}] * 3 + [{"confidence": 0.65, "outcome": "loss"}]
    cal = calibration(trades)
    row = cal["reliability"][0]
    assert row["bucket"] == "0.6-0.7" and row["realized_win_rate"] == 0.75 and row["trades"] == 4
    assert 0 < cal["brier_score"] < 0.25


def test_small_sample_verdict():
    from engine.evaluation import evaluate
    df = _df([1.1] * 10)
    out = evaluate(df, [], cost=0.0, max_hold_bars=2)
    assert out["verdict"].startswith("insufficient")
    assert "not run" in out["fundamentals_baseline"]
