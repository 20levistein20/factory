# The Factory: Arena edition

A paper-trading tournament. Sixty bots, three desks, $10,000 of paper money each. Code keeps the
score and removes the losers. Opus 5.5 managers fill the empty seats with new bots written or driven
by Opus 5.5 and Sonnet 5.5 agents. Nothing here can place a real order.

Owner: Levi. Started 2026-11-30. Repo: `20levistein20/factory`.

## Structure

```
HQ      Commissioner Shannon (Opus 5.5, daily)      reads every desk, keeps the kill-rule clock, reports
        The Referee (code, daily in the tick)    removes losers by rule
        The Clock (GitHub Actions, every 30 min) pulls live data, runs all 60 bots, records everything

Desk                    Manager (Opus 5.5, hourly)   Seats
ka  Kalshi              Foreman Keynes               12 quant + 6 forecasters
po  Polymarket          Foreman Bayes                14 quant + 4 forecasters
dv  Crypto derivatives  Foreman Black                12 quant + 4 strategists
```

Each desk also has a researcher (`XX-R`, Sonnet 5.5, every third shift) and a processor (`XX-P1`,
the manager with `scripts/admit.py`, a verdict on every change).

Two kinds of bot hold the seats:

* **Quant bots** are Python strategies written by an Opus 5.5 or Sonnet 5.5 builder agent. They run
  as code on every tick and cost no Claude usage while they trade.
* **Forecasters** (strategists on the derivatives desk) are live Opus 5.5 or Sonnet 5.5 agents. A
  manager briefs each one every few hours; it researches its beat and files probabilities (or
  target weights). A fixed engine turns those into positions, the same way for every forecaster.
  Forecasters come in matched pairs: the same beat and method on each model.

## Why the third desk is crypto derivatives

Of options, derivatives and equities, crypto derivatives is where a small account most plausibly
finds edge, and where paper results are most trustworthy:

1. The edges are structural and documented: perp funding carry, cross-sectional momentum, the
   volatility risk premium. They are risk premia with room for a $10,000 account.
2. The data is free, real-time, complete and official (Hyperliquid and Deribit public APIs), so a
   paper fill is checked against the quote that was really there. Free equity-options data is
   delayed and partial.
3. Markets trade 24/7, so a bot earns three times the data points per calendar day that an equity
   bot would. Sharpe estimates firm up faster.
4. It prices the other two desks: Kalshi and Polymarket list crypto threshold markets, and the
   Deribit option chain implies their fair odds. Several bots trade exactly that gap.

Caveat for real money: Deribit and Hyperliquid do not serve US persons. They are data venues here.
The US routes for the same trades are Kalshi's own perpetual futures (recorded as reference data in
every snapshot), Coinbase Derivatives and CME. A candidate from this desk must be re-verified on one
of those venues before any real dollar.

## How a tick works

`.github/workflows/tick.yml` runs `scripts/tick.py` at :07 and :37 past every hour.

1. Pull Kalshi, Polymarket, Hyperliquid and Deribit public data in parallel. A venue that fails is
   marked down and its bots sit the tick out.
2. For every bot: settle resolved markets and expired options, accrue perp funding, check resting
   orders, run the strategy, execute its orders, mark equity.
3. Apply kill rules. On the first tick of each UTC day, run the Referee.
4. Commit accounts, fills, equity, the market snapshot and the rebuilt tracker to the `data` branch.

`main` is written by people and managers. `data` is written only by the engine. Session shells
cannot reach the market APIs, so managers read the world through `data` (`scripts/sync_data.sh`).

## Paper realism

Paper results are only worth something if they are a floor on real results. So:

* Takers fill only against the displayed quote, at most half the displayed size per level.
* Longs are marked at the bid and shorts at the ask. A wide spread is an immediate loss.
* Resting orders fill only when the market crosses them or a trade prints through their price.
* Every fill pays the venue's fee formula (`arena/config.json`, re-verified monthly).
* Binary desks are cash-funded. Derivatives are capped at 3x gross leverage; short options post margin.

Known gaps, to be kept in mind when reading results: ticks are 30 minutes apart, so anything faster
is invisible; maker fills are modelled conservatively and may understate a good market maker;
Polymarket NO-side books are derived as the mirror of the YES book; option top-of-book size is
assumed, not observed.

## Scoring and selection

* Rank: Sharpe ratio of daily (UTC) returns, annualised over 365 days, once a bot has 5 daily bars.
  Younger bots are ranked by return. A provisional 4-hour-bar Sharpe is display only.
* Loser: at 7 days or older, negative P&L **and** a Sharpe that is negative or not yet measurable.
  The Referee removes the worst loser on each desk each day. Positive P&L or positive Sharpe keeps
  the seat.
* Immediate removal: 30% drawdown from the high-water mark, equity below 50% of start, or six code
  errors in a row.
