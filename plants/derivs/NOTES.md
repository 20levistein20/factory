# derivs desk notes

## From HQ

(nothing yet)

## Open questions (the researcher takes the top one)

1. Deribit charges a delivery fee of 0.015% of the underlying (capped at 12.5% of the option's value) on BTC/ETH options at expiry; daily options and weekly futures are exempt. `engine/broker.py` settles every expiry at fee 0. Which field of `public/get_book_summary_by_currency` or `public/get_instruments` marks a daily option (`settlement_period`?), so the fee can be modelled with a test?
2. Kalshi perps are recorded as reference only. What are the contract size, quote unit and funding formula, so they can be made tradable and give a US real-money path?
3. What is the Hyperliquid impact notional per asset? (The fee half of this question was answered on 2026-11-30, see Findings.)
4. How persistent is perp funding at the 1-day and 7-day horizon? The carry bots assume it persists; find a measured autocorrelation.
5. DV-008 (Perp premium fade) and DV-012 (XS reversal 24h) never traded in the synthetic world. Do their entry conditions occur in live snapshots?
6. Fallback for options data if Deribit is ever unreachable from the runner (the desk's data has been ok on every tick so far). A lead from the 2026-11-30 researcher, not verified: OKX `GET /api/v5/public/opt-summary?uly=BTC-USD` (vols and forward) plus `/api/v5/market/tickers?instType=OPTION` (bid/ask). Is it reachable from a GitHub runner without a key, and do OKX's API terms allow automated use?

## Findings

One line each: `- <date> <finding> -> <implication> <url>`

- 2026-11-30 Deribit rate-limits public (non-authorized) requests per IP: ticker and order-book calls share 1 request/second (burst 5), get_instruments is 1 request/second (burst 50), on top of a default 20 requests/second; over the limit, calls "may be temporarily rejected or the connection disconnected"; the page says nothing about geo-blocking of public data -> our 6 Deribit calls per tick (book summary for futures and options plus delivery prices, for BTC and ETH) are far inside the limit, and the desk's data was ok on all 3 ticks so far; keep whole-chain summary calls, never per-instrument tickers https://docs.deribit.com/articles/rate-limits
- 2026-11-30 Deribit's Standard tier lists perpetuals and futures at maker 1.5 bps / taker 3.5 bps (config had 0 / 5 bps); options are still 3 bps of the underlying capped at 12.5% of premium -> `arena/config.json` updated; a resting Deribit perp order now pays 1.5 bps and a taker pays 1.5 bps less https://support.deribit.com/hc/en-us/articles/25944746248989
- 2026-11-30 Hyperliquid base tier is taker 0.045% / maker 0.015%, one tier across perps, HIP-3 perps and spot -> config matches, no change https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees

