import math

from helpers import cfg

from engine.broker import Broker
from engine.fees import fee
from engine.model import Deriv, Market, new_account

NOW = 1_800_000_000.0


def mk(**kw):
    d = {"id": "K:A", "desk": "kalshi", "kind": "binary", "title": "A?", "event": "K:EV", "close": NOW + 86400,
         "yb": 0.40, "ya": 0.42, "ybs": 1000.0, "yas": 600.0, "nb": 0.58, "na": 0.60, "nbs": 600.0, "nas": 1000.0,
         "last": 0.41, "vol": 1000.0, "vol24": 5000.0, "fee": ["k", 1.0, 0], "tick": 0.01, "min": 1}
    d.update(kw)
    return Market(d)


def broker(book, prev=None, tick=1, **kw):
    return Broker(cfg(), NOW, tick, {i["id"]: i for i in book}, prev or {}, **kw)


def test_fee_formulas():
    c = cfg()
    assert fee(c, mk(), 0.5, 100) == 1.75                                   # ceil(0.07*100*0.25) to the cent
    assert fee(c, mk(), 0.5, 1) == 0.02                                     # rounds UP per fill
    assert fee(c, mk(), 0.5, 100, maker=True) == 0.0                        # no maker fee on this series
    assert fee(c, mk(fee=["k", 1.0, 1]), 0.5, 100, maker=True) == 0.44
    assert fee(c, mk(fee=["p", 0.05, 1.0]), 0.5, 100) == 1.25
    assert fee(c, mk(fee=["p", 0.05, 1.0]), 0.5, 100, maker=True) == 0.0
    assert fee(c, mk(fee=["p", 0.0, 1.0]), 0.3, 100) == 0.0
    hl = Deriv({"id": "HL:BTC", "kind": "perp", "venue": "hl"})
    assert abs(fee(c, hl, 95000.0, 1.0) - 42.75) < 1e-9
    opt = Deriv({"id": "DRB:X", "kind": "option", "venue": "drb", "index": 95000.0, "mult": 1.0})
    assert abs(fee(c, opt, 3000.0, 0.1) - 2.85) < 1e-9                      # 3 bps of index
    assert abs(fee(c, opt, 100.0, 0.1) - 1.25) < 1e-9                       # capped at 12.5% of premium


def test_taker_buy_respects_displayed_size_cash_and_marks_at_bid():
    b = broker([mk()])
    a = new_account("B1", 10000.0, NOW)
    fills = b.execute(a, {"inst": "K:A:Y", "side": "buy", "qty": 5000, "limit": 0.42}, "kalshi", 10000.0)
    assert len(fills) == 1 and fills[0]["qty"] == 300.0 and fills[0]["px"] == 0.42      # half of the 600 displayed
    f = fee(cfg(), mk(), 0.42, 300)
    assert abs(a["cash"] - (10000.0 - 300 * 0.42 - f)) < 1e-9 and abs(a["fees"] - f) < 1e-9
    assert abs(b.equity(a) - (a["cash"] + 300 * 0.40)) < 1e-9                           # marked at the bid, not mid


def test_limit_below_ask_does_not_fill_and_ioc_does_not_rest():
    b = broker([mk()])
    a = new_account("B1", 10000.0, NOW)
    assert b.execute(a, {"inst": "K:A:Y", "side": "buy", "qty": 10, "limit": 0.41}, "kalshi", 10000.0) == []
    assert a["orders"] == [] and a["cash"] == 10000.0


def test_market_and_event_caps_clip_the_order():
    big = mk(yas=1e6)
    b = broker([big, mk(id="K:B", yas=1e6)])
    a = new_account("B1", 10000.0, NOW)
    b.execute(a, {"inst": "K:A:Y", "side": "buy", "qty": 1e6}, "kalshi", 10000.0)
    spent = a["pos"]["K:A:Y"]["q"] * 0.42 + a["fees"]
    assert 1990.0 < spent <= 2000.0 + 1e-6                                              # 20% of equity per market, fees included
    b.execute(a, {"inst": "K:B:Y", "side": "buy", "qty": 1e6}, "kalshi", 10000.0)
    total = sum(p["q"] * p["avg"] for p in a["pos"].values())
    assert total <= 3500.0 + 1e-6                                                       # 35% per event (same event)
    assert a["cash"] >= 0


