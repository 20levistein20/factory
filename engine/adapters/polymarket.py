"""Polymarket public market data -> normalised binary markets.

Read-only, unauthenticated (docs.polymarket.com):
  Gamma  GET  /markets   discovery, metadata, fee schedule, resolution
  CLOB   POST /books     order books for up to 500 tokens per request
Outcome 0 of every two-outcome market is treated as the Y token and outcome 1 as N. The N book is
the mirror of the Y book (a NO buy at p matches a YES buy at 1-p), so one book per market is enough.
"""
from __future__ import annotations

import json
import re
import time
from urllib.parse import urlencode

from ..util import HttpError, fnum, http_json, iso, parse_iso

UND = [(re.compile(r"\b(bitcoin|btc)\b", re.I), "BTC"), (re.compile(r"\b(ethereum|eth)\b", re.I), "ETH"),
       (re.compile(r"\b(solana|sol)\b", re.I), "SOL"), (re.compile(r"\bxrp\b", re.I), "XRP"),
       (re.compile(r"\b(dogecoin|doge)\b", re.I), "DOGE")]
NUM = r"\$?\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*([kKmM])?"
RE_BETWEEN = re.compile(r"(?:between\s+)?" + NUM + r"\s*(?:-|–|to|and)\s*" + NUM)
RE_ABOVE = re.compile(r"(?:above|over|greater than|higher than|at least|>=?|≥)\s*" + NUM, re.I)
RE_BELOW = re.compile(r"(?:below|under|less than|lower than|<=?|≤)\s*" + NUM, re.I)
RE_TOUCH_UP = re.compile(r"(?:reach|hit|touch|climb to|rise to|all[- ]time high)\D{0,12}" + NUM, re.I)
RE_TOUCH_DN = re.compile(r"(?:dip to|drop to|fall to|crash to|dip below|drop below|fall below)\s*" + NUM, re.I)
CAT_TAGS = [("crypto", "crypto"), ("sports", "sports"), ("nfl", "sports"), ("nba", "sports"), ("soccer", "sports"),
            ("mlb", "sports"), ("nhl", "sports"), ("tennis", "sports"), ("esports", "sports"),
            ("geopolitics", "geopolitics"), ("world", "geopolitics"), ("middle east", "geopolitics"),
            ("politics", "politics"), ("elections", "politics"), ("economy", "economics"), ("economics", "economics"),
            ("fed", "economics"), ("finance", "finance"), ("stocks", "finance"), ("business", "finance"),
            ("tech", "tech"), ("ai", "tech"), ("weather", "weather"), ("climate", "weather"),
            ("culture", "culture"), ("pop culture", "culture"), ("movies", "culture"), ("music", "culture"),
            ("mentions", "mentions")]


def _num(g1, g2):
    v = fnum((g1 or "").replace(",", ""))
    if v is None:
        return None
    if g2 in ("k", "K"):
        v *= 1e3
    elif g2 in ("m", "M"):
        v *= 1e6
    return v


def parse_crypto(question, group_title=""):
    """(und, strike dict) parsed from a market question, or (None, None)."""
    und = next((u for rx, u in UND if rx.search(question or "")), None)
    if not und:
        return None, None
    for text in (group_title or "", question or ""):
        if not text:
            continue
        mt = RE_TOUCH_DN.search(text)
        if mt:
            return und, {"type": "touch_down", "floor": None, "cap": _num(mt.group(1), mt.group(2))}
        mt = RE_TOUCH_UP.search(text)
        if mt and not RE_ABOVE.search(text):
            return und, {"type": "touch_up", "floor": _num(mt.group(1), mt.group(2)), "cap": None}
        ma = RE_ABOVE.search(text)
        if ma:
            return und, {"type": "greater", "floor": _num(ma.group(1), ma.group(2)), "cap": None}
        mb = RE_BELOW.search(text)
        if mb:
            return und, {"type": "less", "floor": None, "cap": _num(mb.group(1), mb.group(2))}
        mr = RE_BETWEEN.search(text)
        if mr:
            lo, hi = _num(mr.group(1), mr.group(2)), _num(mr.group(3), mr.group(4))
            if lo is not None and hi is not None and hi > lo and lo > 10:
                return und, {"type": "between", "floor": lo, "cap": hi}
    return und, None


