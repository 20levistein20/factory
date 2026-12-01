#!/usr/bin/env python3
"""Seat a new bot in the arena (fills a vacancy). The engine gives it $10,000 at its first tick.

Quant bot (must already pass scripts/admit.py; this script re-runs it and refuses on REWORK):
  python3 scripts/new_bot.py --file arena/strategies/kalshi/my_bot.py --model opus-5.5 [--parent KA-004] [--params '{"x":1}']
Forecaster bot (needs arena/agents/<ID>.md written afterwards; the id is printed):
  python3 scripts/new_bot.py --forecaster --desk polymarket --model sonnet-5.5 --name "Geopolitics" --beat '{"cats":["geopolitics"]}'
"""
import argparse
import json
import pathlib
import sys
import time

from _common import MODELS, ROOT, next_id, out, roster, save_roster, store

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--file")
    ap.add_argument("--forecaster", action="store_true")
    ap.add_argument("--desk")
    ap.add_argument("--model", required=True, choices=MODELS)
    ap.add_argument("--name")
    ap.add_argument("--beat", default=None, help="JSON: {cats:[], keywords:[], exclude:[], max_days: n}")
    ap.add_argument("--params", default=None)
    ap.add_argument("--parent", default=None)
    ap.add_argument("--author", default=None)
    ap.add_argument("--skip-admit", action="store_true", help="only for the founding roster build")
    a = ap.parse_args()
    r = roster()
    st = store()
    want = st.config()["llm"].get("new_seat_model")
    if want and a.model != want:
        sys.exit(f"new seats run on {want} (arena/config.json llm.new_seat_model, the owner's rule); got {a.model}")
    params = json.loads(a.params) if a.params else {}
    if a.forecaster:
        if a.desk not in ("kalshi", "polymarket", "derivs") or not a.name:
            sys.exit("--forecaster needs --desk and --name")
        bot = {"id": next_id(a.desk, r, status=st.status()), "name": a.name, "desk": a.desk, "species": "forecaster",
               "module": "engine.forecast_trader", "cls": "ViewTrader" if a.desk == "derivs" else "ForecastTrader",
               "model": a.model, "beat": json.loads(a.beat) if a.beat else {}, "params": params}
        bot["thesis"] = f"{a.model} agent forecasting its beat every shift; positions sized by fractional Kelly. See arena/agents/{bot['id']}.md."
    else:
        if not a.file:
            sys.exit("--file is required for a quant bot")
        import admit
        path = pathlib.Path(a.file)
        if not a.skip_admit:
            v = admit.admit(path)
            if v["verdict"] != "ship":
                out(v)
                sys.exit("REWORK: not seated")
        modname, found = admit.load(path)
        if len(found) != 1:
            sys.exit("file must define exactly one Strategy")
        cls = found[0]
        if any(b["module"] == modname and not params for b in r["bots"]):
            sys.exit(f"{modname} is already seated; a clone needs different --params")
        bot = {"id": next_id(cls.DESK, r, status=st.status()), "name": a.name or cls.NAME, "desk": cls.DESK, "species": "quant",
               "module": modname, "model": a.model, "thesis": cls.THESIS, "params": params}
        # Fast clock (2 minutes) only for bots that do not churn on it; the churn test decides, not the author.
        bot["cadence"] = "slow"
        if not a.skip_admit:
            import cadence_check
            probe = [dict(bot, id="TEST-1")]
            s_, f_ = cadence_check.run(probe, "slow", 1.0, 11)["TEST-1"], cadence_check.run(probe, "fast", 1.0, 11)["TEST-1"]
            if (not f_["err"] and not f_["killed"] and f_["fills"] <= 3 * s_["fills"] + 10
                    and (f_["eq"] or 0) >= (s_["eq"] or 0) - 100.0 and (f_["ms"] or 0) < 400):
                bot["cadence"] = "fast"
    bot["author"] = a.author or f"{a.model} agent"
    bot["gen"] = 1
    if a.parent:
        par = next((b for b in r["bots"] if b["id"] == a.parent), None)
        bot["parent"] = a.parent
        bot["gen"] = (par or {}).get("gen", 1) + 1
    bot["seated"] = int(time.time())
    r["bots"].append(bot)
    save_roster(r)
    import subprocess, sys                      # every seat gets its worker card (validate.py requires one)
    subprocess.run([sys.executable, str(ROOT / "scripts" / "roster.py")], check=False, capture_output=True)
    out({"seated": bot["id"], "desk": bot["desk"], "species": bot["species"], "model": bot["model"], "name": bot["name"]})
