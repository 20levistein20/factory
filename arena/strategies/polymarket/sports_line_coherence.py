"""Sports game-line coherence (basketball).

One game is listed as a moneyline, a ladder of point spreads and a ladder of totals, each in its own
book. Every leg is a point on one survival curve: P(margin > k) for the spreads and moneyline (k = 0),
P(total > k) for O/U. In probit space that curve is close to a straight line (margin and total are
roughly normal), so each leg gets a fair value from a weighted fit through its SIBLINGS only (the leg
itself is left out). A leg quoted off that curve is stale relative to the books beside it.

Entries: take the ask only when the gap beats the 0.05-rate taker fee; otherwise rest a free maker bid
below fair. Exits: a free maker sell at the fitted fair, an IOC sell if the leg turns rich, else hold to
settlement (games close within hours). Basketball only: football margins pile up on key numbers (3, 7),
so a smooth curve would flag correctly priced legs. No locked pairs: that lane belongs to PO-007.
"""
import math
import re

from engine.sdk import Strategy, norm_cdf, norm_ppf

SPREAD = re.compile(r"^\s*Spread:\s*(.+?)\s*\((-?\d+(?:\.\d+)?)\)")
OU = re.compile(r"O/U\s*(\d+(?:\.\d+)?)")
YN = re.compile(r"\[Y=([^,\]]+),\s*N=([^\]]+)\]")


def ladders(ms):
    """{'mar'|'tot': [(k, prob_of_Y_from_ref_view, market, orient)]} for one game. orient=-1 means the
    market's YES is the complement of the reference-team curve at k."""
    ml, spreads, tots = None, [], []
    for m in ms:
        t = m.title or ""
        if m.yb is None or m.ya is None or m.ya <= m.yb:
            continue
        mid = 0.5 * (m.yb + m.ya)
        y = YN.search(t)
        if not y:
            continue
        s, o = SPREAD.match(t), OU.search(t)
        if s:
            spreads.append((s.group(1).strip(), -float(s.group(2)), mid, m, y.group(1).strip()))
        elif o and y.group(1).strip().lower() == "over":
            tots.append((float(o.group(1)), mid, m, 1))
        elif " vs" in t and not m.leg:
            ml = (y.group(1).strip(), mid, m)
    ref = ml[0] if ml else (spreads[0][4] if spreads else None)
    mar = []
    for _team, k, mid, m, yt in spreads:
        mar.append((k, mid, m, 1) if yt == ref else (-k, 1.0 - mid, m, -1))
    if ml:
        o = 1 if ml[0] == ref else -1
        mar.append((0.0, ml[1] if o == 1 else 1.0 - ml[1], ml[2], o))
    return {"mar": mar, "tot": tots}


def loo_fair(pts, i, p):
    """Fair P(X > k_i) from a distance-weighted probit line through the other points, or None."""
    k0 = pts[i][0]
    oth = [q for j, q in enumerate(pts) if j != i]
    if len(oth) < p.min_sibs or not (min(q[0] for q in oth) < k0 < max(q[0] for q in oth)):
        return None
    ws = [math.exp(-abs(q[0] - k0) / p.bandwidth) for q in oth]
    zs = [norm_ppf(min(0.97, max(0.03, q[1]))) for q in oth]
    sw = sum(ws)
    mx = sum(w * q[0] for w, q in zip(ws, oth)) / sw
    mz = sum(w * z for w, z in zip(ws, zs)) / sw
    sxx = sum(w * (q[0] - mx) ** 2 for w, q in zip(ws, oth))
    if sxx <= 1e-9:
        return None
    b = sum(w * (q[0] - mx) * (z - mz) for w, q, z in zip(ws, oth, zs)) / sxx
    if b >= 0 or not (p.min_sd <= -1.0 / b <= p.max_sd):
        return None                                    # curve not decreasing or implausible spread of outcomes
    return norm_cdf(mz + b * (k0 - mx))


