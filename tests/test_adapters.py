from helpers import NOW, cfg, fake_http

from engine.adapters import derivs, kalshi, polymarket
from engine.fetch import fetch_all, health_of


def by_id(rows):
    return {r["id"]: r for r in rows}


def test_kalshi_normalises_fixed_point_fields():
    http = fake_http()
    series = kalshi.fetch_series_meta(cfg(), http)
    out = kalshi.fetch(cfg(), NOW, must={"K:KXOLD-26NOV30-YES", "K:KXOLD-26NOV30-NO", "K:KXPEND-26DEC01-X"}, series_meta=series, http=http)
    assert out["ok"] and out["stats"]["pages"] == 2 and not out["stats"]["truncated"]
    m = by_id(out["markets"])
    b = m["K:KXBTCD-26DEC0217-T95000"]
    assert (b["yb"], b["ya"], b["ybs"], b["yas"]) == (0.42, 0.44, 310.0, 120.0)
    assert abs(b["na"] - 0.58) < 1e-9 and abs(b["nb"] - 0.56) < 1e-9
    assert b["nas"] == 310.0 and b["nbs"] == 120.0          # the NO ask is the YES bid seen from the other side
    assert b["und"] == "BTC" and b["strike"] == {"type": "greater", "floor": 95000.0, "cap": None}
    assert b["cat"] == "crypto" and b["fee"] == ["k", 1.0, 0] and b["event"] == "K:KXBTCD-26DEC0217"
    assert "$95,000 or above" in b["title"] and b["close"] > NOW
    assert m["K:KXFED-26DEC-T3.75"]["fee"] == ["k", 1.0, 1] and m["K:KXFED-26DEC-T3.75"]["cat"] == "economics"
    assert m["K:KXHIGHNY-26DEC02-B45.5"]["strike"]["type"] == "between" and m["K:KXHIGHNY-26DEC02-B45.5"]["cat"] == "weather"
    assert m["K:KXNFLGAME-26DEC06-KC"]["cat"] == "sports"
    for dropped in ("K:KXDEAD-26DEC-NOBID", "K:KXWIDE-26DEC-X", "K:KXCLOSED-26NOV-X"):
        assert dropped not in m                               # too thin, too wide, not active
    assert out["resolved"] == {"K:KXOLD-26NOV30-YES": 1.0, "K:KXOLD-26NOV30-NO": 0.0}
    assert m["K:KXPEND-26DEC01-X"].get("stale") == 1          # held, closed, unresolved: kept for marking only
    assert "K:KXBTCD-26DEC0217-T95000" in out["rules"]


def test_kalshi_no_bid_and_no_ask_are_none():
    raw = {"ticker": "X-1", "event_ticker": "X", "status": "active", "close_time": "2026-12-05T00:00:00Z",
           "yes_bid_dollars": "0.0000", "yes_ask_dollars": "1.0000", "no_bid_dollars": "0.0000", "no_ask_dollars": "1.0000",
           "yes_bid_size_fp": "0.00", "yes_ask_size_fp": "0.00", "last_price_dollars": "0.0000", "volume_fp": "0.00", "volume_24h_fp": "0.00"}
    n = kalshi.normalise(raw, {}, NOW)
    assert n["yb"] is None and n["ya"] is None and n["na"] is None and n["nb"] is None and n["last"] is None


def test_polymarket_books_fees_and_parsing():
    http = fake_http()
    out = polymarket.fetch(cfg(), NOW, must={"P:490", "P:491"}, http=http)
    assert out["ok"] and out["stats"]["books"] == 6
    m = by_id(out["markets"])
    b = m["P:501"]
    assert (b["yb"], b["ybs"], b["ya"], b["yas"]) == (0.40, 800.0, 0.42, 600.0)       # best level is LAST in the raw book
    assert b["lv"]["yb"][0] == [0.40, 800.0] and b["lv"]["ya"][0] == [0.42, 600.0] and len(b["lv"]["yb"]) == 3
    assert abs(b["na"] - 0.60) < 1e-9 and b["nas"] == 800.0
    assert b["fee"] == ["p", 0.07, 1.0] and b["cat"] == "crypto" and b["und"] == "BTC"
    assert b["strike"] == {"type": "greater", "floor": 95000.0, "cap": None}
    assert m["P:502"]["fee"][1] == 0.0 and m["P:502"]["cat"] == "geopolitics"       # fee-free
    assert "[Y=Lakers, N=Celtics]" in m["P:503"]["title"] and m["P:503"]["cat"] == "sports"
    assert m["P:504"]["event"] == m["P:505"]["event"] == "PE:9001" and m["P:504"]["neg"] == 1 and m["P:504"]["leg"] == "Candidate A"
    assert m["P:506"]["strike"] == {"type": "touch_up", "floor": 4000.0, "cap": None} and m["P:506"]["und"] == "ETH"
    assert "P:507" not in m and "P:508" not in m                                     # too thin; not two-outcome
    assert out["resolved"] == {"P:490": 1.0, "P:491": 0.0}


