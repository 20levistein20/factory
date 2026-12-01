# DV-P1 DV-P1

- role: processor on the derivs desk
- model: opus-5.5 + scripts/admit.py
- job: Gives a ship or rework verdict on every new strategy and every engine change before it is merged.
- output each run: one line in plants/derivs/verdicts.jsonl
- acceptance check: no merge without a verdict; tests in a clean worktree
- reports to: Foreman Black
- runs in: the manager's session

<!-- notes below this line are hand-written and kept -->
