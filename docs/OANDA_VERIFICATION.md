# OANDA practice account: endpoint verification

Checked 2026-12-15 against `api-fxpractice.oanda.com` with the practice token from `.env`
(read-only requests; the token is never logged or committed).

| Endpoint | Result | Notes |
|---|---|---|
| `GET /v3/accounts`, `/summary` | OK | Account currency USD, balance available |
| `GET /v3/accounts/{id}/instruments` | OK | |
| `GET /v3/accounts/{id}/pricing` | OK | Live bid/ask → spread: EUR_USD 1.4, USD_JPY 1.2, XAU_USD 4.1 pips (at check time) |
| Pricing stream (`stream-fxpractice`) | OK | `PRICE` messages received |
| Candles D, H4, H1, M15, M5, M1 (`price=MBA`) | OK | 5000 candles each, bid+ask+mid included; last candle `complete: false` (must be dropped for signals) |
| Candles `count=5001` | **400** | "Maximum value for 'count' exceeded": 5000-candle cap confirmed |
| `GET /v3/instruments/{i}/orderBook` | OK | Usable as sentiment context only |
| `GET /v3/instruments/{i}/positionBook` | OK | Usable as sentiment context only |
| ForexLabs `/labs/v1/calendar` | **403** | Not available: no economic calendar from OANDA |
| ForexLabs `/labs/v1/commitments_of_traders` | **403** | Not available |
| ForexLabs `/labs/v1/orderbook_data` | **403** | Not available (use v20 orderBook instead) |
| ForexLabs `/labs/v1/historical_position_ratios` | **403** | Not available (use v20 positionBook instead) |
| ForexLabs `/labs/v1/spreads` | **403** | Not available (use live pricing instead) |

## Rate limits (OANDA documentation)

- 120 REST requests per second per IP; above that returns HTTP 429.
- At most 2 new connections per second: reuse one HTTP session.
- Source: https://developer.oanda.com/rest-live-v20/development-guide and
  https://developer.oanda.com/rest-live-v20/best-practices

## Consequences for the system

- OANDA stays the source for prices, spreads and (practice) execution.
- The economic calendar and news must come from another provider: see the
  provider comparison and choose one before the fundamentals module is enabled.
- Until a calendar provider is configured, signals state "News not checked".
