"""Builds the tracker: data/site/data.json (+ index.html copied from site/template.html).

Everything on the screen comes from engine files. The page has no numbers of its own.

data.json is plain JSON written one top-level key per line and one bot per line, so a reader that
pages by line (a desk manager before it publishes the screen) can read all of it. The two heavy
per-bot fields are capped: CURVE_POINTS equity points and RECENT_FILLS fills.
"""
from __future__ import annotations

import json
import os
import shutil
from statistics import median

from . import stats as stats_mod
from .referee import vacancies
from .scoring import downsample
from .store import read_json
from .util import iso

MODEL_LABEL = {"opus-5.5": "Opus 5.5", "sonnet-5.5": "Sonnet 5.5", "fable": "Fable (seed)"}
CURVE_POINTS = 24            # equity points per bot (was 140); first and last point are always kept
RECENT_FILLS = 5             # newest fills per bot (was 10)
LINE_LISTS = ("bots", "graveyard")   # lists written one element per line


def dump_lines(data):
    """data.json as text: one top-level key per line, one element per line for LINE_LISTS. Still plain JSON."""
    def enc(x):
        return json.dumps(x, separators=(",", ":"))
    parts = []
    for k, v in data.items():
        if k in LINE_LISTS and isinstance(v, list) and v:
            parts.append(enc(k) + ":[\n" + ",\n".join(enc(x) for x in v) + "\n]")
        else:
            parts.append(enc(k) + ":" + enc(v))
    return "{\n" + ",\n".join(parts) + "\n}\n"


def _write_text(path, text):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)                # the old file stays whole if anything above raised


def _curve(points):
    """[[ts, equity]] with whole-second timestamps (the page only draws them)."""
    return [[int(t), e] for t, e in points]


def _r(x, n=4):
    return None if x is None else round(x, n)


def _badge(s, stt, cfg, passes):
    if stt.get("status", "active") != "active":
        return stt.get("status")
    if passes:
        return "candidate"
    if s["age_days"] < cfg["referee"]["min_eval_days"]:
        return "rookie"
    if s["pnl"] < 0 and (s["sharpe"] is None or s["sharpe"] < 0):
        return "on notice"
    if s["pnl"] > 0 or (s["sharpe"] or 0) > 0:
        return "winner"
    return "flat"


def _group(bots, key):
    out = {}
    for b in bots:
        out.setdefault(b[key], []).append(b)
    rows = []
    for k, xs in out.items():
        live = [x for x in xs if x["status"] in ("active", "pending")]
        sh = [x["sharpe"] for x in live if x["sharpe"] is not None]
        best = max(live, key=lambda x: x["pnl_pct"], default=None)
        rows.append({"key": k, "n": len(live), "pnl": _r(sum(x["pnl"] for x in xs), 2),
                     "avg_ret": _r(sum(x["pnl_pct"] for x in live) / len(live), 5) if live else None,
                     "med_sharpe": _r(median(sh), 3) if sh else None,
                     "winners": sum(1 for x in live if x["pnl"] > 0),
                     "best": best["id"] if best else None, "best_ret": _r(best["pnl_pct"], 5) if best else None})
    rows.sort(key=lambda r: -(r["avg_ret"] if r["avg_ret"] is not None else -9))
    return rows


