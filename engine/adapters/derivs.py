"""Crypto derivatives public market data -> normalised perps, futures and options.

Venues (all public, unauthenticated, official APIs meant for programmatic use):
  hl   Hyperliquid  POST /info {"type":"metaAndAssetCtxs"}   every perp in one call; funding is hourly
  drb  Deribit      GET  /public/get_book_summary_by_currency BTC/ETH options, perps, dated futures
  kxp  Kalshi perps GET  /margin/markets                      reference only (US-regulated venue)
Each venue fails independently; the desk is "ok" if at least one tradable venue answered.
All prices are normalised to USD. Deribit BTC/ETH options are quoted in coin and converted at the
Deribit index. Perp funding is normalised to a rate PER HOUR (longs pay when positive).
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from urllib.parse import urlencode

from ..util import HttpError, fnum, http_json

MONTHS = {m: i + 1 for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}
HL_IMPACT_USD = {"BTC": 20000.0, "ETH": 20000.0}
OPTION_MIN = {"BTC": 0.1, "ETH": 1.0}


def drb_expiry(code):
    """'27DEC26' -> unix seconds at 08:00 UTC that day."""
    try:
        i = 0
        while code[i].isdigit():
            i += 1
        d, mon, yy = int(code[:i]), MONTHS[code[i:i + 3].upper()], int(code[i + 3:])
        return datetime(2000 + yy, mon, d, 8, 0, 0, tzinfo=timezone.utc).timestamp()
    except Exception:
        return None


def hl_normalise(meta_ctx, cfg, must=()):
    u = cfg["universe"]["derivs"]
    hs = cfg["execution"]["perp_fallback_half_spread_bps"] / 1e4
    universe = (meta_ctx[0] or {}).get("universe") or []
    ctxs = meta_ctx[1] or []
    rows = []
    for a, c in zip(universe, ctxs):
        name = a.get("name")
        if not name or a.get("isDelisted"):
            continue
        mark, mid, oracle = fnum(c.get("markPx")), fnum(c.get("midPx")), fnum(c.get("oraclePx"))
        px = mid or mark
        if not px or px <= 0:
            continue
        vol24 = fnum(c.get("dayNtlVlm"), 0.0)
        iid = "HL:" + name
        if vol24 < u["hl_min_vol24"] and iid not in must:
            continue
        imp = c.get("impactPxs") or []
        bid = fnum(imp[0]) if len(imp) > 0 else None
        ask = fnum(imp[1]) if len(imp) > 1 else None
        if not bid or not ask or bid >= ask or abs(bid / px - 1) > 0.02 or abs(ask / px - 1) > 0.02:
            bid, ask = px * (1 - hs), px * (1 + hs)
        notional = HL_IMPACT_USD.get(name, 6000.0)
        rows.append({
            "id": iid, "desk": "derivs", "kind": "perp", "venue": "hl", "und": name,
            "title": f"{name} perp (Hyperliquid)", "bid": bid, "ask": ask, "mark": mark or px,
            "index": oracle, "fund": fnum(c.get("funding"), 0.0), "oi": fnum(c.get("openInterest")),
            "vol24": vol24, "prev": fnum(c.get("prevDayPx")), "maxlev": a.get("maxLeverage"),
            "bid_sz": notional / px, "ask_sz": notional / px,
        })
    rows.sort(key=lambda r: -(r["vol24"] or 0))
    keep = [r for i, r in enumerate(rows) if i < u["hl_max_perps"] or r["id"] in must]
    return keep


def drb_normalise(cur, options, futures, cfg, now, must=()):
    u = cfg["universe"]["derivs"]
    out = []
    index = None
    for f in futures or []:
        name = f.get("instrument_name") or ""
        if "_" in name.split("-")[0]:
            continue                         # linear USDC contracts: skip, keep the inverse classics
        idx = fnum(f.get("estimated_delivery_price"))
        bid, ask, mark = fnum(f.get("bid_price")), fnum(f.get("ask_price")), fnum(f.get("mark_price"))
        if not mark:
            continue
        if name.endswith("-PERPETUAL"):
            index = idx or index
            f8 = fnum(f.get("funding_8h"))
            cf = fnum(f.get("current_funding"))
            fund = (cf if cf is not None else (f8 or 0.0)) / 8.0
            out.append({"id": "DRB:" + name, "desk": "derivs", "kind": "perp", "venue": "drb", "und": cur,
                        "title": f"{cur} perp (Deribit)", "bid": bid, "ask": ask, "mark": mark, "index": idx,
                        "fund": fund, "oi": fnum(f.get("open_interest")), "vol24": fnum(f.get("volume_usd"), 0.0)})
        else:
            parts = name.split("-")
            exp = drb_expiry(parts[1]) if len(parts) == 2 else None
            if exp and exp > now:
                out.append({"id": "DRB:" + name, "desk": "derivs", "kind": "future", "venue": "drb", "und": cur,
                            "title": f"{cur} future {parts[1]} (Deribit)", "bid": bid, "ask": ask, "mark": mark,
                            "index": idx, "exp": exp, "oi": fnum(f.get("open_interest")),
                            "vol24": fnum(f.get("volume_usd"), 0.0)})
    for o in options or []:
        name = o.get("instrument_name") or ""
        parts = name.split("-")
        if len(parts) != 4 or "_" in parts[0]:
            continue
        exp, k, cp = drb_expiry(parts[1]), fnum(parts[2]), parts[3]
        idx = fnum(o.get("estimated_delivery_price")) or index or fnum(o.get("underlying_price"))
        if not exp or not k or cp not in ("C", "P") or not idx:
            continue
        iid = "DRB:" + name
        if iid not in must:
            if exp <= now or exp - now > u["drb_option_max_days"] * 86400:
                continue
            if abs(k / idx - 1.0) > u["drb_option_moneyness"]:
                continue
        bid, ask, mark = fnum(o.get("bid_price")), fnum(o.get("ask_price")), fnum(o.get("mark_price"))
        if (not bid and not ask) and iid not in must:
            continue
        iv = fnum(o.get("mark_iv"))
        out.append({
            "id": iid, "desk": "derivs", "kind": "option", "venue": "drb", "und": cur,
            "title": f"{cur} {parts[1]} {parts[2]} {'call' if cp == 'C' else 'put'} (Deribit)",
            "bid": bid * idx if bid else None, "ask": ask * idx if ask else None,
            "mark": mark * idx if mark is not None else None, "index": idx,
            "exp": exp, "k": k, "cp": cp, "iv": iv / 100.0 if iv else None, "u": fnum(o.get("underlying_price")),
            "oi": fnum(o.get("open_interest")), "vol24": fnum(o.get("volume_usd"), 0.0),
            "mult": 1.0, "min": OPTION_MIN.get(cur, 1.0),
        })
    return out, index


def fetch(cfg, now, must=(), http=http_json, kalshi_perps=None):
    """Returns {'ok', 'insts', 'index', 'dlv', 'kxp', 'venues', 'stats', 'err'}."""
    u = cfg["universe"]["derivs"]
    t0 = time.time()
    must = set(must)
    insts, index, dlv, venues = [], {}, {}, {}
    # ---- Hyperliquid
    try:
        j = http(u["hl"], method="POST", body={"type": "metaAndAssetCtxs"})
        rows = hl_normalise(j, cfg, must)
        insts.extend(rows)
        for r in rows:
            if r.get("index"):
                index[r["und"]] = r["index"]
        venues["hl"] = {"ok": True, "n": len(rows)}
    except (HttpError, IndexError, TypeError, KeyError, AttributeError) as e:
        venues["hl"] = {"ok": False, "n": 0, "err": str(e)[:160]}
    # ---- Deribit
    n_drb, drb_err = 0, None
    for cur in u["drb_currencies"]:
        try:
            fut = http(f"{u['drb']}/public/get_book_summary_by_currency?{urlencode({'currency': cur, 'kind': 'future'})}")
            opt = http(f"{u['drb']}/public/get_book_summary_by_currency?{urlencode({'currency': cur, 'kind': 'option'})}", timeout=20)
            rows, idx = drb_normalise(cur, opt.get("result"), fut.get("result"), cfg, now, must)
            insts.extend(rows)
            n_drb += len(rows)
            if idx:
                index[cur] = idx            # Deribit index is the settlement reference for its options
            try:
                d = http(f"{u['drb']}/public/get_delivery_prices?{urlencode({'index_name': cur.lower() + '_usd', 'count': 6})}")
                dlv[cur] = {x["date"]: fnum(x["delivery_price"]) for x in (d.get("result") or {}).get("data") or []
                            if x.get("date") and fnum(x.get("delivery_price"))}
            except (HttpError, AttributeError, TypeError):
                pass
        except (HttpError, AttributeError, TypeError, KeyError) as e:
            drb_err = str(e)[:160]
    venues["drb"] = {"ok": n_drb > 0, "n": n_drb}
    if drb_err:
        venues["drb"]["err"] = drb_err
    # ---- Kalshi perps (reference only)
    kxp = []
    if u.get("kalshi_perps_reference") and kalshi_perps is not None:
        try:
            kxp = kalshi_perps(cfg, http=http) or []
            venues["kxp"] = {"ok": True, "n": len(kxp)}
        except (HttpError, AttributeError, TypeError, KeyError) as e:
            venues["kxp"] = {"ok": False, "n": 0, "err": str(e)[:160]}
    ok = venues.get("hl", {}).get("ok") or venues["drb"]["ok"]
    err = None if ok else "; ".join(f"{k}: {v.get('err')}" for k, v in venues.items() if v.get("err"))
    return {"ok": bool(ok), "insts": insts, "index": index, "dlv": dlv, "kxp": kxp, "venues": venues,
            "stats": {"n": len(insts)}, "err": err, "ms": int((time.time() - t0) * 1000)}


def hl_daily_candles(cfg, coin, now, days=120, http=http_json):
    """[(day_start_ts, close)] from Hyperliquid 1d candles (back-fill for momentum-style strategies)."""
    u = cfg["universe"]["derivs"]
    body = {"type": "candleSnapshot", "req": {"coin": coin, "interval": "1d",
                                              "startTime": int((now - days * 86400) * 1000), "endTime": int(now * 1000)}}
    j = http(u["hl"], method="POST", body=body)
    out = []
    for c in j if isinstance(j, list) else []:
        t, close = fnum(c.get("t")), fnum(c.get("c"))
        if t and close:
            out.append([int(t / 1000), close])
    return out
