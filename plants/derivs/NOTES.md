# derivs desk notes

## From HQ

(nothing yet)

## Open questions (the researcher takes the top one)

1. Do GitHub Actions runners reach Deribit and Hyperliquid every tick (see `venues` in data/health.json)? If one is blocked, what is the fallback venue for options data?
2. Kalshi perps are recorded as reference only. What are the contract size, quote unit and funding formula, so they can be made tradable and give a US real-money path?
3. What are the current Hyperliquid and Deribit base-tier fees and the HL impact notional per asset? Check `arena/config.json` against the venues' docs.
4. How persistent is perp funding at the 1-day and 7-day horizon? The carry bots assume it persists; find a measured autocorrelation.
5. DV-008 (Perp premium fade) and DV-012 (XS reversal 24h) never traded in the synthetic world. Do their entry conditions occur in live snapshots?

## Findings

One line each: `- <date> <finding> -> <implication> <url>`