class SportsLineCoherence(Strategy):
    NAME = "PM sports line coherence"
    DESK = "polymarket"
    THESIS = ("Basketball spread and total ladders on Polymarket sit in separate thin books, so individual legs go "
              "stale off the smooth margin/total curve implied by their siblings; buying the cheap side of an off-curve "
              "leg (maker when the gap is under the fee) earns the gap as siblings and settlement pull it back. "
              "Wrong if, over 100+ fills, average settlement or exit value minus entry cost is below zero, i.e. the "
              "fitted sibling curve is no better a forecast than the leg's own quote.")
    PARAMS = {"sports": "nba-,cbb-,wnba-,bkfiba,ncaab", "min_sibs": 2, "bandwidth": 4.0, "min_sd": 6.0,
              "max_sd": 30.0, "max_resid": 0.08, "take_edge": 0.008, "make_edge": 0.02, "min_hours": 0.4,
              "stake_frac": 0.015, "event_frac": 0.05, "max_pos": 30, "max_quotes": 8, "ttl": 2,
              "rich_exit": 0.01, "min_qty": 5, "min_resid": 0.012}

    def on_tick(self, ctx):
        p = self.p
        prefixes = tuple(s for s in str(p.sports).split(",") if s)
        events = {}
        for m in ctx.markets or []:
            try:
                if m.cat != "sports" or m.neg or not m.event or not (m.series or "").startswith(prefixes):
                    continue
                h = m.hours_left(ctx.now)
                if h is not None and h > 0:
                    events.setdefault(m.event, []).append(m)
            except (AttributeError, TypeError):
                continue
        fair = {}                                      # token -> (fair, market, event, hours_left)
        for ev, ms in events.items():
            for name, pts in ladders(ms).items():
                for i, (k, prob, m, orient) in enumerate(pts):
                    if name == "mar" and (k == 0.0 or abs(k) < 2.0):
                        continue                       # no ties in basketball: the curve is kinked near 0
                    f = loo_fair(pts, i, p)
                    if f is None or abs(f - prob) > p.max_resid:
                        continue                       # outlier this large is news or bad data, not staleness
                    fy = f if orient == 1 else 1.0 - f
                    fair[m.token("Y")] = (fy, m, ev, m.hours_left(ctx.now))
                    fair[m.token("N")] = (1.0 - fy, m, ev, m.hours_left(ctx.now))
        # ---- refresh: cancel every resting order, re-place only what the curve still supports
        for o in ctx.resting:
            ctx.cancel(o.id)
        pos = ctx.positions
        n_orders = 0
        ev_cost = {}
        for tok, ps in pos.items():
            q, avg = ps.q or 0, ps.avg or 0
            if q <= 0:
                continue
            m = ctx.get(tok)
            if m is None:
                continue
            ev_cost[m.event] = ev_cost.get(m.event, 0.0) + q * avg
            side = tok[-1]
            bid = m.bid(side)
            fv = fair.get(tok, (None,))[0]
            if bid is not None and fv is not None and bid >= fv + p.rich_exit and bid > avg:
                ctx.sell(tok, q, limit=bid, tag="rich exit")
            else:
                tgt = max(fv if fv is not None else avg + 0.03, avg + 0.01)
                px = round(math.ceil(tgt * 100 - 1e-6) / 100.0, 2)
                if px < 1.0:
                    ctx.sell(tok, q, limit=px, tif="gtc", ttl=p.ttl, tag="exit at curve")
            n_orders += 1
        # ---- entries
        cands = []
        for tok, (fv, m, ev, h) in fair.items():
            if h is None or h < p.min_hours:
                continue
            side, other = tok[-1], m.token("N" if tok[-1] == "Y" else "Y")
            if ctx.pos(tok) > 0 or ctx.pos(other) > 0:
                continue
            ask, bid = m.ask(side), m.bid(side)
            if ask is None or bid is None or ask <= 0 or ask >= 1:
                continue
            take = fv - ask - ctx.fee(m.id, ask, 100) / 100.0
            if take >= p.take_edge and (m.ask_size(side) or 0) >= 2 * p.min_qty:
                cands.append((take, "take", tok, m, ev, ask))
                continue
            tick = m.tick or 0.01
            px = round(math.floor((fv - p.make_edge) / tick + 1e-6) * tick, 4)
            px = min(px, bid)
            if px >= bid - tick and px > 0.02 and fv - 0.5 * (ask + bid) >= p.min_resid:
                cands.append((fv - px - p.make_edge, "make", tok, m, ev, px))
        cands.sort(key=lambda c: -c[0])
        npos, quotes, used_ev = len([1 for v in pos.values() if (v.q or 0) > 0]), 0, set()
        for edge, kind, tok, m, ev, px in cands:
            if npos >= p.max_pos or n_orders >= 24:
                break
            if (ev, tok[-1], kind) in used_ev:
                continue                               # one new bet per event and side each tick
            room = p.event_frac * ctx.equity - ev_cost.get(ev, 0.0)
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
            ev_cost[ev] = ev_cost.get(ev, 0.0) + qty * cost
            used_ev.add((ev, tok[-1], kind))
            npos += 1
            n_orders += 1
        ctx.log("games=%d legs=%d cands=%d quotes=%d" % (len(events), len(fair) // 2, len(cands), quotes))
