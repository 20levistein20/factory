"""Low-volatility anomaly on Hyperliquid perps.

Rank liquid perps by realised daily volatility. Long the calmest few, short the wildest few.
Each leg is sized to the same daily risk (dollars = risk / vol), so the long side holds more
dollars than the short side. Rebalanced every ~3 days; volatility falls back to ctx.hist on day one.
"""
from engine.sdk import Strategy, stdev, returns

DAY = 86400


class LowVolAnomaly(Strategy):
    NAME = "Low-vol minus high-vol"
    DESK = "derivs"
    THESIS = ("Lottery-seeking demand overpays for high-volatility altcoin perps, so calm coins earn more per "
              "unit of risk; equal-risk long-low/short-high harvests it. "
              "Wrong if the high-vol basket outperforms the low-vol basket on a risk-adjusted basis over weeks.")
    PARAMS = {"n_side": 5, "leg_risk": 0.003, "min_vol24": 1e7, "vol_days": 30, "min_days": 14,
              "max_gross": 1.8, "max_leg": 0.3, "rebalance_h": 70, "tol": 0.3, "dd_stop": 0.12,
              "pause_days": 2}

    def vol_of(self, ctx, x):
        """Daily-return stdev from daily closes; else scaled from the ~24h of half-hour ticks."""
        px = [c for _, c in ctx.daily(x.id, self.p.vol_days + 1) if c]
        if len(px) > self.p.min_days:
            return stdev(returns([(0, c) for c in px]))
        h = [v for _, v in ctx.hist(x.id, "mid") if v]
        if len(h) >= 24:
            return stdev(returns([(0, c) for c in h])) * 48 ** 0.5
        return None

    def on_tick(self, ctx):
        p, mem = self.p, ctx.memory
        peak = max(mem.get("peak", 0.0), ctx.equity)
        mem["peak"] = peak
        if ctx.now < mem.get("pause_until", 0):
            return
        if peak > 0 and ctx.equity < peak * (1 - p.dd_stop):
            for iid, pos in ctx.positions.items():
                if pos.kind == "perp":
                    ctx.close(iid, tag="dd stop")
            mem["pause_until"] = ctx.now + p.pause_days * DAY
            mem["peak"] = ctx.equity
            return
        if ctx.now - mem.get("last", 0) < p.rebalance_h * 3600:
            return
        rows = []
        for x in ctx.perps:
            if x.venue != "hl" or not x.mark or (x.vol24 or 0) < p.min_vol24:
                continue
            v = self.vol_of(ctx, x)
            if v and v > 0.003:                               # drop stale or pegged series
                rows.append((v, x))
        if len(rows) < 3 * p.n_side:
            return
        rows.sort(key=lambda r: r[0])
        want = {}
        for side, grp in ((1, rows[:p.n_side]), (-1, rows[-p.n_side:])):
            for v, x in grp:
                usd = min(p.leg_risk * ctx.equity / v, p.max_leg * ctx.equity)
                want[x.id] = side * usd / x.mark
        gross = sum(abs(q) * ctx.get(i).mark for i, q in want.items())
        cap = p.max_gross * ctx.equity
        if gross > cap:                                       # scale both sides, keeps risk balance
            want = {i: q * cap / gross for i, q in want.items()}
        for iid, pos in ctx.positions.items():
            if pos.kind == "perp" and iid not in want:
                ctx.close(iid, tag="rotate out")
        for iid, q in want.items():
            ctx.target(iid, q, tol=p.tol, tag="low-vol")
        mem["last"] = ctx.now
