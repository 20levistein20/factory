"""Resolution-lag carry: near-certain Polymarket outcomes close to their end date.

A token at 0.95-0.995 a few days before its end date mostly prices the cost of locking capital
until the oracle settles, not real doubt. We rank such tokens by annualised yield net of the taker
fee and the time to *settlement* (end date plus a resolution buffer, because UMA payouts lag), then
build a book spread across events and categories. A "certainty" that cracks (the bid falls well
below entry) is cut, since a near-certainty that moves that far usually means new information.
"""
from engine.sdk import YEAR_S, Strategy


class ResolutionLag(Strategy):
    NAME = "Resolution lag carry"
    DESK = "polymarket"
    THESIS = ("Holders of near-certain tokens sell at 0.95-0.995 before the end date to free capital, so buying them "
              "earns a time premium well above the fee and the true tail risk. Wrong if the realised loss rate on these "
              "tokens (including stop-outs) exceeds the average net discount captured at entry.")
    PARAMS = {"min_px": 0.95, "max_px": 0.995, "max_days": 6.0, "min_hours": 1.0, "settle_buffer_h": 24.0,
              "min_net": 0.004, "min_ann": 0.25, "max_spread": 0.02, "min_vol24": 3000, "stake_frac": 0.045,
              "max_cat_frac": 0.3, "max_book_frac": 0.85, "max_new": 5, "stop_drop": 0.07, "crack_px": 0.88,
              "skip_cats": "crypto", "fee_free_bonus": 1.25, "max_wobble": 0.06}

    def manage(self, ctx):
        """Exit tokens whose certainty cracked. Returns per-category and per-event exposure of what is kept."""
        p = self.p
        cat_exp, ev_held = {}, set()
        for tok, pos in ctx.positions.items():
            m = ctx.get(tok)
            if m is None or not pos.q or pos.q <= 0:
                continue
            side = tok[-1]
            bid = m.bid(side)
            hl = m.hours_left(ctx.now)
            avg = pos.avg or 0.0
            # cut if the price broke well below entry or below the crack line (an hour from close we just hold)
            if bid is not None and (hl is None or hl > 1.0) and (bid < avg - p.stop_drop or bid < p.crack_px):
                ctx.sell(tok, pos.q, tag="certainty cracked")
                continue
            cat_exp[m.cat or "other"] = cat_exp.get(m.cat or "other", 0.0) + pos.q * avg
            ev_held.add(m.event or m.id)
        return cat_exp, ev_held

    def on_tick(self, ctx):
        p = self.p
        cat_exp, ev_held = self.manage(ctx)
        eq = ctx.equity or 0.0
        if eq <= 0:
            return
        deployed = sum(cat_exp.values())
        cash = (ctx.cash or 0.0) - 0.03 * eq
        skip = set((p.skip_cats or "").split(","))
        cands = []
        for m in ctx.markets:
            hl = m.hours_left(ctx.now)
            if hl is None or hl < p.min_hours or hl > p.max_days * 24 or m.cat in skip:
                continue
            if (m.vol24 or 0) < p.min_vol24 or (m.event or m.id) in ev_held:
                continue
            for side in ("Y", "N"):
                ask, bid = m.ask(side), m.bid(side)
                if ask is None or bid is None or not (p.min_px <= ask <= p.max_px) or ask - bid > p.max_spread:
                    continue
                cost = ask + ctx.fee(m.id, ask, 100) / 100.0
                net = 1.0 - cost
                if net < p.min_net:
                    continue
                # a calm history is part of "certain": skip tokens that wobbled recently
                h = [v for _, v in ctx.hist(m.id, "mid", 24) if v is not None]
                if len(h) >= 4:
                    hs = h if side == "Y" else [1.0 - v for v in h]
                    if min(hs) < ask - p.max_wobble:
                        continue
                years = (hl + p.settle_buffer_h) * 3600.0 / YEAR_S
                ann = net / cost / years
                if ann < p.min_ann:
                    continue
                score = ann * (p.fee_free_bonus if ctx.fee(m.id, ask, 100) == 0 else 1.0)
                cands.append((score, m, side, ask, cost, bid))
        cands.sort(key=lambda c: -c[0])
        opened, used_ev = 0, set()
        for score, m, side, ask, cost, bid in cands:
            if opened >= p.max_new or len(ctx.positions) + opened >= 38:
                break
            ev, cat = m.event or m.id, m.cat or "other"
            if ev in used_ev:
                continue
            stake = min(p.stake_frac * eq, p.max_cat_frac * eq - cat_exp.get(cat, 0.0),
                        p.max_book_frac * eq - deployed, cash)
            # do not take more than half of the top level: deeper levels are worse prices
            qty = int(min(stake / cost, 0.5 * m.ask_size(side)))
            if qty < max(m.min or 1, 5) or qty * cost < 50:
                continue
            ctx.buy(m.token(side), qty, limit=ask, tag="carry")
            opened += 1
            used_ev.add(ev)
            spent = qty * cost
            cash -= spent
            deployed += spent
            cat_exp[cat] = cat_exp.get(cat, 0.0) + spent
            ctx.log(f"{side} {m.title[:50]} @{ask} ann {score:.0%}")