def build(st, cfg, roster, now, view=None):
    status = st.status()
    stats = stats_mod.compute(st, cfg, roster, now, curve_points=CURVE_POINTS)
    health = read_json(st.data / "health.json", {})
    tstate = read_json(st.data / "tick_state.json", {})
    factory = read_json(st.root / "state.json", {})
    grave = read_json(st.root / "arena" / "graveyard.json", {"bots": []})
    fills = st.recent_fills(days=4)
    by_bot = {}
    for f in fills:
        by_bot.setdefault(f["bot"], []).append(f)
    book = view["by_id"] if view else {}
    bots = []
    for b in roster.get("bots", []):
        bid = b["id"]
        s = stats.get(bid)
        acct = st.account(bid)
        stt = status.get(bid, {})
        if s is None or acct is None:
            bots.append({"id": bid, "name": b.get("name"), "desk": b["desk"], "species": b.get("species", "quant"),
                         "model": b.get("model"), "thesis": b.get("thesis"), "status": "pending", "badge": "pending",
                         "equity": cfg["start_cash"], "pnl": 0.0, "pnl_pct": 0.0, "sharpe": None, "sharpe_prov": None,
                         "psr": None, "dsr": None, "maxdd": 0.0, "age_days": 0.0, "fills": 0, "closed": 0, "winrate": None,
                         "fees": 0.0, "npos": 0, "curve": [], "positions": [], "recent": [], "gen": b.get("gen", 1)})
            continue
        passes, fails = stats_mod.paper_bar(s, cfg)
        pos = []
        for tok, p in acct.get("pos", {}).items():
            mult = p.get("mult", 1.0)
            mk = p.get("mk", p["avg"])
            if p["kind"] in ("binary", "option"):
                val = p["q"] * mk * mult
            else:
                val = p["q"] * mk * mult
            upnl = (mk - p["avg"]) * p["q"] * mult
            pos.append({"inst": tok, "t": p.get("t") or tok, "q": _r(p["q"], 4), "avg": _r(p["avg"], 4), "mk": _r(mk, 4),
                        "val": _r(val, 2), "upnl": _r(upnl, 2), "kind": p["kind"]})
        pos.sort(key=lambda x: -abs(x["val"] or 0))
        rec = [{"ts": int(f["ts"]), "inst": f["inst"], "t": f.get("title"), "side": f["side"], "qty": f["qty"], "px": f["px"],
                "fee": f.get("fee", 0), "tag": f.get("tag"), "maker": f.get("maker", False)} for f in by_bot.get(bid, [])[-RECENT_FILLS:]][::-1]
        e = {
            "id": bid, "name": b.get("name"), "desk": b["desk"], "species": b.get("species", "quant"),
            "model": b.get("model"), "author": b.get("author"), "thesis": b.get("thesis"), "gen": b.get("gen", 1),
            "parent": b.get("parent"), "beat": b.get("beat"), "status": stt.get("status", "active"),
            "reason": stt.get("reason"), "detail": stt.get("detail"),
            "equity": _r(s["equity"], 2), "pnl": _r(s["pnl"], 2), "pnl_pct": _r(s["pnl_pct"], 5),
            "sharpe": _r(s["sharpe"], 3), "sharpe_prov": _r(s["sharpe_prov"], 3), "psr": _r(s["psr"], 3), "dsr": _r(s["dsr"], 3),
            "vol": _r(s["vol"], 4), "maxdd": _r(s["maxdd"], 4), "bars": s["bars"], "age_days": _r(s["age_days"], 2),
            "born": s["born"], "fills": s["fills"], "closed": s["closed"], "winrate": _r(s["winrate"], 3),
            "fees": _r(s["fees"], 2), "funding": _r(s["funding"], 2), "npos": s["npos"], "nrest": s["nrest"],
            "errs": s["errs"], "last_error": acct.get("last_error") if s["errs"] else None, "last_fill": s["last_fill"],
            "notes": (acct.get("notes") or [])[:3], "curve": _curve(s["curve"]), "positions": pos[:8], "recent": rec,
            "badge": _badge(s, stt, cfg, passes), "bar_fails": fails[:5],
        }
        if e["species"] == "forecaster":
            fc = st.forecast(bid) or {}
            items = fc.get("forecasts") or fc.get("views") or []
            out_items = []
            for it in items[:10]:
                inst = book.get(it.get("id")) if book else None
                out_items.append({"id": it.get("id"), "t": (inst.get("title") if inst else None) or it.get("title") or it.get("id"),
                                  "p": it.get("p"), "w": it.get("w"), "mkt": _r(inst.mid, 4) if inst is not None and inst.mid is not None else None,
                                  "why": (it.get("why") or "")[:220], "src": (it.get("src") or [None])[0]})
            e["forecast"] = {"asof": fc.get("asof"), "n": len(items), "items": out_items}
        bots.append(e)
    # arena-wide P&L curve (sum of every bot's last known P&L at each tick)
    last, curve = {}, []
    cur_ts = None
    start = {b["id"]: (st.account(b["id"]) or {}).get("start", cfg["start_cash"]) for b in roster.get("bots", [])}
    for ts, bot, eq, _c, _n in st.equity_rows():
        if cur_ts is not None and ts != cur_ts:
            curve.append([cur_ts, round(sum(last.values()), 2)])
        cur_ts = ts
        last[bot] = eq - start.get(bot, cfg["start_cash"])
    if cur_ts is not None:
        curve.append([cur_ts, round(sum(last.values()), 2)])
    # ticks landed in the last 24h
    landed = fast_24h = 0
    last_tick = None
    try:
        with open(st.data / "ticks.jsonl", "r", encoding="utf-8") as f:
            for ln in f.readlines()[-1600:]:
                try:
                    t = json.loads(ln)
                except json.JSONDecodeError:
                    continue
                last_tick = t["ts"]
                if now - t["ts"] <= 86400:
                    if t.get("f"):
                        fast_24h += 1
                    else:
                        landed += 1
    except FileNotFoundError:
        pass
    dead = [{"id": b["id"], "name": b["name"], "desk": b["desk"], "model": b.get("model"), "species": b.get("species"),
             "reason": b["reason"], "detail": b.get("detail"), "ts": status[b["id"]].get("ts"), "final_equity": b["equity"],
             "age_days": b["age_days"], "post_mortem": None, "replaced_by": None}
            for b in bots if b["status"] in ("culled", "killed")]
    for g in grave.get("bots", []):
        dead.append({k: g.get(k) for k in ("id", "name", "desk", "model", "species", "reason", "detail", "ts", "final_equity",
                                           "age_days", "post_mortem", "replaced_by")})
    dead.sort(key=lambda x: -(x.get("ts") or 0))
    live = [b for b in bots if b["status"] in ("active", "pending")]
    elapsed_days = (now - tstate["first_ts"]) / 86400.0 if tstate.get("first_ts") else 0.0
    expected = min(1440 / cfg["tick"]["minutes"], max(1.0, elapsed_days * 1440 / cfg["tick"]["minutes"]))
    expected = max(expected, min(landed, 1440 / cfg["tick"]["minutes"]))     # forced ticks never make the ratio exceed 1
    data = {
        "generated": now, "generated_iso": iso(now),
        "arena": {
            "name": factory.get("name", "The Arena"), "start_cash": cfg["start_cash"], "bots_live": len(live),
            "bots_total_ever": len(bots) + len(grave.get("bots", [])),
            "equity": _r(sum(b["equity"] for b in live), 2), "pnl": _r(sum(b["pnl"] for b in bots) + sum((g.get("final_equity") or cfg["start_cash"]) - cfg["start_cash"] for g in grave.get("bots", [])), 2),
            "winners": sum(1 for b in live if b["pnl"] > 0), "losers": sum(1 for b in live if b["pnl"] < 0),
            "candidates": [b["id"] for b in live if b["badge"] == "candidate"],
            "first_tick": tstate.get("first_ts"), "last_tick": last_tick, "tick_no": tstate.get("n", 0),
            "ticks_24h": landed, "ticks_expected_24h": round(expected), "tick_minutes": cfg["tick"]["minutes"],
            "fast_ticks_24h": fast_24h, "fast_seconds": cfg["tick"].get("fast_seconds"), "fast_n": tstate.get("fast_n", 0),
            "vacancies": vacancies(cfg, roster, status), "curve": _curve(downsample(curve, 220)),
            "review_date": (factory.get("kill_rule") or {}).get("review_date"),
            "decision_date": (factory.get("kill_rule") or {}).get("decision_date"),
        },
        "desks": [{"id": d, "label": v["label"], "plant": v["plant"], "target": v["target_bots"],
                   "ok": (health.get("desks") or {}).get(d, {}).get("ok"),
                   "n_markets": (health.get("desks") or {}).get(d, {}).get("n"),
                   "err": (health.get("desks") or {}).get(d, {}).get("err"),
                   "venues": (health.get("desks") or {}).get(d, {}).get("venues"),
                   "manager": ((factory.get("desks") or {}).get(d) or {}).get("manager")} for d, v in cfg["desks"].items()],
        "league": {"model": _group(bots, "model"), "desk": _group(bots, "desk"), "species": _group(bots, "species")},
        "rules": {"referee": cfg["referee"], "paper_bar": {k: v for k, v in cfg["paper_bar"].items() if not k.startswith("_")},
                  "scoring": cfg["scoring"], "execution": cfg["execution"]},
        "health": {"strategy_errors": health.get("strategy_errors", []), "elapsed_ms": health.get("elapsed_ms"),
                   "killed": health.get("killed", []), "culled": health.get("culled", [])},
        "model_labels": MODEL_LABEL,
        "bots": bots, "graveyard": dead[:80],
    }
    out = st.data / "site"
    out.mkdir(parents=True, exist_ok=True)
    _write_text(out / "data.json", dump_lines(data))
    tpl = st.root / "site" / "template.html"
    if tpl.exists():
        shutil.copyfile(tpl, out / "index.html")
    return data