def _jlist(x):
    if isinstance(x, list):
        return x
    if isinstance(x, str) and x:
        try:
            v = json.loads(x)
            return v if isinstance(v, list) else []
        except ValueError:
            return []
    return []


def _category(m, rate):
    labels = []
    for t in m.get("tags") or []:
        lab = (t.get("label") or t.get("slug") or "") if isinstance(t, dict) else str(t)
        labels.append(lab.lower())
    if m.get("category"):
        labels.append(str(m["category"]).lower())
    for key, cat in CAT_TAGS:
        if any(key == lab or (len(key) > 3 and key in lab) for lab in labels):
            return cat
    q = (m.get("question") or "").lower()
    if any(rx.search(q) for rx, _ in UND):
        return "crypto"
    if rate is not None and abs(rate - 0.07) < 1e-9:
        return "crypto"
    if rate == 0:
        return "geopolitics"
    return "other"


def normalise(m, cfg, now):
    """Raw Gamma market -> normalised dict plus the Y token id, or (None, None)."""
    outs = _jlist(m.get("outcomes"))
    toks = _jlist(m.get("clobTokenIds"))
    if len(outs) != 2 or len(toks) != 2 or not m.get("id"):
        return None, None
    fees = cfg["fees"]["polymarket"]
    fs = m.get("feeSchedule") or {}
    rate = fnum(fs.get("rate"))
    exp = fnum(fs.get("exponent"), fees["default_exponent"])
    if rate is None:
        rate = 0.0 if m.get("feesEnabled") is False else None
    cat = _category(m, rate)
    if rate is None:
        rate = fees["by_category"].get(cat, fees["default_rate"])
    yb, ya = fnum(m.get("bestBid")), fnum(m.get("bestAsk"))
    if yb is not None and yb <= 0:
        yb = None
    if ya is not None and (ya >= 1 or ya <= 0):
        ya = None
    q = (m.get("question") or "").strip()
    title = q
    if [o.lower() for o in outs] != ["yes", "no"]:
        title = f"{q} [Y={outs[0]}, N={outs[1]}]"
    evs = m.get("events") or []
    ev = evs[0] if evs and isinstance(evs[0], dict) else {}
    last = fnum(m.get("lastTradePrice"))
    out = {
        "id": "P:" + str(m["id"]), "desk": "polymarket", "kind": "binary", "title": title[:160],
        "event": "PE:" + str(ev.get("id")) if ev.get("id") else "P:" + str(m["id"]),
        "series": ev.get("slug") or m.get("slug"), "cat": cat,
        "close": parse_iso(m.get("endDate")) or parse_iso(m.get("endDateIso")),
        "status": "active" if (m.get("active") and not m.get("closed")) else "closed",
        "yb": yb, "ya": ya, "ybs": 0.0, "yas": 0.0,
        "nb": None if ya is None else round(1 - ya, 6), "na": None if yb is None else round(1 - yb, 6),
        "nbs": 0.0, "nas": 0.0,
        "last": last if last and last > 0 else None,
        "vol": fnum(m.get("volumeNum"), fnum(m.get("volume"), 0.0)), "vol24": fnum(m.get("volume24hr"), 0.0),
        "liq": fnum(m.get("liquidityNum"), fnum(m.get("liquidity"), 0.0)),
        "fee": ["p", rate, exp], "tick": fnum(m.get("orderPriceMinTickSize"), 0.01),
        "min": fnum(m.get("orderMinSize"), 5.0),
        "neg": 1 if (m.get("negRisk") or ev.get("negRisk")) else 0,
        "tok": str(toks[0]),
    }
    git = m.get("groupItemTitle") or ""
    if git:
        out["leg"] = git[:40]
    und, strike = parse_crypto(q, git)
    if und:
        out["und"] = und
        if strike:
            out["strike"] = strike
    return out, str(toks[0])


