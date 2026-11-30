"""Near-expiry favourite carry, diversified and ranked by annualised net yield.

Contracts priced ~0.90-0.98 shortly before close pay a small premium for tail risk and locked cash.
We buy many small positions (one per event, capped per category), skip markets whose price is still
moving, rank by annualised yield after fee and a tail-risk haircut, hold to settlement, and cut a
favourite that cracks.
"""
from engine.sdk import Strategy


class ExpiryCarry(Strategy):
    NAME = "Expiry carry book"
    DESK = "kalshi"
    THESIS = ("Favourites at 0.91-0.98 within 3 days of close settle at 1 slightly more often than priced, and a "
              "many-name book earns it steadily. Wrong if the hit rate on entries is below the average entry "
              "price plus fees, or if cracked favourites cost more than the carry earns.")
    PARAMS = {"min_px": 0.91, "max_px": 0.98, "min_hours": 2.0, "max_hours": 72.0, "max_spread": 0.02,
              "min_vol24": 300, "max_range": 0.02, "lookback": 6, "haircut": 0.85, "min_net": 0.003,
              "stake_frac": 0.03, "max_per_cat": 6, "max_pos": 24, "max_new": 4, "crack": 0.06, "hard_floor": 0.80}

    def on_tick(self, ctx):
        p = self.p
        held_events, cat_n = set(), {}
        # 1) exits: a favourite that cracked is cut; otherwise hold to settlement (engine pays out)
        for tok, pos in list(ctx.positions.items()):
            m = ctx.get(tok)
            if m is None or pos.q <= 0:
                continue
            held_events.add(m.event or m.id)
            cat_n[m.cat] = cat_n.get(m.cat, 0) + 1
            b = m.bid(tok[-1])
            if b is not None and (b <= pos.avg - p.crack or b < p.hard_floor):
                ctx.sell(tok, pos.q, tag="crack")
        n_pos = len(ctx.positions)
        # 2) candidates
        cands = []
        for m in ctx.markets:
            h = m.hours_left(ctx.now)
            if h is None or h < p.min_hours or h > p.max_hours or (m.vol24 or 0) < p.min_vol24:
                continue
            if m.spread is None or m.spread > p.max_spread or (m.event or m.id) in held_events:
                continue
            mids = [v for _, v in ctx.hist(m.id, "mid", p.lookback)]
            # skip if price still moving (or no history to prove it is calm)
            if len(mids) < 3 or max(mids) - min(mids) > p.max_range:
                continue
            for side in ("Y", "N"):
                ask = m.ask(side)
                if ask is None or not (p.min_px <= ask <= p.max_px):
                    continue
                cost = ask + ctx.fee(m.id, ask, 100) / 100.0
                net = 1.0 - cost - p.haircut * (1.0 - ask)   # carry left after fee and tail-risk haircut
                if net < p.min_net:
                    continue
                score = net / cost * 8760.0 / max(h, 6.0)    # annualised; floor on h avoids tiny-h blowups
                cands.append((score, m, side, ask, cost))
        cands.sort(key=lambda c: -c[0])
        opened = 0
        for score, m, side, ask, cost in cands:
            if opened >= p.max_new or n_pos >= p.max_pos:
                break
            ev = m.event or m.id
            if ev in held_events or cat_n.get(m.cat, 0) >= p.max_per_cat:
                continue
            size = m.ask_size(side) or 0
            qty = int(min(p.stake_frac * ctx.equity / cost, size / 2.0))
            if qty < max(5, m.min or 1) or qty * cost > ctx.cash:
                continue
            ctx.buy(m.token(side), qty, limit=ask, tag="carry")
            held_events.add(ev)
            cat_n[m.cat] = cat_n.get(m.cat, 0) + 1
            opened += 1
            n_pos += 1
