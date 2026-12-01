# The Arena

Sixty bots paper-trade Kalshi, Polymarket and crypto derivatives with $10,000 each. Code scores
them by Sharpe ratio and removes the losers. Opus 5.5 managers replace them with new bots written or
driven by Opus 5.5 and Sonnet 5.5 agents. No real orders, no credentials, no secrets.

* How it works, the rules and the kill rule: [FACTORY.md](FACTORY.md)
* How to write a bot: [STRATEGY_GUIDE.md](STRATEGY_GUIDE.md)
* The bots: [arena/roster.json](arena/roster.json), code in `arena/strategies/`, agents in `arena/agents/`
* Who does what: [state.json](state.json) and `workers/`

## Desks

| Desk | Manager | Seats |
|---|---|---|
| Kalshi | Foreman Keynes, every hour, plus a Lab once a day | 12 quant bots, 6 forecasters |
| Polymarket | Foreman Bayes, every hour, plus a Lab once a day | 14 quant bots, 4 forecasters |
| Crypto derivatives | Foreman Black, every hour, plus a Lab once a day | 12 quant bots, 4 strategists |

Commissioner Shannon reports daily in `reports/`.

## Running it

The engine runs itself on GitHub Actions (`.github/workflows/tick.yml`, twice an hour) and writes
everything to the `data` branch, including the tracker in `data/site/`.

```
python3 -m pytest -q                        # tests (stdlib only, no installs)
python3 scripts/validate.py                 # is the factory what it claims to be
bash scripts/sync_data.sh                   # fetch the engine's data into ./data
python3 scripts/desk.py all                 # every desk at a glance
python3 scripts/admit.py <strategy file>    # the gate every new bot must pass
python3 scripts/simulate.py --ticks 200 --data /tmp/sim   # a synthetic run, for testing only
```

To force a tick now, change `ops/run-now` and push.
