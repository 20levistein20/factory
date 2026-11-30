"""Range breakouts confirmed by open interest and volume, on liquid Hyperliquid perps.

Idea: a close beyond the 20-day range is only worth following when new positions are being
opened (open interest up over the last ~12h) and 24h volume is above its recent norm; otherwise
it is usually short covering or a thin squeeze that fades. Risk-based sizing, a trailing stop
scaled to each coin's daily volatility, a time stop, and a cap on simultaneous positions.
"""
from engine.sdk import Strategy, stdev, clamp


class OiBreakout(Strategy):
    NAME = "OI-confirmed breakout"
    DESK = "derivs"
    THESIS = ("Range breakouts that come with rising open interest and volume reflect new money and trend further; "
              "unconfirmed ones fade. Wrong if confirmed breakouts do not out-earn their stops and costs over a few weeks.")
    PARAMS = {"range_days": 20, "buffer": 0.003, "min_vol24": 5e7, "oi_gain": 0.03, "vol_mult": 1.15,
              "max_pos": 5, "risk": 0.004, "trail_vols": 2.5, "trail_min": 0.03, "trail_max": 0.09,
              "max_days": 10, "max_fund": 0.0002, "pos_cap": 0.3, "max_spread": 0.0015}

    def dvol(self, ctx, iid):
        c = [v for _, v in ctx.daily(iid, 21) if v]
        r = [b / a - 1.0 for a, b in zip(c, c[1:]) if a > 0]
        return clamp(stdev(r), 0.015, 0.12) if len(r) >= 5 else 0.05

    def confirmed(self, ctx, x):
        oi = [v for _, v in ctx.hist(x.id, "oi", 24) if v]
        if len(oi) < 8 or oi[0] <= 0 or x.oi is None or x.oi / oi[0] - 1.0 < self.p.oi_gain:
            return False
        vs = sorted(v for _, v in ctx.hist(x.id, "vol24", 48) if v)
        # volume check uses its own history when present; otherwise the liquidity floor already applied
        return len(vs) < 8 or (x.vol24 or 0) >= self.p.vol_mult * vs[len(vs) // 2]

    def on_tick(self, ctx):
        p, mem = self.p, ctx.memory
        tr = mem.setdefault("tr", {})                 # id -> {"pk": best price, "tp": trail frac, "t": entry ts}
        n_open = 0
        for iid in list(tr):
            q, x = ctx.pos(iid), ctx.get(iid)
            if abs(q) < 1e-12:
                del tr[iid]
                continue
            n_open += 1
            if x is None or not x.mark:
                continue
            s = tr[iid]
            long = q > 0
            s["pk"] = max(s["pk"], x.mark) if long else min(s["pk"], x.mark)
            dd = (s["pk"] - x.mark) / s["pk"] * (1 if long else -1)
            if dd > s["tp"] or (ctx.now - s["t"]) > p.max_days * 86400:
                ctx.close(iid, tag="trail" if dd > s["tp"] else "time")
                del tr[iid]
                n_open -= 1
        if n_open >= p.max_pos or ctx.equity <= 0:
            return
        cands = []
        for x in ctx.perps:
            if x.venue != "hl" or x.id in tr or not x.mark or not x.bid or not x.ask or (x.vol24 or 0) < p.min_vol24:
                continue
            if (x.ask - x.bid) / x.mark > p.max_spread:
                continue
            c = [v for _, v in ctx.daily(x.id, p.range_days + 1)][:-1]    # exclude today's partial bar
            if len(c) < p.range_days * 0.75:
                continue
            up, dn = x.mark > max(c) * (1 + p.buffer), x.mark < min(c) * (1 - p.buffer)
            f = x.fund or 0.0
            if (up and f < p.max_fund) or (dn and f > -p.max_fund):       # skip crowded side: carry eats the edge
                if (up or dn) and self.confirmed(ctx, x):
                    cands.append((x.oi or 0, x, 1 if up else -1))
        cands.sort(key=lambda t: -t[0])
        for _, x, d in cands[:p.max_pos - n_open]:
            vol = self.dvol(ctx, x.id)
            tp = clamp(p.trail_vols * vol, p.trail_min, p.trail_max)
            usd = min(p.risk * ctx.equity / tp, p.pos_cap * ctx.equity)   # lose ~risk of equity if trail is hit
            if d > 0:
                ctx.buy(x.id, usd / x.ask, tag="breakout up")
            else:
                ctx.sell(x.id, usd / x.bid, tag="breakout down")
            tr[x.id] = {"pk": x.mark, "tp": tp, "t": ctx.now}
