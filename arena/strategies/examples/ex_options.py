"""EXAMPLE (not in the arena): options.

Short strangle: sell one out-of-the-money call and put about a week out, take profit at half the
premium, stop at twice the premium. Short options post margin, so size is small.
"""
from engine.sdk import Strategy, bs_delta


class ShortStrangle(Strategy):
    NAME = "Example: short strangle"
    DESK = "derivs"
    THESIS = ("Implied volatility on BTC options usually exceeds realised (variance risk premium), so selling "
              "wings earns the gap. Wrong if stops in volatility spikes cost more than the premium collected in calm weeks.")
    PARAMS = {"und": "BTC", "target_delta": 0.15, "min_days": 4, "max_days": 10, "qty": 0.1, "take": 0.5, "stop": 2.0}

    def on_tick(self, ctx):
        p = self.p
        legs = {iid: pos for iid, pos in ctx.positions.items() if pos.kind == "option"}
        for iid, pos in legs.items():                    # manage open shorts
            o = ctx.get(iid)
            if o is None or o.ask is None:
                continue
            if o.ask <= pos.avg * (1 - p.take):
                ctx.buy(iid, -pos.q, tag="take profit")
            elif o.ask >= pos.avg * (1 + p.stop):
                ctx.buy(iid, -pos.q, tag="stop")
        if legs:
            return
        chain = [o for o in ctx.options if o.und == p.und and o.bid and o.iv and o.u
                 and p.min_days <= o.days_left(ctx.now) <= p.max_days]
        if not chain:
            return
        exp = min({o.exp for o in chain})                # nearest eligible expiry
        t = (exp - ctx.now) / (365 * 86400.0)
        for cp in ("C", "P"):
            side = [o for o in chain if o.exp == exp and o.cp == cp]
            if not side:
                continue
            best = min(side, key=lambda o: abs(abs(bs_delta(o.u, o.k, t, o.iv, cp)) - p.target_delta))
            ctx.sell(best.id, p.qty, limit=best.bid, tag="open strangle")
