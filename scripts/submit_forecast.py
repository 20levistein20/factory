#!/usr/bin/env python3
"""Validate a forecaster's output and file it as arena/forecasts/<BOT>.json. This is the forecaster's
acceptance check: a shift only counts for that agent if this script prints ACCEPTED.

  python3 scripts/submit_forecast.py KA-013 /tmp/KA-013.json

Input (binary desks):  {"forecasts": [{"id": "K:...", "p": 0.63, "conf": 0.7, "why": "...", "src": ["https://..."]}]}
Input (derivs):        {"views":     [{"id": "HL:BTC", "w": 0.5, "stop": 0.06, "why": "...", "src": ["https://..."]}]}
An empty list is valid (the agent found no edge) and clears the bot's open theses.
"""
import json
import sys
import time

from _common import ROOT, latest_snapshot, roster, store

from engine.store import write_json

if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    bid, path = sys.argv[1], sys.argv[2]
    bot = next((b for b in roster()["bots"] if b["id"] == bid), None)
    if bot is None or bot.get("species") != "forecaster":
        sys.exit(f"REJECTED: {bid} is not a forecaster in the roster")
    st = store()
    cfg = st.config()
    try:
        raw = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError) as e:
        sys.exit(f"REJECTED: cannot read JSON: {e}")
    snap = latest_snapshot(st)
    if not snap:
        sys.exit("REJECTED: no market snapshot yet (run scripts/sync_data.sh)")
    now = time.time()
    ttl = cfg["llm"]["forecast_ttl_hours"] * 3600
    key = "views" if bot["desk"] == "derivs" else "forecasts"
    items = raw.get(key)
    if not isinstance(items, list):
        sys.exit(f"REJECTED: top-level '{key}' list is required")
    if len(items) > cfg["llm"]["forecast_max_markets"]:
        sys.exit(f"REJECTED: at most {cfg['llm']['forecast_max_markets']} items")
    d = snap["desks"].get(bot["desk"]) or {}
    known = {m["id"]: m for m in (d.get("markets") or []) + (d.get("insts") or [])}
    errs, clean, seen = [], [], set()
    for i, it in enumerate(items):
        tag = f"item {i + 1} ({it.get('id') if isinstance(it, dict) else '?'})"
        if not isinstance(it, dict) or it.get("id") not in known:
            errs.append(f"{tag}: id is not on this desk's current sheet")
            continue
        if it["id"] in seen:
            errs.append(f"{tag}: duplicate id")
            continue
        seen.add(it["id"])
        why = str(it.get("why") or "").strip()
        src = [s for s in (it.get("src") or []) if isinstance(s, str) and s.startswith(("http://", "https://"))]
        if len(why) < 30:
            errs.append(f"{tag}: 'why' must give the reasoning (30+ characters)")
        if not src:
            errs.append(f"{tag}: at least one source URL is required")
        o = {"id": it["id"], "why": why[:500], "src": src[:4], "expires": int(now + ttl)}
        try:
            if key == "forecasts":
                p = float(it.get("p"))
                conf = float(it.get("conf", 0.6))
                if not (0.02 <= p <= 0.98):
                    errs.append(f"{tag}: p must be within 0.02-0.98")
                if not (0.0 <= conf <= 1.0):
                    errs.append(f"{tag}: conf must be within 0-1")
                o.update({"p": round(p, 4), "conf": round(conf, 3)})
                close = known[it["id"]].get("close")
                if close:
                    o["expires"] = int(min(o["expires"], close))
            else:
                if known[it["id"]].get("kind") != "perp":
                    errs.append(f"{tag}: views are on perps only")
                w = float(it.get("w"))
                stop = float(it.get("stop", 0.08))
                if not (-1.0 <= w <= 1.0):
                    errs.append(f"{tag}: w must be within -1..1")
                if not (0.01 <= stop <= 0.25):
                    errs.append(f"{tag}: stop must be within 0.01-0.25")
                o.update({"w": round(w, 3), "stop": round(stop, 3)})
        except (TypeError, ValueError):
            errs.append(f"{tag}: numbers are missing or malformed")
        clean.append(o)
    if errs:
        sys.exit("REJECTED:\n  " + "\n  ".join(errs))
    doc = {"bot": bid, "model": bot["model"], "asof": int(now), "snapshot_ts": int(snap["ts"]), key: clean}
    if raw.get("note"):
        doc["note"] = str(raw["note"])[:300]
    write_json(ROOT / "arena" / "forecasts" / f"{bid}.json", doc, indent=1)
    print(f"ACCEPTED: {bid} {len(clean)} {key} filed")
