"""Ladder grouping: a strike ladder is one subject. Pairing across players is not an arbitrage."""
from helpers import cfg

from arena.strategies.kalshi.ladder_monotone import LadderMonotone
from engine.model import Market, Obj
from engine.sdk import game_key, ladder_key

NOW = 1_800_000_000.0


def mk(tid, title, floor, ya, yb, ev="K:KXNFLRECYDS-26NOV30CARTB"):
    return Market({"id": tid, "desk": "kalshi", "kind": "binary", "title": title, "event": ev, "series": "KXNFLRECYDS",
                   "close": NOW + 86400, "strike": {"type": "greater", "floor": floor, "cap": None},
                   "ya": ya, "yb": yb, "yas": 5000.0, "ybs": 5000.0, "na": round(1 - yb, 2), "nb": round(1 - ya, 2),
                   "nas": 5000.0, "nbs": 5000.0, "fee": ["k", 1.0, 0], "min": 1})


class Ctx:
    def __init__(self, markets):
        self.markets, self.now, self.memory, self.positions = markets, NOW, {}, {}
        self.equity = self.cash = 10000.0
        self.orders, self.logs = [], []
        self._m = {m.id: m for m in markets}

    def get(self, i):
        return self._m.get(i[:-2] if i.endswith((":Y", ":N")) else i)

    def pos(self, i):
        return 0.0

    def fee(self, i, px, q, maker=False):
        from engine.fees import fee
        return fee(cfg(), self.get(i), px, q, maker)

    def buy(self, tok, qty, **kw):
        self.orders.append((tok, qty))

    def sell(self, tok, qty, **kw):
        self.orders.append((tok, -qty))

    def log(self, msg):
        self.logs.append(msg)


def test_ladder_key_separates_players_and_teams():
    a = mk("K:KXNFLRECYDS-26NOV30CARTB-CARJMETCHIE13-10", "John Metchie III: 10+ receiving yards", 9.5, 0.48, 0.47)
    b = mk("K:KXNFLRECYDS-26NOV30CARTB-CARJMETCHIE13-15", "John Metchie III: 15+ receiving yards", 14.5, 0.27, 0.24)
    c = mk("K:KXNFLRECYDS-26NOV30CARTB-TBKGAINWELL1-15", "Kenny Gainwell: 15+ receiving yards", 14.5, 0.55, 0.54)
    assert ladder_key(a) == ladder_key(b) != ladder_key(c)
    t1 = mk("K:KXNFLSPREAD-26NOV30CARTB-TB8", "Tampa Bay wins by over 7.5 points?", 7.5, 0.3, 0.29, ev="K:KXNFLSPREAD-26NOV30CARTB")
    t2 = mk("K:KXNFLSPREAD-26NOV30CARTB-TB4", "Tampa Bay wins by over 3.5 points?", 3.5, 0.5, 0.49, ev="K:KXNFLSPREAD-26NOV30CARTB")
    c1 = mk("K:KXNFLSPREAD-26NOV30CARTB-CAR4", "Carolina wins by over 3.5 points?", 3.5, 0.3, 0.29, ev="K:KXNFLSPREAD-26NOV30CARTB")
    assert ladder_key(t1) == ladder_key(t2) != ladder_key(c1)
    x = mk("K:KXBTCD-26NOV3017-T59999.99", "Bitcoin price on Nov 30? [$59,999.99 or above]", 59999.99, 0.5, 0.49, ev="K:KXBTCD-26NOV3017")
    y = mk("K:KXBTCD-26NOV3017-T60499.99", "Bitcoin price on Nov 30? [$60,499.99 or above]", 60499.99, 0.4, 0.39, ev="K:KXBTCD-26NOV3017")
    assert ladder_key(x) == ladder_key(y)


def test_game_key():
    assert game_key("K:KXNFLTD-26NOV30CARTB") == game_key("K:KXNFLSPREAD-26NOV30CARTB") == "G:26NOV30CARTB"
    assert game_key("K:KXCPI-26NOV") == "K:KXCPI-26NOV"
    assert game_key("K:KXBTCD-26NOV3017") != game_key("K:KXETHD-26NOV3017")
    assert game_key("P:12345") == "P:12345"


def test_no_lock_across_two_players():
    # the live mispair of 2026-11-30: Metchie 10+ YES at 0.48 with Gainwell 15+ NO at 0.46 "costs" 0.94
    ms = [mk("K:KXNFLRECYDS-26NOV30CARTB-CARJMETCHIE13-10", "John Metchie III: 10+ receiving yards", 9.5, 0.48, 0.47),
          mk("K:KXNFLRECYDS-26NOV30CARTB-TBKGAINWELL1-15", "Kenny Gainwell: 15+ receiving yards", 14.5, 0.55, 0.54)]
    ctx = Ctx(ms)
    LadderMonotone().on_tick(ctx)
    assert ctx.orders == []


def test_real_violation_inside_one_ladder_is_taken():
    # same player: 15+ is offered ABOVE what 10+ costs, so YES(10+) + NO(15+) < $1 and pays >= $1
    ms = [mk("K:KXNFLRECYDS-26NOV30CARTB-CARJMETCHIE13-10", "John Metchie III: 10+ receiving yards", 9.5, 0.40, 0.39),
          mk("K:KXNFLRECYDS-26NOV30CARTB-CARJMETCHIE13-15", "John Metchie III: 15+ receiving yards", 14.5, 0.56, 0.55)]
    ctx = Ctx(ms)
    LadderMonotone().on_tick(ctx)
    toks = {t for t, q in ctx.orders if q > 0}
    assert toks == {ms[0].id + ":Y", ms[1].id + ":N"}
