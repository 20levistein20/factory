"""Synthetic market world in the normalised schema. Used ONLY for tests and for the admission smoke
test of new strategies (does it run, trade, respect limits) before real recorded snapshots exist.
It is not a backtest: prices are random walks with mild, deliberately planted inefficiencies
(favourite-longshot bias, quote noise, a volatility risk premium, persistent funding).
Never publish sim results as performance.
"""
from __future__ import annotations

import math
import random
from datetime import datetime, timezone

from .sdk import bs_price, prob_above
from .util import norm_cdf

YEAR = 365 * 86400.0
COINS = {"BTC": (95000.0, 0.55), "ETH": (3400.0, 0.70), "SOL": (180.0, 0.90), "XRP": (2.2, 0.95), "DOGE": (0.31, 1.1),
         "AVAX": (38.0, 1.0), "LINK": (19.0, 0.95), "HYPE": (27.0, 1.2), "SUI": (3.9, 1.1), "ARB": (0.8, 1.1),
         "BNB": (690.0, 0.6), "ADA": (0.9, 1.0), "LTC": (110.0, 0.8), "APT": (11.0, 1.1), "TON": (5.5, 0.9)}
TOPICS = [("economics", "Will the Fed cut rates at the {m} meeting?"), ("politics", "Will the {m} budget bill pass the Senate?"),
          ("sports", "Will the {m} home team win on Sunday?"), ("weather", "Will the high in {m} exceed 60F tomorrow?"),
          ("culture", "Will {m} top the box office this weekend?"), ("geopolitics", "Will a ceasefire be announced in {m}?"),
          ("tech", "Will {m} release a new model this month?"), ("finance", "Will the S&P close above {m} on Friday?")]
NAMES = ["Alpha", "Bravo", "Cedar", "Delta", "Ember", "Fjord", "Gale", "Harbor", "Iris", "Juno", "Kite", "Lumen", "Mesa", "Nova"]


