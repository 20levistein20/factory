#!/usr/bin/env python3
"""OWNER ONLY: remove bots by the owner's decision (not on results) and record why.

  python3 scripts/restructure.py --reason "<why, for the next builder>" KA-005 KA-012 ...

The Referee removes bots on results; managers and Labs never remove one. This script exists for the one
other case: the owner restructures the arena in chat (a family of strategies is dropped, a bot is
found to be broken). The bot leaves the roster, goes to the graveyard with reason "restructure" and
its numbers at removal, and the reason is appended to the desk's LESSONS.md. Removed bots still count
as trials in the deflated Sharpe, so cutting bots never makes the survivors look better.
"""
import argparse
import sys
import time

from _common import ROOT, graveyard, roster, save_graveyard, save_roster, store

from engine.store import read_json
from engine.util import iso

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("bots", nargs="+")
    ap.add_argument("--reason", required=True)
    ap.add_argument("--replaced-by", default=None)
    a = ap.parse_args()
    if len(a.reason.strip()) < 40:
        sys.exit("reason too short: say why, in terms the next builder can use (at least 40 characters)")
    r, g, st = roster(), graveyard(), store()
    site = read_json(st.data / "site" / "data.json", {}) or {}
    live = {b["id"]: b for b in site.get("bots", [])}
    now = time.time()
    for bid in a.bots:
        bot = next((b for b in r["bots"] if b["id"] == bid), None)
        if bot is None:
            sys.exit(f"{bid} is not in the roster")
        s = live.get(bid, {})
        entry = {k: bot.get(k) for k in ("id", "name", "desk", "species", "model", "module", "thesis", "gen", "parent", "beat")}
        entry.update({"reason": "restructure", "detail": "removed by the owner's decision, not on results", "ts": now,
                      "final_equity": s.get("equity"), "age_days": round(s.get("age_days") or 0.0, 2),
                      "sharpe": s.get("sharpe"), "fills": s.get("fills"), "closed": s.get("closed"),
                      "post_mortem": a.reason.strip(), "replaced_by": a.replaced_by})
        g["bots"].append(entry)
        r["bots"] = [b for b in r["bots"] if b["id"] != bid]
        with open(ROOT / "plants" / bot["desk"] / "LESSONS.md", "a", encoding="utf-8") as f:
            f.write(f"- {iso(now)[:10]} {bid} \"{bot.get('name')}\" ({bot.get('model')}, {bot.get('species')}) removed: "
                    f"restructure (owner). {a.reason.strip()}\n")
        print(f"removed {bid} {bot.get('name')}")
    save_graveyard(g)
    save_roster(r)
