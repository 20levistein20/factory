"""Longshot NO: sell the favourite-longshot bias by buying N on many unrelated longshots.

YES priced 3-13c on sensational outcomes is systematically too high (people overpay for lottery
tickets). We buy the N token, one position per event, tiny size each, so a single surprise costs
well under 1% of equity. Fee-free geopolitics gets the lowest edge hurdle; every entry must clear
the actual taker fee plus the paid spread. Mostly held to resolution; exits only free capital
(N bid >= 0.99) or cut a market whose YES has re-rated sharply (information, not bias).
"""
from engine.sdk import Strategy


class LongshotNo(Strategy):
    NAME = "Longshot NO basket"
    DESK = "polymarket"
    THESIS = ("YES tokens at 3-13c are overpriced relative to true frequency, so a wide basket of N tokens "
              "earns a small positive carry at resolution. Wrong if the realised YES hit rate on our "
              "entries is not below the average YES mid we paid for, net of fees.")
    PARAMS = {"min_yes": 0.03, "max_yes": 0.13, "overprice": 0.20, "min_edge": 0.006,
              "min_hours": 72, "max_hours": 24 * 120, "max_spread": 0.025, "min_vol24": 300,
              "stake_frac": 0.012, "max_pos": 30, "max_new": 4, "max_gross": 0.5,
              "skip_cats": "sports,crypto,finance", "bail_yes": 0.30, "sell_bid": 0.99}

    def on_tick(self, ctx):
        p = self.p
        skip = set(p.skip_cats.split(","))
        held = {t: q for t, q in ctx.positions.items() if t.endswith(":N")}
        events = set()
        gross = 0.0
        # 1) manage open longshots
        for tok, pos in held.items():
            m = ctx.get(tok)
            if m is None:
                continue
            events.add(m.event or m.id)
            nb = m.bid("N")
            gross += pos.q * (nb if nb is not None else pos.avg)
            if nb is None or pos.q <= 0:
                continue
            ym = m.mid
            if nb >= p.sell_bid:
                ctx.sell(tok, pos.q, tag="free_cap")        # nearly paid out: recycle the cash
            elif ym is not None and ym >= p.bail_yes and ym > 2.0 * (1.0 - pos.avg):
                ctx.sell(tok, pos.q, tag="rerated")         # longshot became a contender
        # 2) open new ones, cheapest hurdle first
        cands = []
        for m in ctx.markets:
            h = m.hours_left(ctx.now)
            ym, na, sp = m.mid, m.ask("N"), m.spread
            if None in (h, ym, na, sp) or m.cat in skip:
                continue
            if not (p.min_yes <= ym <= p.max_yes) or not (p.min_hours <= h <= p.max_hours):
                continue
            if sp > p.max_spread or (m.vol24 or 0) < p.min_vol24 or na >= 0.995:
                continue
            if (m.event or m.id) in events or ctx.pos(m.token("N")) > 0 or ctx.pos(m.token("Y")) > 0:
                continue
            fee_pc = ctx.fee(m.id, na, 100) / 100.0
            edge = 1.0 - ym * (1.0 - p.overprice) - na - fee_pc   # expected profit per contract
            if edge >= p.min_edge:
                cands.append((edge / na, m, na, fee_pc))
        cands.sort(key=lambda c: -c[0])
        opened = 0
        for _, m, na, fee_pc in cands:
            if opened >= p.max_new or len(held) + opened >= p.max_pos or gross >= p.max_gross * ctx.equity:
                break
            if (m.event or m.id) in events:
                continue
            stake = p.stake_frac * ctx.equity
            qty = int(min(stake, ctx.cash) / (na + fee_pc))
            qty = min(qty, int(m.ask_size("N") * 0.5))       # fills take at most half the level
            if qty >= max(m.min or 1, 5):
                ctx.buy(m.token("N"), qty, limit=na, tag="longshot")
                events.add(m.event or m.id)
                gross += qty * na
                opened += 1
