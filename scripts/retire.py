#!/usr/bin/env python3
"""Move a bot the Referee removed from the roster to the graveyard, with its post-mortem.

  python3 scripts/retire.py KA-007 --post-mortem "Fee drag: 61 fills, average edge 0.6c against 1.7c cost." [--replaced-by KA-021]
The post-mortem must say WHY it lost in terms the next builder can use. It is also appended to the desk's LESSONS.md.
"""
import argparse
import sys
import time

from _common import ROOT, graveyard, roster, save_graveyard, save_roster, store

from engine import stats as stats_mod
from engine.util import iso

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("bot")
    ap.add_argument("--post-mortem", required=True)
    ap.add_argument("--replaced-by", default=None)
    a = ap.parse_args()
    if len(a.post_mortem.strip()) < 40:
        sys.exit("post-mortem too short: say what specifically went wrong (at least 40 characters)")
    r, g, st = roster(), graveyard(), store()
    status = st.status().get(a.bot)
    bot = next((b for b in r["bots"] if b["id"] == a.bot), None)
    if bot is None:
        sys.exit(f"{a.bot} is not in the roster")
    if not status or status.get("status") == "active":
        sys.exit(f"{a.bot} is still active: only the Referee removes bots")
    cfg = st.config()
    s = stats_mod.compute(st, cfg, {"bots": [bot]}, time.time(), curve_points=2).get(a.bot, {})
    entry = {k: bot.get(k) for k in ("id", "name", "desk", "species", "model", "module", "thesis", "gen", "parent", "beat")}
    entry.update({"reason": status.get("reason"), "detail": status.get("detail"), "ts": status.get("ts"),
                  "final_equity": status.get("final_equity"), "age_days": round(s.get("age_days", 0.0), 2),
                  "sharpe": s.get("sharpe"), "fills": s.get("fills"), "closed": s.get("closed"),
                  "post_mortem": a.post_mortem.strip(), "replaced_by": a.replaced_by})
    g["bots"].append(entry)
    r["bots"] = [b for b in r["bots"] if b["id"] != a.bot]
    save_graveyard(g)
    save_roster(r)
    lessons = ROOT / "plants" / bot["desk"] / "LESSONS.md"
    with open(lessons, "a", encoding="utf-8") as f:
        f.write(f"- {iso(time.time())[:10]} {a.bot} \"{bot.get('name')}\" ({bot.get('model')}, {bot.get('species')}) removed: "
                f"{status.get('reason')}. {a.post_mortem.strip()}\n")
    print(f"retired {a.bot}; lesson appended to {lessons.relative_to(ROOT)}")
