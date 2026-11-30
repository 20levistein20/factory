"""Pairs trading on ratios of related Hyperliquid perps.

Idea: coins with a shared driver (ETH/BTC, SOL/ETH, ...) have ratios that wander around a slow
mean. When the log ratio is a couple of standard deviations from its 30-day mean we buy the cheap
leg and short the rich leg in equal dollars (market-neutral), exit when the ratio is back near
its mean, and stop out if it diverges further or the trade is stale. Daily closes give the
distribution; the live mark gives the current point.
"""
import math

from engine.sdk import Strategy, mean, stdev

# (leg A, leg B): ratio is A/B. Pairs with missing data are simply skipped.
PAIRS = (("ETH", "BTC"), ("SOL", "ETH"), ("LINK", "ETH"), ("AVAX", "SOL"), ("ARB", "OP"), ("LTC", "BTC"))


class PairsRatio(Strategy):
    NAME = "Pairs ratio z-score"
    DESK = "derivs"
    THESIS = ("Ratios of related perps mean-revert around a slow mean; trading the cheap leg against the rich leg "
              "earns the convergence without market beta. "
              "Wrong if ratios beyond 2 sigma keep trending (stops hit more often than exits at the mean).")
    PARAMS = {"lookback": 30, "z_in": 2.0, "z_out": 0.4, "z_stop": 3.6, "leg_frac": 0.22, "min_std": 0.02,
              "max_days": 10, "max_pairs": 4, "max_spread": 0.0015}

    def zsc(self, ctx, a, b, xa, xb):
        da, db = dict(ctx.daily("HL:" + a, self.p.lookback + 2)), dict(ctx.daily("HL:" + b, self.p.lookback + 2))
        ts = sorted(set(da) & set(db))[-self.p.lookback - 1:-1]       # drop the (partial) latest day
        lr = [math.log(da[t] / db[t]) for t in ts if da[t] and db[t] and da[t] > 0 and db[t] > 0]
        if len(lr) < 15:
            return None, 0.0
        sd = stdev(lr)
        if sd <= 0:
            return None, 0.0
        return (math.log(xa.mark / xb.mark) - mean(lr)) / sd, sd

    def on_tick(self, ctx):
        p, mem = self.p, ctx.memory
        st = mem.setdefault("open", {})
        for a, b in PAIRS:
            key = a + "/" + b
            xa, xb = ctx.get("HL:" + a), ctx.get("HL:" + b)
            if xa is None or xb is None or not xa.mark or not xb.mark or xa.mark <= 0 or xb.mark <= 0:
                continue
            z, sd = self.zsc(ctx, a, b, xa, xb)
            cur = st.get(key)
            if cur:
                if abs(ctx.pos(xa.id)) < 1e-12 and abs(ctx.pos(xb.id)) < 1e-12:
                    del st[key]                                # legs were clipped or closed elsewhere
                    continue
                if z is None:
                    continue
                age = (ctx.now - cur["t"]) / 86400.0
                held_z = z * cur["d"]                          # >0: ratio still stretched as at entry
                if abs(held_z) < p.z_out:
                    why = "converged"
                elif held_z > p.z_stop:
                    why = "stop"
                elif age > p.max_days:
                    why = "stale"
                else:
                    continue
                ctx.close(xa.id, tag=why)
                ctx.close(xb.id, tag=why)
                del st[key]
                continue
            if z is None or abs(z) < p.z_in or sd < p.min_std or len(st) >= p.max_pairs:
                continue
            if any(not x.bid or not x.ask or (x.ask - x.bid) / x.mark > p.max_spread for x in (xa, xb)):
                continue
            usd = p.leg_frac * ctx.equity
            if z < 0:                                          # A cheap vs B: long A, short B
                ctx.buy(xa.id, usd / xa.ask, tag="pair")
                ctx.sell(xb.id, usd / xb.bid, tag="pair")
            else:
                ctx.sell(xa.id, usd / xa.bid, tag="pair")
                ctx.buy(xb.id, usd / xb.ask, tag="pair")
            st[key] = {"t": ctx.now, "d": 1 if z > 0 else -1}
