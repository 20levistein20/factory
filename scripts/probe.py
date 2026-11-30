#!/usr/bin/env python3
"""Hit every public endpoint the adapters use and save what came back (shape and one sample) to
data/probe.json. Runs on GitHub Actions on manual ticks, because session shells cannot reach these
hosts. A manager debugging an adapter reads data/probe.json after pushing a change to ops/run-now.
"""
import argparse
import json
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.store import read_json, write_json  # noqa: E402
from engine.util import HttpError, http_json, iso  # noqa: E402


def shape(x, depth=0):
    if isinstance(x, dict):
        return {k: shape(v, depth + 1) for k, v in list(x.items())[:60]} if depth < 2 else "{...}"
    if isinstance(x, list):
        return [shape(x[0], depth + 1)] + [f"... {len(x)} items"] if x else []
    s = json.dumps(x)
    return s if len(s) <= 90 else s[:90] + "..."


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data"))
    a = ap.parse_args()
    cfg = read_json(ROOT / "arena" / "config.json")
    u = cfg["universe"]
    now = int(time.time())
    k, pm, dv = u["kalshi"], u["polymarket"], u["derivs"]
    calls = [
        ("kalshi markets", f"{k['base']}/markets?limit=3&mve_filter=exclude&min_close_ts={now}&max_close_ts={now + 7 * 86400}", "GET", None),
        ("kalshi markets (alt host)", f"{k['base_alt']}/markets?limit=2&status=open", "GET", None),
        ("kalshi series list", f"{k['base']}/series?category=Crypto", "GET", None),
        ("kalshi perps", f"{k['base_alt']}/margin/markets?status=active", "GET", None),
        ("polymarket gamma markets", f"{pm['gamma']}/markets?closed=false&limit=40&order=volume24hr&ascending=false&include_tag=true", "GET", None),
        ("hyperliquid metaAndAssetCtxs", dv["hl"], "POST", {"type": "metaAndAssetCtxs"}),
        ("hyperliquid candles", dv["hl"], "POST", {"type": "candleSnapshot", "req": {"coin": "BTC", "interval": "1d", "startTime": (now - 3 * 86400) * 1000, "endTime": now * 1000}}),
        ("deribit futures BTC", f"{dv['drb']}/public/get_book_summary_by_currency?currency=BTC&kind=future", "GET", None),
        ("deribit options BTC", f"{dv['drb']}/public/get_book_summary_by_currency?currency=BTC&kind=option", "GET", None),
        ("deribit delivery prices", f"{dv['drb']}/public/get_delivery_prices?index_name=btc_usd&count=3", "GET", None),
    ]
    out = {"ts": now, "iso": iso(now), "calls": []}
    token = None
    for name, url, method, body in calls:
        t0 = time.time()
        rec = {"name": name, "url": url, "method": method}
        try:
            j = http_json(url, method=method, body=body, retries=1, timeout=15)
            rec.update({"ok": True, "shape": shape(j)})
            if name == "polymarket gamma markets" and isinstance(j, list) and j:
                try:
                    token = json.loads(j[0].get("clobTokenIds") or "[]")[0]
                except (ValueError, IndexError, TypeError):
                    token = None
                rec["fee_fields"] = [{"q": (m.get("question") or "")[:60], "tags": [t.get("label") for t in (m.get("tags") or [])][:5],
                                      **{k: m.get(k) for k in m if "fee" in k.lower()}} for m in j[:40]]
            if name == "kalshi perps" and isinstance(j, dict):
                rec["sample"] = (j.get("markets") or [])[:2]
        except HttpError as e:
            rec.update({"ok": False, "status": e.status, "err": str(e)[:300]})
        except Exception as e:
            rec.update({"ok": False, "err": f"{type(e).__name__}: {e}"[:300]})
        rec["ms"] = int((time.time() - t0) * 1000)
        out["calls"].append(rec)
        print(f"{'ok ' if rec['ok'] else 'ERR'} {rec['ms']:5d}ms  {name}  {rec.get('err', '')}")
    if token:
        try:
            j = http_json(f"{pm['clob']}/books", method="POST", body=[{"token_id": token}], retries=1, timeout=15)
            out["calls"].append({"name": "polymarket clob books", "ok": True, "shape": shape(j)})
            print("ok          polymarket clob books")
        except Exception as e:
            out["calls"].append({"name": "polymarket clob books", "ok": False, "err": str(e)[:300]})
            print("ERR         polymarket clob books", str(e)[:200])
    write_json(pathlib.Path(a.data) / "probe.json", out, indent=1)
