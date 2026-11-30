# Factory change form: Polymarket desk

Filled in 2026-11-30 from the owner's request ("a paper-money trading bot for Kalshi, Polymarket and
one derivatives desk, arena style, 40-100 agents with $10,000 each, losers replaced, agents on Opus
5.5 or Sonnet 5.5, managers on Fable"). Fields the owner did not specify use the stated default.

## 1. What is changing

- [x] **New subdivision**

## 2. Identity

| Field | Answer |
|---|---|
| Name | Polymarket desk |
| Plant id | po |
| Repo | `20levistein20/factory` (private; shared by all three desks) |
| Sector | money (active, full team), paper only |
| One-line mission | Find rule-based and forecast-based edges on Polymarket on paper, so that an audited winner can be run with real dollars where the owner is eligible to trade. |

## 3. Money path

| Field | Answer |
|---|---|
| How it makes real money | A candidate bot's rules are run on Polymarket US, or on the international venue where lawful for the owner, at small size first. |
| What the workers produce | Strategies and forecasts with an audited paper record, plus the fill-by-fill audit of any candidate. |
| What only the owner can do | Open and fund the account, hold the API keys, approve the first real dollar in chat. |
| Paper bar before real money | 30 days live, 50 closed trades, Sharpe >= 1.5, deflated Sharpe probability >= 0.95, max drawdown <= 15% |
| First dollar target date | none set; not before 2026-12-30 |

## 4. Schedule

| Field | Answer |
|---|---|
| Foreman name | Foreman Bayes (Fable) |
| Shift cadence | every 2 hours (the owner chose the heavy usage setting) |
| Shift minute | `CRON_TZ=America/Chicago 54 */2 * * *` |
| Shift length cap | 25 min |
| Extra scheduled job | The Clock: `scripts/tick.py` on GitHub Actions at :07 and :37 every hour (shared by all desks) |
| Push alerts | only when something needs the owner, and only from the Head |

## 5. Team

| Id | Role | Job | Output each run | Acceptance check |
|---|---|---|---|---|
| PO-FOREMAN | supervisor (Fable) | Runs the Polymarket shift: briefs the forecasters, retires the dead, fills seats, keeps the desk's data healthy. | `plants/polymarket/shifts/<UTC date>-<HHMM>.md` | a shift file every run; tests green |
| PO-R | researcher (Sonnet 5.5) | Answers the desk's top open question with one sourced finding the bots can use. | one line under Findings in plants/polymarket/NOTES.md | the source link opens and says what the finding claims |
| PO-P1 | processor | Gives a ship or rework verdict on every new strategy and every engine change before it is merged. | one line in plants/polymarket/verdicts.jsonl | no merge without a verdict; tests in a clean worktree |
| PO-001 | minion (quant bot, Opus 5.5) | Crypto binaries vs Deribit chain | orders every tick | `admit.py` SHIP; Referee daily |
| PO-002 | minion (quant bot, Sonnet 5.5) | Depth imbalance drift | orders every tick | `admit.py` SHIP; Referee daily |
| PO-003 | minion (quant bot, Sonnet 5.5) | Event sum dispersion | orders every tick | `admit.py` SHIP; Referee daily |
| PO-004 | minion (quant bot, Sonnet 5.5) | Fee-free favourite carry | orders every tick | `admit.py` SHIP; Referee daily |
| PO-005 | minion (quant bot, Opus 5.5) | PM inside maker | orders every tick | `admit.py` SHIP; Referee daily |
| PO-006 | minion (quant bot, Opus 5.5) | PM Kalshi parity | orders every tick | `admit.py` SHIP; Referee daily |
| PO-007 | minion (quant bot, Opus 5.5) | PM ladder consistency | orders every tick | `admit.py` SHIP; Referee daily |
| PO-008 | minion (quant bot, Sonnet 5.5) | Longshot NO basket | orders every tick | `admit.py` SHIP; Referee daily |
| PO-009 | minion (quant bot, Opus 5.5) | NegRisk basket arb | orders every tick | `admit.py` SHIP; Referee daily |
| PO-010 | minion (quant bot, Opus 5.5) | Resolution lag carry | orders every tick | `admit.py` SHIP; Referee daily |
| PO-011 | minion (quant bot, Sonnet 5.5) | Thin-volume move fade | orders every tick | `admit.py` SHIP; Referee daily |
| PO-012 | minion (quant bot, Sonnet 5.5) | Volume-backed trend follow | orders every tick | `admit.py` SHIP; Referee daily |
| PO-013 | minion (live forecaster, Opus 5.5) | World events (Opus) | `arena/forecasts/PO-013.json` when briefed | `submit_forecast.py` ACCEPTED; Referee daily |
| PO-014 | minion (live forecaster, Sonnet 5.5) | World events (Sonnet) | `arena/forecasts/PO-014.json` when briefed | `submit_forecast.py` ACCEPTED; Referee daily |
| PO-015 | minion (live forecaster, Opus 5.5) | Elections and policy (Opus) | `arena/forecasts/PO-015.json` when briefed | `submit_forecast.py` ACCEPTED; Referee daily |
| PO-016 | minion (live forecaster, Sonnet 5.5) | Elections and policy (Sonnet) | `arena/forecasts/PO-016.json` when briefed | `submit_forecast.py` ACCEPTED; Referee daily |
| PO-017 | minion (live forecaster, Opus 5.5) | Crypto and markets (Opus) | `arena/forecasts/PO-017.json` when briefed | `submit_forecast.py` ACCEPTED; Referee daily |
| PO-018 | minion (live forecaster, Sonnet 5.5) | Crypto and markets (Sonnet) | `arena/forecasts/PO-018.json` when briefed | `submit_forecast.py` ACCEPTED; Referee daily |
| PO-019 | minion (live forecaster, Opus 5.5) | Sports and culture (Opus) | `arena/forecasts/PO-019.json` when briefed | `submit_forecast.py` ACCEPTED; Referee daily |
| PO-020 | minion (live forecaster, Sonnet 5.5) | Sports and culture (Sonnet) | `arena/forecasts/PO-020.json` when briefed | `submit_forecast.py` ACCEPTED; Referee daily |

## 6. Rules for this plant

| Field | Answer |
|---|---|
| Test command | `python3 -m pytest -q in a clean worktree` |
| Things it must never do | place a real order or hold exchange credentials; edit the data branch; edit a seated strategy file; present simulated results as performance. Hard rules 1-6 in FACTORY.md always apply. |
| Data and site terms | Polymarket Gamma and CLOB public read endpoints; docs.polymarket.com, within published rate limits |

## 7. Kill rule

| Field | Answer |
|---|---|
| Review date | 2026-12-28 (4 weeks). At least 90% of ticks landed over the trailing two weeks, each desk's data up at least 90% of ticks, every seat filled. Freeze each desk's top quartile by Sharpe. |
| Keep going only if | Decision 2027-01-25 (8 weeks). Each desk's frozen top quartile made money, combined, over weeks 5 to 8 (scripts/persistence.py evaluate). |
| If it fails | pause the desk: manager schedule off, bots frozen in the ledger, code and history kept. The Head recommends, the owner decides. |
