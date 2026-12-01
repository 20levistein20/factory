# polymarket desk notes

## From HQ

(nothing yet)

## Open questions (the researcher takes the top one)

1. Is the NO-token book the exact mirror of the YES book on every market we trade? The docs never say so and the engine derives the NO side from the YES token alone, so it is unobserved. Needs a live check: fetch both clobTokenIds for about 20 markets (include neg-risk and 0.001-tick ones) and diff the NO book against 1 - YES.
2. How long does resolution take after the end date, by category, and how often are 0.97+ outcomes overturned? The resolution-lag bots depend on it.
3. For neg-risk events, how do we know every outcome is listed in our universe? Is there a field on the event that says the set is complete?
4. PO-003 (Event sum dispersion) never traded in the synthetic world. Do live neg-risk events show YES sums more than 3 cents off 1?

## Findings

One line each: `- <date> <finding> -> <implication> <url>`

- 2026-11-30 Polymarket's fee page lists the same taker rates as the per-market Gamma schedules (0.01 economics, politics ex-elections, crypto, culture, weather; 0.05 sports, finance, tech, elections; 0 geopolitics), the formula fee = C x feeRate x p x (1 - p), and "Makers are never charged fees. Only takers pay fees"; it sends readers to per-market details for the parameters -> keep charging each market's own schedule with makers free; this matches the formula in STRATEGY_GUIDE.md. The older, higher rates on trading/fees could not be opened and stay unverified. https://docs.polymarket.com/programs/fee-and-rebate-changes-november-2026.md
- 2026-11-30 The CLOB docs give each outcome token its own book (GET /book?token_id=) and never state that NO mirrors YES; their batch example does show YES and NO sizes swapped at complementary prices (YES bid 0.01 size = NO ask 0.99 size) -> the mirror is consistent with the docs but unproven, and our NO quotes are derived, not observed (engine/adapters/polymarket.py sets nb = 1 - ya, nbs = yas). The researcher's claim of a documented 0.60 + 0.40 mint example was not on the page and is dropped. https://docs.polymarket.com/trading/orderbook.md
- 2026-12-01 The forecast engine opens a position only when p minus (ask + fee) is at least 0.04 / max(conf, 0.3) (engine/forecast_trader.py, PARAMS min_edge and the entry test): 4 cents at conf 1, 8 at conf 0.5, 10 at conf 0.4, 13.3 at conf 0.3, and nothing below conf 0.3. The brief in prompts/forecaster.md says "about 4 cents". At the 00:55Z quotes, 4 of the 5 forecasts filed this shift were under their own bar (PO-014 P:6935423 edge 8.0 vs bar 8.9; PO-015 P:3215013 7.8 vs 8.0; PO-017 P:701501 5.8 vs 7.3; PO-018 P:1339768 2.2 vs 10.0) -> paste this into every forecaster sheet until the brief is corrected: a forecast 5 to 8 cents from the ask at conf 0.4 to 0.55 is filed and does nothing. engine/forecast_trader.py
