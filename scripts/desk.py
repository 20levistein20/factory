#!/usr/bin/env python3
"""Desk status for a manager's shift: health, vacancies, the dead awaiting retirement, stalest forecasters, table.

  python3 scripts/desk.py kalshi          (run scripts/sync_data.sh first)
"""
import argparse
import sys
import time

from _common import AGENT_MODEL, ROOT, out, roster, store

from engine import stats as stats_mod
from engine.referee import vacancies
from engine.store import read_json

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("desk", choices=("kalshi", "polymarket", "derivs", "all"))
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    st = store()
    cfg, r, status = st.config(), roster(), st.status()
    now = time.time()
    health = read_json(st.data / "health.json", {})
    stats = stats_mod.compute(st, cfg, r, now, curve_points=2)
    desks = list(cfg["desks"]) if a.desk == "all" else [a.desk]
    res = {"now": int(now), "last_tick_age_min": round((now - health.get("ts", 0)) / 60, 1) if health else None, "desks": {}}
    for d in desks:
        bots = [b for b in r["bots"] if b["desk"] == d]
        live = [b for b in bots if status.get(b["id"], {}).get("status", "active") == "active"]
        dead = [{"id": b["id"], "name": b.get("name"), "species": b.get("species"), "model": b.get("model"),
                 **{k: status[b["id"]].get(k) for k in ("reason", "detail", "final_equity")}}
                for b in bots if status.get(b["id"], {}).get("status", "active") != "active"]
        fc = []
        for b in live:
            if b.get("species") != "forecaster":
                continue
            f = st.forecast(b["id"]) or {}
            age_h = (now - f["asof"]) / 3600 if f.get("asof") else None
            fc.append({"id": b["id"], "name": b.get("name"), "model": b["model"], "agent_model": AGENT_MODEL[b["model"]],
                       "forecast_age_h": None if age_h is None else round(age_h, 1), "n": len(f.get("forecasts") or f.get("views") or [])})
        fc.sort(key=lambda x: -(x["forecast_age_h"] if x["forecast_age_h"] is not None else 1e9))
        table = []
        for b in live:
            s = stats.get(b["id"])
            if s:
                table.append({"id": b["id"], "name": b.get("name"), "species": b.get("species"), "model": b.get("model"),
                              "pnl_pct": round(100 * s["pnl_pct"], 2), "sharpe": None if s["sharpe"] is None else round(s["sharpe"], 2),
                              "age_d": round(s["age_days"], 1), "fills": s["fills"], "npos": s["npos"], "errs": s["errs"]})
        table.sort(key=lambda x: -x["pnl_pct"])
        mix = {"quant": sum(1 for b in live if b.get("species") == "quant"), "forecaster": sum(1 for b in live if b.get("species") == "forecaster"),
               "opus-5.5": sum(1 for b in live if b.get("model") == "opus-5.5"), "sonnet-5.5": sum(1 for b in live if b.get("model") == "sonnet-5.5")}
        res["desks"][d] = {"health": (health.get("desks") or {}).get(d), "vacancies": vacancies(cfg, r, status)[d], "mix": mix,
                           # Seats come from config: quant_seats and forecaster_seats per desk since the 2026-12-01
                           # restructure (derivs 12 + 4), half of the desk on either model.
                           "target_mix": {"quant": cfg["desks"][d].get("quant_seats", cfg["desks"][d]["target_bots"] - 8),
                                          "forecaster": cfg["desks"][d].get("forecaster_seats", 8),
                                          "opus-5.5": cfg["desks"][d]["target_bots"] // 2,
                                          "sonnet-5.5": cfg["desks"][d]["target_bots"] - cfg["desks"][d]["target_bots"] // 2},
                           "awaiting_retirement": dead, "forecasters_stalest_first": fc,
                           "refresh_now": [x["id"] for x in fc[: cfg["llm"]["forecasters_per_shift"]]],
                           "table": table, "errors": [e for e in health.get("strategy_errors", []) if e["bot"][:2] == d[:2].upper()]}
    if a.json:
        out(res)
        sys.exit(0)
    print(f"last tick {res['last_tick_age_min']} min ago")
    for d, x in res["desks"].items():
        h = x["health"] or {}
        print(f"\n== {d}: data ok={h.get('ok')} instruments={h.get('n')} err={h.get('err')}")
        if h.get("venues"):
            print("   venues:", {k: (v.get("ok"), v.get("n")) for k, v in h["venues"].items()})
        print(f"   vacancies={x['vacancies']}  mix={x['mix']}  target={x['target_mix']}")
        for dd in x["awaiting_retirement"]:
            print(f"   RETIRE {dd['id']} {dd['name']} [{dd['species']}, {dd['model']}]: {dd['reason']} - {dd['detail']}")
        print("   refresh forecasters now:", ", ".join(f"{f['id']}({f['agent_model']}, {f['forecast_age_h']}h)" for f in x["forecasters_stalest_first"][: cfg['llm']['forecasters_per_shift']]) or "none")
        for e in x["errors"]:
            print(f"   ERROR {e['bot']}: {e['err']}")
        print("   id      pnl%   sharpe  age  fills pos  name")
        for t in x["table"]:
            print(f"   {t['id']:7s} {t['pnl_pct']:+6.2f} {str(t['sharpe']):>7s} {t['age_d']:4.1f} {t['fills']:5d} {t['npos']:3d}  {t['name']} [{t['species'][:1]}/{(t['model'] or '')[:1]}]")
