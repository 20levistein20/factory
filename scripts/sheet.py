#!/usr/bin/env python3
"""Market sheet for a forecaster agent: what is tradable on its beat right now, with prices and rules.

  python3 scripts/sheet.py KA-013 [--n 24]        (run scripts/sync_data.sh first)
The manager pastes this sheet into the forecaster's prompt. Only ids on this sheet may be forecast.
"""
import argparse
import sys
import time

from _common import latest_snapshot, roster, store

from engine.forecast_trader import ForecastTrader
from engine.store import read_json
from engine.util import iso

P_MIN, P_MAX = 0.02, 0.98          # the limits scripts/submit_forecast.py puts on a forecast's p
ASK_MIN, ASK_MAX = 0.01, 0.99      # engine/forecast_trader.py skips a side whose ask is at or outside these


def sides_open(m):
    """How many sides of a binary market (0, 1 or 2) the forecast engine could open on some allowed forecast.

    The engine buys a side when its probability beats the ask plus the fee by min_edge / conf. The most a
    forecast can claim for a side is P_MAX (p = 0.98 for YES, p = 0.02 for NO), so at conf 1 a side is open
    only while its ask is at most P_MAX - min_edge (0.94 today), and above the engine's ASK_MIN. The fee is
    left out, which makes this slightly generous (under 0.3 cents at these prices). A market at 0.951/0.952
    has one side open (NO), one at 0.024/0.025 has one (YES), one at 0.001/0.002 has none: no forecast can
    trade it. Ranking by volume alone filled the sheet with such rows (17 of 24 on one beat, 2026-12-01).
    """
    top = P_MAX - ForecastTrader.PARAMS["min_edge"]
    ya, yb, na = m.get("ya"), m.get("yb"), m.get("na")
    if na is None and yb is not None:
        na = 1.0 - yb
    return sum(1 for ask in (ya, na) if ask is not None and ASK_MIN < ask < ASK_MAX and ask <= top + 1e-9)


def match(m, beat):
    cats = beat.get("cats")
    if cats and m.get("cat") not in cats:
        return False
    t = (m.get("title") or "").lower()
    if beat.get("keywords") and not any(k.lower() in t for k in beat["keywords"]):
        return False
    if any(k.lower() in t for k in beat.get("exclude", [])):
        return False
    return True


