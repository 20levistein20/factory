"""Crypto ladder coherence (relative value inside one Polymarket crypto strike ladder).

Polymarket lists each strike of a crypto ladder ("above $X on <date>", "reach $X", "dip to $X", same
underlying, same close) as its own book. Every leg is one point on a single smooth curve of probability
against log-strike. Each leg gets a fair value from its SIBLINGS only (the leg is left out): a cubic /
quadratic Lagrange fit in logit space through up to two siblings on each side, cross-checked against
plain linear interpolation between the two nearest siblings. When the two fits disagree the curve is too
bent there to judge (short-dated ladders near the money) and the leg is skipped. No external volatility,
no option chain (that is PO-001), no locked pairs (PO-007), crypto only (PO-021 does basketball).

Entries: take the ask when the conservative fair beats ask + taker fee by take_edge; otherwise rest a free
maker bid one tick above the bid when the gap is at least make_edge. Exits: sell when the leg is back on
the curve, IOC if it turns rich, a time stop after max_hold_h, else settlement.
"""
import math

from engine.sdk import Strategy

TYPES = ("greater", "touch_up", "touch_down")


def logit(p):
    p = min(0.995, max(0.005, p))
    return math.log(p / (1.0 - p))


def inv_logit(z):
    z = max(-30.0, min(30.0, z))
    return 1.0 / (1.0 + math.exp(-z))


def lagrange(xs, ys, x0):
    s = 0.0
    for i, (xi, yi) in enumerate(zip(xs, ys)):
        w = 1.0
        for j, xj in enumerate(xs):
            if j != i:
                w *= (x0 - xj) / (xi - xj)
        s += w * yi
    return s


def ladder_fair(pts, i, p):
    """(lo, hi) fair band for leg i from its siblings, or None. pts sorted by log-strike: (x, mid, m)."""
    x0 = pts[i][0]
    lo = [q for q in pts[max(0, i - 2):i] if p.sib_lo <= q[1] <= 1 - p.sib_lo]
    hi = [q for q in pts[i + 1:i + 3] if p.sib_lo <= q[1] <= 1 - p.sib_lo]
    if not lo or not hi or len(lo) + len(hi) < 3:
        return None
    sib = lo + hi
    ys = [logit(q[1]) for q in sib]
    d = [b - a for a, b in zip(ys, ys[1:])]
    if not (all(v > 0 for v in d) or all(v < 0 for v in d)):
        return None                                   # siblings not monotone: bad data or PO-007's lane
    a, b = lo[-1], hi[0]
    if abs(logit(b[1]) - logit(a[1])) > p.max_gap:
        return None                                   # curve too steep between the neighbours to interpolate
    lin = inv_logit(logit(a[1]) + (logit(b[1]) - logit(a[1])) * (x0 - a[0]) / (b[0] - a[0]))
    poly = inv_logit(lagrange([q[0] for q in sib], ys, x0))
    if abs(poly - lin) > p.max_disagree:
        return None
    return min(poly, lin), max(poly, lin)


