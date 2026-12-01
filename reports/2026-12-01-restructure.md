# Owner restructure, 2026-12-01 (about 02:00 UTC)

Made in the owner's chat session at his request, 4.5 hours after launch. Nothing here was decided on
results: six ticks say nothing about any strategy.

## What was wrong

1. The Clock. GitHub has never fired a scheduled run for this repo (0 `schedule` events; all 9 runs
   were pushes of `ops/run-now`). The repo is still private, so the 2-minute loop is skipped. The
   arena ticked 6 times in 4.5 hours, only when a session found the data over 40 minutes old.
   Forecasts filed between ticks waited up to 2.7 hours to trade: that, not the forecasters, is why
   16 of them had no fills.
2. KA-004 "Ladder monotone arb" grouped strike ladders by event. A Kalshi props event holds one
   ladder per player, so it bought YES(player A) + NO(player B) as a "lock": 40 fills, about $270
   in fees, -$455, almost all of it in one NFL game.
3. PO-009 "NegRisk basket arb" took YES baskets when listed mids summed to 0.96. The universe filter
   drops thin legs, so it bought two legs of the Fed January event as a lock.
4. The per-event cap (35%) did not see that one game is many Kalshi events (props, spread, totals).
5. 67 bots and three hourly Labs: a new trial every hour with no results to learn from.

## What changed

- `engine/sdk.py`: `ladder_key` (one ladder = one subject, checked by ticker and by title shape) and
  `game_key`. `ladder_monotone.py` uses both; KA-004 removed, the fixed code reseated as KA-022.
  On the 01:39 snapshot the fixed bot finds 88 ladders and 0 locks.
- `negrisk_basket.py`: YES baskets off (`allow_yes`), NO baskets (safe with missing legs) stay.
- `engine/broker.py`: `risk.binary.max_group_frac` 0.35 caps one game across all its events.
- Roster 67 -> 49, seats 90 -> 52 (Kalshi 12 quant + 6 forecasters, Polymarket 14 + 4, derivatives
  12 + 4). Removed: price-pattern takers (KA-005, KA-012, PO-012, PO-024, DV-006, DV-009, DV-011,
  DV-012) and forecaster beats with no plausible information edge (sports lines, crypto direction:
  KA-017/018, PO-017 to PO-020, DV-013/014, DV-019/020). All are in the graveyard as "restructure"
  and still count as trials in the deflated Sharpe.
- Labs once a day (21:44, 22:24, 23:04 Central) with new rules: build from evidence only, no
  price-pattern takers, a structure check for anything that claims a lock, at most 2 new seats a week.
- Sessions force a tick when the data is over 20 minutes old (was 40).
- `scripts/restructure.py`: the owner-only way to remove a bot for a reason other than results.

## Still open

- The repo must be public for the 2-minute loop (owner's decision). Until then the arena ticks
  only when a manager clocks in.
- Existing positions of removed bots are simply dropped from the ledger (paper money).