def test_polymarket_crypto_parser():
    f = polymarket.parse_crypto
    assert f("Will Bitcoin be above $100,000 on December 5?") == ("BTC", {"type": "greater", "floor": 100000.0, "cap": None})
    assert f("Ethereum below $3k on Friday?") == ("ETH", {"type": "less", "floor": None, "cap": 3000.0})
    assert f("Bitcoin price on December 5?", "96,000-98,000") == ("BTC", {"type": "between", "floor": 96000.0, "cap": 98000.0})
    assert f("Will Solana dip to $150 in December?") == ("SOL", {"type": "touch_down", "floor": None, "cap": 150.0})
    assert f("Will the Fed cut rates?") == (None, None)


def test_derivs_normalises_to_usd_and_hourly_funding():
    http = fake_http()
    out = derivs.fetch(cfg(), NOW, http=http, kalshi_perps=kalshi.fetch_perps_reference)
    assert out["ok"] and out["venues"]["hl"]["ok"] and out["venues"]["drb"]["ok"] and out["venues"]["kxp"]["n"] == 1
    m = by_id(out["insts"])
    btc = m["HL:BTC"]
    assert (btc["bid"], btc["ask"], btc["mark"]) == (94990.0, 95012.0, 95001.0) and btc["fund"] == 0.0000125
    assert abs(btc["bid_sz"] - 20000.0 / 95000.5) < 1e-9
    sol = m["HL:SOL"]
    assert abs(sol["bid"] - 180.10 * (1 - 0.0005)) < 1e-9 and sol["ask"] > sol["bid"]        # no impact prices: fallback spread
    assert "HL:DEAD" not in m and "HL:TINY" not in m
    perp = m["DRB:BTC-PERPETUAL"]
    assert abs(perp["fund"] - 0.00008 / 8.0) < 1e-12 and perp["kind"] == "perp"
    assert m["DRB:BTC-25DEC26"]["kind"] == "future" and m["DRB:BTC-25DEC26"]["exp"] > NOW
    c = m["DRB:BTC-11DEC26-95000-C"]
    assert abs(c["bid"] - 0.0305 * 95000.0) < 1e-6 and abs(c["ask"] - 0.0320 * 95000.0) < 1e-6
    assert abs(c["iv"] - 0.524) < 1e-9 and c["k"] == 95000.0 and c["cp"] == "C" and c["min"] == 0.1
    assert c["exp"] == 1796976000.0                                                     # 2026-12-11 08:00 UTC
    for dropped in ("DRB:BTC-11DEC26-200000-C", "DRB:BTC-27MAR27-95000-C", "DRB:BTC_USDC-11DEC26-95000-C",
                    "DRB:BTC-11DEC26-97000-C", "DRB:BTC_USDC-PERPETUAL"):
        assert dropped not in m
    assert out["index"]["BTC"] == 95000.0 and out["index"]["SOL"] == 180.0
    assert out["dlv"]["BTC"]["2026-12-01"] == 94810.55
    assert out["kxp"][0]["ticker"] == "KXBTCPERP" and out["kxp"][0]["bid"] == 95000.0


def test_hl_candles():
    rows = derivs.hl_daily_candles(cfg(), "BTC", NOW, 120, fake_http())
    assert len(rows) == 11 and rows[-1][1] == 91000.0 and rows[0][0] < rows[-1][0]


def test_fetch_all_survives_a_dead_venue():
    good = fake_http()

    def flaky(url, **kw):
        if "polymarket" in url:
            raise RuntimeError("boom")
        return good(url, **kw)

    snap = fetch_all(cfg(), NOW, http=flaky)
    h = health_of(snap)
    assert h["kalshi"]["ok"] and h["derivs"]["ok"] and not h["polymarket"]["ok"] and "boom" in h["polymarket"]["err"]


def test_kalshi_far_discovery_ranks_by_volume_and_fetch_uses_it():
    http = fake_http()
    c = cfg()
    found = kalshi.discover_far(c, NOW, http)
    assert found["pages"] == 2 and not found["truncated"]
    assert found["tickers"][:2] == ["KXNFLGAME-26DEC06-KC", "KXFED-26DEC-T3.75"]      # 250k and 33k contracts in 24h
    assert "KXDEAD-26DEC-NOBID" not in found["tickers"]                                # under the discovery volume floor
    out = kalshi.fetch(c, NOW, far=["KXOLD-26NOV30-YES"], http=http)                   # a far ticker is fetched by name
    assert out["ok"] and out["stats"]["far"] == 1
