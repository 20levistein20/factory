"""Strategy SDK. Everything a bot may use lives here. See STRATEGY_GUIDE.md.

A strategy is a class with on_tick(ctx). It is stateless between ticks except for
ctx.memory (a small JSON dict the engine persists for it). It may READ every desk
(ctx.ref) but can only TRADE instruments on its own desk.
"""
from __future__ import annotations

import math
import re

from .fees import fee as _fee
from .model import Obj, split_token
from .util import clamp, norm_cdf, norm_ppf  # noqa: F401  (re-exported for strategies)

YEAR_S = 365.0 * 86400.0


class Strategy:
    """Base class for every quant bot.

    Class attributes (all required on subclasses):
      NAME    short codename shown on the tracker
      DESK    'kalshi' | 'polymarket' | 'derivs'
      THESIS  one or two sentences: why this should make money and what would prove it wrong
      PARAMS  dict of default parameters; roster.json may override per bot
    """

    NAME = ""
    DESK = ""
    THESIS = ""
    PARAMS: dict = {}
    CADENCE = "slow"       # "slow": on_tick every 30 minutes. "fast": also on every 2-minute fast tick.

    def __init__(self, params=None):
        merged = dict(self.PARAMS)
        merged.update(params or {})
        self.p = Obj(merged)

    def on_tick(self, ctx):  # pragma: no cover - interface
        raise NotImplementedError


class History:
    """Rolling per-instrument history built from the last N recorded snapshots (plus this tick)."""

    def __init__(self, frames):
        self.frames = frames          # list of (ts, {id: instrument dict}) oldest -> newest
        self._cache = {}

    def series(self, inst_id, field="mid", n=None):
        key = (inst_id, field)
        out = self._cache.get(key)
        if out is None:
            out = []
            for ts, book in self.frames:
                d = book.get(inst_id)
                if d is None:
                    continue
                if field == "mid":
                    if d.get("kind") == "binary":
                        b, a = d.get("yb"), d.get("ya")
                    else:
                        b, a = d.get("bid"), d.get("ask")
                    v = (b + a) / 2.0 if (b is not None and a is not None) else (d.get("last") if d.get("kind") == "binary" else d.get("mark"))
                else:
                    v = d.get(field)
                if v is not None:
                    out.append((ts, v))
            self._cache[key] = out
        return out[-n:] if n else out


