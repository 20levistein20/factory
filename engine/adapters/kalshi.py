"""Kalshi public market data -> normalised binary markets.

Uses only unauthenticated endpoints of the Trade API v2 (docs.kalshi.com):
  GET /markets          fixed-point fields (*_dollars, *_fp); legacy cent fields were removed in 2026
  GET /series           category and fee settings per series (cached daily)
  GET /margin/markets   perpetual futures, kept as REFERENCE data only (see derivs adapter)
Nothing here places orders or needs an account.
"""
from __future__ import annotations

import time
from urllib.parse import urlencode

from ..util import HttpError, fnum, http_json, parse_iso

CRYPTO = {"KXBTC": "BTC", "KXETH": "ETH", "KXSOL": "SOL", "KXXRP": "XRP", "KXDOGE": "DOGE", "BTC": "BTC", "ETH": "ETH"}
CAT_PREFIX = [
    (("KXBTC", "KXETH", "KXSOL", "KXXRP", "KXDOGE", "KXCRYPTO"), "crypto"),
    (("KXHIGH", "KXLOW", "KXRAIN", "KXSNOW", "KXTEMP", "KXHURR", "KXWEATHER"), "weather"),
    (("KXFED", "KXCPI", "KXGDP", "KXPAYROLL", "KXJOBS", "KXU3", "KXPCE", "KXRATE", "KXRECESS", "KXECON"), "economics"),
    (("KXNFL", "KXNBA", "KXMLB", "KXNHL", "KXNCAA", "KXUFC", "KXEPL", "KXATP", "KXWTA", "KXPGA", "KXMLS", "KXF1", "KXWNBA", "KXSOCCER", "KXTENNIS", "KXGOLF", "KXBOX"), "sports"),
    (("KXINX", "KXNASDAQ", "KXSP", "KXWTI", "KXGOLD", "KXTSLA", "KXNVDA", "KXUSD", "KXEUR", "KXTNOTE"), "finance"),
    (("KXPRES", "KXSENATE", "KXHOUSE", "KXGOV", "KXELECT", "KXTRUMP", "KXCONGRESS", "KXSCOTUS", "KXMAYOR", "KXAPPROVE"), "politics"),
]
RESOLVED_STATUS = {"determined", "finalized", "settled", "amended"}


def _und(series):
    for pre, u in CRYPTO.items():
        if series.startswith(pre):
            return u
    return None


def _cat(series, meta):
    c = (meta or {}).get("c")
    if c:
        c = c.lower()
        for key, norm in (("crypto", "crypto"), ("climate", "weather"), ("weather", "weather"), ("econom", "economics"),
                          ("financ", "finance"), ("sport", "sports"), ("politic", "politics"), ("election", "politics"),
                          ("world", "geopolitics"), ("tech", "tech"), ("science", "tech"), ("entertain", "culture"),
                          ("culture", "culture"), ("compan", "finance"), ("mention", "mentions"), ("health", "other")):
            if key in c:
                return norm
        return "other"
    for prefixes, name in CAT_PREFIX:
        if series.startswith(prefixes):
            return name
    return "other"


def _tick(m, px):
    rngs = m.get("price_ranges") or []
    best = None
    for r in rngs:
        s, e, st = fnum(r.get("start")), fnum(r.get("end")), fnum(r.get("step"))
        if st is None:
            continue
        if px is not None and s is not None and e is not None and s <= px <= e:
            return st
        best = st if best is None else max(best, st)
    return best or 0.01