def resolution(m):
    """Y payout in [0,1] if the raw market is closed and resolved, else None."""
    if not m.get("closed"):
        return None
    prices = [fnum(x) for x in _jlist(m.get("outcomePrices"))]
    if len(prices) != 2 or prices[0] is None or prices[1] is None:
        return None
    status = (m.get("umaResolutionStatus") or "").lower()
    p0, p1 = prices
    settled_looking = (max(p0, p1) >= 0.999 and min(p0, p1) <= 0.001) or (abs(p0 - 0.5) < 1e-6 and abs(p1 - 0.5) < 1e-6)
    if status == "resolved" or settled_looking:
        return min(1.0, max(0.0, p0))
    return None


def apply_book(n, book, levels):
    """Overlay a CLOB book (bids ascending, asks descending: best is LAST) onto a normalised market."""
    bids = [(fnum(x.get("price")), fnum(x.get("size"))) for x in (book.get("bids") or [])]
    asks = [(fnum(x.get("price")), fnum(x.get("size"))) for x in (book.get("asks") or [])]
    bids = sorted([(p, s) for p, s in bids if p and s and 0 < p < 1], key=lambda x: -x[0])[:levels]
    asks = sorted([(p, s) for p, s in asks if p and s and 0 < p < 1], key=lambda x: x[0])[:levels]
    n["yb"], n["ybs"] = (bids[0][0], bids[0][1]) if bids else (None, 0.0)
    n["ya"], n["yas"] = (asks[0][0], asks[0][1]) if asks else (None, 0.0)
    n["nb"] = None if n["ya"] is None else round(1 - n["ya"], 6)
    n["na"] = None if n["yb"] is None else round(1 - n["yb"], 6)
    n["nbs"], n["nas"] = n["yas"], n["ybs"]
    n["lv"] = {"yb": [[p, s] for p, s in bids], "ya": [[p, s] for p, s in asks]}
    ts = fnum(book.get("tick_size"))
    if ts:
        n["tick"] = ts
    ms = fnum(book.get("min_order_size"))
    if ms:
        n["min"] = ms