class Context:
    """What a strategy sees and can do on one tick."""

    def __init__(self, *, now, tick, desk, cfg, acct, equity, broker, view, history, daily, forecast=None):
        self.now = now
        self.tick = tick
        self.desk = desk
        self.cfg = cfg
        self._acct = acct
        self._broker = broker
        self._view = view
        self._history = history
        self._daily = daily
        self.equity = equity
        self.forecast = forecast
        self.memory = acct["mem"]
        self.orders = []
        self._logs = []
        # market data ----------------------------------------------------------
        self.markets = view["desks"].get(desk, []) if desk != "derivs" else []
        self.perps = view["perps"]
        self.options = view["options"]
        self.futures = view["futures"]
        self.index = view["index"]
        self.ref = Obj(kalshi=view["desks"].get("kalshi", []), polymarket=view["desks"].get("polymarket", []),
                       perps=view["perps"], options=view["options"], futures=view["futures"],
                       index=view["index"], kxp=view.get("kxp", []), ok=view.get("ok", {}))

    # ---- lookups
    def get(self, inst_id):
        """Instrument by id (a token id like 'K:X:Y' resolves to its market)."""
        return self._view["by_id"].get(split_token(inst_id)[0])

    @property
    def cash(self):
        """Cash free to spend (resting buy orders already reserved)."""
        return self._acct["cash"] - self._broker.reserved_cash(self._acct)

    @property
    def positions(self):
        """{token_or_instrument_id: Obj(q, avg, kind, mk, open, m, ev, ...)}"""
        return {k: Obj(v) for k, v in self._acct["pos"].items()}

    def pos(self, inst_id):
        """Signed quantity held (0.0 if none)."""
        p = self._acct["pos"].get(inst_id)
        return p["q"] if p else 0.0

    @property
    def resting(self):
        return [Obj(o) for o in self._acct["orders"]]

    # ---- history
    def hist(self, inst_id, field="mid", n=None):
        """[(ts, value)] over the recent ticks, oldest first, including this tick.
        Binary fields: mid, yb, ya, last, vol, vol24. Derivative fields: mid, mark, bid, ask, fund, iv, oi."""
        return self._history.series(split_token(inst_id)[0], field, n)

    def daily(self, inst_id, n=None):
        """[(ts, close)] daily closes, oldest first (HL perps are back-filled ~120 days)."""
        s = self._daily.get(split_token(inst_id)[0], [])
        return s[-n:] if n else s

    # ---- trading
    def buy(self, inst_id, qty, limit=None, tif="ioc", ttl=None, tag=""):
        """Buy qty. Binary: inst_id is a token ('<market id>:Y' or ':N'). limit=None takes the ask.
        tif='gtc' with a limit rests the unfilled part as a maker order for ttl ticks."""
        self.orders.append({"inst": inst_id, "side": "buy", "qty": qty, "limit": limit, "tif": tif, "ttl": ttl, "tag": tag})

    def sell(self, inst_id, qty, limit=None, tif="ioc", ttl=None, tag=""):
        """Sell qty. Binary tokens can only be sold if held; derivatives may go short."""
        self.orders.append({"inst": inst_id, "side": "sell", "qty": qty, "limit": limit, "tif": tif, "ttl": ttl, "tag": tag})

    def close(self, inst_id, tag="close"):
        q = self.pos(inst_id)
        if q > 0:
            self.sell(inst_id, q, tag=tag)
        elif q < 0:
            self.buy(inst_id, -q, tag=tag)

    def target(self, inst_id, qty, tol=0.0, tag=""):
        """Derivatives: trade to a signed target position. Skips changes smaller than tol (fraction)."""
        cur = self.pos(inst_id)
        d = qty - cur
        if abs(d) <= 1e-9 or (tol and abs(d) <= tol * max(abs(qty), abs(cur))):
            return
        (self.buy if d > 0 else self.sell)(inst_id, abs(d), tag=tag)

    def cancel(self, order_id):
        self._acct["orders"] = [o for o in self._acct["orders"] if o["id"] != order_id]

    def cancel_all(self, inst_id=None):
        self._acct["orders"] = [o for o in self._acct["orders"] if inst_id is not None and o["inst"] != inst_id]

    # ---- utilities
    def fee(self, inst_id, px, qty, maker=False):
        inst = self.get(inst_id)
        return _fee(self.cfg, inst, px, qty, maker) if inst is not None else 0.0

    def log(self, msg):
        if len(self._logs) < 6:
            self._logs.append(str(msg)[:160])


# --------------------------------------------------------------------------- maths
def mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else 0.0


def stdev(xs):
    xs = list(xs)
    n = len(xs)
    if n < 2:
        return 0.0
    m = sum(xs) / n
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))


def zscore(x, xs):
    s = stdev(xs)
    return 0.0 if s <= 0 else (x - mean(xs)) / s


def ema(xs, span):
    xs = list(xs)
    if not xs:
        return None
    a = 2.0 / (span + 1.0)
    e = xs[0]
    for x in xs[1:]:
        e = a * x + (1 - a) * e
    return e


def returns(series):
    """Simple returns from [(ts, px)]."""
    out = []
    for (_, a), (_, b) in zip(series, series[1:]):
        if a and a > 0 and b is not None:
            out.append(b / a - 1.0)
    return out


def realized_vol(series):
    """Annualised volatility from an irregular [(ts, px)] series (log returns, time-scaled). None if too short."""
    acc = 0.0
    span = 0.0
    n = 0
    for (t0, a), (t1, b) in zip(series, series[1:]):
        if a and b and a > 0 and b > 0 and t1 > t0:
            acc += math.log(b / a) ** 2
            span += t1 - t0
            n += 1
    if n < 3 or span <= 0:
        return None
    return math.sqrt(acc / span * YEAR_S)


def kelly_binary(p, cost):
    """Kelly fraction of bankroll for a contract costing `cost` (price + fee per contract) that pays 1
    with probability p. Negative means no bet."""
    if cost <= 0 or cost >= 1:
        return 0.0
    return (p - cost) / (1.0 - cost)


