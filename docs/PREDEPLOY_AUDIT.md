# Pre-deployment audit

Initial audit: **NO-GO**. This document tracks remediation status for checklist blockers.

## Open blockers (pre-fix)

1. Truncate-at-t look-ahead identity test missing
2. Account IDOR on balance update/delete
3. Hard caps incomplete (`max_concurrent_trades`, `MAX_LOT` in `size_trade`)
4. Secret scan missing in CI; `Secured.txt` tracked
5. News fail-open; stale candles warning-only

## Remediation status

| Blocker | Status | Fix |
|---------|--------|-----|
| Look-ahead identity test | Fixed | `tests/test_no_lookahead.py` |
| Account IDOR | Fixed | `update_balance`/`delete_account` require `user_id` |
| Hard caps | Fixed | `MAX_LOT`, concurrent open, consecutive-loss wired in `size_trade` |
| Secret scan + Secured.txt | Fixed | gitleaks CI job; `Secured.txt` untracked |
| News fail-open | Fixed | `risk=unavailable` + confidence penalty |
| Stale candles | Fixed | age over threshold → validation error |

## Non-code (ops) items

- Paper soak 2–4 weeks before live size scale-up
- Legal review for signal distribution jurisdiction
- NTP / load test / production restore drill

## Rollout

1. Paper / signals-only (`LIVE_TRADING=false`)
2. Small size with tight daily loss caps
3. Gradual scale-up after calibration matches backtest

## Re-audit after remediation

| Blocker | Result |
|---------|--------|
| Truncate-at-t look-ahead test | **PASS** — `tests/test_no_lookahead.py` |
| Account IDOR | **PASS** — owner-scoped update/delete |
| Hard caps (lot / concurrent / streak) | **PASS** — `services/risk.py` + `day_limits.py` |
| Secret scan + Secured.txt | **PASS** — gitleaks CI; file untracked |
| News fail-open | **PASS** — `risk=unavailable` |
| Stale candles | **PASS** — validation error blocks trades |

Operational N/A (not code blockers): paper soak 2–4 weeks, legal review, NTP, load test.

## Artifacts

- Confidence calibration table path: `exports/confidence_calibration_table.json` (empty until paper soak outcomes exist)
- Backtest reproducibility: `config_snapshot` + data hash embedded in backtest summary output

## Verdict

**GO for paper deploy** (`LIVE_TRADING=false`). Do not scale live size until soak + calibration review.
