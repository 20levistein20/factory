"""Neg-risk basket arbitrage on Polymarket multi-outcome events.

Legs of a neg-risk event (m.neg == 1, same m.event) are mutually exclusive. Two locked trades:
  YES basket: one YES of every leg pays exactly 1 if one listed outcome wins. Needs a complete
              basket. OFF by default (allow_yes) since 2026-12-01: the universe filter drops thin
              legs, so "mids sum to 0.96" passed for events with unlisted outcomes (Fed January: two
              of the legs bought as a "lock"). Completeness cannot be proved from the snapshot.
  NO basket:  one NO of every leg pays n-1 if a listed outcome wins and n if none does, so it is
              safe even when some outcomes are missing from the universe. Preferred.
Cost is walked through the depth (m.lv) at half the displayed size, fees included, so the
displayed edge is what we actually pay. Partial fills are repaired next tick by either completing
the basket or selling the surplus legs, whichever is worth more.
"""
from engine.sdk import Strategy


def _levels(m, side):
    """Ask levels [(px, size)] for buying the side token, best first (N book mirrors the Y bids)."""
    lv = m.lv or {}
    raw = lv.get("ya") if side == "Y" else lv.get("yb")
    if raw:
        out = [(float(p) if side == "Y" else round(1.0 - float(p), 6), float(s)) for p, s in raw if p and s and s > 0]
        return [(p, s) for p, s in out if 0 < p < 1]
    px, sz = m.ask(side), m.ask_size(side)
    return [(px, sz)] if px and 0 < px < 1 and sz and sz > 0 else []


