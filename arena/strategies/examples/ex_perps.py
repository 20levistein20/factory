"""EXAMPLE (not in the arena): perps with target positions.

Funding carry: short the perps that pay the most funding and long the ones that charge the least,
dollar-neutral, rebalanced slowly so fees do not eat the carry.
"""
from engine.sdk import Strategy


class FundingCarry(Strategy):
    NAME = "Example: funding carry"
    DESK = "derivs"
    THESIS = ("Perp funding is persistent, so a dollar-neutral basket short high-funding and long low-funding "
              "collects carry. Wrong if price moves against crowded-funding coins exceed the carry collected.")
    PARAMS = {"n_side": 4, "gross": 1.6, "min_vol24": 2e7, "min_abs_fund": 0.00002, "rebalance_every": 8, "tol": 0.25}

    def on_tick(self, ctx):
        p = self.p
        if ctx.tick % p.rebalance_every != ctx.memory.setdefault("phase", ctx.tick % p.rebalance_every):
            return
        perps = [x for x in ctx.perps if x.venue == "hl" and (x.vol24 or 0) >= p.min_vol24 and x.fund is not None and x.mark]
        if len(perps) < 2 * p.n_side:
            return
        perps.sort(key=lambda x: x.fund)
        longs = [x for x in perps[: p.n_side] if x.fund < -p.min_abs_fund]
        shorts = [x for x in perps[-p.n_side:] if x.fund > p.min_abs_fund]
        want = {}
        per_leg = p.gross * ctx.equity / (2 * p.n_side)
        for x in longs:
            want[x.id] = per_leg / x.mark
        for x in shorts:
            want[x.id] = -per_leg / x.mark
        for iid, pos in ctx.positions.items():          # close anything no longer wanted
            if pos.kind == "perp" and iid not in want:
                ctx.close(iid, tag="rotate out")
        for iid, qty in want.items():
            ctx.target(iid, qty, tol=p.tol, tag="carry")
