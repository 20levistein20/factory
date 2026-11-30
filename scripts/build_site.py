#!/usr/bin/env python3
"""Rebuild the tracker from the data tree without running a tick.  python3 scripts/build_site.py [--data data]"""
import argparse
import time

from _common import ROOT, store

from engine import sitegen
from engine.store import read_json

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data"))
    a = ap.parse_args()
    st = store(a.data)
    ts = read_json(st.data / "tick_state.json", {})
    d = sitegen.build(st, st.config(), st.roster(), ts.get("last_ts") or time.time())
    print(f"built {st.data / 'site'}: {len(d['bots'])} bots, tick {d['arena']['tick_no']}")
