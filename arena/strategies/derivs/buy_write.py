"""Buy-write: long perp plus a short ~20-delta call about a week out.

Underlying is BTC if one 0.1 lot fits comfortably, otherwise ETH (1 ETH lot). Perp size equals the
calls sold. Roll when the call has <1.5 days left or spot is within 3% of the strike. Exit the whole
structure after a sharp sell-off and stand aside for two days (a naked-call risk is never left on).
"""
from engine.sdk import Strategy, bs_delta

DAY = 86400


class BuyWrite(Strategy):
    NAME = "Perp buy-write"
    DESK = "derivs"
    THESIS = ("Calls are usually priced above realised moves, so selling them against a long perp adds premium "
              "to the carry of holding spot-like exposure; buyers of upside are the counterparty. "
              "Wrong if capped upside and sell-off losses exceed premium collected over several weekly cycles.")
    PARAMS = {"max_lever": 0.8, "target_delta": 0.2, "min_days": 5, "max_days": 9, "roll_days": 1.5,
              "roll_buffer": 0.03, "crash_24h": 0.07, "crash_7d": 0.12, "pause_days": 2, "min_prem": 0.004}

    def pick(self, ctx):
        """(und, lot, perp, spot) for the first underlying where one lot fits the account."""
        for und, lot in (("BTC", 0.1), ("ETH", 1.0)):
            perps = [x for x in ctx.perps if x.und == und and x.mark and x.bid and x.ask]
            perps.sort(key=lambda x: x.venue != "hl")        # prefer cheaper Hyperliquid fees
            if not perps:
                continue
            spot = ctx.index.get(und) or perps[0].mark
            if lot * spot <= self.p.max_lever * ctx.equity:
                return und, lot, perps[0], spot
        return None

    def crashed(self, ctx, perp):
        p = self.p
        if perp.prev and perp.mark / perp.prev - 1 < -p.crash_24h:
            return True
        d = [c for _, c in ctx.daily(perp.id, 7) if c]
        return len(d) >= 4 and perp.mark / max(d) - 1 < -p.crash_7d

    def on_tick(self, ctx):
        p, mem = self.p, ctx.memory
        sel = self.pick(ctx)
        calls = {i: q for i, q in ctx.positions.items() if q.kind == "option" and q.q < 0}
        if sel is None:                                       # nothing fits: only unwind
            for i, q in calls.items():
                o = ctx.get(i)
                if o is not None and o.ask:
                    ctx.buy(i, -q.q, tag="unwind")
            return
        und, lot, perp, spot = sel
        if ctx.now < mem.get("pause_until", 0):
            return
        if self.crashed(ctx, perp):                           # cut the whole structure
            for i, q in calls.items():
                o = ctx.get(i)
                if o is not None and o.ask:
                    ctx.buy(i, -q.q, tag="crash cut")
            ctx.close(perp.id, tag="crash cut")
            mem["pause_until"] = ctx.now + p.pause_days * DAY
            return
        n = max(1, int(p.max_lever * ctx.equity / (lot * spot) + 1e-9))
        qty = round(n * lot, 6)
        # roll expiring or threatened calls
        for i, q in calls.items():
            o = ctx.get(i)
            if o is None or not o.ask:
                continue
            if o.days_left(ctx.now) < p.roll_days or spot >= o.k * (1 - p.roll_buffer):
                ctx.buy(i, -q.q, tag="roll")
                calls = {k: v for k, v in calls.items() if k != i}
        ctx.target(perp.id, qty, tol=0.1, tag="long leg")
        if calls:
            return
        chain = [o for o in ctx.options if o.und == und and o.cp == "C" and o.bid and o.iv and o.u and o.k
                 and p.min_days <= o.days_left(ctx.now) <= p.max_days and o.k > spot]
        if not chain:
            return
        exp = min(o.exp for o in chain)
        t = (exp - ctx.now) / (365 * DAY)
        best = min((o for o in chain if o.exp == exp),
                   key=lambda o: abs(bs_delta(o.u, o.k, t, o.iv, "C") - p.target_delta))
        if best.bid / spot < p.min_prem:                      # premium must clear fees and spread
            return
        ctx.sell(best.id, round(n * lot, 6), limit=best.bid, tag="write call")
