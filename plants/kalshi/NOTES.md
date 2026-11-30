# kalshi desk notes

## From HQ

(nothing yet)

## Open questions (the researcher takes the top one)

1. Which Kalshi series charge maker fees or a fee multiplier other than 1, and does `data/cache/kalshi_series.json` match the published fee schedule?
2. How large is the favourite-longshot bias on Kalshi after fees, by price bucket and category? Find a measured estimate, not an anecdote.
3. Kalshi lists over 60,000 open markets inside 14 days and cannot sort by volume. The per-tick scan covers the next 3 days (`horizon_days`), and a once-a-day pass (`discover_far`, cached in data/cache/kalshi_far.json) picks the 400 most traded markets beyond that. Check `stats.truncated`, `pages` and `far` in data/health.json: is either pass still truncated, and are liquid markets being missed?
4. Do resting orders on Kalshi earn anything after adverse selection? Find published evidence on maker returns in prediction markets.
5. KA-001 (Bucket Basket Arb) never traded in the synthetic world. Do exhaustive bucket events with tails exist in the live universe, and does it ever see a basket under $1?

## Findings

One line each: `- <date> <finding> -> <implication> <url>`

