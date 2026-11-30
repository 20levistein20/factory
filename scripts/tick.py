#!/usr/bin/env python3
"""Run one live arena tick (GitHub Actions calls this every 30 minutes).

  python3 scripts/tick.py --data data
"""
import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.runner import run_tick  # noqa: E402

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--no-site", action="store_true")
    a = ap.parse_args()
    s = run_tick(ROOT, a.data, build_site=not a.no_site)
    print(json.dumps({k: s[k] for k in ("tick", "bots", "fills", "killed", "culled", "elapsed_ms")}))
    for desk, h in s["health"].items():
        print(f"  {desk:11s} ok={h['ok']} n={h['n']} ms={h.get('ms')} err={h.get('err')}")
    if s["errors"]:
        print("  strategy errors:", json.dumps(s["errors"][:10]))
    # A tick with every desk down is a failed run (shows red in Actions); one desk down is not.
    sys.exit(0 if any(h["ok"] for h in s["health"].values()) else 2)