def test_cannot_sell_unheld_or_trade_another_desk_or_bare_market_id():
    b = broker([mk()])
    a = new_account("B1", 10000.0, NOW)
    assert b.execute(a, {"inst": "K:A:Y", "side": "sell", "qty": 10}, "kalshi", 10000.0) == []
    assert b.execute(a, {"inst": "K:A:Y", "side": "buy", "qty": 10}, "polymarket", 10000.0) == [] and a["rej"] == 1
    assert b.execute(a, {"inst": "K:A", "side": "buy", "qty": 10}, "kalshi", 10000.0) == [] and a["rej"] == 2
    assert b.execute(a, {"inst": "K:A:Y", "side": "buy", "qty": float("nan")}, "kalshi", 10000.0) == [] and a["rej"] == 3


def test_round_trip_and_settlement_accounting():
    b = broker([mk()])
    a = new_account("B1", 10000.0, NOW)
    b.execute(a, {"inst": "K:A:Y", "side": "buy", "qty": 100}, "kalshi", 10000.0)
    b.execute(a, {"inst": "K:A:N", "side": "buy", "qty": 50}, "kalshi", 10000.0)
    b.execute(a, {"inst": "K:A:Y", "side": "sell", "qty": 40}, "kalshi", 10000.0)
    assert a["pos"]["K:A:Y"]["q"] == 60 and a["n_closed"] == 0
    cash_before = a["cash"]
    b.settle(a, {"K:A": 1.0})
    assert a["pos"] == {} and abs(a["cash"] - (cash_before + 60 * 1.0 + 50 * 0.0)) < 1e-9
    assert a["n_closed"] == 2 and a["n_wins"] == 1
    assert abs((a["cash"] - 10000.0) - a["real"]) < 1e-9                                # realised P&L reconciles with cash


def test_depth_walk_uses_levels_best_first():
    m = mk(id="P:1", desk="polymarket", fee=["p", 0.0, 1.0], min=5,
           lv={"ya": [[0.42, 100.0], [0.43, 400.0]], "yb": [[0.40, 100.0], [0.39, 400.0]]})
    b = broker([m])
    a = new_account("B1", 10000.0, NOW)
    fills = b.execute(a, {"inst": "P:1:Y", "side": "buy", "qty": 200, "limit": 0.43}, "polymarket", 10000.0)
    assert [(f["px"], f["qty"]) for f in fills] == [(0.42, 50.0), (0.43, 150.0)]
    fills = b.execute(a, {"inst": "P:1:N", "side": "buy", "qty": 60}, "polymarket", 10000.0)
    assert [(f["px"], f["qty"]) for f in fills] == [(0.60, 50.0), (0.61, 10.0)]          # NO asks mirror YES bids


