"""Range versus threshold: a KXBTC/KXETH bucket [a,b) equals above(a) minus above(b).

Bucket and threshold events close together on one reference price, so for a bucket with floor f and
cap c the matching thresholds are "greater" markets of the same underlying and close with strike
f-0.01 (lower) and c (upper). Three-leg sets then pay a fixed amount in every outcome:
  YES(bucket)+NO(above lo)+YES(above hi) = $1,  NO(bucket)+YES(above lo)+NO(above hi) = $2.
"""
from engine.sdk import Strategy

SERIES = {"KXBTC": "KXBTCD", "KXETH": "KXETHD"}


class RangeThreshold(Strategy):
    NAME = "Range vs threshold arb"
    DESK = "kalshi"
    THESIS = ("A crypto range bucket and the two same-close threshold markets at its edges settle on one "
              "price, so bucket + opposite threshold legs pay a fixed $1 or $2; buying a set under its "
              "payout after ceil-fees and ask spread locks profit from stale quotes in separate books. "
              "Wrong if sets we buy settle below payout, i.e. edges that look matched are not.")
    PARAMS = {"min_net": 0.01, "tol": 0.006, "max_set_frac": 0.06, "max_sets": 4,
              "min_hours": 0.5, "min_size": 4}

    def on_tick(self, ctx):
        p = self.p
        thr, buckets = {}, []
        for m in ctx.markets or []:
            s = m.strike or {}
            if m.close is None or not m.id or m.series is None:
                continue
            if m.series in SERIES and s.get("type") == "between":
                if s.get("floor") is not None and s.get("cap") is not None:
                    buckets.append(m)
            elif m.series in SERIES.values() and s.get("type") == "greater" and s.get("floor") is not None:
                thr.setdefault((m.series, m.close), []).append((float(s["floor"]), m))
        held = set(ctx.positions)
        cands = []
        for b in buckets:
            rows = thr.get((SERIES[b.series], b.close))
            h = b.hours_left(ctx.now)
            if not rows or h is None or h < p.min_hours:
                continue
            lo = [m for k, m in rows if abs(k - (b.strike["floor"] - 0.01)) <= p.tol]
            hi = [m for k, m in rows if abs(k - b.strike["cap"]) <= p.tol]
            if not lo or not hi or lo[0].id == hi[0].id:
                continue
            for side, payout in (("Y", 1.0), ("N", 2.0)):
                legs = [(b, side), (lo[0], "N" if side == "Y" else "Y"), (hi[0], side)]
                asks = [m.ask(sd) for m, sd in legs]
                sizes = [m.ask_size(sd) for m, sd in legs]
                if any(a is None or not (0 < a < 1) for a in asks) or any(z is None or z < p.min_size for z in sizes):
                    continue
                if any(m.token(sd) in held for m, sd in legs):
                    continue
                cost = sum(asks)
                qty = int(min(min(sizes) / 2, p.max_set_frac * ctx.equity / cost))
                while qty > 0:
                    fees = sum(ctx.fee(m.id, a, qty) for (m, _), a in zip(legs, asks))
                    if (payout - cost) - fees / qty >= p.min_net:
                        break
                    qty -= 1
                if qty >= max([m.min or 1 for m, _ in legs]):
                    net = (payout - cost) - fees / qty
                    cands.append((net / cost, net, payout, legs, asks, qty))
        cands.sort(key=lambda c: -c[0])
        used, n = set(), 0
        used, n, cash = set(), 0, ctx.cash
        for _, net, payout, legs, asks, qty in cands:
            ids = {m.id for m, _ in legs}
            if n >= p.max_sets or ids & used:
                continue
            cost = sum(asks)
            while qty > 0 and (cost + 0.02) * qty > cash:
                qty -= 1
            if qty < max([m.min or 1 for m, _ in legs]):
                continue
            for (m, sd), a in zip(legs, asks):
                ctx.buy(m.token(sd), qty, limit=a, tag="rt")
            cash -= (cost + 0.02) * qty
            used |= ids
            n += 1
            ctx.log("set %s x%d net %.3f" % (legs[0][0].id[-18:], qty, net))
