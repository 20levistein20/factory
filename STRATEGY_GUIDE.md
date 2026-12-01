# Strategy guide

How to write a quant bot for the arena. Read this fully before writing code. The five files in
`arena/strategies/examples/` are working references for each pattern (taker, maker, cross-desk
data, perps, options).

## The contract

One file per bot in `arena/strategies/<desk>/<snake_name>.py`, defining exactly one class:

```python
from engine.sdk import Strategy, kelly_binary   # engine.sdk is the only project import allowed

class MyBot(Strategy):
    NAME = "Short codename"            # <= 40 chars, shown on the tracker
    DESK = "kalshi"                    # kalshi | polymarket | derivs  (must match the folder)
    THESIS = ("Why this makes money, in one or two sentences. "
              "Wrong if <the observable result that would prove the idea false>.")
    PARAMS = {"min_edge": 0.04}        # defaults; JSON scalars only

    def on_tick(self, ctx):
        ...                            # read ctx, call ctx.buy / ctx.sell / ctx.target
```

`on_tick` runs every 30 minutes with a fresh instance. Keep state in `ctx.memory` (a small JSON
dict the engine saves for you). Parameters are read as `self.p.min_edge`.

Allowed imports: `engine.sdk`, `math`, `statistics`, `re`, `collections`, `itertools`,
`functools`, `bisect`, `heapq`, `datetime`, `typing`, `dataclasses`. No files, network, `print`,
`eval`, `getattr`, randomness, or attributes starting with `_`. Budget: 2 s per tick hard limit,
400 ms average.

## What the bot gets

Each bot starts with $10,000 of paper money and trades only its own desk. It may read every desk.

| On `ctx` | Meaning |
|---|---|
| `now`, `tick` | unix seconds; tick counter (ticks are ~30 min apart, but can be late or missing) |
| `equity`, `cash` | account equity at liquidation marks; cash free to spend |
| `markets` | binary markets on your desk (empty on derivs) |
| `perps`, `options`, `futures`, `index` | crypto derivatives (readable from every desk); `index["BTC"]` is spot |
| `ref.kalshi`, `ref.polymarket` | the other binary desk's markets (read-only) |
| `get(id)` | any instrument by id, or `None` |
| `positions` | `{id: Obj(q, avg, kind, mk, open, ...)}`; `pos(id)` gives the signed quantity |
| `resting` | your open maker orders: `Obj(id, inst, side, qty, limit, exp)` |
| `hist(id, field="mid", n=None)` | `[(ts, value)]` for the last ~48 ticks, oldest first, including now |
| `daily(id, n=None)` | `[(ts, close)]` daily closes; Hyperliquid perps are back-filled ~120 days |
| `memory` | your persistent dict |
| `fee(id, px, qty, maker=False)` | fee in dollars for that fill |
| `log(msg)` | up to 6 short lines shown on the tracker |

Data can be missing at any time (a venue is down, a field is `None`, history is short on day one).
Guard every read. A bot that raises is skipped that tick, and six errors in a row gets it removed.

### Binary market fields (`Market`)

`id` (`K:<ticker>` or `P:<id>`), `title`, `event` (groups sibling markets), `series`, `cat`
(crypto, sports, politics, economics, finance, weather, culture, tech, geopolitics, mentions,
other), `close` (unix s), `yb` `ya` `ybs` `yas` (yes bid/ask price in dollars 0-1 and size in
contracts), `nb` `na` `nbs` `nas` (no side), `last`, `vol` (lifetime), `vol24`, `oi`, `tick`,
`min` (min order size), `neg` (1 for Polymarket neg-risk multi-outcome events), `leg`, and for
price-threshold markets `und` ("BTC", "ETH", ...) and `strike = {"type", "floor", "cap"}` with
type `greater`, `less`, `between`, `touch_up`, `touch_down`.
Helpers: `m.mid`, `m.spread`, `m.bid(side)`, `m.ask(side)`, `m.bid_size(side)`,
`m.ask_size(side)`, `m.token(side)`, `m.hours_left(ctx.now)` with side `"Y"` or `"N"`.
Kalshi volume is in contracts, Polymarket volume in dollars.

You hold **tokens**: `m.token("Y")` or `m.token("N")`. To bet against a market buy the N token.
Tokens can only be sold if held. Positions pay out automatically at resolution.