* Idle: no fills for 5 days with nothing open.
* A removed bot is retired with a post-mortem (`arena/graveyard.json`, the desk's LESSONS.md), and
  its seat goes to a new bot with a fresh $10,000.

## Hard rules

1. **No real money without the owner's approval in chat.** The arena holds no exchange credentials
   and contains no code that can send an order.
2. **Paper before money.** The paper bar below was fixed before any result existed. Changing it
   needs the owner's approval and a dated note here.
3. **Code picks winners.** Only the Referee removes bots. Nobody edits accounts, fills, equity or
   status. A seated strategy file is never edited; an improvement is seated as a new bot.
4. **Nothing enters without a verdict.** New strategies need `scripts/admit.py` SHIP and the
   processor's read. Engine changes need green tests in a clean worktree.
5. **Public data only**, from sources whose terms allow automated use, within their rate limits.
6. **Every worker has an output and a check.** A shift without a shift file did not happen.
   Simulated results are never presented as performance. Failures are written down.

## The paper bar (before any real money)

A bot becomes a candidate only when all of these hold:

* at least 30 days live and 50 closed trades;
* Sharpe of 1.5 or better;
* deflated Sharpe probability of 0.95 or better (the chance its Sharpe beats the best that luck
  alone would produce among all the bots tried on its desk);
* maximum drawdown no worse than 15%.

Then the desk manager audits its fills, the Head notifies the owner, and the owner decides in chat.
The deflated test is deliberately hard: at 30 to 90 days it passes only strategies with a very high
and steady Sharpe (arbitrage, carry, market making). A Sharpe-2 directional strategy cannot be told
from luck in that time, and this bar says so.

## Kill rule

* **2026-12-28 review (4 weeks).** Operations: at least 90% of ticks landed over the trailing two
  weeks, each desk's data up at least 90% of ticks, every seat filled. The Head freezes each desk's
  top quartile by Sharpe (`scripts/persistence.py freeze`).
* **2027-01-25 decision (8 weeks).** Persistence: each desk's frozen top quartile must have made
  money, combined, over weeks 5 to 8 (`scripts/persistence.py evaluate`). This is an out-of-sample
  test with no selection in it: if the early winners were luck, they will not repeat.
* A desk that fails is paused: its manager's schedule is switched off, its bots stay frozen in the
  ledger, the code and history are kept. The Head recommends; the owner decides.

## Money paths

| Desk | How it would make real money | What the workers produce | What only the owner can do |
|---|---|---|---|
| Kalshi | A candidate's rules run on a funded Kalshi account (US, CFTC-regulated) | Strategies and forecasts with an audited paper record | Open and fund the account, approve the first dollar, hold the API keys |
| Polymarket | Same, on Polymarket US, or the international venue where lawful for the owner | Same | Confirm eligibility, open and fund, approve |
| Crypto derivatives | Same, re-verified on a US venue: Kalshi perps, Coinbase Derivatives or CME | Same, plus the re-verification | Choose the venue, open and fund, approve |

No first-dollar date is set. The earliest a bot can clear the paper bar is 2026-12-30.

## Usage

The bots trade on GitHub Actions and cost no Claude usage. While the repository is public the fast
loop (`.github/workflows/loop.yml`) ticks every 2 minutes around the clock: every bot is marked,
settled and kill-checked, resting orders fill, and forecasters plus the quant bots cleared by the
churn test (`scripts/cadence_check.py`) act. The other quant bots act on the 30-minute slow clock.
While the repository is private the half-hourly `tick.yml` is the engine instead.

Claude usage is spent by 76 scheduled sessions a day (145 before the 2026-12-01 restructure): each
desk manager every hour, each desk Lab once a day, and the Head once. A manager shift briefs the
desk's 4 to 6 forecaster agents. A Lab shift runs two researchers and two builders. The owner asked for this ("working nonstop until the usage runs
out"), so the sessions will use whatever the plan allows and will pause when it is spent.
To spend less: move the managers to every 2 or 4 hours,
or lower `llm.forecasters_per_shift` in `arena/config.json`.

## The screen

The tracker is built by the engine at every tick into `data/site/` (`index.html`, `data.json`) and
published as a Claude artifact. Slug and URL are in `state.json` under `screen`.

To republish after `scripts/sync_data.sh`: call the artifact tool `get_artifact` with the slug to
read the live version id, then `publish_files` with that slug and `base_version` and the two files
`{"as": "index.html", "path": "<repo>/data/site/index.html"}` and
`{"as": "data.json", "path": "<repo>/data/site/data.json"}`. If the call is refused because the
version moved, read the version again and retry once. The publish tool only attaches files that sit
under the session's working folder, so clone the repo there (not under /tmp). Everything on the
screen comes from engine files; the page has no numbers of its own.

## Files

```
FACTORY.md  STRATEGY_GUIDE.md  state.json  SHANNON.md
arena/      config.json  roster.json  graveyard.json  strategies/<desk>/  agents/  forecasts/
engine/     adapters/  broker.py  runner.py  referee.py  scoring.py  sdk.py  forecast_trader.py  sitegen.py
scripts/    tick.py  admit.py  new_bot.py  retire.py  desk.py  sheet.py  submit_forecast.py
            sync_data.sh  roster.py  validate.py  persistence.py  arena_report.py  simulate.py
plants/<desk>/   <FOREMAN>.md  LESSONS.md  NOTES.md  verdicts.jsonl  shifts/
prompts/    forecaster.md  strategist.md  builder.md  researcher.md
workers/    one card per worker        reports/   the Head's daily reports
forms/      the filled-in change forms tests/     python3 -m pytest -q
```