def test_resting_order_fills_on_cross_and_trade_through_only():
    a = new_account("B1", 10000.0, NOW)
    b = broker([mk()])
    assert b.execute(a, {"inst": "K:A:Y", "side": "buy", "qty": 100, "limit": 0.38, "tif": "gtc", "ttl": 3}, "kalshi", 10000.0) == []
    assert len(a["orders"]) == 1 and Broker.reserved_cash(a) == 38.0
    # next tick: a trade printed AT our price -> no fill (we are behind the queue)
    b2 = broker([mk(last=0.38, vol=1200.0)], prev={"K:A": {"vol": 1000.0}}, tick=2)
    assert b2.process_resting(a, "kalshi", 10000.0) == []
    # a trade printed THROUGH our price -> fill at our limit, capped by a fraction of the traded volume
    b3 = broker([mk(last=0.37, vol=1300.0)], prev={"K:A": {"vol": 1200.0}}, tick=3)
    f = b3.process_resting(a, "kalshi", 10000.0)
    assert len(f) == 1 and f[0]["px"] == 0.38 and f[0]["qty"] == 25.0 and f[0]["maker"] and f[0]["fee"] == 0.0
    # the ask comes down to our limit -> the rest fills
    b4 = broker([mk(yb=0.36, ya=0.38, yas=1000.0)], tick=4)
    b4.process_resting(a, "kalshi", 10000.0)        # tick 4 == exp (placed at tick 1, ttl 3): expired, not filled
    assert a["orders"] == [] and a["pos"]["K:A:Y"]["q"] == 25.0


def test_resting_order_fill_on_cross_before_expiry():
    a = new_account("B1", 10000.0, NOW)
    broker([mk()]).execute(a, {"inst": "K:A:Y", "side": "buy", "qty": 100, "limit": 0.38, "tif": "gtc", "ttl": 5}, "kalshi", 10000.0)
    f = broker([mk(yb=0.36, ya=0.38, yas=120.0)], tick=2).process_resting(a, "kalshi", 10000.0)
    assert f[0]["qty"] == 60.0 and a["orders"][0]["qty"] == 40.0 and Broker.reserved_cash(a) == 40 * 0.38


def perp(**kw):
    d = {"id": "HL:BTC", "desk": "derivs", "kind": "perp", "venue": "hl", "und": "BTC", "title": "BTC perp",
         "bid": 99990.0, "ask": 100010.0, "mark": 100000.0, "index": 100000.0, "fund": 0.0001, "bid_sz": 5.0, "ask_sz": 5.0}
    d.update(kw)
    return Deriv(d)


def test_perp_pnl_leverage_cap_and_funding():
    a = new_account("D1", 10000.0, NOW)
    b = broker([perp()])
    b.execute(a, {"inst": "HL:BTC", "side": "buy", "qty": 1.0}, "derivs", 10000.0)
    q = a["pos"]["HL:BTC"]["q"]
    assert abs(q - 1.5 * 10000.0 / 100010.0) < 1e-5                                     # 1.5x per-instrument cap
    f0 = a["fees"]
    assert abs(a["cash"] - (10000.0 - f0)) < 1e-9                                       # perps move no notional through cash
    assert abs(b.equity(a) - (10000.0 - f0 + q * (99990.0 - 100010.0))) < 1e-6          # long marked at the bid
    b.accrue_funding(a, 2.0)
    assert abs(a["fund"] + q * 100000.0 * 0.0001 * 2.0) < 1e-9                          # longs pay positive funding
    b2 = broker([perp(bid=101000.0, ask=101020.0, mark=101010.0)])
    cash = a["cash"]
    b2.execute(a, {"inst": "HL:BTC", "side": "sell", "qty": q}, "derivs", b2.equity(a))
    assert "HL:BTC" not in a["pos"]
    gain = q * (101000.0 - 100010.0)
    assert abs(a["cash"] - (cash + gain - fee(cfg(), perp(), 101000.0, q))) < 1e-6
    # shorting from flat works and is capped the same way
    b2.execute(a, {"inst": "HL:BTC", "side": "sell", "qty": 5.0}, "derivs", b2.equity(a))
    assert a["pos"]["HL:BTC"]["q"] < 0 and abs(a["pos"]["HL:BTC"]["q"]) * 101000.0 <= 1.5 * b2.equity(a) * 1.001


def opt(**kw):
    d = {"id": "DRB:BTC-X-110000-C", "desk": "derivs", "kind": "option", "venue": "drb", "und": "BTC", "title": "call",
         "bid": 900.0, "ask": 1000.0, "mark": 950.0, "index": 100000.0, "u": 100000.0, "exp": NOW + 7 * 86400, "k": 110000.0,
         "cp": "C", "iv": 0.5, "mult": 1.0, "min": 0.1}
    d.update(kw)
    return Deriv(d)