def prob_above(spot, strike, t_years, vol):
    """P(S_T > K) for a driftless lognormal: N(d2)."""
    if spot <= 0 or strike <= 0:
        return None
    if t_years <= 0 or vol <= 0:
        return 1.0 if spot > strike else 0.0
    sd = vol * math.sqrt(t_years)
    return norm_cdf((math.log(spot / strike) - 0.5 * sd * sd) / sd)


def prob_touch(spot, barrier, t_years, vol):
    """Probability a driftless lognormal touches `barrier` before T (reflection principle, approx)."""
    if spot <= 0 or barrier <= 0:
        return None
    if spot == barrier:
        return 1.0
    if t_years <= 0 or vol <= 0:
        return 0.0
    sd = vol * math.sqrt(t_years)
    return clamp(2.0 * norm_cdf(-abs(math.log(barrier / spot)) / sd), 0.0, 1.0)


def bs_price(forward, strike, t_years, vol, cp="C"):
    """Undiscounted Black-76 price in the same units as forward."""
    if t_years <= 0 or vol <= 0:
        return max(0.0, forward - strike) if cp == "C" else max(0.0, strike - forward)
    sd = vol * math.sqrt(t_years)
    d1 = (math.log(forward / strike) + 0.5 * sd * sd) / sd
    d2 = d1 - sd
    if cp == "C":
        return forward * norm_cdf(d1) - strike * norm_cdf(d2)
    return strike * norm_cdf(-d2) - forward * norm_cdf(-d1)


def bs_delta(forward, strike, t_years, vol, cp="C"):
    if t_years <= 0 or vol <= 0:
        itm = forward > strike
        return (1.0 if itm else 0.0) if cp == "C" else (-1.0 if not itm else 0.0)
    sd = vol * math.sqrt(t_years)
    d1 = (math.log(forward / strike) + 0.5 * sd * sd) / sd
    return norm_cdf(d1) if cp == "C" else norm_cdf(d1) - 1.0


def chain_prob_above(options, und, strike, expiry_ts, now):
    """Risk-neutral P(S_T > strike) at expiry_ts implied by an option chain (list of Deriv options).

    Picks the two listed expiries bracketing expiry_ts, interpolates total variance in time and
    implied vol across strikes, and applies the skew correction to N(d2). Returns None when the
    chain cannot support the estimate (wrong underlying, no expiries, target too far out).
    """
    by_exp = {}
    for o in options:
        if o.get("und") != und or o.get("iv") is None or o.get("exp") is None or o.get("k") is None:
            continue
        if o["exp"] <= now:
            continue
        by_exp.setdefault(o["exp"], []).append(o)
    if not by_exp or expiry_ts <= now:
        return None
    exps = sorted(by_exp)
    lo = [e for e in exps if e <= expiry_ts]
    hi = [e for e in exps if e >= expiry_ts]
    e0 = lo[-1] if lo else hi[0]
    e1 = hi[0] if hi else lo[-1]
    if expiry_ts > exps[-1] + 14 * 86400:
        return None

    def smile(e):
        pts = {}
        for o in by_exp[e]:
            pts.setdefault(o["k"], []).append(o["iv"])
        ks = sorted(pts)
        ivs = [sum(pts[k]) / len(pts[k]) for k in ks]
        fwd = next((o.get("u") for o in by_exp[e] if o.get("u")), None)
        return ks, ivs, fwd

    def iv_at(e, k):
        ks, ivs, fwd = smile(e)
        if not ks:
            return None, None, None
        if k <= ks[0]:
            i0, i1 = 0, min(1, len(ks) - 1)
        elif k >= ks[-1]:
            i0, i1 = max(0, len(ks) - 2), len(ks) - 1
        else:
            i1 = next(i for i, kk in enumerate(ks) if kk >= k)
            i0 = max(0, i1 - 1)
        if i0 == i1 or ks[i1] == ks[i0]:
            return ivs[i0], 0.0, fwd
        slope = (ivs[i1] - ivs[i0]) / (ks[i1] - ks[i0])
        iv = ivs[i0] + slope * (clamp(k, ks[0], ks[-1]) - ks[i0])
        return iv, slope, fwd

    iv0, sl0, f0 = iv_at(e0, strike)
    iv1, sl1, f1 = iv_at(e1, strike)
    if iv0 is None or iv1 is None:
        return None
    t = (expiry_ts - now) / YEAR_S
    t0 = max((e0 - now) / YEAR_S, 1e-6)
    t1 = max((e1 - now) / YEAR_S, 1e-6)
    if e0 == e1:
        iv, slope, fwd = iv0, sl0, f0
    else:
        w = clamp((t - t0) / (t1 - t0), 0.0, 1.0)
        var = (iv0 * iv0 * t0) * (1 - w) + (iv1 * iv1 * t1) * w
        iv = math.sqrt(max(var, 1e-12) / max(t, 1e-6))
        slope = sl0 * (1 - w) + sl1 * w
        fwd = (f0 or f1) if w < 0.5 else (f1 or f0)
    if not fwd or iv <= 0:
        return None
    sd = iv * math.sqrt(max(t, 1e-9))
    d1 = (math.log(fwd / strike) + 0.5 * sd * sd) / sd
    d2 = d1 - sd
    pdf = math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi)
    vega = fwd * math.sqrt(max(t, 1e-9)) * pdf
    return clamp(norm_cdf(d2) - vega * slope, 0.0, 1.0)


