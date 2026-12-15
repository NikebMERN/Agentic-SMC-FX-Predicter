# Production readiness report — 2026-12-15

What works, what is mocked, what is missing. Every claim below was checked in
code and by tests (348 passing) or by a live call against the OANDA practice API.

## 1. Works (verified)

| Area | Status | Where |
|---|---|---|
| Registration | No admin approval: register, sign in, use the app. A pending account is activated at first login. | `services/user_service.py`, `services/user_access.py` |
| Pair sorting | Sorts: tradeable now (default), A–Z, majors first, tightest live spread, most volatile, most analysed. Closed or halted pairs go to the bottom. Same order in web and Telegram (`/pairs spread`). | `services/pair_ranking.py` |
| Live risk planner | Sliders for risk % (synced with a $ input), stop distance and reward:risk (synced with a target-profit $ input). Shows lot, SL/TP prices, $ loss and $ profit live. Says "no trade" when 0.01 lot exceeds the risk budget, warns above the 3 % daily limit. | `smc-frontend/src/components/RiskPlanner.jsx` |
| Web ↔ Telegram | One wallet and risk % per user, stored on the default account: `/setbalance` and the web "Save wallet" change the same value. `/stats` and `/history` read the same outcome tables as the web. Web trade/WAIT signals are copied to the linked Telegram chat (`WEB_SIGNALS_TO_TELEGRAM`). | `services/shared_profile.py` |
| Quota requests | User asks (web Settings or `/request 20 reason`). Admin approves with an amount or rejects on the "Quota requests" page. Quota tops up atomically. User notified on web and Telegram. One pending request at a time, rate limited. | `services/quota_requests.py`, migration `009` |
| Feedback | Only asked for trades the user marked ENTERED. WAIT signals create a confirmation watch, and the user gets "READY TO ENTER" when the setup confirms. | `services/feedback_reminder.py`, `services/prediction_record.py` |
| Candles | Complete candles only, duplicates and unsorted rows rejected, bad ticks flagged, gaps counted (the weekend close is not a gap), stale feed blocks signals, closed market blocks signals. | `engine/data.py`, `engine/candle_validator.py` |
| Spread | Live OANDA bid/ask spread drives the spread gate. The stop is widened by the spread and never sits inside 3× spread. A sample is saved every 5 min per pair; backtests use the median of the samples once 20 exist. | `services/market_pricing.py`, `engine/confluence.py`, `engine/backtest.py` |
| Sentiment | OANDA position book and order book (majors) shown as context only, never an input to direction, confidence or size. "Unavailable" when OANDA does not publish a book. | `services/oanda_sentiment.py` |
| Safety | Paper or practice by default. No code path submits broker orders, and `LIVE_TRADING` must be set to true before one could. Kill switch: admin Settings `predictions_enabled` / `disabled_pairs`. Telegram allowlist. Daily loss limit 3 %, risk 1 % default. | `services/execution_guard.py` |
| Alerts | Admins are alerted (web + Telegram, max once an hour per issue) after 3 consecutive data-feed failures, when live pricing fails, and when 7 of the last 10 verified signals hit their stop. | `services/ops_alerts.py` |
| Times | `generated_at` and `last_candle_utc` are UTC. Candle analysis runs on the New York clock on purpose (ICT kill zones), stated in every result's `timezone` field. | `engine/pipeline.py` |

## 2. Mocked or estimated (labelled in the product)

* **Spread before samples exist**: the profile default (0.8 pips) until 20 live samples are recorded; the backtest output names its `spread_source`.
* **Pip value** for crosses without a live USD rate is approximate, and the planner says "(approximate)".
* **Confidence** is an engine estimate, not a probability of profit. Calibration below.

## 3. Missing (needs a decision or more data)

1. **Economic calendar and headlines.** OANDA has no calendar or news, and all five ForexLabs endpoints return 403 on this account. `NEWS_PROVIDER=none`, so every signal says **"Fundamentals unavailable"** and is technical-only. You pick the source (options in section 5); the classifier and event blocking are ready to receive it.
2. **Proof of edge.** See section 4. No demonstrated edge yet.
3. **Live orders.** Deliberately absent. Adding them needs your written approval plus a manual confirm step per order.
4. **Production infra.** Hosted database for Render, Redis for rate limits (`RATELIMIT_STORAGE_URI`), and a strong `ADMIN_PASSWORD`.
5. **Secrets hygiene.** Revoke the old Telegram token and Alpha Vantage key that leaked in the old repository's history.

## 4. Walk-forward results (with costs, no look-ahead)

Method: expanding window. At each step the engine sees only closed candles up
to that bar and decides; the trade is then simulated forward with spread,
slippage, commission, breakeven/partial management and a 4 h time stop.
Baseline: each trade replayed in the opposite direction with identical exits
and costs (a no-skill reference). Calibration: realized win rate per
confidence bucket, plus the Brier score.

| Pair (cached CSV) | Bars | Trades | Result |
|---|---|---|---|
| EURUSD 15m | 2000 (~3 weeks) | 0 | insufficient sample |
| GBPUSD 15m | 2000 | 0 | insufficient sample |
| XAUUSD 15m | 2000 | 0 | insufficient sample |
| EURUSD 5m | 2000 (~1 week) | 0 | insufficient sample |

Why zero: on single-timeframe history the rules almost never fire. In a sample
of 126 EURUSD decisions, 99 were WAIT_FOR_CONFIRMATION and 27 NO_TRADE. The top
vetoes were "missing displaced MSS/CHoCH after sweep", "price has not refined
into FVG/OB" and premium/discount.
The rules were **not** loosened to manufacture trades: that would be curve-fitting.