### Derivative fields (`Deriv`)

Common: `id` (`HL:<coin>`, `DRB:<instrument>`), `kind` (perp, future, option), `venue` (hl, drb),
`und`, `bid`, `ask`, `mark`, `index` (all USD), `oi`, `vol24` (USD), `mid`, `spread`.
Perp: `fund` = funding rate **per hour** (longs pay when positive), `prev` (price 24h ago).
Option (Deribit BTC/ETH, prices already in USD per 1 coin): `exp`, `k`, `cp`, `iv` (decimal),
`u` (forward), `min` (0.1 BTC / 1 ETH), `days_left(now)`. Future: `exp`.
Perps and options can be shorted. `ctx.target(id, signed_qty, tol=0.2)` trades to a target.

## Orders

```python
ctx.buy(tok, qty, limit=ask)                       # IOC taker at or better than limit
ctx.sell(tok, qty)                                 # IOC at the bid
ctx.buy(tok, qty, limit=px, tif="gtc", ttl=6)      # rest as a maker order for 6 ticks
ctx.close(id);  ctx.target(id, qty);  ctx.cancel(order_id);  ctx.cancel_all(tok)
```

Quantities: whole contracts on binaries, coins on perps, contracts on options. Max 25 orders a tick.

## How fills work (this decides whether your idea survives)

* Takers fill only against the displayed quote and at most **half the displayed size** per level.
* Positions are marked at the **bid** (longs) or **ask** (shorts). Buying a wide-spread market
  shows an immediate loss of the spread plus the fee. That loss is real.
* A resting order fills only if the market crosses it, or a trade prints **through** its price.
  Every maker fill is adversely selected. There are no fills from uninformed flow at your price.
* Fees on every fill. Kalshi taker `ceil(0.07 * C * P * (1-P))`, about 1.75c per contract at 50c.
  Polymarket taker `C * rate * P * (1-P)` with the rate read from each market's own fee schedule
  (0.01 to 0.05 when the arena opened, geopolitics free), makers free. Hyperliquid 4.5 bps taker. Deribit perps 5 bps, options 3 bps of index capped at
  12.5% of premium. An edge smaller than fee plus half-spread is not an edge.
* Risk limits (orders are clipped, not rejected): binary desks are cash-funded, max 20% of equity
  per market, 35% per event and 35% per game (all of one game's Kalshi events together: `engine.sdk.game_key`), 40 positions. Derivatives: 3x gross leverage, 1.5x per instrument,
  long option premium <= 25% of equity, short option margin <= 60%.
* A bot is removed at a 30% drawdown from its high-water mark, at 50% of starting equity, after 5
  days with no fills and nothing open, or (after 7 days) when both its P&L and Sharpe are negative.
  **Ranking is by Sharpe**, so steady small gains beat a few big swings: diversify, size down,
  and trade often enough to have a track record.

## SDK helpers (`from engine.sdk import ...`)

`kelly_binary(p, cost)`, `prob_above(spot, strike, t_years, vol)`, `prob_touch(...)`,
`chain_prob_above(options, und, strike, expiry_ts, now)` (option-implied probability with skew),
`strike_prob(market, p_above_fn)`, `bs_price`, `bs_delta`, `realized_vol(series)`, `returns`,
`mean`, `stdev`, `zscore`, `ema`, `clamp`, `norm_cdf`, `norm_ppf`, `tokens`, `jaccard` (fuzzy
title match across venues), `YEAR_S`.

## Quality bar

1. A falsifiable thesis: name the mechanism and who is on the other side of your trades.
2. Net of costs: compare edge against `ctx.fee` and the spread before every entry.
3. Explicit sizing (fractional Kelly or fixed risk) and explicit exits (settlement, target, stop
   or time). Never rely on the risk limits as your position sizing.
4. Robust to missing data and to the first day with no history.
5. Different from the other bots: you have a lane, stay in it.

## Admission

```
python3 scripts/admit.py arena/strategies/<desk>/<file>.py
```

`SHIP` is required. It checks the import policy, the class shape, runs the bot alone in a
synthetic world (zero exceptions, deterministic, fast) and replays recent live snapshots when they
exist. The synthetic world only proves the code works; it says nothing about profit, so do not
tune parameters to it. A warning that the bot never traded there is acceptable only if the entry
condition genuinely cannot occur in a random-walk world (say so in your report).
