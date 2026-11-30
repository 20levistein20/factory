#!/usr/bin/env python3
"""Churn test: is a quant bot safe to run on the 2-minute fast clock?

  python3 scripts/cadence_check.py [--days 2] [--seed 11] [--apply] [--only arena/strategies/derivs/foo.py]

Runs every seated quant bot (or one file) through the same simulated market twice at 2-minute steps:
once acting only on the 30-minute slow tick, once acting on every fast tick. A bot is cleared for
"fast" when the fast run has no errors, does not multiply its trading (fills <= 3x slow + 10) and does
not give up more than 1% of starting equity to the extra turnover. Anything else stays "slow".
--apply writes the verdicts into arena/roster.json. The simulator is not the market: a "fast" bot
that churns live is put back to "slow" by its desk manager (edit `cadence` in the roster).
"""
import argparse
import json
import pathlib
import shutil
import sys
import tempfile

from _common import ROOT, out, roster, save_roster


def run(bots, cadence, days, seed):
    from engine.runner import run_tick
    from engine.sim import SimWorld
    from engine.store import read_json
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cad_"))
    try:
        (tmp / "root" / "arena").mkdir(parents=True)
        shutil.copy(ROOT / "arena" / "config.json", tmp / "root" / "arena" / "config.json")
        json.dump({"bots": [dict(b, cadence=cadence) for b in bots]}, open(tmp / "root" / "arena" / "roster.json", "w"))
        w = SimWorld(seed=seed, tick_min=2)
        (tmp / "data" / "hist").mkdir(parents=True)
        json.dump(w.backfill(), open(tmp / "data" / "hist" / "hl_daily.json", "w"))
        carry, errs = {}, {}
        for _ in range(int(days * 720)):
            s = run_tick(tmp / "root", tmp / "data", now=w.now + w.dt, snapshot=w.step(), build_site=False, record=True,
                         fast="auto", carry=carry)
            for e in s["errors"]:
                errs[e["bot"]] = e["err"]
        res = {}
        status = read_json(tmp / "data" / "arena" / "status.json", {})
        for b in bots:
            a = read_json(tmp / "data" / "accounts" / f"{b['id']}.json", {})
            pos_val = None
            res[b["id"]] = {"fills": a.get("n_fills", 0), "fees": round(a.get("fees", 0.0), 2), "err": errs.get(b["id"]),
                            "killed": (status.get(b["id"]) or {}).get("reason"), "ms": a.get("ms")}
        last = {}
        for p in sorted((tmp / "data" / "equity").glob("*.csv")):
            for ln in open(p):
                r = ln.strip().split(",")
                last[r[1]] = float(r[2])
        for k in res:
            res[k]["eq"] = last.get(k)
        return res
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=2)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--only")
    a = ap.parse_args()
    r = roster()
    if a.only:
        import admit
        modname, found = admit.load(pathlib.Path(a.only))
        bots = [{"id": "TEST-1", "name": "candidate", "desk": found[0].DESK, "species": "quant", "module": modname}]
    else:
        bots = [b for b in r["bots"] if b.get("species") == "quant"]
    slow, fast = run(bots, "slow", a.days, a.seed), run(bots, "fast", a.days, a.seed)
    rows, verdict = [], {}
    for b in bots:
        s, f = slow[b["id"]], fast[b["id"]]
        start = 10000.0
        ok = (not f["err"] and not f["killed"] and f["fills"] <= 3 * s["fills"] + 10
              and (f["eq"] or 0) >= (s["eq"] or 0) - 0.01 * start and (f["ms"] or 0) < 400)
        verdict[b["id"]] = "fast" if ok else "slow"
        rows.append({"id": b["id"], "name": b["name"], "cadence": verdict[b["id"]], "fills_slow": s["fills"], "fills_fast": f["fills"],
                     "eq_slow": s["eq"], "eq_fast": f["eq"], "fees_slow": s["fees"], "fees_fast": f["fees"],
                     "err": f["err"], "killed": f["killed"]})
    if a.apply and not a.only:
        for b in r["bots"]:
            if b["id"] in verdict:
                b["cadence"] = verdict[b["id"]]
        save_roster(r)
    out({"days": a.days, "fast": sum(1 for v in verdict.values() if v == "fast"), "slow": sum(1 for v in verdict.values() if v == "slow"),
         "bots": rows})
