# PO-P1 PO-P1

- role: processor on the polymarket desk
- model: opus-5.5 + scripts/admit.py
- job: Gives a ship or rework verdict on every new strategy and every engine change before it is merged.
- output each run: one line in plants/polymarket/verdicts.jsonl
- acceptance check: no merge without a verdict; tests in a clean worktree
- reports to: Foreman Bayes
- runs in: the manager's session

<!-- notes below this line are hand-written and kept -->