**Fundamentals baseline:** not run. There is no historical calendar source, so a
"with fundamentals" backtest would need data we do not have, or look-ahead.

**Forward evidence:** the local database has 0 recorded signal outcomes so far.

**Verdict: no demonstrated edge. Keep paper mode.** To get a meaningful answer:
pull 5000-candle histories (the OANDA maximum per request, more with paging),
replay the WAIT → confirmation path in the backtest, and collect ≥ 30 verified
outcomes per setup from paper use (the outcome monitor already records them).

## 5. Fundamentals source — your choice

| Option | Cost | Gives | Terms to check |
|---|---|---|---|
| Financial Modeling Prep (calendar) | paid tiers (~$20–$70/mo at last check — confirm) | currency, impact, forecast, previous, actual | API redistribution limits |
| Trading Economics | enterprise pricing | calendar + news, high quality | licence for commercial display |
| Central-bank RSS (Fed, ECB, BoE, BoJ...) | free | official statements, no forecasts | attribution |
| Headline classifier (Claude API) | per-token | structured currency/direction/strength/horizon/link, article text treated as data | data retention settings |

Prices change; confirm on each vendor's site before buying.

## Round 3 — charts, strategy choice, strictness, risk controls (2026-12-15)

**Charts (Predict, History, Confirm).** One analysis chart (`AnalysisChart.jsx`, data from `engine/chart_overlays.py`):
order blocks, FVGs, breakers and OTE as boxes; liquidity, equilibrium, session levels; BOS/CHoCH/sweep markers;
entry/SL/TP lines; layer toggles. On WAIT FOR CONFIRMATION the chart draws exactly what is awaited (zone retrace,
structure break level, liquidity sweep, premium/discount, kill-zone time, better-RR entry) and, when acceptable,
a pending BUY/SELL LIMIT plan (stop beyond the zone + spread, min 5 pips and spread <= 15 % of SL, RR >= 1.5).
History charts are saved with each prediction (`data/snapshots/{id}.chart.json`) plus the candles that followed.

**Strategy choice.** SMC + ICT / SMC only / ICT only; Scalp / Intraday / Daily-swing; automatic or custom
top-down breakdown (bias > structure > entry > execution, validated) or one timeframe. Saved per user in
`user_preferences` (migration 010) and used by the website, the scanner and Telegram.

**Confidence = strictness.** `engine/strictness.py`. 35-44 % very aggressive (up to 3 quality rules relaxed,
no lower-TF confirmation), 45-54 % aggressive (up to 2), 55-69 % standard (none), 70-90 % strict (RR >= 2,
lower-TF confirmation). Each relaxed rule costs 5 % confidence and is listed on the signal as HIGHER RISK.
Never relaxed: stale/invalid data, spread, news, daily loss/day limits, missing stop/target, stop beyond the
max distance, HTF conflict, RR below 1.2, the user's own confidence floor.
Measured on cached EURUSD/GBPUSD 15m (every 10th bar): 35 % gives a few BUY/SELL where 50-80 % give none.

**Enter now.** `POST /opportunities` and Telegram `/best`: scans the most tradeable pairs and returns
Enter now (market) -> Place limit order (pending plan) -> Watch -> Skip. Costs 1 prediction, refunded on failure,
blocked by the kill switch before any quota is spent.

**Risk controls (admin).** `/admin/api/risk-controls` + page: max risk per trade, daily loss limit, max trades/day,
default and lowest user confidence, stop/target distance caps, kill switch, disabled pairs. Bounds are enforced
server-side; every change is audit-logged. Users can never set risk above the platform cap.

**Performance.** `/my/performance` (equity curve in R and $, rolling win rate, daily bars, by pair/style,
drawdown, streaks) and `/admin/api/performance/curve` for the platform. Verified outcomes only; open
signals are counted, never guessed.

**Fixes.** Admin Quota requests page called `/admin/api/admin/api/...` (always 404). Invalid timeframe input no
longer costs quota. API client shows "restart the API" instead of a bare "NOT FOUND" when the running server
is older than the frontend. Vite dev proxy now forwards `/analysis` and `/opportunities`.

**Restart needed.** The API (port 10000) must be restarted to load the new routes and create `user_preferences`.

### Round 3b — launch check in a real browser (isolated instance, scratch DB)
Checked end to end: sign in, Settings save + "Request predictions" (both work on a current server), Analyze EURUSD
(WAIT with chart triggers and a 1:1.64 BUY LIMIT plan sized by the risk planner), home groups, best-trade scan,
admin dashboard, Risk controls, Quota requests, user detail.
Fixed from that run:
- The scan took ~2 min, longer than the 120 s gunicorn timeout. It now runs as a background job (shared state file,
  so any gunicorn worker can answer the polls); the page shows "Scanning n/8 pairs" and polls. Only starting a new
  scan costs 1 prediction; repeated clicks and polls are free; refunded on failure.
- The scanner skips pairs the OANDA account does not offer (e.g. USDBRL), which only burned retries.
- WAIT charts no longer draw the untradeable decision Entry/SL/TP; close price labels no longer overlap.
- Pair picker sorted A-Z; duplicated "Waiting for:" text; slider gets an accessible label.
- New responsive navigation with active page, quota chip and a phone menu; removed 4 unused components.
- Admin: dashboard risk-status strip (kill switch, limits, waiting quota requests), user detail shows the user's
  strategy settings, wallet/risk and 90-day equity curve.
Note: the intraday style runs a 15M bias / 5M entry ladder (from the intraday trade profile config), and scalping
runs 1H/4H bias / 15M entry. The UI shows exactly that. If you want intraday on 4H/1H bias, change the profile.