def normalise(m, series_meta, now):
    """Raw Kalshi market dict -> normalised market dict (or None if unusable)."""
    t = m.get("ticker")
    if not t:
        return None
    ev = m.get("event_ticker") or t
    series = ev.split("-")[0]
    meta = (series_meta or {}).get(series)
    yb, ya = fnum(m.get("yes_bid_dollars")), fnum(m.get("yes_ask_dollars"))
    nb, na = fnum(m.get("no_bid_dollars")), fnum(m.get("no_ask_dollars"))
    if yb is not None and yb <= 0:
        yb = None
    if ya is not None and (ya >= 1 or ya <= 0):
        ya = None
    if nb is not None and nb <= 0:
        nb = None
    if na is not None and (na >= 1 or na <= 0):
        na = None
    if na is None and yb is not None:
        na = round(1.0 - yb, 6)
    if nb is None and ya is not None:
        nb = round(1.0 - ya, 6)
    ybs, yas = fnum(m.get("yes_bid_size_fp"), 0.0), fnum(m.get("yes_ask_size_fp"), 0.0)
    last = fnum(m.get("last_price_dollars"))
    if last is not None and last <= 0:
        last = None
    title = (m.get("title") or "").strip()
    sub = (m.get("yes_sub_title") or "").strip()
    if sub and sub.lower() not in title.lower():
        title = f"{title} [{sub}]" if title else sub
    out = {
        "id": "K:" + t, "desk": "kalshi", "kind": "binary", "title": title[:160],
        "event": "K:" + ev, "series": series, "cat": _cat(series, meta),
        "close": parse_iso(m.get("close_time")), "status": m.get("status"),
        "yb": yb, "ya": ya, "ybs": ybs if yb is not None else 0.0, "yas": yas if ya is not None else 0.0,
        "nb": nb, "na": na, "nbs": yas if nb is not None else 0.0, "nas": ybs if na is not None else 0.0,
        "last": last, "vol": fnum(m.get("volume_fp"), 0.0), "vol24": fnum(m.get("volume_24h_fp"), 0.0),
        "oi": fnum(m.get("open_interest_fp"), 0.0),
        "fee": ["k", (meta or {}).get("m", 1.0) or 1.0, 1 if "maker" in ((meta or {}).get("f") or "") else 0],
        "tick": _tick(m, yb if yb is not None else ya), "min": 1,
    }
    st = m.get("strike_type")
    if st and st not in ("custom", "structured", "functional"):
        out["strike"] = {"type": st, "floor": fnum(m.get("floor_strike")), "cap": fnum(m.get("cap_strike"))}
    u = _und(series)
    if u:
        out["und"] = u
    return out


def resolution(m):
    """Yes-payout in [0,1] if the raw market has a final result, else None."""
    res = m.get("result")
    if m.get("status") not in RESOLVED_STATUS and not res:
        return None
    sv = fnum(m.get("settlement_value_dollars"))
    if sv is not None and 0.0 <= sv <= 1.0 and (res or m.get("status") in RESOLVED_STATUS):
        return sv
    if res == "yes":
        return 1.0
    if res == "no":
        return 0.0
    return None


def _get(base, alt, path, params, http):
    url = f"{base}{path}?{urlencode(params)}" if params else f"{base}{path}"
    try:
        return http(url)
    except HttpError as e:
        if alt and e.status in (0, 403, 404, 502, 503):
            return http(f"{alt}{path}?{urlencode(params)}" if params else f"{alt}{path}")
        raise


def fetch_series_meta(cfg, http=http_json):
    """{series_ticker: {c: category, f: fee_type, m: fee_multiplier}} - call once a day."""
    u = cfg["universe"]["kalshi"]
    j = _get(u["base"], u.get("base_alt"), "/series", {}, http)
    out = {}
    for s in j.get("series") or []:
        tk = s.get("ticker")
        if tk:
            out[tk] = {"c": s.get("category"), "f": s.get("fee_type"), "m": fnum(s.get("fee_multiplier"), 1.0)}
    return out


