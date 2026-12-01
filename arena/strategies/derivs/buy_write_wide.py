"""Buy-write, wide call window: DV-001 with one change, the call's days-to-expiry rule.

DV-001 only writes a call 5 to 9 days out; weekly Friday expiries are 7 days apart, so that window is
empty about 3 days in 7. Here the window is 3.5 to 10.5 days (7 wide, so it always holds a weekly) and
the expiry chosen is the Friday one (else the one nearest 7 days), so the tenor stays about a week.
The perp leg is only opened or added to on a tick where a call is short or can be written. Everything else (underlying, sizing, 20 delta, rolls, crash cut, pause) is as in DV-001.
"""
from datetime import datetime, timezone

from engine.sdk import Strategy, bs_delta

DAY = 86400


class BuyWriteWide(Strategy):
    NAME = "Buy-write wide window"
    DESK = "derivs"
    THESIS = ("Calls are usually priced above realised moves, so selling them against a long perp adds premium "
              "to the carry of the perp; the call is taken from a 7-day-wide expiry window centred on a week, so a weekly "
              "is always writable, and no perp is opened or added to on a tick with no call to write against it. Buyers of upside are the counterparty. "
              "Wrong if capped upside and sell-off losses exceed premium collected over several weekly cycles.")
    PARAMS = {"max_lever": 0.8, "target_delta": 0.2, "min_days": 3.5, "max_days": 10.5, "roll_days": 1.5,
              "roll_buffer": 0.03, "crash_24h": 0.07, "crash_7d": 0.12, "pause_days": 2, "min_prem": 0.004}

    def pick(self, ctx):
        """(und, lot, perp, spot) for the first underlying where one lot fits the account."""
        for und, lot in (("BTC", 0.1), ("ETH", 1.0)):
            perps = [x for x in ctx.perps if x.und == und and x.mark and x.bid and x.ask]
            perps.sort(key=lambda x: x.venue != "hl")        # prefer cheaper Hyperliquid fees
            if not perps:
                continue
            spot = ctx.index.get(und) or perps[0].mark
            if spot and lot * spot <= self.p.max_lever * ctx.equity:
                return und, lot, perps[0], spot
        return None

    def crashed(self, ctx, perp):
        p = self.p
        if perp.prev and perp.mark / perp.prev - 1 < -p.crash_24h:
            return True
        d = [c for _, c in (ctx.daily(perp.id, 7) or []) if c]
        return len(d) >= 4 and perp.mark / max(d) - 1 < -p.crash_7d

    def candidate(self, ctx, und, spot):
        """The call to write now: ~target delta in the nearest expiry inside the window, or None."""
        p = self.p
        chain = [o for o in ctx.options if o.und == und and o.cp == "C" and o.bid and o.iv and o.u and o.k
                 and o.exp and p.min_days <= o.days_left(ctx.now) <= p.max_days and o.k > spot]
        if not chain:
            return None
        def rank(e):                                          # weekly Friday first, else nearest a week
            fri = datetime.fromtimestamp(e, timezone.utc).weekday() == 4
            return (not fri, abs((e - ctx.now) / DAY - 7))
        exp = min({o.exp for o in chain}, key=rank)
        t = (exp - ctx.now) / (365 * DAY)
        if t <= 0:
            return None
        best = min((o for o in chain if o.exp == exp),
                   key=lambda o: abs(bs_delta(o.u, o.k, t, o.iv, "C") - p.target_delta))
        return best if best.bid / spot >= p.min_prem else None   # premium must clear fees and spread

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
        for i, q in list(calls.items()):                      # roll expiring or threatened calls
            o = ctx.get(i)
            if o is None or not o.ask:
                continue
            if o.days_left(ctx.now) < p.roll_days or spot >= o.k * (1 - p.roll_buffer):
                ctx.buy(i, -q.q, tag="roll")
                del calls[i]
        best = None if calls else self.candidate(ctx, und, spot)
        if best is not None:
            ctx.sell(best.id, qty, limit=best.bid, tag="write call")
        if calls or best is not None:                         # perp leg only with a call on or writable
            ctx.target(perp.id, qty, tol=0.1, tag="long leg")
