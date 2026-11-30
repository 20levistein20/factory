"""Pull all three desks in parallel into one normalised snapshot. A desk that fails is marked not ok
and its bots simply sit out the tick; the other desks are unaffected."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

from .adapters import derivs, kalshi, polymarket
from .util import http_json


def _guard(fn, *a, **k):
    t0 = time.time()
    try:
        return fn(*a, **k)
    except Exception as e:  # an adapter must never take the tick down
        return {"ok": False, "markets": [], "insts": [], "resolved": {}, "rules": {}, "index": {}, "dlv": {},
                "kxp": [], "venues": {}, "stats": {}, "err": f"{type(e).__name__}: {e}"[:200],
                "ms": int((time.time() - t0) * 1000)}


def fetch_all(cfg, now, must=(), series_meta=None, http=http_json, kalshi_far=()):
    must = set(must)
    with ThreadPoolExecutor(max_workers=3) as ex:
        fk = ex.submit(_guard, kalshi.fetch, cfg, now, must, series_meta, http, kalshi_far)
        fp = ex.submit(_guard, polymarket.fetch, cfg, now, must, http)
        fd = ex.submit(_guard, derivs.fetch, cfg, now, must, http, kalshi.fetch_perps_reference)
        k, p, d = fk.result(), fp.result(), fd.result()
    return {"ts": now, "desks": {"kalshi": k, "polymarket": p, "derivs": d}}


def health_of(snap):
    out = {}
    for desk, d in snap["desks"].items():
        h = {"ok": bool(d.get("ok")), "n": len(d.get("markets") or d.get("insts") or []), "ms": d.get("ms"),
             "err": d.get("err")}
        if d.get("stats"):
            h["stats"] = d["stats"]
        if d.get("venues"):
            h["venues"] = d["venues"]
        out[desk] = h
    return out


def fetch_light_all(cfg, now, universe, must=(), series_meta=None, http=http_json):
    """Fast-tick fetch: re-quote the last full universe on the binary desks, full pull on derivatives
    (it is only a handful of requests). `universe` is the snapshot returned by the last fetch_all."""
    must = set(must)
    ku = (universe["desks"].get("kalshi") or {}).get("markets") or []
    pu = (universe["desks"].get("polymarket") or {}).get("markets") or []
    with ThreadPoolExecutor(max_workers=3) as ex:
        fk = ex.submit(_guard, kalshi.fetch_light, cfg, now, ku, must, series_meta, http)
        fp = ex.submit(_guard, polymarket.fetch_light, cfg, now, pu, http)
        fd = ex.submit(_guard, derivs.fetch, cfg, now, must, http, None)
        k, p, d = fk.result(), fp.result(), fd.result()
    d["kxp"] = (universe["desks"].get("derivs") or {}).get("kxp") or []
    return {"ts": now, "desks": {"kalshi": k, "polymarket": p, "derivs": d}}