def discover_far(cfg, now, http=http_json):
    """Tickers of the most traded markets closing AFTER the near window. Kalshi lists tens of thousands of
    open markets and cannot sort by volume, so the per-tick scan only covers the next few days; this
    slower pass runs once a day and its result is fetched by ticker on every tick."""
    u = cfg["universe"]["kalshi"]
    params = {"limit": 1000, "mve_filter": "exclude", "min_close_ts": int(now + u["horizon_days"] * 86400),
              "max_close_ts": int(now + u["far_days"] * 86400)}
    best, cursor, pages, seen = [], "", 0, 0
    for _ in range(u["discovery_max_pages"]):
        q = dict(params)
        if cursor:
            q["cursor"] = cursor
        try:
            j = _get(u["base"], u.get("base_alt"), "/markets", q, http)
        except HttpError:
            break
        pages += 1
        for m in j.get("markets") or []:
            seen += 1
            v = fnum(m.get("volume_24h_fp"), 0.0)
            if m.get("status") == "active" and v >= u["discovery_min_vol24"] and m.get("ticker"):
                best.append((v, m["ticker"]))
        cursor = j.get("cursor") or ""
        if not cursor:
            break
    best.sort(reverse=True)
    return {"tickers": [t for _, t in best[: u["discovery_keep"]]], "pages": pages, "seen": seen, "truncated": bool(cursor)}


def fetch(cfg, now, must=(), series_meta=None, http=http_json, far=()):
    """Returns {'ok', 'markets', 'resolved', 'rules', 'stats', 'err'}. `far` = tickers from discover_far."""
    u = cfg["universe"]["kalshi"]
    t0 = time.time()
    stats = {"pages": 0, "raw": 0, "truncated": False}
    raw = {}
    try:
        cursor = ""
        params = {"limit": 1000, "mve_filter": "exclude", "min_close_ts": int(now),
                  "max_close_ts": int(now + u["horizon_days"] * 86400)}
        for _ in range(u["max_pages"]):
            q = dict(params)
            if cursor:
                q["cursor"] = cursor
            j = _get(u["base"], u.get("base_alt"), "/markets", q, http)
            stats["pages"] += 1
            for m in j.get("markets") or []:
                if m.get("ticker"):
                    raw[m["ticker"]] = m
            cursor = j.get("cursor") or ""
            if not cursor:
                break
        else:
            stats["truncated"] = bool(cursor)
    except HttpError as e:
        return {"ok": False, "markets": [], "resolved": {}, "rules": {}, "stats": stats, "err": str(e)[:200],
                "ms": int((time.time() - t0) * 1000)}
    always = set()
    for s in u.get("series_always") or []:
        try:
            j = _get(u["base"], u.get("base_alt"), "/markets", {"limit": 1000, "series_ticker": s, "status": "open"}, http)
            for m in j.get("markets") or []:
                if m.get("ticker"):
                    raw[m["ticker"]] = m
                    always.add(m["ticker"])
        except HttpError:
            stats.setdefault("series_errors", []).append(s)
    far = [t for t in far if t not in raw]
    for i in range(0, len(far), 100):
        try:
            j = _get(u["base"], u.get("base_alt"), "/markets", {"tickers": ",".join(far[i:i + 100]), "limit": 1000}, http)
            for m in j.get("markets") or []:
                if m.get("ticker"):
                    raw[m["ticker"]] = m
        except HttpError:
            stats["far_errors"] = stats.get("far_errors", 0) + 1
    stats["far"] = len(far)
    stats["raw"] = len(raw)
    # held markets that are no longer listed: fetch them for quotes and results
    resolved = {}
    need = [t[2:] for t in must if t.startswith("K:")]
    missing = [t for t in need if t not in raw]
    held_raw = {}
    for i in range(0, len(missing), 40):
        try:
            j = _get(u["base"], u.get("base_alt"), "/markets", {"tickers": ",".join(missing[i:i + 40]), "limit": 1000}, http)
            for m in j.get("markets") or []:
                if m.get("ticker"):
                    held_raw[m["ticker"]] = m
        except HttpError:
            stats["held_errors"] = stats.get("held_errors", 0) + 1
    for t in need:
        m = raw.get(t) or held_raw.get(t)
        if m is not None:
            r = resolution(m)
            if r is not None:
                resolved["K:" + t] = r
    cands = []
    rules = {}
    for t, m in raw.items():
        if m.get("status") != "active":
            continue
        n = normalise(m, series_meta, now)
        if n is None or not n["close"] or n["close"] <= now:
            continue
        if n["yb"] is None and n["ya"] is None:
            continue
        two_sided = n["yb"] is not None and n["ya"] is not None
        keep = t in need or (t in always and (two_sided or (n["vol24"] or 0) >= u["min_vol24"]))
        if not keep:
            if (n["vol24"] or 0) < u["min_vol24"]:
                continue
            if two_sided and n["ya"] - n["yb"] > u["max_spread"]:
                continue
        cands.append((keep, n, m))
    cands.sort(key=lambda x: (not x[0], -(x[1]["vol24"] or 0)))
    out = []
    ranked = 0
    for keep, n, m in cands:
        if not keep:
            if ranked >= u["max_markets"]:      # the cap applies to the volume-ranked scan, not to must-keep markets
                continue
            ranked += 1
        out.append(n)
        rp = (m.get("rules_primary") or "").strip()
        if rp:
            rules[n["id"]] = rp[:400]
    for t, m in held_raw.items():   # held but unlisted and unresolved: keep a quote so marks stay live
        if "K:" + t in resolved:
            continue
        n = normalise(m, series_meta, now)
        if n is not None:
            n["stale"] = 1
            out.append(n)
    stats["n"] = len(out)
    return {"ok": True, "markets": out, "resolved": resolved, "rules": rules, "stats": stats, "err": None,
            "ms": int((time.time() - t0) * 1000)}


