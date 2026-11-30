"""EXAMPLE (not in the arena): maker strategy with resting orders on a binary desk.

Quote inside wide spreads on busy markets. A resting order only fills when the market crosses it or
a trade prints through it, so every fill is adversely selected: keep inventory small and exits quick.
"""
from engine.sdk import Strategy


class SpreadCapture(Strategy):
    NAME = "Example: spread capture"
    DESK = "polymarket"
    THESIS = ("Wide spreads on high-volume markets pay a liquidity premium to patient orders. Wrong if fills are "
              "so adversely selected that the average exit is below the average entry.")
    PARAMS = {"min_spread": 0.04, "min_vol24": 5000, "min_hours": 24, "clip_frac": 0.02, "max_markets": 6,
              "ttl": 4, "take_profit": 0.02, "stop": 0.05}

    def on_tick(self, ctx):
        p = self.p
        # 1) manage inventory: rest a sell above cost, or cut if the bid has fallen away
        for tok, pos in ctx.positions.items():
            m = ctx.get(tok)
            side = tok[-1]
            if m is None or m.bid(side) is None:
                continue
            if m.bid(side) <= pos.avg - p.stop:
                ctx.cancel_all(tok)
                ctx.sell(tok, pos.q, tag="stop")
            elif not any(o.inst == tok and o.side == "sell" for o in ctx.resting):
                ctx.sell(tok, pos.q, limit=round(pos.avg + p.take_profit, 2), tif="gtc", ttl=12, tag="exit")
        # 2) quote new bids one tick inside the spread on the YES side
        quoting = {o.inst for o in ctx.resting if o.side == "buy"}
        n = len(quoting) + len(ctx.positions)
        for m in sorted(ctx.markets, key=lambda m: -(m.vol24 or 0)):
            if n >= p.max_markets:
                break
            h = m.hours_left(ctx.now)
            if m.spread is None or m.spread < p.min_spread or (m.vol24 or 0) < p.min_vol24 or h is None or h < p.min_hours:
                continue
            if not (0.15 <= m.mid <= 0.85):
                continue
            tok = m.token("Y")
            if tok in quoting or ctx.pos(tok) > 0:
                continue
            px = round(m.yb + (m.tick or 0.01), 4)
            qty = int(p.clip_frac * ctx.equity / px)
            if qty >= (m.min or 1) and px < m.ya:
                ctx.buy(tok, qty, limit=px, tif="gtc", ttl=p.ttl, tag="quote")
                n += 1