def fetch(cfg, now, must=(), http=http_json):
    """Returns {'ok', 'markets', 'resolved', 'rules', 'stats', 'err'}."""
    u = cfg["universe"]["polymarket"]
    t0 = time.time()
    stats = {"pages": 0, "raw": 0, "books": 0}
    raw = []
    try:
        for page in range(u["max_pages"]):
            q = {"closed": "false", "limit": u["page_size"], "offset": len(raw), "order": "volume24hr",
                 "ascending": "false", "include_tag": "true", "end_date_min": iso(now),
                 "end_date_max": iso(now + u["horizon_days"] * 86400)}
            j = http(f"{u['gamma']}/markets?{urlencode(q)}")
            stats["pages"] += 1
            if not isinstance(j, list) or not j:
                break
            raw.extend(j)
            if fnum(j[-1].get("volume24hr"), 0.0) < u["min_vol24"]:
                break
    except HttpError as e:
        if not raw:
            return {"ok": False, "markets": [], "resolved": {}, "rules": {}, "stats": stats, "err": str(e)[:200],
                    "ms": int((time.time() - t0) * 1000)}
        stats["partial"] = str(e)[:120]
    stats["raw"] = len(raw)
    need = {t[2:] for t in must if t.startswith("P:")}
    out, tokmap, rules, seen = [], {}, {}, set()
    for m in raw:
        mid = str(m.get("id"))
        if mid in seen:
            continue
        seen.add(mid)
        if m.get("closed") or m.get("archived") or not m.get("enableOrderBook", True) or m.get("acceptingOrders") is False:
            continue
        n, tok = normalise(m, cfg, now)
        if n is None or not n["close"] or n["close"] <= now:
            continue
        held = mid in need
        if not held and ((n["vol24"] or 0) < u["min_vol24"] or (n["liq"] or 0) < u["min_liquidity"]):
            continue
        if len(out) >= u["max_markets"] and not held:
            continue
        out.append(n)
        tokmap[tok] = n
        d = (m.get("description") or "").strip()
        if d:
            rules[n["id"]] = d[:400]
    # held markets that dropped out of the listing: fetch for quotes and results
    resolved = {}
    missing = [x for x in need if "P:" + x not in {n["id"] for n in out}]
    for i in range(0, len(missing), 40):
        chunk = missing[i:i + 40]
        for closed in ("true", "false"):
            try:
                qs = urlencode([("id", x) for x in chunk] + [("closed", closed), ("limit", 100)])
                j = http(f"{u['gamma']}/markets?{qs}")
            except HttpError:
                stats["held_errors"] = stats.get("held_errors", 0) + 1
                continue
            for m in j if isinstance(j, list) else []:
                r = resolution(m)
                if r is not None:
                    resolved["P:" + str(m.get("id"))] = r
                    continue
                n, tok = normalise(m, cfg, now)
                if n is not None and n["id"] not in {x["id"] for x in out}:
                    n["stale"] = 1
                    out.append(n)
                    if not m.get("closed"):
                        tokmap[tok] = n
    # order books
    toks = list(tokmap)
    for i in range(0, len(toks), 400):
        try:
            books = http(f"{u['clob']}/books", method="POST", body=[{"token_id": t} for t in toks[i:i + 400]], timeout=20)
        except HttpError as e:
            stats["book_error"] = str(e)[:120]
            continue
        for b in books if isinstance(books, list) else []:
            n = tokmap.get(str(b.get("asset_id")))
            if n is not None:
                apply_book(n, b, u["book_levels"])
                stats["books"] += 1
    out = [n for n in out if n["yb"] is not None or n["ya"] is not None or n.get("stale")]
    stats["n"] = len(out)
    return {"ok": True, "markets": out, "resolved": resolved, "rules": rules, "stats": stats, "err": None,
            "ms": int((time.time() - t0) * 1000)}


def fetch_light(cfg, now, universe, http=http_json):
    """Re-quote the markets found by the last full fetch, straight from the CLOB (one or two requests).
    Metadata and resolution are left to the next full fetch."""
    u = cfg["universe"]["polymarket"]
    t0 = time.time()
    out, tokmap = [], {}
    for m in universe:
        if m.get("stale") or not m.get("tok") or not m.get("close") or m["close"] <= now:
            continue
        n = dict(m)
        out.append(n)
        tokmap[n["tok"]] = n
    stats = {"light": 1, "books": 0}
    toks = list(tokmap)
    seen = set()
    for i in range(0, len(toks), 400):
        try:
            books = http(f"{u['clob']}/books", method="POST", body=[{"token_id": t} for t in toks[i:i + 400]], timeout=20)
        except HttpError as e:
            return {"ok": False, "markets": [], "resolved": {}, "rules": {}, "stats": stats, "err": str(e)[:200],
                    "ms": int((time.time() - t0) * 1000)}
        for b in books if isinstance(books, list) else []:
            n = tokmap.get(str(b.get("asset_id")))
            if n is not None:
                apply_book(n, b, u["book_levels"])
                seen.add(n["id"])
                stats["books"] += 1
    out = [n for n in out if n["id"] in seen and (n["yb"] is not None or n["ya"] is not None)]
    stats["n"] = len(out)
    return {"ok": True, "markets": out, "resolved": {}, "rules": {}, "stats": stats, "err": None,
            "ms": int((time.time() - t0) * 1000)}
