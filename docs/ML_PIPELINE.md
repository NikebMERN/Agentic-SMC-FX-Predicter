# ML and feedback pipeline

ML estimates signal quality; it does not predict direction independently and
cannot override the rule engine.

Features are versioned through `ml/feature_schema.py`. Training applies
selection, imbalance handling, calibration, walk-forward validation and
recency weighting. Prediction confidence passes through `engine/ml_gate.py`,
which can veto or reduce confidence while preserving the rules decision.

Feedback is untrusted on receipt. The system compares candles, broker evidence,
trade duration, SL/TP traversal, duplicate payloads and statistical
consistency. Records move through pending, approved, rejected and gold
governance tiers. Dataset manifests are immutable, comparable and promotable.

The training collector (`services/training_collector.py`) analyzes 5 of its (up to
20) pairs every 15 minutes, in turn, and saves the setups it finds, at most one per pair every 4 hours. Admins turn it
on or off and pick its pairs under ML operations. Its setups belong to no user
and are left out of accuracy and performance figures.

Training mode (`services/training_autopilot.py`): in automatic mode (default) the same
15-minute check approves clean, market-verified records and retrains after 50 new ones, or
after 7 days if any arrived, at most once a day. In manual mode the admin does both.

One model per market group, timeframe and style (`ml/scopes.py`), because single pairs
collect too few setups. The name shows what a model learned from:

| Prefix | Trained on | Stored as | Used for |
| --- | --- | --- | --- |
| `FX-` | currency pairs only | `FX` | currency pairs |
| `XAU-` | gold only | `XAUUSD` | gold |
| `MIX-` | currencies and gold | `ALL` | either, when its own model has no champion |

Walk-forward uses 45-day training and 7-day test windows. While the history is shorter
than that (but at least 5 days), it trains on the older records and tests on the newer
ones in up to four steps. The promotion gate is the same in both cases.

Live win rate (`services/model_live.py`, Models page): each model scores every setup made
after its training data ended; the win rate counts the ones it accepts (P(win) of 0.6 or
more), next to the win rate of all setups.

Retraining requires minimum sample volume, multiple markets and strategies,
and sufficient quality. Candidate and active models are compared with win
rate, profit factor, expectancy, drawdown, precision, recall, F1 and Sharpe.
Promotion requires statistical improvement. Rollback activates a previous
registered version; datasets and models are never overwritten.

Production still requires external object storage so every API/worker instance
can load the same verified model artifact.