def test_option_short_margin_and_expiry_settlement():
    a = new_account("D1", 10000.0, NOW)
    b = broker([opt()], index={"BTC": 100000.0})
    b.execute(a, {"inst": "DRB:BTC-X-110000-C", "side": "sell", "qty": 5.0}, "derivs", 10000.0)
    q = a["pos"]["DRB:BTC-X-110000-C"]["q"]
    # margin per contract = max(15% * 100k - 10k OTM, 10% * 100k) = 10,000; budget 60% of equity -> 0.6 contracts
    assert abs(q + 0.6) < 1e-9 and math.isclose(a["cash"], 10000.0 + 0.6 * 900.0 - a["fees"])
    assert abs(b.equity(a) - (a["cash"] - 0.6 * 1000.0)) < 1e-9                         # short marked at the ask
    later = Broker(cfg(), NOW + 8 * 86400, 9, {}, {}, {"BTC": 112000.0}, {"BTC": {}})
    later.dlv = {"BTC": {__import__("engine.util", fromlist=["day"]).day(NOW + 7 * 86400): 113000.0}}
    cash = a["cash"]
    later.settle(a, {})
    assert a["pos"] == {} and abs(a["cash"] - (cash - 0.6 * 3000.0)) < 1e-9             # pays intrinsic at the delivery price


def test_long_option_premium_cap():
    a = new_account("D1", 10000.0, NOW)
    b = broker([opt()], index={"BTC": 100000.0})
    b.execute(a, {"inst": "DRB:BTC-X-110000-C", "side": "buy", "qty": 50.0}, "derivs", 10000.0)
    q = a["pos"]["DRB:BTC-X-110000-C"]["q"]
    assert q * 1000.0 <= 2500.0 + 1e-6 and q >= 2.0 and abs(q * 10 - round(q * 10)) < 1e-9   # 25% premium cap, 0.1 lots


def test_liquidate_closes_everything():
    a = new_account("B1", 10000.0, NOW)
    b = broker([mk(), perp()])
    b.execute(a, {"inst": "K:A:Y", "side": "buy", "qty": 100}, "kalshi", 10000.0)
    b.liquidate(a)
    assert a["pos"] == {} and a["orders"] == [] and abs(b.equity(a) - a["cash"]) < 1e-9


def test_game_cap_counts_every_event_of_one_game_together():
    # props and spread of one NFL game are separate Kalshi events but one risk: 35% of equity in total
    book = [mk(id="K:KXNFLTD-26NOV30CARTB-TBX1-2", event="K:KXNFLTD-26NOV30CARTB", yas=1e6),
            mk(id="K:KXNFLSPREAD-26NOV30CARTB-TB4", event="K:KXNFLSPREAD-26NOV30CARTB", yas=1e6),
            mk(id="K:KXCPI-26NOV-T0.1", event="K:KXCPI-26NOV", yas=1e6)]
    b = broker(book)
    a = new_account("B1", 10000.0, NOW)
    for m in book:
        b.execute(a, {"inst": m["id"] + ":Y", "side": "buy", "qty": 100000, "limit": 0.42}, "kalshi", 10000.0)
    cost = {t: p["q"] * p["avg"] for t, p in a["pos"].items()}
    game = cost["K:KXNFLTD-26NOV30CARTB-TBX1-2:Y"] + cost.get("K:KXNFLSPREAD-26NOV30CARTB-TB4:Y", 0.0)
    assert game <= 3500.0 + 1e-6
    assert cost["K:KXNFLTD-26NOV30CARTB-TBX1-2:Y"] <= 2000.0 + 1e-6          # the per-market cap still binds first
    assert cost["K:KXCPI-26NOV-T0.1:Y"] > 1900.0                              # an unrelated event is untouched
