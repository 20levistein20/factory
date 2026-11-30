"""EXAMPLE (not in the arena): taker strategy on a binary desk.

Favourite carry: near expiry, contracts priced in the mid-90s still pay a small premium for the
tail risk and for tying up cash. Buy a diversified basket of them and hold to settlement.
"""
from engine.sdk import Strategy, kelly_binary


class FavouriteCarry(Strategy):
    NAME = "Example: favourite carry"
    DESK = "kalshi"
    THESIS = ("Favourites priced 0.93-0.98 within 48h of close settle at 1 more often than the price implies "
              "(favourite-longshot bias). Wrong if the hit rate on these is below the average entry price plus fees.")
    PARAMS = {"min_px": 0.93, "max_px": 0.98, "max_hours": 48, "max_spread": 0.03, "min_vol24": 500,
              "assumed_edge": 0.012, "kelly_mult": 0.3, "max_stake_frac": 0.06, "max_new": 4}

    def on_tick(self, ctx):
        p = self.p
        opened = 0
        # rank candidates by time to close: soonest first, so capital recycles quickly
        cands = []
        for m in ctx.markets:
            h = m.hours_left(ctx.now)
            if h is None or h <= 0.5 or h > p.max_hours or (m.vol24 or 0) < p.min_vol24:
                continue
            if m.spread is None or m.spread > p.max_spread:
                continue
            for side in ("Y", "N"):
                ask = m.ask(side)
                if ask is not None and p.min_px <= ask <= p.max_px:
                    cands.append((h, m, side, ask))
        cands.sort(key=lambda c: c[0])
        for h, m, side, ask in cands:
            if opened >= p.max_new:
                break
            tok = m.token(side)
            if ctx.pos(tok) > 0 or ctx.pos(m.token("N" if side == "Y" else "Y")) > 0:
                continue
            cost = ask + ctx.fee(m.id, ask, 100) / 100.0          # price + fee per contract
            fair = min(0.995, ask + p.assumed_edge)
            f = kelly_binary(fair, cost) * p.kelly_mult
            stake = min(max(f, 0.0), p.max_stake_frac) * ctx.equity
            qty = int(stake / cost)
            if qty >= 5 and stake <= ctx.cash:
                ctx.buy(tok, qty, limit=ask, tag="carry")           # IOC at the displayed ask
                opened += 1
        # no exits: positions are held to settlement (the engine pays them out)
