"""One tick of the arena: fetch -> settle -> fund -> resting orders -> strategies -> mark -> kill
checks -> persist -> (daily) referee -> record snapshot -> build the tracker.

The runner is stateless between ticks. Everything it needs is on disk in the data tree, so a tick can
run on GitHub Actions, on a laptop, or inside a replay with a synthetic snapshot.
"""
from __future__ import annotations

import importlib
import signal
import sys
import threading
import time

from . import referee as ref
from . import stats as stats_mod
from .broker import Broker
from .fetch import fetch_all, fetch_light_all, health_of
from .model import Deriv, Market, new_account, split_token
from .sdk import Context, History, Strategy
from .store import Store, append_lines, read_json, write_json
from .util import day, http_json, iso

_CLS_CACHE = {}
_FRAME_CACHE = {}      # snapshot path -> (ts, flat book); makes replays and simulations fast
_FRAME_CACHE_MAX = 64


def _cache_put(key, frame):
    _FRAME_CACHE[key] = frame
    while len(_FRAME_CACHE) > _FRAME_CACHE_MAX:      # bounded: a long simulation must not grow without limit
        _FRAME_CACHE.pop(next(iter(_FRAME_CACHE)))


class StrategyTimeout(Exception):
    pass


def _alarm(signum, frame):
    raise StrategyTimeout("strategy exceeded its time budget")


def call_with_timeout(fn, seconds):
    """Budget is CPU time, not wall-clock, so a busy host cannot make a healthy strategy time out."""
    if threading.current_thread() is threading.main_thread() and hasattr(signal, "setitimer"):
        old = signal.signal(signal.SIGVTALRM, _alarm)
        signal.setitimer(signal.ITIMER_VIRTUAL, seconds)
        try:
            return fn()
        finally:
            signal.setitimer(signal.ITIMER_VIRTUAL, 0)
            signal.signal(signal.SIGVTALRM, old)
    return fn()


def load_strategy(bot):
    key = (bot["module"], bot.get("cls"))
    cls = _CLS_CACHE.get(key)
    if cls is None:
        mod = importlib.import_module(bot["module"])
        if bot.get("cls"):
            cls = getattr(mod, bot["cls"])
        else:
            found = [v for v in vars(mod).values()
                     if isinstance(v, type) and issubclass(v, Strategy) and v is not Strategy and v.__module__ == mod.__name__]
            if len(found) != 1:
                raise ImportError(f"{bot['module']} must define exactly one Strategy subclass (found {len(found)})")
            cls = found[0]
        _CLS_CACHE[key] = cls
    inst = cls(bot.get("params"))
    if bot.get("cls") and not inst.DESK:
        inst.DESK = bot["desk"]
    return inst


def cadence_of(bot):
    """"fast" bots act on every fast tick, "slow" bots every 30 minutes. The roster entry wins, then the
    Strategy's CADENCE; forecasters are fast (acting on a fresh forecast is the whole point)."""
    c = bot.get("cadence")
    if c in ("fast", "slow"):
        return c
    if bot.get("species") == "forecaster":
        return "fast"
    try:
        key = (bot["module"], bot.get("cls"))
        cls = _CLS_CACHE.get(key) or type(load_strategy(bot))
        return "fast" if getattr(cls, "CADENCE", "slow") == "fast" else "slow"
    except Exception:
        return "slow"


def flat_book(snap):
    out = {}
    for d in snap.get("desks", {}).values():
        for m in d.get("markets") or []:
            out[m["id"]] = m
        for i in d.get("insts") or []:
            out[i["id"]] = i
    return out


def build_view(snap):
    by_id, desks = {}, {}
    for desk in ("kalshi", "polymarket"):
        d = snap["desks"].get(desk) or {}
        ms = [Market(m) for m in d.get("markets") or []]
        for m in ms:
            by_id[m["id"]] = m
        desks[desk] = [m for m in ms if not m.get("stale")]
    dv = snap["desks"].get("derivs") or {}
    insts = [Deriv(i) for i in dv.get("insts") or []]
    for i in insts:
        by_id[i["id"]] = i
    return {
        "desks": desks, "by_id": by_id,
        "perps": [i for i in insts if i["kind"] == "perp"],
        "options": [i for i in insts if i["kind"] == "option"],
        "futures": [i for i in insts if i["kind"] == "future"],
        "index": dict(dv.get("index") or {}), "dlv": dict(dv.get("dlv") or {}), "kxp": list(dv.get("kxp") or []),
        "ok": {k: bool(v.get("ok")) for k, v in snap["desks"].items()},
    }


