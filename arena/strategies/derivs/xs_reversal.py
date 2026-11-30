"""Short-term cross-sectional reversal on Hyperliquid perps.

Idea: after a day of outsized moves, liquidity demanders overshoot and the market-maker/arb side
earns the bounce. Each cycle we rank liquid perps by 24h return relative to the cross-sectional
median (strips the common market move), go long the worst losers and short the best winners with
inverse-volatility sizing so each leg carries similar risk, and keep the book dollar-neutral.
Positions are held for a few hours, then closed; any leg that keeps running is stopped out.
"""
from engine.sdk import Strategy, stdev, clamp


class XsReversal(Strategy):
    NAME = "XS reversal 24h"
    DESK = "derivs"
    THESIS = ("Coins that moved most in the last day, net of the market, partly mean-revert over the next hours as "
              "forced flow fades; a dollar-neutral basket harvests this. "
              "Wrong if the reversal basket loses over a week of baskets (momentum, not reversal, dominates).")
    PARAMS = {"n_side": 4, "gross": 1.0, "min_vol24": 3e7, "min_dev": 0.04, "hold_ticks": 12,
              "wait_ticks": 4, "stop_vols": 1.2, "stop_cap": 0.06, "max_spread": 0.0015, "leg_cap": 0.12}

    def dvol(self, ctx, iid):
        # daily return stdev over ~20 days; fallback keeps sizing sane on day one
        c = [v for _, v in ctx.daily(iid, 21) if v]
        r = [b / a - 1.0 for a, b in zip(c, c[1:]) if a > 0]
        return clamp(stdev(r), 0.01, 0.15) if len(r) >= 5 else 0.05

    def on_tick(self, ctx):
        p, mem = self.p, ctx.memory
        held = {i: q for i, q in ((i, ctx.pos(i)) for i in ctx.positions) if abs(q) > 0 and i.startswith("HL:")}
        cool = mem.setdefault("cool", {})
        # ---- exits: time stop, or the leg keeps running against us
        if held:
            age = ctx.tick - mem.get("t0", ctx.tick)
            for iid, q in held.items():
                x, ps = ctx.get(iid), ctx.positions[iid]
                if x is None or not x.mark or not ps.avg:
                    continue
                move = (x.mark / ps.avg - 1.0) * (1 if q > 0 else -1)
                lim = min(p.stop_cap, p.stop_vols * mem.get("vol", {}).get(iid, 0.05))
                if age >= p.hold_ticks or move < -lim:
                    ctx.close(iid, tag="time" if age >= p.hold_ticks else "stop")
                    if move < -lim:
                        cool[iid] = ctx.tick + 24      # do not fade the same runner again right away
            mem["last"] = ctx.tick
            return
        if ctx.tick - mem.get("last", -99) < p.wait_ticks or ctx.equity <= 0:
            return
        # ---- build a new basket
        rows = []
        for x in ctx.perps:
            if x.venue != "hl" or not x.mark or not x.prev or not x.bid or not x.ask:
                continue
            if (x.vol24 or 0) < p.min_vol24 or (x.ask - x.bid) / x.mark > p.max_spread:
                continue
            if cool.get(x.id, 0) > ctx.tick:
                continue
            rows.append((x.mark / x.prev - 1.0, x))
        if len(rows) < 3 * p.n_side:
            return
        rows.sort(key=lambda t: t[0])
        med = rows[len(rows) // 2][0]
        longs = [x for r, x in rows[:p.n_side] if med - r >= p.min_dev]   # edge must beat ~20bps costs
        shorts = [x for r, x in rows[-p.n_side:] if r - med >= p.min_dev]
        k = min(len(longs), len(shorts))                  # keep it dollar-neutral: equal leg counts
        if k == 0:
            return
        vols = mem["vol"] = {}
        budget = p.gross * ctx.equity / 2.0
        for side, grp in ((1, longs[::-1][:k]), (-1, shorts[-k:])):
            w = {}
            for x in grp:
                vols[x.id] = self.dvol(ctx, x.id)
                w[x.id] = 1.0 / vols[x.id]
            tot = sum(w.values())
            for x in grp:
                usd = min(budget * w[x.id] / tot, p.leg_cap * ctx.equity)
                ctx.buy(x.id, usd / x.ask, tag="loser") if side > 0 else ctx.sell(x.id, usd / x.bid, tag="winner")
        mem["t0"] = ctx.tick
