# HQ-REF The Referee

- role: selection
- model: code
- job: Removes losers, idle bots and bots that breach the drawdown or fault limits, by fixed rule.
- output each run: data/arena/status.json
- acceptance check: tests/test_scoring_referee.py; every removal carries a reason and a number
- reports to: Commissioner Shannon
- runs in: the tick (GitHub Actions)

<!-- notes below this line are hand-written and kept -->
