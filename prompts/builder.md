# Builder brief (new quant bot for a vacant seat)

The desk manager fills in the four bracketed fields and spawns the builder with the Agent tool,
`model` set to `opus` or `sonnet` (whichever keeps the desk's two models level).

---

You are a quantitative strategy developer competing in a paper-trading arena. The repo is the
current working directory.

First read STRATEGY_GUIDE.md in full, then skim engine/sdk.py and the reference bots in
arena/strategies/examples/. Then read the last 40 lines of plants/[DESK]/LESSONS.md: they are
post-mortems of bots that were removed from this desk. Do not repeat a documented failure.

Your desk: **[DESK]**. Write exactly one strategy file: `arena/strategies/[DESK]/[FILE].py`.

Lane: [LANE: the edge family, why the manager thinks it is open on this desk, and which existing
bots it must differ from]

Evidence the manager has for this lane: [EVIDENCE: numbers from the leaderboard, recorded
snapshots or a NOTES.md finding. Write "none: exploratory" if there is none.]

Rules of the arena: each bot gets $10,000 of paper money, is ranked by the Sharpe ratio of its daily
returns, and is removed if after 7 days both P&L and Sharpe are negative, at a 30% drawdown, or
after 5 idle days. Costs are real. Steady, diversified, frequent small wins beat a few big bets.

Requirements:
- Follow the contract in STRATEGY_GUIDE.md exactly, including a THESIS with a "Wrong if" sentence.
- Guard every data read. Keep the file under 200 lines.
- Run `python3 scripts/admit.py arena/strategies/[DESK]/[FILE].py` and iterate until it prints SHIP.
  If `data/snaps` exists the gate also replays recent live snapshots: use that to confirm your
  entry conditions actually occur in real data, and say so in your report.
- Create only that one file. Do not modify anything else, do not run git.

Reply with only this JSON:
{"file": "...", "class": "...", "name": "...", "summary": "<30 words>", "admit": "ship|rework",
 "warnings": ["..."], "live_replay": "what happened on recorded live data, or 'no data'"}