class NegRiskBasket(Strategy):
    NAME = "NegRisk basket arb"
    DESK = "polymarket"
    THESIS = ("Neg-risk outcome books are quoted leg by leg, so their YES asks sometimes sum below 1 or their YES bids "
              "above 1; buying every leg (YES or NO) locks the gap at resolution. Wrong if completed baskets settle "
              "below their all-in cost, i.e. listed legs were not exhaustive or fills slip past the modelled depth.")
    PARAMS = {"min_edge": 0.008, "min_profit": 2.0, "max_basket_frac": 0.12, "max_legs": 10, "min_hours": 2.0,
              "min_mid_sum": 0.96, "allow_yes": False, "fill_frac": 0.5, "max_new": 2, "cash_reserve": 0.05}

    def leg_cost(self, ctx, m, side, q):
        """All-in dollars for q contracts walking the depth at the fill fraction, and the worst price."""
        rem, cost, worst = q, 0.0, None
        for px, sz in _levels(m, side):
            take = min(rem, int(self.p.fill_frac * sz))
            if take <= 0:
                break
            cost += take * px + ctx.fee(m.id, px, take)
            worst, rem = px, rem - take
            if rem <= 0:
                return cost, worst
        return None, None

    def complete_basket(self, ctx, ev, legs):
        """Heuristic completeness for YES baskets: leg count never shrank and mids sum to about 1."""
        seen = ctx.memory.setdefault("seen", {})
        n_max = max(seen.get(ev, 0), len(legs))
        seen[ev] = n_max
        mids = [m.mid for m in legs]
        if len(legs) < n_max or any(x is None for x in mids):
            return False
        named_other = any(any(w in (m.leg or m.title or "").lower() for w in ("other", "none", "field")) for m in legs)
        return sum(mids) >= self.p.min_mid_sum or named_other

    def repair(self, ctx, ev, bk, budget):
        """Balance a partly filled basket: buy the short legs or sell the long ones, whichever is worth more."""
        toks = bk["t"]
        qs = [ctx.pos(t) for t in toks]
        hi, lo = max(qs), min(qs)
        mk = [ctx.get(t) for t in toks]
        if hi <= 0:
            return 0.0
        if hi - lo < 1 or any(m is None or (m.close or 0) <= ctx.now for m in mk):
            return 0.0
        side = bk["s"]
        pay = 1.0 if side == "Y" else len(toks) - 1.0
        short = [i for i, q in enumerate(qs) if q < hi]
        long_ = [i for i, q in enumerate(qs) if q > lo]
        buy = sum((mk[i].ask(side) or 9) + ctx.fee(mk[i].id, mk[i].ask(side) or 0.5, 1) for i in short)
        sell = sum((mk[i].bid(side) or 0) - ctx.fee(mk[i].id, mk[i].bid(side) or 0.5, 1) for i in long_)
        # value of one extra completed unit vs liquidating the surplus legs of one unit
        if pay - buy >= sell and buy < 9:
            spent = 0.0
            for i in short:
                need = int(hi - qs[i])
                px = mk[i].ask(side)
                if need >= (mk[i].min or 1) and spent + need * px <= budget:
                    ctx.buy(toks[i], need, limit=px, tag="basket fill")
                    spent += need * px
            return spent
        for i in long_:
            if qs[i] - lo >= 1:
                ctx.sell(toks[i], int(qs[i] - lo), tag="basket trim")
        return 0.0

    def on_tick(self, ctx):
        p = self.p
        bks = ctx.memory.setdefault("bk", {})
        cash = max(0.0, (ctx.cash or 0.0) - p.cash_reserve * ctx.equity)
        for ev in list(bks):                         # 1) maintain open baskets
            if all(ctx.pos(t) <= 0 for t in bks[ev]["t"]):
                del bks[ev]                          # settled or fully unwound
                continue
            cash -= self.repair(ctx, ev, bks[ev], cash)
        events = {}
        for m in ctx.markets:
            if m.neg == 1 and m.event:
                events.setdefault(m.event, []).append(m)
        live = set(events)
        ctx.memory["seen"] = {k: v for k, v in ctx.memory.get("seen", {}).items() if k in live}
        n_pos = len(ctx.positions)
        cands = []
        for ev, legs in events.items():              # 2) scan for new locked baskets
            complete = self.complete_basket(ctx, ev, legs)
            if ev in bks or len(legs) < 2 or len(legs) > p.max_legs or n_pos + len(legs) > 40:
                continue
            if any(m.close is None or m.hours_left(ctx.now) < p.min_hours for m in legs):
                continue
            for side in ("N", "Y"):
                if side == "Y" and not (p.allow_yes and complete):
                    continue
                pay = 1.0 if side == "Y" else len(legs) - 1.0
                tops = [_levels(m, side) for m in legs]
                if any(not t for t in tops):
                    continue
                if pay - sum(t[0][0] for t in tops) < p.min_edge:   # cheap pre-filter on top of book
                    continue
                q = int(min(sum(int(p.fill_frac * s) for _, s in t) for t in tops))
                q = min(q, int(min(p.max_basket_frac * ctx.equity, cash) / pay))
                best = None
                while q >= max(m.min or 1 for m in legs):        # shrink until the edge clears
                    parts = [self.leg_cost(ctx, m, side, q) for m in legs]
                    if all(c is not None for c, _ in parts):
                        tot = sum(c for c, _ in parts)
                        edge = pay - tot / q
                        if edge >= p.min_edge and edge * q >= p.min_profit:
                            best = (edge * q, ev, side, q, parts, tot)
                            break
                    q = int(q * 0.7)
                if best:
                    cands.append(best)
        cands.sort(key=lambda c: -c[0])
        for prof, ev, side, q, parts, tot in cands[: p.max_new]:
            legs = events[ev]
            if tot > cash or len(ctx.orders) + len(legs) > 25 or n_pos + len(legs) > 40:
                continue
            for m, (_, worst) in zip(legs, parts):
                ctx.buy(m.token(side), q, limit=worst, tag="basket " + side)
            bks[ev] = {"s": side, "t": [m.token(side) for m in legs]}
            cash -= tot
            n_pos += len(legs)
            ctx.log(f"basket {side} {ev} x{q} locks ${prof:.2f}")