def build(bot, st, n, now):
    snap = latest_snapshot(st)
    if not snap:
        return None, "no snapshot yet"
    beat = bot.get("beat") or {}
    acct = st.account(bot["id"]) or {"pos": {}}
    prev = {f["id"]: f for f in (st.forecast(bot["id"]) or {}).get("forecasts", []) + (st.forecast(bot["id"]) or {}).get("views", [])}
    rules = read_json(st.data / "meta" / "rules.json", {})
    lines = [f"# Market sheet for {bot['id']} \"{bot.get('name')}\"  (snapshot {iso(snap['ts'])}, now {iso(now)})", ""]
    if bot["desk"] == "derivs":
        d = snap["desks"].get("derivs") or {}
        allp = sorted((i for i in d.get("insts", []) if i["kind"] == "perp"), key=lambda i: -(i.get("vol24") or 0))
        off = beat.get("exclude_unds") or []
        perps = [i for i in allp if (not beat.get("unds") or i["und"] in beat["unds"]) and i["und"] not in off]
        head = ["id | mark | 24h % | funding %/day | 24h volume $m | your position | your last view", "---|---|---|---|---|---|---"]

        def row(i):
            ch = (i["mark"] / i["prev"] - 1) * 100 if i.get("prev") else None
            pos = acct["pos"].get(i["id"], {}).get("q", 0)
            pv = prev.get(i["id"], {})
            return (f"{i['id']} | {i['mark']:.6g} | {'' if ch is None else f'{ch:+.1f}'} | {(i.get('fund') or 0) * 2400:+.3f} | "
                    f"{(i.get('vol24') or 0) / 1e6:.0f} | {pos:.4g} | {pv.get('w', '')}")

        lines += head + [row(i) for i in perps[:n]]
        # A beat that excludes underlyings (the altcoin beat excludes BTC and ETH) still needs them as the
        # other side of a pair: its method says to hedge, and the brief allows only ids on the sheet.
        hedges = [i for i in allp if i["und"] in off]
        if hedges:
            lines += ["", "Hedge legs (off your beat: list one only as the other side of a pair with a perp above):"]
            lines += head + [row(i) for i in hedges]
        # Every refresh is a new agent. It saw the weight of a held view but not why it was opened, and a
        # view that is not repeated is closed: 7 round trips in one shift were closed that way, each tagged
        # "view expired" (LESSONS.md, 2026-12-01). With the reason printed, a close is a decision.
        fc = st.forecast(bot["id"]) or {}
        mine = [v for v in fc.get("views", []) if v.get("w")]
        if mine:
            lines += ["", f"Views you filed at {iso(fc['asof']) if fc.get('asof') else 'the last refresh'}, with the reason for each "
                          "(repeat a view to keep it; leave one out only if its reason no longer holds, and say which in your note):"]
            lines += [f"- {v['id']} w={v['w']:+g} stop={v.get('stop')}: {v.get('why') or '(no reason recorded)'}" for v in mine]
        ix = d.get("index") or {}
        lines += ["", "Index: " + ", ".join(f"{k} {v:,.6g}" for k, v in list(ix.items())[:8])]
        opts = [o for o in d.get("insts", []) if o["kind"] == "option" and o.get("iv")]
        for und in ("BTC", "ETH"):
            near = sorted((o for o in opts if o["und"] == und and abs(o["k"] / (ix.get(und) or o["k"]) - 1) < 0.03), key=lambda o: o["exp"])
            if near:
                lines.append(f"{und} at-the-money implied vol by expiry: " + ", ".join(
                    f"{(o['exp'] - snap['ts']) / 86400:.0f}d {o['iv'] * 100:.0f}%" for o in near[::max(1, len(near) // 5)][:5]))
        return "\n".join(lines), None
    ms = [m for m in (snap["desks"].get(bot["desk"]) or {}).get("markets", []) if not m.get("stale") and match(m, beat)]
    max_days = beat.get("max_days")
    if max_days:
        ms = [m for m in ms if m.get("close") and (m["close"] - snap["ts"]) <= max_days * 86400]
    held = {t[:-2] for t in acct["pos"]}
    # held and previously forecast first; then markets a forecast can still trade, both sides before one side
    # before none; then 24h volume. Nothing is dropped: the dead rows only move down.
    ms.sort(key=lambda m: (m["id"] not in held and m["id"] not in prev, -sides_open(m), -(m.get("vol24") or 0)))
    live = [sides_open(m) for m in ms]
    lines.append(f"{len(ms)} markets match the beat; showing {min(n, len(ms))} (held and previously forecast first, then markets "
                 f"where a forecast can open both sides, one side, neither; within each, by 24h volume).")
    lines.append(f"Of the {len(ms)}: {live.count(2)} can be opened on both sides by an allowed forecast, {live.count(1)} on one side only "
                 f"(the other side's ask is past {P_MAX - ForecastTrader.PARAMS['min_edge']:.2f}), {live.count(0)} on neither.")
    for m in ms[:n]:
        days = (m["close"] - snap["ts"]) / 86400 if m.get("close") else None
        pos = ", ".join(f"{k[-1]} x{v['q']:.0f} @ {v['avg']:.2f}" for k, v in acct["pos"].items() if k[:-2] == m["id"])
        pv = prev.get(m["id"])
        lines += ["", f"## {m['id']}", f"{m['title']}",
                  f"- yes bid/ask: {m.get('yb')} / {m.get('ya')}   last: {m.get('last')}   24h volume: {m.get('vol24'):,.0f}   category: {m.get('cat')}",
                  f"- closes: {iso(m['close']) if m.get('close') else '?'}" + (f"  ({days:.1f} days)" if days is not None else "")]
        if rules.get(m["id"]):
            lines.append(f"- rules: {rules[m['id']]}")
        if pos:
            lines.append(f"- you hold: {pos}")
        if pv:
            lines.append(f"- your last forecast: p={pv.get('p')} conf={pv.get('conf')} ({pv.get('why', '')[:120]})")
    return "\n".join(lines), None


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("bot")
    ap.add_argument("--n", type=int, default=24)
    a = ap.parse_args()
    bot = next((b for b in roster()["bots"] if b["id"] == a.bot), None)
    if bot is None or bot.get("species") != "forecaster":
        sys.exit(f"{a.bot} is not a forecaster in the roster")
    text, err = build(bot, store(), a.n, time.time())
    if err:
        sys.exit(err)
    print(text)