def held_ids(accounts):
    must = set()
    for a in accounts.values():
        for tok in a.get("pos", {}):
            must.add(split_token(tok)[0])
        for o in a.get("orders", []):
            must.add(split_token(o["inst"])[0])
    return must


def active_bots(roster, status):
    return [b for b in roster.get("bots", []) if status.get(b["id"], {}).get("status", "active") == "active"]


def run_tick(root, data, now=None, snapshot=None, http=http_json, build_site=True, record=True, verbose=False,
             fast=None, carry=None):
    """Run one tick. Returns a summary dict. Pass snapshot=... to replay or simulate (no network).

    Two clocks. The SLOW clock (tick.minutes, 30) is the one strategies were written against: ctx.tick,
    the frames of ctx.hist and order TTLs all count slow ticks. With fast="auto" (the loop) the engine
    also runs FAST ticks in between: every bot gets settlement, funding, resting-order fills, marks and
    kill checks; forecasters and bots seated with cadence "fast" also get to act. fast=None (a single
    scheduled run, a replay, a test) makes every call a slow tick, exactly as before.
    `carry` is a dict the loop keeps between calls (last full universe, previous book)."""
    t_start = time.time()
    st = Store(root, data)
    cfg = st.config()
    roster = st.roster()
    now = float(now if now is not None else time.time())
    status = st.status()
    ts_path = st.data / "tick_state.json"
    tstate = read_json(ts_path, {"n": 0, "last_ts": None, "ref_day": None, "first_ts": None})
    slow_s = cfg["tick"]["minutes"] * 60
    is_slow = fast is None or tstate.get("slow_ts") is None or tstate["n"] == 0 or now - tstate["slow_ts"] >= slow_s - 20
    tick_no = tstate["n"] + (1 if is_slow else 0)
    carry = carry if carry is not None else {}
    lp = cfg.get("loop") or {}
    bots = active_bots(roster, status)
    accounts = {}
    for b in bots:
        a = st.account(b["id"])
        accounts[b["id"]] = a if a is not None else new_account(b["id"], cfg["start_cash"], now)
    live = snapshot is None
    if live:
        cache_p = st.data / "cache" / "kalshi_series.json"
        cache = read_json(cache_p, {"ts": 0, "series": {}})
        if now - cache.get("ts", 0) > 86400:
            try:
                from .adapters import kalshi
                series = kalshi.fetch_series_meta(cfg, http)
                if series:
                    cache = {"ts": now, "series": series}
                    write_json(cache_p, cache)
            except Exception:
                pass
        far_p = st.data / "cache" / "kalshi_far.json"
        far = read_json(far_p, {"ts": 0, "tickers": []})
        if now - far.get("ts", 0) > 86400:        # once a day: find the liquid markets beyond the near window
            try:
                from .adapters import kalshi
                found = kalshi.discover_far(cfg, now, http)
                if found["tickers"] or not far.get("tickers"):
                    far = dict(found, ts=now)
                    write_json(far_p, far)
            except Exception:
                pass
        uni = carry.get("universe")
        if is_slow or uni is None or now - carry.get("full_ts", 0) >= lp.get("full_scan_every_s", 900):
            snapshot = fetch_all(cfg, now, held_ids(accounts), cache.get("series"), http, far.get("tickers") or ())
            if any(d.get("ok") for d in snapshot["desks"].values()):
                carry["universe"], carry["full_ts"] = snapshot, now
        else:
            snapshot = fetch_light_all(cfg, now, uni, held_ids(accounts), cache.get("series"), http)
    snap = snapshot
    snap["ts"] = now
    view = build_view(snap)
    # history frames (previous snapshots + this one)
    frames = []
    for p in st.snapshot_paths()[-cfg["tick"]["history_ticks"]:]:
        key = str(p)
        fr = _FRAME_CACHE.get(key)
        if fr is None:
            s = st.read_snapshot(p)
            if not s:
                continue
            fr = (s.get("ts", 0), flat_book(s))
            _cache_put(key, fr)
        if fr[0] < now:
            frames.append(fr)
    prev_book = frames[-1][1] if frames and now - frames[-1][0] < 3 * 3600 else {}
    if carry.get("prev_book") is not None and now - carry.get("prev_ts", 0) < 3 * 3600:
        prev_book = carry["prev_book"]              # the previous FAST tick, for trade-through detection
    cur_book = flat_book(snap)
    frames.append((now, cur_book))
    carry["prev_book"], carry["prev_ts"] = cur_book, now
    history = History(frames)
    daily = st.daily_closes()
    resolved = {}
    for d in ("kalshi", "polymarket"):
        resolved.update((snap["desks"].get(d) or {}).get("resolved") or {})
    broker = Broker(cfg, now, tick_no, view["by_id"], prev_book, view["index"], view["dlv"])
    dt_h = min(max(0.0, (now - tstate["last_ts"]) / 3600.0), 3.0) if tstate.get("last_ts") else 0.0
    rf = cfg["referee"]
    rows, errors, killed = [], [], []
    for b in bots:
        bid, desk = b["id"], b["desk"]
        acct = accounts[bid]
        broker.settle(acct, resolved)
        broker.accrue_funding(acct, dt_h)
        eq = broker.equity(acct)
        acts = is_slow or cadence_of(b) == "fast"
        if view["ok"].get(desk):
            broker.process_resting(acct, desk, eq)
            eq = broker.equity(acct)
        if view["ok"].get(desk) and acts:
            try:
                strat = load_strategy(b)
                fc = st.forecast(bid) if b.get("species") == "forecaster" else None
                if fc and fc.get("asof") != acct.get("fc_asof"):
                    acct["fc_asof"] = fc.get("asof")
                    acct["fc_n"] = acct.get("fc_n", 0) + 1          # how many times this agent has been briefed
                n_before = acct["n_fills"]
                ctx = Context(now=now, tick=tick_no, desk=desk, cfg=cfg, acct=acct, equity=eq, broker=broker,
                              view=view, history=history, daily=daily, forecast=fc)
                t_s = time.perf_counter()
                ret = call_with_timeout(lambda: strat.on_tick(ctx), cfg["tick"]["strategy_timeout_s"])
                acct["ms"] = round(0.8 * acct.get("ms", 0.0) + 0.2 * (time.perf_counter() - t_s) * 1000.0, 2)
                orders = list(ctx.orders)
                if isinstance(ret, list):
                    orders.extend(o for o in ret if isinstance(o, dict))
                for o in orders[: cfg["tick"]["max_orders_per_tick"]]:
                    broker.execute(acct, o, desk, eq)
                acct["errs"] = 0
                acct["notes"] = ctx._logs
                if acct["n_fills"] > n_before:
                    acct["fc_at_fill"] = acct.get("fc_n", 0)
            except Exception as e:  # a broken strategy must never stop the arena
                acct["errs"] = acct.get("errs", 0) + 1
                acct["last_error"] = f"{type(e).__name__}: {e}"[:200]
                errors.append({"bot": bid, "err": acct["last_error"]})
        eq = broker.equity(acct)
        acct["hwm"] = max(acct.get("hwm", acct["start"]), eq)
        reason = None
        if eq <= rf["bust_equity_frac"] * acct["start"]:
            reason = ("killed", "bust", f"equity {eq:.2f} fell below {rf['bust_equity_frac']:.0%} of start")
        elif acct["hwm"] > 0 and 1.0 - eq / acct["hwm"] >= rf["kill_drawdown"]:
            reason = ("killed", "drawdown", f"drawdown {1.0 - eq / acct['hwm']:.1%} from high-water mark")
        elif acct.get("errs", 0) >= rf["max_consecutive_errors"]:
            reason = ("culled", "faulted", f"{acct['errs']} consecutive code errors: {acct.get('last_error')}")
        if reason:
            broker.liquidate(acct, tag=reason[1])
            eq = broker.equity(acct)
            status[bid] = {"status": reason[0], "reason": reason[1], "detail": reason[2], "ts": now,
                           "final_equity": round(eq, 2)}
            killed.append(bid)
        rows.append((bid, eq, acct["cash"], len(acct["pos"])))
        st.save_account(acct)
    if is_slow or now - tstate.get("eq_ts", 0) >= lp.get("equity_every_s", 600) or killed:
        st.append_equity(now, rows)
        tstate["eq_ts"] = now
    st.append_fills(now, broker.fills)
    # ---- day rollover: daily closes + referee
    today = day(now)
    culled = []
    if tstate.get("ref_day") != today:
        if tstate.get("ref_day") is not None:
            closes = {}
            for iid, inst in view["by_id"].items():
                if inst.get("kind") == "option":
                    continue
                mid = inst.mid
                if mid is not None:
                    closes[iid] = round(mid, 6)
            write_json(st.data / "daily" / f"{day(now - 86400)}.json", closes)
            stats = stats_mod.compute(st, cfg, roster, now, curve_points=2)
            for bid, why, detail in ref.daily_cull(cfg, roster, status, stats, accounts, now):
                acct = accounts.get(bid)
                if acct is None:
                    continue
                n0 = len(broker.fills)
                broker.liquidate(acct, tag=why)
                st.save_account(acct)
                st.append_fills(now, broker.fills[n0:])
                status[bid] = {"status": "culled", "reason": why, "detail": detail, "ts": now,
                               "final_equity": round(broker.equity(acct), 2)}
                culled.append(bid)
        tstate["ref_day"] = today
    if killed or culled:
        st.save_status(status)
    # ---- record
    health = {"ts": now, "iso": iso(now), "tick": tick_no, "desks": health_of(snap), "bots_active": len(bots) - len(killed) - len(culled),
              "strategy_errors": errors[:20], "killed": killed, "culled": culled, "fills": len(broker.fills),
              "interval_min": cfg["tick"]["minutes"], "slow": bool(is_slow), "fast_n": tstate.get("fast_n", 0) + (0 if is_slow else 1)}
    if record and is_slow:
        rec = {"ts": now, "desks": {}}
        for desk, d in snap["desks"].items():
            rec["desks"][desk] = {k: d[k] for k in ("ok", "markets", "insts", "index", "dlv", "kxp", "resolved") if k in d and d[k] not in (None, [], {})}
            rec["desks"][desk]["ok"] = bool(d.get("ok"))
        sp = st.write_snapshot(rec)
        _cache_put(str(sp), (now, flat_book(rec)))
        st.prune_snapshots(now, cfg["tick"]["snapshot_retention_days"])
        rules = read_json(st.data / "meta" / "rules.json", {})
        new_rules = dict(rules)
        for desk in ("kalshi", "polymarket"):
            new_rules.update((snap["desks"].get(desk) or {}).get("rules") or {})
        if len(new_rules) > 2500:
            keep = set(view["by_id"])
            new_rules = {k: v for k, v in new_rules.items() if k in keep}
        if new_rules != rules:
            write_json(st.data / "meta" / "rules.json", new_rules)
    if live:
        _hl_backfill(st, cfg, view, now, http, tstate)
    tstate.update({"n": tick_no, "last_ts": now, "first_ts": tstate.get("first_ts") or now})
    if is_slow:
        tstate["slow_ts"] = now
    else:
        tstate["fast_n"] = tstate.get("fast_n", 0) + 1
    do_site = build_site and (is_slow or fast is None or now - tstate.get("site_ts", 0) >= lp.get("site_every_s", 300))
    if do_site:
        tstate["site_ts"] = now
    write_json(ts_path, tstate)
    health["elapsed_ms"] = int((time.time() - t_start) * 1000)
    write_json(st.data / "health.json", health, indent=1)
    append_lines(st.data / "ticks.jsonl", [__import__("json").dumps({
        "ts": int(now), "n": tick_no, "ok": {k: v["ok"] for k, v in health["desks"].items()}, "fills": len(broker.fills),
        "bots": health["bots_active"], "errs": len(errors), "ms": health["elapsed_ms"], **({} if is_slow else {"f": 1})},
        separators=(",", ":"))])
    site_error = None
    if do_site:
        from . import sitegen
        try:
            sitegen.build(st, cfg, roster, now, view=view)
        except Exception as e:           # the screen is drawn from the books; it must never cost a tick
            site_error = f"{type(e).__name__}: {e}"[:300]
            print(f"sitegen failed, tick kept: {site_error}", file=sys.stderr)
    summary = {"tick": tick_no, "slow": bool(is_slow), "ts": now, "bots": len(bots), "fills": len(broker.fills), "errors": errors,
               "killed": killed, "culled": culled, "health": health["desks"], "elapsed_ms": health["elapsed_ms"]}
    if site_error:
        summary["site_error"] = site_error
    if verbose:
        print(__import__("json").dumps(summary, indent=1, default=str))
    return summary


def _hl_backfill(st, cfg, view, now, http, tstate, per_tick=6):
    """Keep ~120 days of daily closes for the Hyperliquid perps in the universe (a few coins per tick)."""
    from .adapters import derivs
    path = st.data / "hist" / "hl_daily.json"
    hist = read_json(path, {})
    seen = tstate.setdefault("hl_bf", {})
    todo = [p for p in view["perps"] if p.get("venue") == "hl" and now - seen.get(p["id"], 0) > 20 * 3600]
    changed = False
    for p in todo[:per_tick]:
        try:
            rows = derivs.hl_daily_candles(cfg, p["und"], now, 120, http)
            if rows:
                hist[p["id"]] = rows[:-1] if rows and now - rows[-1][0] < 86400 else rows   # drop the unfinished day
                changed = True
        except Exception:
            pass
        seen[p["id"]] = now
    if changed:
        write_json(path, hist)
