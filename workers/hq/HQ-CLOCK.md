# HQ-CLOCK The Clock

- role: engine
- model: code
- job: Pulls live public data and runs every bot twice an hour.
- output each run: one commit on the data branch per tick: accounts, fills, equity, snapshot, health, tracker
- acceptance check: data/health.json; at least 90% of ticks land (data/ticks.jsonl)
- reports to: Commissioner Shannon
- runs in: GitHub Actions, cron 7,37 * * * *

<!-- notes below this line are hand-written and kept -->
