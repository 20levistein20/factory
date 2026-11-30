#!/usr/bin/env python3
"""The kill-rule test: do early winners keep winning out of sample?

  python3 scripts/persistence.py freeze      on the review date: record each desk's top quartile by Sharpe
  python3 scripts/persistence.py evaluate    on the decision date: did those bots make money since?
A desk passes if its frozen bots' combined P&L since the freeze is positive. No selection happens after
the freeze, so luck does not repeat and skill should.
"""
import sys
import time

from _common import ROOT, store

from engine import stats as stats_mod
from engine.store import read_json, write_json
from engine.util import day

PATH = ROOT / "reports" / "persistence.json"

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("freeze", "evaluate"):
        sys.exit(__doc__)
    st = store()
    cfg, roster, status = st.config(), st.roster(), st.status()
    now = time.time()
    stats = stats_mod.compute(st, cfg, roster, now, curve_points=2)
    if sys.argv[1] == "freeze":
        out = {"frozen": day(now), "ts": now, "desks": {}}
        for desk in cfg["desks"]:
            live = [(stats[b["id"]]["sharpe"], b["id"]) for b in roster["bots"]
                    if b["desk"] == desk and b["id"] in stats and status.get(b["id"], {}).get("status", "active") == "active"
                    and stats[b["id"]]["sharpe"] is not None]
            live.sort(reverse=True)
            top = live[: max(1, len(live) // 4)]
            out["desks"][desk] = {"bots": {bid: {"sharpe_at_freeze": round(sh, 3), "equity_at_freeze": round(stats[bid]["equity"], 2)} for sh, bid in top},
                                  "ranked": len(live)}
        write_json(PATH, out, indent=1)
        print(f"frozen {PATH.relative_to(ROOT)}:", {d: list(v["bots"]) for d, v in out["desks"].items()})
        sys.exit(0)
    fr = read_json(PATH)
    if not fr:
        sys.exit("nothing frozen: run `freeze` on the review date first")
    ok_all = True
    for desk, d in fr["desks"].items():
        tot = 0.0
        for bid, f in d["bots"].items():
            if bid in stats:
                eq = stats[bid]["equity"]
            else:
                eq = (status.get(bid) or {}).get("final_equity", f["equity_at_freeze"])
            tot += eq - f["equity_at_freeze"]
        verdict = "PASS" if tot > 0 else "FAIL"
        ok_all &= tot > 0
        print(f"{desk:11s} {verdict}  frozen top quartile ({len(d['bots'])} bots) made {tot:+,.2f} since {fr['frozen']}")
    sys.exit(0 if ok_all else 1)