def strike_prob(m, p_above_fn):
    """Fair YES probability of a binary market with a numeric strike, given p_above_fn(K) -> P(S_T > K).
    Handles strike types greater / less / between. Returns None if the market has no usable strike."""
    s = m.get("strike") or {}
    typ, lo, hi = s.get("type"), s.get("floor"), s.get("cap")
    try:
        if typ in ("greater", "greater_or_equal") and lo is not None:
            return p_above_fn(lo)
        if typ in ("less", "less_or_equal") and hi is not None:
            pa = p_above_fn(hi)
            return None if pa is None else 1.0 - pa
        if typ == "between" and lo is not None and hi is not None:
            a, b = p_above_fn(lo), p_above_fn(hi)
            return None if a is None or b is None else max(0.0, a - b)
    except (ValueError, ZeroDivisionError):
        return None
    return None


_WORD = re.compile(r"[a-z0-9]+")


def tokens(text):
    """Lower-cased word set, for fuzzy title matching across venues."""
    return set(_WORD.findall((text or "").lower()))


def jaccard(a, b):
    a, b = tokens(a) if isinstance(a, str) else a, tokens(b) if isinstance(b, str) else b
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


_NUM = re.compile(r"-?\d[\d.,]*")
_GAME = re.compile(r"^\d{2}[A-Z]{3}\d{2}(?:\d{4})?[A-Z]{3,}")


def ladder_key(m):
    """What one strike ladder shares: (event, subject, title shape, close). Two markets belong to the
    same ladder only if this key is equal. A Kalshi event often holds MANY ladders (one per player
    in a props event, one per team in a spread event), so grouping by event alone pairs unrelated
    outcomes. Subject comes from the ticker: K:SERIES-GAME-PLAYER-25 -> 'PLAYER', ...-TB8 -> 'TB'.
    The title with its numbers blanked is a second, independent check."""
    mid = str(m.id or "")
    body = mid.split(":", 1)[-1]
    parts = body.split("-")
    last = parts[-1] if parts else ""
    if len(parts) >= 3 and _NUM.fullmatch(last):
        subject = "-".join(parts[2:-1]) or "#"
    elif len(parts) >= 3:
        subject = re.sub(r"[\d.]+$", "", last) or "#"
    else:
        subject = "#"
    shape = _NUM.sub("#", (m.title or "").lower()).strip()
    return (m.event, subject, shape, m.close)


def game_key(event_id):
    """The game a Kalshi event belongs to, or the event itself. Kalshi lists a game's props, spread,
    totals and moneyline as separate events that share the game code (K:KXNFLTD-26NOV30CARTB and
    K:KXNFLSPREAD-26NOV30CARTB -> 'G:26NOV30CARTB'); they all ride on one game, so risk is counted
    together. Date-only codes (K:KXCPI-26NOV, K:KXBTCD-26NOV3017) are not games and stay separate."""
    ev = str(event_id or "")
    parts = ev.split(":", 1)[-1].split("-")
    if ev.startswith("K:") and len(parts) >= 2 and _GAME.match(parts[1]):
        return "G:" + parts[1]
    return ev
