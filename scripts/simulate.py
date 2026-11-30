#!/usr/bin/env python3
"""Run the arena against the synthetic world (tests, smoke checks, tracker previews). No network.

  python3 scripts/simulate.py --ticks 400 --data /tmp/simdata [--root DIR] [--seed 7]
Sim output is test data. Never publish it as performance.
"""
import argparse
import json
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.runner import run_tick  # noqa: E402
from engine.sim import SimWorld  # noqa: E402


def simulate(root, data, ticks, seed=7, site_every=0, start_ts=None, quiet=False):
    w = SimWorld(seed=seed, start_ts=start_ts)
    hist = pathlib.Path(data) / "hist" / "hl_daily.json"
    if not hist.exists():
        hist.parent.mkdir(parents=True, exist_ok=True)
        json.dump(w.backfill(), open(hist, "w"))
    t0 = time.time()
    last = None
    for i in range(ticks):
        snap = w.step()
        last = run_tick(root, data, now=w.now, snapshot=snap, build_site=bool(site_every and (i + 1) % site_every == 0) or i == ticks - 1)
        if not quiet and (i + 1) % 100 == 0:
            print(f"  tick {i + 1}/{ticks}  fills={last['fills']}  errors={len(last['errors'])}  {time.time() - t0:.1f}s")
    return last


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticks", type=int, default=300)
    ap.add_argument("--data", required=True)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    s = simulate(a.root, a.data, a.ticks, a.seed)
    print(json.dumps({k: s[k] for k in ("tick", "bots", "fills", "killed", "culled", "elapsed_ms")}))
