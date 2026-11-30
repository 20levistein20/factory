"""Mutually exclusive bucket events: exactly one leg pays, so YES prices must sum to 1.

We act only on events whose legs we can PROVE are exhaustive: a low tail ("less"), contiguous
"between" buckets with no overlap or gap, and a high tail ("greater"), all unresolved with the same
close and fully quoted. Then buy every YES (pays 1 for sure) if asks + fees < 1, or every NO
(pays n-1 for sure) if n-1 exceeds the NO asks + fees. Hold to settlement.
"""
from engine.sdk import Strategy


def exhaustive_legs(ms, gap_frac):
    """Return legs sorted low->high if ms is a contiguous, tailed partition, else None."""
    lo = [m for m in ms if (m.strike or {}).get("type") in ("less", "less_or_equal")]
    hi = [m for m in ms if (m.strike or {}).get("type") in ("greater", "greater_or_equal")]
    mid = [m for m in ms if (m.strike or {}).get("type") == "between"]
    if len(lo) != 1 or len(hi) != 1 or len(lo) + len(hi) + len(mid) != len(ms) or len(mid) < 1:
        return None
    for m in mid:
        s = m.strike
        if s.get("floor") is None or s.get("cap") is None or s["cap"] < s["floor"]:
            return None
    mid.sort(key=lambda m: m.strike["floor"])
    widths = sorted(m.strike["cap"] - m.strike["floor"] for m in mid)
    tol = max(widths[len(widths) // 2] * gap_frac, 1e-9)
    # boundaries must abut: gap in [0, tol] (a negative gap is overlap, rejected)
    pairs = [(lo[0].strike.get("cap"), mid[0].strike["floor"])]
    pairs += [(a.strike["cap"], b.strike["floor"]) for a, b in zip(mid, mid[1:])]
    pairs.append((mid[-1].strike["cap"], hi[0].strike.get("floor")))
    for a, b in pairs:
        if a is None or b is None or not (-1e-9 <= b - a <= tol):
            return None
    return lo + mid + hi


class BucketBasket(Strategy):
    NAME = "Bucket Basket Arb"
    DESK = "kalshi"
    THESIS = ("In a provably exhaustive set of exclusive buckets exactly one YES settles at 1, so a basket "
              "costing less than its guaranteed payout after fees is risk-free. Wrong if baskets we buy "
              "settle below payout, meaning an event we judged exhaustive had a missing or void leg.")
    PARAMS = {"min_legs": 3, "max_legs": 14, "min_net": 0.015, "max_event_frac": 0.10, "gap_frac": 0.5}

    def on_tick(self, ctx):
        p = self.p
        groups = {}
        for m in ctx.markets:
            if m.event:
                groups.setdefault(m.event, []).append(m)
        held_ev = {ctx.get(t).event for t in ctx.positions if ctx.get(t) is not None}
        for ev, ms in groups.items():
            if ev in held_ev or not (p.min_legs <= len(ms) <= p.max_legs):
                continue
            if len({m.close for m in ms}) != 1 or ms[0].close is None or ms[0].hours_left(ctx.now) < 1:
                continue
            legs = exhaustive_legs(ms, p.gap_frac)
            if legs is None:
                continue
            for side in ("Y", "N"):
                asks = [m.ask(side) for m in legs]
                sizes = [m.ask_size(side) for m in legs]
                if any(a is None or not (0 < a < 1) for a in asks) or min(sizes) < 2:
                    continue
                payout = 1.0 if side == "Y" else len(legs) - 1.0
                cost = sum(asks)
                if payout - cost < p.min_net:
                    continue
                qty = int(min(min(sizes) / 2, p.max_event_frac * ctx.equity / cost))
                while qty > 0:
                    fees = sum(ctx.fee(m.id, a, qty) for m, a in zip(legs, asks))
                    if (payout - cost) * qty - fees >= p.min_net * qty * 0.5 and cost * qty + fees <= ctx.cash:
                        break
                    qty -= 1
                if qty >= max(m.min or 1 for m in legs):
                    for m, a in zip(legs, asks):
                        ctx.buy(m.token(side), qty, limit=a, tag="basket")
                    held_ev.add(ev)
                    break
