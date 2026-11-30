#!/usr/bin/env python3
"""The Head's daily numbers, from the engine's own files.  python3 scripts/arena_report.py   (after sync_data.sh)"""
import glob
import json
import time

from _common import ROOT, store

from engine.store import read_json

if __name__ == "__main__":
    st = store()
    d = read_json(st.data / "site" / "data.json")
    if not d:
        raise SystemExit("no site data yet: the engine has not ticked")
    a = d["arena"]
    now = time.time()
    print(f"ARENA  P&L {a['pnl']:+,.0f}  live {a['bots_live']}  winning {a['winners']}  losing {a['losers']}  "
          f"ticks 24h {a['ticks_24h']}/{a['ticks_expected_24h']}  last tick {(now - (a['last_tick'] or 0)) / 60:.0f} min ago")
    print(f"       open seats {a['vacancies']}  candidates {a['candidates'] or 'none'}  review {a['review_date']}  decision {a['decision_date']}")
    for key in ("model", "desk", "species"):
        print(f"\nLEAGUE by {key}")
        for r in d["league"][key]:
            print(f"  {r['key']:12s} n={r['n']:2d} winning={r['winners']:2d} avg={100 * (r['avg_ret'] or 0):+6.2f}% "
                  f"median Sharpe={r['med_sharpe']} total={r['pnl']:+,.0f} best={r['best']}")
    for desk in d["desks"]:
        bots = sorted((b for b in d["bots"] if b["desk"] == desk["id"] and b["status"] == "active"), key=lambda b: -b["pnl_pct"])
        print(f"\nDESK {desk['id']}  data ok={desk['ok']}  instruments={desk['n_markets']}  err={desk['err']}")
        for b in bots[:3] + bots[-3:]:
            print(f"  {b['id']} {(b['name'] or '')[:32]:32s} {100 * b['pnl_pct']:+6.2f}%  Sharpe {b['sharpe']}  fills {b['fills']}  {b['badge']}")
        since = time.strftime("%Y-%m-%d", time.gmtime(now - 86400))
        shifts = [p for p in glob.glob(str(ROOT / "plants" / desk["id"] / "shifts" / "*.md")) if p.split("/")[-1][:10] >= since]
        stale = [b["id"] for b in bots if b["species"] == "forecaster" and (not (b.get("forecast") or {}).get("asof") or now - b["forecast"]["asof"] > 12 * 3600)]
        print(f"  shift files since {since}: {len(shifts)} (12 a day expected)   forecasters stale > 12h: {stale or 'none'}")
    dead = [g for g in d["graveyard"] if g.get("ts") and now - g["ts"] < 86400]
    print(f"\nREMOVED in the last 24h: {len(dead)}")
    for g in dead:
        print(f"  {g['id']} {g['name']} ({g['reason']}): {g.get('detail')}  post-mortem: {'yes' if g.get('post_mortem') else 'MISSING'}")
    if d["health"]["strategy_errors"]:
        print("\nSTRATEGY ERRORS:", json.dumps(d["health"]["strategy_errors"][:8]))
