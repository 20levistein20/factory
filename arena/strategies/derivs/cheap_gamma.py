"""Long gamma when BTC/ETH implied volatility is cheap against realised.

Entry: the implied vol we would actually pay (solved from the straddle ASK, so the spread is
included) sits clearly below realised vol on both the 24h half-hour series and, when present, the
14-day daily series. Buy a near-the-money straddle ~1-2 weeks out, then delta-hedge with the perp
whenever net delta drifts past a band: each re-hedge locks in gamma P&L. Exit when implied has
richened back to realised, when theta has eaten a set fraction of the premium, or near expiry.
"""
import math

from engine.sdk import Strategy, realized_vol, bs_price, bs_delta, YEAR_S


def implied_from_price(price, fwd, k, t):
    """Vol that makes a Black-76 straddle worth `price` (bisection; None if out of range)."""
    lo, hi = 0.05, 3.0
    if price <= bs_price(fwd, k, t, lo, "C") + bs_price(fwd, k, t, lo, "P"):
        return lo
    if price >= bs_price(fwd, k, t, hi, "C") + bs_price(fwd, k, t, hi, "P"):
        return None
    for _ in range(40):
        mid = 0.5 * (lo + hi)
        if bs_price(fwd, k, t, mid, "C") + bs_price(fwd, k, t, mid, "P") < price:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


class CheapGamma(Strategy):
    NAME = "Cheap gamma straddles"
    DESK = "derivs"
    THESIS = ("Option sellers anchor implied vol to a calm past, so after realised vol picks up the near-dated "
              "straddle can be bought below realised and delta-hedging harvests the difference. Wrong if hedged "
              "straddles bought at an implied discount to realised lose money net of theta, spread and hedge fees.")
    PARAMS = {"unds": "BTC,ETH", "discount": 0.12, "min_days": 6, "max_days": 16, "target_days": 10,
              "prem_frac": 0.10, "rich_exit": 1.0, "vega_take": 0.20, "theta_cut": 0.40, "exit_days": 3,
              "hedge_band": 0.15, "daily_days": 14}

    def hedge_id(self, ctx, und):
        for iid in ("HL:" + und, "DRB:%s-PERPETUAL" % und):
            x = ctx.get(iid)
            if x is not None and x.bid and x.ask:
                return iid
        return None

    def realised(self, ctx, und):
        """Conservative realised vol: the LOWER of the 24h and 14d estimates that exist."""
        vals = []
        for iid in ("HL:" + und, "DRB:%s-PERPETUAL" % und):
            v = realized_vol(ctx.hist(iid, "mid"))
            if v:
                vals.append(v)
                break
        d = realized_vol(ctx.daily("HL:" + und, self.p.daily_days + 1))
        if d:
            vals.append(d)
        return min(vals) if vals else None

    def on_tick(self, ctx):
        p = self.p
        books = ctx.memory.setdefault("books", {})
        for und in [u.strip() for u in str(p.unds).split(",") if u.strip()]:
            if und in books:
                self.manage(ctx, und, books)
            else:
                self.enter(ctx, und, books)

    def enter(self, ctx, und, books):
        p = self.p
        rv = self.realised(ctx, und)
        if not rv or ctx.equity <= 0:
            return
        chain = [o for o in ctx.options if o.und == und and o.ask and o.bid and o.iv and o.u and o.k
                 and o.exp and p.min_days <= (o.days_left(ctx.now) or 0) <= p.max_days]
        if not chain:
            return
        exp = min({o.exp for o in chain}, key=lambda e: abs((e - ctx.now) / 86400.0 - p.target_days))
        legs = [o for o in chain if o.exp == exp]
        fwd = legs[0].u
        calls = {o.k: o for o in legs if o.cp == "C"}
        puts = {o.k: o for o in legs if o.cp == "P"}
        ks = sorted(set(calls) & set(puts), key=lambda k: abs(k - fwd))
        if not ks:
            return
        k = ks[0]
        c, pt = calls[k], puts[k]
        t = (exp - ctx.now) / YEAR_S
        cost = c.ask + pt.ask
        iv_pay = implied_from_price(cost, fwd, k, t)
        if iv_pay is None or iv_pay > rv * (1 - p.discount):
            return
        step = c.min or (0.1 if und == "BTC" else 1.0)
        # Premium budget per underlying; two underlyings together stay under the 25% long-premium cap.
        qty = math.floor(p.prem_frac * ctx.equity / cost / step + 1e-9) * step
        if qty < step:
            return
        ctx.buy(c.id, qty, limit=c.ask, tag="straddle C")
        ctx.buy(pt.id, qty, limit=pt.ask, tag="straddle P")
        books[und] = {"c": c.id, "p": pt.id, "iv0": iv_pay, "t0": t, "prem": cost}
        ctx.log(f"{und} buy {qty} {int(k)} straddle iv {iv_pay:.0%} < rv {rv:.0%}")

    def manage(self, ctx, und, books):
        p = self.p
        b = books[und]
        c, pt = ctx.get(b["c"]), ctx.get(b["p"])
        qc, qp = ctx.pos(b["c"]), ctx.pos(b["p"])
        hid = self.hedge_id(ctx, und)
        if qc <= 0 and qp <= 0:                       # nothing filled or fully closed: flatten hedge, reset
            for iid in ("HL:" + und, "DRB:%s-PERPETUAL" % und):
                ctx.close(iid, tag="unwind hedge")
            if abs(ctx.pos("HL:" + und)) + abs(ctx.pos("DRB:%s-PERPETUAL" % und)) <= 1e-9:
                del books[und]
            return
        o = c or pt
        if o is None or not o.exp or not o.u:
            return
        t = max((o.exp - ctx.now) / YEAR_S, 1e-6)
        ivs = [x.iv for x in (c, pt) if x is not None and x.iv]
        iv_now = sum(ivs) / len(ivs) if ivs else b["iv0"]
        rv = self.realised(ctx, und)
        # ATM straddle value scales with sqrt(T): this is the share of premium theta has consumed.
        theta_used = 1.0 - math.sqrt(t / b["t0"]) if b["t0"] > 0 else 1.0
        why = None
        if rv and iv_now >= rv * p.rich_exit:
            why = "implied richened"
        elif iv_now >= b["iv0"] * (1 + p.vega_take):
            why = "vega take"
        elif theta_used >= p.theta_cut:
            why = "theta cut"
        elif t * 365 <= p.exit_days:
            why = "near expiry"
        if why:
            for x, q in ((c, qc), (pt, qp)):
                if x is not None and q > 0 and x.bid:
                    ctx.sell(x.id, q, limit=x.bid, tag=why)
            for iid in ("HL:" + und, "DRB:%s-PERPETUAL" % und):
                ctx.close(iid, tag=why)
            ctx.log(f"{und} exit: {why}")
            return
        # Delta hedge: net option delta plus perp holdings on both venues, re-hedged outside a band
        # measured in units of the straddle size so small wiggles do not pay fees.
        if hid is None:
            return
        delta = 0.0
        for x, q in ((c, qc), (pt, qp)):
            if x is not None and q > 0 and x.k:
                delta += q * bs_delta(x.u or o.u, x.k, t, x.iv or iv_now, x.cp)
        hedge = ctx.pos("HL:" + und) + ctx.pos("DRB:%s-PERPETUAL" % und)
        net = delta + hedge
        size = max(qc, qp)
        if abs(net) > p.hedge_band * size:
            ctx.target(hid, ctx.pos(hid) - net, tag="delta hedge")
