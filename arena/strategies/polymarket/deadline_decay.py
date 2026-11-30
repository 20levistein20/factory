"""Deadline decay: buy N on mid-priced "by <date>" / "before <year>" questions.

Deadline questions are bought by people who want the exciting outcome, and YES decays too slowly
while the deadline nears with nothing happening. We buy N when YES is 0.13-0.50 on non-neg-risk,
non-price-threshold, non-sports deadline-worded questions, one per event, small clips, mostly
held to resolution. Exits: recycle near 0.97, cut if YES re-rates well above entry (news, not bias).
"""
import re

from engine.sdk import Strategy

DEADLINE = re.compile(r"\b(by|before)\b", re.I)


class DeadlineDecay(Strategy):
    NAME = "Deadline decay NO"
    DESK = "polymarket"
    THESIS = ("YES on mid-priced 'by <date>' questions (0.13-0.50) decays more slowly than the odds of nothing "
              "happening, so a small diversified basket of N tokens earns carry as deadlines pass. "
              "Wrong if the realised YES hit rate on our entries is not below the average YES mid paid, net of fees.")
    PARAMS = {"min_yes": 0.13, "max_yes": 0.50, "overprice": 0.16, "min_edge": 0.012,
              "min_hours": 240, "max_hours": 24 * 75, "max_spread": 0.03, "min_vol24": 200,
              "stake_frac": 0.015, "max_pos": 25, "max_new": 3, "max_gross": 0.45,
              "skip_cats": "sports,crypto", "bail_rise": 0.12, "sell_bid": 0.97}

    def on_tick(self, ctx):
        p = self.p
        skip = set(p.skip_cats.split(","))
        held = {t: q for t, q in ctx.positions.items() if t.endswith(":N") and q.q}
        events = set()
        gross = 0.0
        # 1) manage open positions
        for tok, pos in held.items():
            m = ctx.get(tok)
            if m is None:
                continue
            events.add(m.event or m.id)
            nb, ym = m.bid("N"), m.mid
            gross += pos.q * (nb if nb is not None else (pos.avg or 0.0))
            if nb is None:
                continue
            entry_yes = 1.0 - (pos.avg or 0.0)
            if nb >= p.sell_bid:
                ctx.sell(tok, pos.q, tag="recycle")
            elif ym is not None and ym >= entry_yes + p.bail_rise:
                ctx.sell(tok, pos.q, tag="rerated")      # story is moving: respect it
        # 2) new entries, best edge per dollar first
        cands = []
        for m in ctx.markets:
            h = m.hours_left(ctx.now)
            ym, na, sp = m.mid, m.ask("N"), m.spread
            if None in (h, ym, na, sp) or m.cat in skip or m.neg or m.strike or m.und:
                continue
            if not DEADLINE.search(m.title or ""):
                continue
            if not (p.min_yes <= ym <= p.max_yes) or not (p.min_hours <= h <= p.max_hours):
                continue
            if sp > p.max_spread or (m.vol24 or 0) < p.min_vol24 or na >= 0.95:
                continue
            ev = m.event or m.id
            if ev in events or ctx.pos(m.token("N")) > 0 or ctx.pos(m.token("Y")) > 0:
                continue
            fee_pc = ctx.fee(m.id, na, 100) / 100.0
            edge = 1.0 - ym * (1.0 - p.overprice) - na - fee_pc
            if edge >= p.min_edge:
                cands.append((edge / (na + fee_pc), m, na, fee_pc))
        cands.sort(key=lambda c: -c[0])
        opened = 0
        for _, m, na, fee_pc in cands:
            ev = m.event or m.id
            if opened >= p.max_new or len(held) + opened >= p.max_pos or gross >= p.max_gross * ctx.equity:
                break
            if ev in events:
                continue
            stake = min(p.stake_frac * ctx.equity, ctx.cash)
            qty = int(stake / (na + fee_pc))
            qty = min(qty, int((m.ask_size("N") or 0) * 0.5))
            if qty >= max(m.min or 1, 5):
                ctx.buy(m.token("N"), qty, limit=na, tag="decay")
                events.add(ev)
                gross += qty * na
                opened += 1