class SimWorld:
    def __init__(self, seed=7, start_ts=None, tick_min=30):
        self.r = random.Random(seed)
        self.now = float(start_ts or datetime(2026, 12, 1, 0, 7, tzinfo=timezone.utc).timestamp())
        self.dt = tick_min * 60.0
        self.spot = {k: v[0] for k, v in COINS.items()}
        self.vol = {k: v[1] for k, v in COINS.items()}
        self.fund = {k: self.r.gauss(0.00001, 0.00002) for k in COINS}
        self.prem = {k: 0.0 for k in COINS}
        self.mkts = {}        # id -> sim state
        self.seq = 0
        self.resolved = {}
        self.dlv = {"BTC": {}, "ETH": {}}
        for _ in range(70):
            self._spawn_generic("kalshi")
            self._spawn_generic("polymarket")
        for venue in ("kalshi", "polymarket"):
            for und in ("BTC", "ETH"):
                for days in (1, 2, 4, 7):
                    self._spawn_ladder(venue, und, days)
            for _ in range(6):
                self._spawn_buckets(venue)

    def backfill(self, days=120):
        """Synthetic daily closes for every perp, ending at today's spot (stands in for the live HL back-fill)."""
        r = random.Random(self.r.random())
        day0 = math.floor(self.now / 86400) * 86400
        out = {}
        for c, s in self.spot.items():
            px, rows = s, []
            for d in range(1, days + 1):
                rows.append([int(day0 - d * 86400), px])
                px *= math.exp(-self.vol[c] / math.sqrt(365.0) * r.gauss(0, 1))
            out["HL:" + c] = rows[::-1]
        return out

    # ------------------------------------------------------------- generation
    def _id(self, venue):
        self.seq += 1
        return ("K:SIM-%05d" if venue == "kalshi" else "P:9%05d") % self.seq

    def _spawn_generic(self, venue, twin=None):
        r = self.r
        cat, tmpl = r.choice(TOPICS)
        life = r.choice([0.5, 1, 2, 3, 5, 8, 14, 21]) * 86400.0
        p0 = min(0.97, max(0.03, r.betavariate(1.2, 1.2)))
        sig = r.uniform(0.6, 1.6)
        x0 = sig * math.sqrt(life / YEAR) * _ppf(p0)
        mid = self._id(venue)
        self.mkts[mid] = {"venue": venue, "type": "generic", "cat": cat, "title": tmpl.format(m=r.choice(NAMES)) + f" #{self.seq}",
                          "close": self.now + life, "x": x0, "sig": sig, "event": mid.replace(":", "E:") if venue == "kalshi" else "PE:" + mid[2:],
                          "bias": r.gauss(0, 0.015), "vol": 0.0, "v24": r.uniform(200, 60000), "sp": r.choice([0.01, 0.01, 0.02, 0.03, 0.05, 0.08]),
                          "last": None}

    def _spawn_ladder(self, venue, und, days):
        s = self.spot[und]
        close = (math.floor(self.now / 86400) + days) * 86400 + 22 * 3600
        step = 1000.0 if und == "BTC" else 50.0
        base = round(s / step) * step
        ev = ("KE:%s-%d" if venue == "kalshi" else "PE:%s-%d") % (und, int(close))
        if any(m.get("event") == ev for m in self.mkts.values()):
            return
        for i in range(-4, 5):
            k = base + i * step * (2 if days > 3 else 1)
            mid = self._id(venue)
            d = datetime.fromtimestamp(close, timezone.utc).strftime("%b %d")
            self.mkts[mid] = {"venue": venue, "type": "thresh", "cat": "crypto", "und": und, "k": k, "close": close, "event": ev,
                              "title": f"{'Bitcoin' if und == 'BTC' else 'Ethereum'} above ${k:,.0f} on {d}?", "bias": self.r.gauss(0, 0.012),
                              "vol": 0.0, "v24": self.r.uniform(500, 80000), "sp": self.r.choice([0.01, 0.02, 0.03]), "last": None}

    def _spawn_buckets(self, venue):
        r = self.r
        n = r.choice([3, 4, 5])
        life = r.choice([2, 4, 7, 12]) * 86400.0
        w = [r.random() + 0.2 for _ in range(n)]
        tot = sum(w)
        winner = r.choices(range(n), weights=w)[0]
        self.seq += 1
        ev = ("KE:B%d" if venue == "kalshi" else "PE:B%d") % self.seq
        nm = r.choice(NAMES)
        for i in range(n):
            mid = self._id(venue)
            self.mkts[mid] = {"venue": venue, "type": "bucket", "cat": r.choice(["politics", "culture", "sports"]), "event": ev,
                              "title": f"Who wins the {nm} race? [option {i + 1} of {n}]", "close": self.now + life, "p": w[i] / tot,
                              "win": 1.0 if i == winner else 0.0, "bias": r.gauss(0.006, 0.012), "vol": 0.0, "v24": r.uniform(300, 30000),
                              "sp": r.choice([0.01, 0.02, 0.04]), "last": None, "neg": 1, "life": life, "t0": self.now}

    # ------------------------------------------------------------------ step
    def _true_p(self, m):
        tl = max(m["close"] - self.now, 0.0)
        if m["type"] == "generic":
            if tl <= 0:
                return 1.0 if m["x"] > 0 else 0.0
            return norm_cdf(m["x"] / (m["sig"] * math.sqrt(tl / YEAR)))
        if m["type"] == "thresh":
            return prob_above(self.spot[m["und"]], m["k"], tl / YEAR, self.vol[m["und"]])
        frac = min(1.0, max(0.0, (self.now - m["t0"]) / m["life"])) ** 3
        return m["p"] * (1 - frac) + m["win"] * frac

    def step(self):
        r = self.r
        self.now += self.dt
        dty = self.dt / YEAR
        mkt = r.gauss(0, 1)
        for c in self.spot:
            z = 0.6 * mkt + 0.8 * r.gauss(0, 1)
            self.spot[c] *= math.exp(-0.5 * self.vol[c] ** 2 * dty + self.vol[c] * math.sqrt(dty) * z)
            self.fund[c] = 0.97 * self.fund[c] + 0.03 * 0.00001 + r.gauss(0, 0.000006)
            self.prem[c] = 0.8 * self.prem[c] + r.gauss(0, 0.0003)
        for mid, m in list(self.mkts.items()):
            if m["type"] == "generic":
                m["x"] += m["sig"] * math.sqrt(dty) * r.gauss(0, 1)
            if self.now >= m["close"]:
                if m["type"] == "generic":
                    pay = 1.0 if m["x"] > 0 else 0.0
                elif m["type"] == "thresh":
                    pay = 1.0 if self.spot[m["und"]] > m["k"] else 0.0
                else:
                    pay = m["win"]
                self.resolved[mid] = (pay, self.now)
                del self.mkts[mid]
                if m["type"] == "generic":
                    self._spawn_generic(m["venue"])
        if int(self.now // 86400) != int((self.now - self.dt) // 86400):      # once a day, whatever the step
            for venue in ("kalshi", "polymarket"):
                for und in ("BTC", "ETH"):
                    for days in (1, 2, 4, 7):
                        self._spawn_ladder(venue, und, days)
                self._spawn_buckets(venue)
        return self.snapshot()

    # -------------------------------------------------------------- snapshot
    def _binary(self, mid, m):
        r = self.r
        p = self._true_p(m)
        q = p + 0.03 * (0.5 - p) + m["bias"] + r.gauss(0, 0.008)       # longshots a little rich, plus noise
        q = min(0.985, max(0.015, q))
        half = m["sp"] / 2.0
        yb, ya = round(max(0.01, q - half), 2), round(min(0.99, q + half), 2)
        if ya <= yb:
            ya = min(0.99, yb + 0.01)
        traded = r.random() < 0.5
        if traded:
            m["vol"] += r.uniform(5, 400)
            m["last"] = r.choice([yb, ya])
        sz_b, sz_a = round(r.uniform(40, 2500)), round(r.uniform(40, 2500))
        venue = m["venue"]
        out = {"id": mid, "desk": venue, "kind": "binary", "title": m["title"], "event": m["event"], "series": m["event"],
               "cat": m["cat"], "close": m["close"], "status": "active", "yb": yb, "ya": ya, "ybs": sz_b, "yas": sz_a,
               "nb": round(1 - ya, 2), "na": round(1 - yb, 2), "nbs": sz_a, "nas": sz_b, "last": m["last"],
               "vol": round(m["vol"], 2), "vol24": round(m["v24"], 2), "oi": round(m["v24"] * 2),
               "fee": ["k", 1.0, 0] if venue == "kalshi" else ["p", {"crypto": 0.07, "geopolitics": 0.0, "politics": 0.04, "finance": 0.04, "tech": 0.04}.get(m["cat"], 0.05), 1.0],
               "tick": 0.01, "min": 1 if venue == "kalshi" else 5}
        if venue == "polymarket":
            out["liq"] = round(m["v24"] * 0.5)
            out["lv"] = {"yb": [[yb, sz_b], [round(yb - 0.01, 2), sz_b * 2]] if yb > 0.02 else [[yb, sz_b]],
                         "ya": [[ya, sz_a], [round(ya + 0.01, 2), sz_a * 2]] if ya < 0.98 else [[ya, sz_a]]}
            if m.get("neg"):
                out["neg"] = 1
        if m["type"] == "thresh":
            out["und"] = m["und"]
            out["strike"] = {"type": "greater", "floor": m["k"], "cap": None}
        return out

    def _derivs(self):
        r = self.r
        insts, index = [], {}
        for c, s in self.spot.items():
            index[c] = s
            mark = s * (1 + self.prem[c])
            hs = 0.0003 if c in ("BTC", "ETH") else 0.0008
            insts.append({"id": "HL:" + c, "desk": "derivs", "kind": "perp", "venue": "hl", "und": c, "title": f"{c} perp (Hyperliquid)",
                          "bid": mark * (1 - hs), "ask": mark * (1 + hs), "mark": mark, "index": s, "fund": self.fund[c],
                          "oi": 1e6 / s * r.uniform(5, 50), "vol24": r.uniform(3e6, 9e8), "prev": s * (1 + r.gauss(0, 0.02)),
                          "maxlev": 20, "bid_sz": 6000 / mark, "ask_sz": 6000 / mark})
        day0 = math.floor(self.now / 86400) * 86400 + 8 * 3600
        for und in ("BTC", "ETH"):
            s = self.spot[und]
            insts.append({"id": f"DRB:{und}-PERPETUAL", "desk": "derivs", "kind": "perp", "venue": "drb", "und": und,
                          "title": f"{und} perp (Deribit)", "bid": s * 0.9998, "ask": s * 1.0002, "mark": s, "index": s,
                          "fund": self.fund[und] * 0.8, "oi": 5e8, "vol24": 6e8})
            step = 2000.0 if und == "BTC" else 100.0
            for dd in (1, 2, 3, 7, 14, 28):
                exp = day0 + dd * 86400
                if exp <= self.now:
                    continue
                t = (exp - self.now) / YEAR
                code = datetime.fromtimestamp(exp, timezone.utc).strftime("%d%b%y").upper().lstrip("0")
                base = round(s / step) * step
                for i in range(-6, 7):
                    k = base + i * step
                    iv = self.vol[und] * 1.12 + 0.25 * (math.log(k / s)) ** 2 - 0.08 * math.log(k / s)
                    for cp in ("C", "P"):
                        px = bs_price(s, k, t, iv, cp)
                        if px < s * 0.0002:
                            continue
                        insts.append({"id": f"DRB:{und}-{code}-{int(k)}-{cp}", "desk": "derivs", "kind": "option", "venue": "drb",
                                      "und": und, "title": f"{und} {code} {int(k)} {'call' if cp == 'C' else 'put'} (Deribit)",
                                      "bid": px * 0.96, "ask": px * 1.04, "mark": px, "index": s, "exp": exp, "k": k, "cp": cp,
                                      "iv": iv, "u": s, "oi": r.uniform(10, 900), "vol24": r.uniform(1e4, 5e6), "mult": 1.0,
                                      "min": 0.1 if und == "BTC" else 1.0})
            dstr = datetime.fromtimestamp(self.now, timezone.utc).strftime("%Y-%m-%d")
            if self.now >= day0 and dstr not in self.dlv[und]:
                self.dlv[und][dstr] = s
        return {"ok": True, "insts": insts, "index": index, "dlv": {k: dict(v) for k, v in self.dlv.items()}, "kxp": [],
                "venues": {"hl": {"ok": True}, "drb": {"ok": True}}}

    def snapshot(self):
        desks = {"kalshi": {"ok": True, "markets": [], "resolved": {}}, "polymarket": {"ok": True, "markets": [], "resolved": {}}}
        for mid, m in self.mkts.items():
            desks[m["venue"]]["markets"].append(self._binary(mid, m))
        self.resolved = {k: v for k, v in self.resolved.items() if self.now - v[1] < 2 * 86400}
        for mid, (pay, _) in self.resolved.items():
            desks["kalshi" if mid.startswith("K:") else "polymarket"]["resolved"][mid] = pay
        desks["derivs"] = self._derivs()
        return {"ts": self.now, "desks": desks}


def _ppf(p):
    from .util import norm_ppf
    return norm_ppf(p)