def fetch_perps_reference(cfg, http=http_json):
    """Kalshi perpetual futures (US-regulated), reference only until contract specs are verified."""
    u = cfg["universe"]["kalshi"]
    j = _get(u["base_alt"] or u["base"], u["base"], "/margin/markets", {"status": "active"}, http)
    out = []
    for m in j.get("markets") or []:
        smp = m.get("settlement_mark_price") or {}
        out.append({
            "ticker": m.get("ticker"), "title": (m.get("title") or "")[:80],
            "bid": fnum(m.get("bid")), "ask": fnum(m.get("ask")), "last": fnum(m.get("price")),
            "mark": fnum(smp.get("price")), "contract_size": fnum(m.get("contract_size")),
            "mult": fnum(m.get("underlying_multiplier")), "tick": fnum(m.get("tick_size")),
            "oi": fnum(m.get("open_interest")), "vol24_usd": fnum(m.get("volume_24h_notional_value_dollars")),
            "asset_class": m.get("asset_class"),
        })
    return out


def fetch_light(cfg, now, universe, must=(), series_meta=None, http=http_json):
    """Re-quote the markets found by the last full fetch, by ticker (about ten requests instead of a
    forty-page scan). Results of held markets are picked up here too."""
    u = cfg["universe"]["kalshi"]
    t0 = time.time()
    need = [t[2:] for t in must if t.startswith("K:")]
    tickers = list(dict.fromkeys([m["id"][2:] for m in universe if not m.get("stale")] + need))
    raw, stats = {}, {"light": 1, "requests": 0}
    for i in range(0, len(tickers), 100):
        try:
            j = _get(u["base"], u.get("base_alt"), "/markets", {"tickers": ",".join(tickers[i:i + 100]), "limit": 1000}, http)
        except HttpError as e:
            if not raw:
                return {"ok": False, "markets": [], "resolved": {}, "rules": {}, "stats": stats, "err": str(e)[:200],
                        "ms": int((time.time() - t0) * 1000)}
            stats["errors"] = stats.get("errors", 0) + 1
            continue
        stats["requests"] += 1
        for m in j.get("markets") or []:
            if m.get("ticker"):
                raw[m["ticker"]] = m
    out, resolved = [], {}
    for t in need:
        if t in raw:
            r = resolution(raw[t])
            if r is not None:
                resolved["K:" + t] = r
    for t, m in raw.items():
        n = normalise(m, series_meta, now)
        if n is None:
            continue
        if m.get("status") != "active" or not n["close"] or n["close"] <= now:
            if t in need and "K:" + t not in resolved:
                n["stale"] = 1
                out.append(n)
            continue
        if n["yb"] is None and n["ya"] is None:
            continue
        out.append(n)
    stats["n"] = len(out)
    return {"ok": True, "markets": out, "resolved": resolved, "rules": {}, "stats": stats, "err": None,
            "ms": int((time.time() - t0) * 1000)}