class CryptoLadderCoherence(Strategy):
    NAME = "PM crypto ladder coherence"
    DESK = "polymarket"
    THESIS = ("Polymarket crypto strike ladders trade each strike in its own thin book, so single legs go stale off "
              "the smooth log-strike curve set by their sibling legs; buying the cheap side of an off-curve leg earns "
              "the gap as it is pulled back to its neighbours. Wrong if, over 100+ fills, exit or settlement value "
              "minus entry cost averages below zero, i.e. the leave-one-out sibling fit forecasts no better than the "
              "leg's own quote.")
    PARAMS = {"min_hours": 6.0, "max_hours": 900.0, "sib_lo": 0.02, "judge_lo": 0.04, "max_gap": 3.0,
              "max_disagree": 0.015, "max_resid": 0.08, "max_spread": 0.03, "take_edge": 0.012,
              "make_edge": 0.02, "exit_margin": 0.0, "rich_exit": 0.01, "stake_frac": 0.02, "event_frac": 0.06,
              "max_pos": 30, "max_quotes": 6, "ttl": 2, "min_qty": 5, "max_hold_h": 96.0}

    def on_tick(self, ctx):
        p = self.p
        mem = ctx.memory
        held_t = mem.get("t") or {}
        fams = {}
        for m in ctx.markets or []:
            try:
                st = m.strike or {}
                t = st.get("type")
                if m.cat != "crypto" or t not in TYPES or not m.event or not m.und:
                    continue
                k = st.get("floor") if t != "touch_down" else st.get("cap")
                if k is None or k <= 0 or m.yb is None or m.ya is None or m.ya <= m.yb:
                    continue
                h = m.hours_left(ctx.now)
                if h is None or h < p.min_hours or h > p.max_hours:
                    continue
                fams.setdefault((m.event, m.und, t), []).append((math.log(k), 0.5 * (m.yb + m.ya), m))
            except (AttributeError, TypeError, ValueError):
                continue
        fair = {}                                     # token -> (fair_lo, fair_hi, market) in that token's terms
        for key, pts in fams.items():
            pts.sort(key=lambda q: q[0])
            if len(pts) < 4 or len(set(q[0] for q in pts)) < len(pts):
                continue
            for i, (x, mid, m) in enumerate(pts):
                if not p.judge_lo <= mid <= 1 - p.judge_lo:
                    continue
                band = ladder_fair(pts, i, p)
                if band is None or abs(0.5 * (band[0] + band[1]) - mid) > p.max_resid:
                    continue
                fair[m.token("Y")] = (band[0], band[1], m)
                fair[m.token("N")] = (1.0 - band[1], 1.0 - band[0], m)
        for o in ctx.resting:
            ctx.cancel(o.id)
        pos = ctx.positions
        n_orders, ev_cost, live = 0, {}, {}
        for tok, ps in pos.items():
            q, avg = ps.q or 0, ps.avg or 0
            m = ctx.get(tok)
            if q <= 0 or m is None:
                continue
            live[tok] = held_t.get(tok, ctx.now)
            ev_cost[m.event] = ev_cost.get(m.event, 0.0) + q * avg
            side = tok[-1]
            bid = m.bid(side)
            fv = fair.get(tok)
            age_h = (ctx.now - live[tok]) / 3600.0
            if bid is None:
                continue
            if fv is not None and bid >= fv[1] + p.rich_exit:
                ctx.sell(tok, q, limit=bid, tag="rich exit")
            elif fv is not None and bid >= fv[0] - p.exit_margin and bid > avg:
                ctx.sell(tok, q, limit=bid, tag="back on curve")
            elif age_h >= p.max_hold_h:
                ctx.sell(tok, q, limit=bid, tag="time stop")
            else:
                tgt = max(fv[0] if fv is not None else avg + 0.03, avg + 0.01)
                tk = m.tick or 0.01
                px = round(math.ceil(tgt / tk - 1e-6) * tk, 4)
                if px < 1.0:
                    ctx.sell(tok, q, limit=px, tif="gtc", ttl=p.ttl, tag="exit at curve")
            n_orders += 1
        cands = []
        for tok, (flo, fhi, m) in fair.items():
            side = tok[-1]
            if tok in live or m.token("N" if side == "Y" else "Y") in live:
                continue
            ask, bid = m.ask(side), m.bid(side)
            if ask is None or bid is None or not 0 < ask < 1 or ask - bid > p.max_spread:
                continue
            take = flo - ask - ctx.fee(m.id, ask, 100) / 100.0
            if take >= p.take_edge and (m.ask_size(side) or 0) >= 2 * p.min_qty:
                cands.append((take, "take", tok, m, ask))
                continue
            tk = m.tick or 0.01
            px = round(bid + tk, 4)
            if px < ask and flo - px >= p.make_edge and px > 0.02:
                cands.append((flo - px - p.make_edge, "make", tok, m, px))
        cands.sort(key=lambda c: -c[0])
        npos, quotes, used = len(live), 0, set()
        for edge, kind, tok, m, px in cands:
            if npos >= p.max_pos or n_orders >= 24:
                break
            if m.id in used:
                continue
            room = p.event_frac * ctx.equity - ev_cost.get(m.event, 0.0)
            cost = px + (ctx.fee(m.id, px, 100) / 100.0 if kind == "take" else 0.0)
            qty = int(min(p.stake_frac * ctx.equity, room, 0.9 * ctx.cash) / cost)
            if kind == "take":
                qty = min(qty, int(0.5 * (m.ask_size(tok[-1]) or 0)))
            if qty < max(p.min_qty, m.min or 1):
                continue
            if kind == "take":
                ctx.buy(tok, qty, limit=px, tag="off-curve take")
            else:
                if quotes >= p.max_quotes:
                    continue
                ctx.buy(tok, qty, limit=px, tif="gtc", ttl=p.ttl, tag="off-curve bid")
                quotes += 1
            live.setdefault(tok, ctx.now)
            ev_cost[m.event] = ev_cost.get(m.event, 0.0) + qty * cost
            used.add(m.id)
            npos += 1
            n_orders += 1
        mem["t"] = live
        ctx.log("ladders=%d legs=%d cands=%d quotes=%d" % (len(fams), len(fair) // 2, len(cands), quotes))
