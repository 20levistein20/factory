# kalshi desk notes

## From HQ

(nothing yet)

## Open questions (the researcher takes the top one)

1. How large is the favourite-longshot bias on Kalshi after fees, by price bucket and category? Find a measured estimate, not an anecdote.
2. Kalshi lists over 60,000 open markets inside 14 days and cannot sort by volume. The per-tick scan covers the next 3 days (`horizon_days`), and a once-a-day pass (`discover_far`, cached in data/cache/kalshi_far.json) picks the 400 most traded markets beyond that. Check `stats.truncated`, `pages` and `far` in data/health.json: is either pass still truncated, and are liquid markets being missed?
3. Do resting orders on Kalshi earn anything after adverse selection? Find published evidence on maker returns in prediction markets.
4. KA-001 (Bucket Basket Arb) never traded in the synthetic world. Do exhaustive bucket events with tails exist in the live universe, and does it ever see a basket under $1?
5. Kalshi fees, what is left after the 2026-11-30 check (see Findings): combo series (KXMVE in the schedule, fee type `quadratic_with_combo_maker_fees` in the cache) carry a maker multiplier of 2 in the published schedule but GET /series returns one multiplier. Does the API expose the maker multiplier separately, and is a fill's fee rounded up to the cent or to the centicent ($0.0001), as the July 2026 schedule words it?

## Findings

One line each: `- <date> <finding> -> <implication> <url>`

- 2026-11-30 (Keynes, Monday fee check) Kalshi's published schedule (last updated and effective 2026-07-07) reads taker = round up(M x 0.07 x C x P x (1-P)), maker = round up(M x 0.0175 x C x P x (1-P)) on listed series only, no settlement fee. `data/cache/kalshi_series.json` (17,249 series) flags 163 series with maker fees, including 75 of the 76 the PDF lists (the 76th is KXMVE, combos, maker multiplier 2, not in the cache), 18 MLB prop series at multiplier 0.5 and 14 at 0.0 -> the config numbers are right. A resting-order bot pays maker fees on KXFED, KXFEDDECISION, KXCPI, KXCPIYOY, KXNFLGAME, KXNBAGAME, KXINXY and KXAAAGASM, and none on KXAAAGASW, KXHIGHNY, KXBTCD, KXINX or the politics series. The engine charges the 14 zero-fee series the full fee (a 0 multiplier is read as 1) and rounds every fill's fee up to a whole cent: both err on the costly side. https://kalshi.com/docs/kalshi-fee-schedule.pdf
