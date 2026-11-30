"""Shared test helpers: fixture-backed fake HTTP and tiny builders."""
import json
import pathlib
import shutil
import sys
from urllib.parse import parse_qs, urlparse

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FX = ROOT / "tests" / "fixtures"
NOW = 1796126820.0   # 2026-12-01T12:07:00Z, the instant the fixtures were written for


def load(name):
    return json.load(open(FX / f"{name}.json"))


def fake_http():
    k, p, d = load("kalshi"), load("polymarket"), load("derivs")
    calls = []

    def http(url, method="GET", body=None, headers=None, timeout=12, retries=2, backoff=0.8):
        calls.append(url)
        u = urlparse(url)
        q = parse_qs(u.query)
        if "kalshi" in u.netloc:
            if u.path.endswith("/margin/markets"):
                return k["perps"]
            if u.path.endswith("/series"):
                return k["series"]
            if "tickers" in q:
                want = set(q["tickers"][0].split(","))
                pool = {m["ticker"]: m for part in ("page1", "page2", "always", "held") for m in k[part].get("markets", [])}
                return {"cursor": "", "markets": [m for t, m in pool.items() if t in want]}
            if "series_ticker" in q:
                return k["always"]
            return k["page2"] if q.get("cursor") == ["CURSOR2"] else k["page1"]
        if "gamma-api" in u.netloc:
            if "id" in q:
                want = set(q["id"])
                return [m for m in p["held"][q["closed"][0]] if m["id"] in want]
            return p["gamma"] if int(q.get("offset", ["0"])[0]) == 0 else []
        if "clob" in u.netloc:
            want = {b["token_id"] for b in body}
            return [b for b in p["books"] if b["asset_id"] in want]
        if "hyperliquid" in u.netloc:
            return d["candles"] if body.get("type") == "candleSnapshot" else d["hl"]
        if "deribit" in u.netloc:
            if "get_delivery_prices" in u.path:
                return d["drb"][q["index_name"][0].split("_")[0].upper()]["dlv"]
            return d["drb"][q["currency"][0]][q["kind"][0]]
        raise AssertionError("unexpected url " + url)

    http.calls = calls
    return http


def make_root(tmp, bots, forecasts=None):
    root = pathlib.Path(tmp) / "root"
    (root / "arena" / "forecasts").mkdir(parents=True)
    shutil.copy(ROOT / "arena" / "config.json", root / "arena" / "config.json")
    json.dump({"bots": bots}, open(root / "arena" / "roster.json", "w"))
    for bid, fc in (forecasts or {}).items():
        json.dump(fc, open(root / "arena" / "forecasts" / f"{bid}.json", "w"))
    return root


def cfg():
    return json.load(open(ROOT / "arena" / "config.json"))
