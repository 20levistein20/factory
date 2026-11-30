#!/usr/bin/env python3
"""The fast loop: tick every tick.fast_seconds for loop.run_minutes, then hand over to the next run.

  python3 scripts/loop.py --data data [--minutes 27]

Runs on GitHub Actions when the repo is public (unlimited minutes). Between ticks it pulls `main`, so
a forecast or a newly seated bot is picked up within one fast tick. State lives on the runner's disk
and is pushed to the `data` branch every loop.push_every_s; if a run dies, at most that much paper
history is lost and the next run resumes from the last push.
"""
import argparse
import json
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.runner import run_tick  # noqa: E402
from engine.store import read_json  # noqa: E402

GIT_ID = ["-c", "user.name=arena-clock", "-c", "user.email=arena-clock@users.noreply.github.com"]


def git(cwd, *args, check=False):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=check)


def push_data(data, squash=False):
    git(data, "add", "-A")
    r = git(data, *GIT_ID, "commit", "--quiet", "-m", time.strftime("loop %Y-%m-%dT%H:%MZ", time.gmtime()))
    if squash:
        git(data, "checkout", "--quiet", "--orphan", "squashed")
        git(data, "add", "-A")
        git(data, *GIT_ID, "commit", "--quiet", "-m", time.strftime("data, squashed %Y-%m-%d", time.gmtime()))
        p = git(data, "push", "--quiet", "--force", "origin", "squashed:data")
        git(data, "branch", "-M", "data")
    else:
        p = git(data, "push", "--quiet", "origin", "HEAD:data")
    if p.returncode != 0:
        print("push failed:", (p.stderr or p.stdout).strip()[:300], flush=True)
    return p.returncode == 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--minutes", type=float, default=None)
    a = ap.parse_args()
    cfg = read_json(ROOT / "arena" / "config.json")
    lp = cfg.get("loop") or {}
    minutes = a.minutes if a.minutes is not None else lp.get("run_minutes", 27)
    step = cfg["tick"].get("fast_seconds", 120)
    end = time.time() + minutes * 60
    carry, last_push, n, ok_any = {}, time.time(), 0, False
    squashed = False
    while True:
        t0 = time.time()
        pull = git(ROOT, "pull", "--quiet", "--ff-only", "origin", "main")
        if pull.returncode != 0 and n == 0:
            print("pull main:", (pull.stderr or "").strip()[:200], flush=True)
        try:
            s = run_tick(ROOT, a.data, fast="auto", carry=carry)
            n += 1
            ok_any = ok_any or any(h["ok"] for h in s["health"].values())
            print(json.dumps({"tick": s["tick"], "slow": s["slow"], "fills": s["fills"], "ms": s["elapsed_ms"],
                              "ok": {k: v["ok"] for k, v in s["health"].items()}, "errors": len(s["errors"]),
                              "killed": s["killed"], "culled": s["culled"]}), flush=True)
        except Exception as e:      # one bad tick must not end the loop
            print("tick failed:", type(e).__name__, str(e)[:300], flush=True)
        now = time.time()
        if now - last_push >= lp.get("push_every_s", 300):
            # Sunday 00:00-00:30 UTC: squash the data branch once so its history stays small
            g = time.gmtime(now)
            do_squash = (not squashed) and g.tm_wday == 6 and g.tm_hour == 0 and g.tm_min < 30
            push_data(a.data, squash=do_squash)
            squashed = squashed or do_squash
            last_push = now
        if now + step > end:
            break
        time.sleep(max(1.0, step - (time.time() - t0)))
    push_data(a.data)
    print(f"loop done: {n} ticks in {minutes} min", flush=True)
    sys.exit(0 if ok_any or n == 0 else 2)
