"""Multi-day favourite carry on Polymarket, concentrated where fees are lowest.

Favourites priced 0.90-0.975 that are 2-30 days from their end date pay a small premium for tail
risk and for locking up capital. We buy the side with the best annualised yield AFTER the taker
fee, only where the fee is tiny (geopolitics is free), one position per event, many small stakes,
and hold to settlement unless the favourite cracks.
"""
from engine.sdk import Strategy


class FeeFreeCarry(Strategy):
    NAME = "Fee-free favourite carry"
    DESK = "polymarket"
    THESIS = ("Multi-day favourites priced 0.90-0.975 in fee-free and low-fee categories settle YES more often than "
              "their price implies (favourite-longshot bias), and fees there are near zero. "
              "Wrong if the realised hit rate of these entries is below their average cost per contract.")
    PARAMS = {"min_px": 0.90, "max_px": 0.975, "min_days": 2.0, "max_days": 30.0, "max_spread": 0.02,
              "max_fee_per_c": 0.004, "min_net": 0.012, "min_vol24": 1000, "stake_frac": 0.03,
              "max_positions": 20, "max_new": 4, "crack_drop": 0.06, "crack_px": 0.80, "min_qty": 5}

    def on_tick(self, ctx):
        p = self.p
        held_events = set()
        n_pos = 0
        # 1) exits: a favourite that has cracked is sold at the bid (marked there anyway)
        for tok, pos in ctx.positions.items():
            m = ctx.get(tok)
            if m is None or pos.q <= 0:
                continue
            n_pos += 1
            held_events.add(m.get("event") or m.id)
            side = tok[-1]
            bid = m.bid(side)
            if bid is not None and (bid <= pos.avg - p.crack_drop or bid < p.crack_px):
                ctx.sell(tok, pos.q, tag="cracked")
                n_pos -= 1
        # 2) rank new candidates by annualised net yield, best first
        cands = []
        for m in ctx.markets:
            if m.close is None or (m.vol24 or 0) < p.min_vol24:
                continue
            days = (m.close - ctx.now) / 86400.0
            sp = m.spread
            if days < p.min_days or days > p.max_days or sp is None or sp > p.max_spread:
                continue
            for side in ("Y", "N"):
                ask = m.ask(side)
                if ask is None or not (p.min_px <= ask <= p.max_px):
                    continue
                fee_c = ctx.fee(m.id, ask, 100) / 100.0
                if fee_c > p.max_fee_per_c:        # keeps us in fee-free / low-fee categories
                    continue
                cost = ask + fee_c
                net = 1.0 - cost                   # profit per contract if the favourite settles at 1
                if net < p.min_net:
                    continue
                cands.append((net / cost * 365.0 / days, m, side, ask, cost))
        cands.sort(key=lambda c: -c[0])
        opened = 0
        for _, m, side, ask, cost in cands:
            if opened >= p.max_new or n_pos >= p.max_positions:
                break
            ev = m.get("event") or m.id            # diversify: one position per event
            if ev in held_events:
                continue
            tok = m.token(side)
            if ctx.pos(tok) > 0 or ctx.pos(m.token("N" if side == "Y" else "Y")) > 0:
                continue
            qty = int(min(p.stake_frac * ctx.equity, ctx.cash) / cost)
            qty = min(qty, int(m.ask_size(side) / 2.0))     # takers fill at most half the displayed size
            if qty >= max(p.min_qty, m.min or 1):
                ctx.buy(tok, qty, limit=ask, tag="carry")
                held_events.add(ev)
                opened += 1
                n_pos += 1
