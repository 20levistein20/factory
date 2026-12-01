"""Ladder monotone: arbitrage strike ladders whose quotes violate monotonicity.

Within one strike ladder, "above K" markets must satisfy P(above K1) >= P(above K2) for K1 < K2. A ladder
is one subject's strikes: one player's yards, one team's margin, one index at one time. A Kalshi event
often holds many ladders (every player in a props event), and pairing across them is not an arbitrage,
so ladders are keyed by engine.sdk.ladder_key, never by event alone (the 2026-11-30 bug). The pair
YES(K1) + NO(K2) therefore pays at least $1 in every state, and $2 if the price settles between the
strikes. Ladders are quoted strike by strike by different makers, so the books are sometimes
inconsistent; when YES(K1) ask + NO(K2) ask + fees < $1 the pair is a locked profit. We also take
near-locks (worst case a cent or two below $1) when the isotonic-smoothed ladder says the band between
the strikes carries enough probability to make the pair clearly positive in expectation.
"""
from engine.sdk import Strategy, game_key, ladder_key

ABOVE = ("greater", "greater_or_equal")


def isotonic_down(vals):
    """Pool-adjacent-violators fit of a non-increasing sequence (fair P(above K) along the ladder)."""
    blocks = []                                    # [sum, count]
    for v in vals:
        blocks.append([v, 1])
        while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] < blocks[-1][0] / blocks[-1][1]:
            s, c = blocks.pop()
            blocks[-1][0] += s
            blocks[-1][1] += c
    out = []
    for s, c in blocks:
        out += [s / c] * c
    return out


class LadderMonotone(Strategy):
    NAME = "Ladder monotone arb"
    DESK = "kalshi"
    THESIS = ("Strike ladders are quoted market by market, so YES(low K) is sometimes cheaper than YES(high K) can be "
              "sold for; YES(low)+NO(high) pays >= $1 in every state, so buying it under $1 is riskless. Wrong if "
              "locked pairs lose money after fees, i.e. the observed violations are stale quotes that never fill.")
    PARAMS = {
        "min_lock": 0.004,          # locked profit per pair after fees
        "near_tol": 0.015,          # worst-case loss per pair accepted for a near-lock
        "min_ev": 0.03,             # expected profit per pair (smoothed band mass) for a near-lock
        "lock_frac": 0.10, "near_frac": 0.03,   # equity committed per pair trade
        "event_frac": 0.30,         # per game, both legs together: inside the 35% game limit so legs fill alike
        "min_hours": 0.5, "max_new": 4, "min_qty": 5,
        "unwind_gain": 0.005,       # sell the pair early if bids beat expected settlement by this
    }

    def ladders(self, ctx):
        ev = {}
        for m in ctx.markets:
            s = m.strike or {}
            k = s.get("floor")
            if s.get("type") not in ABOVE or k is None or not m.event or m.id is None:
                continue
            h = m.hours_left(ctx.now)
            if h is None or h < self.p.min_hours:
                continue
            ev.setdefault(ladder_key(m) + (s.get("type"),), []).append((float(k), m))
        out = {}
        for e, rows in ev.items():
            rows.sort(key=lambda r: r[0])
            mids = [m.mid for _, m in rows]
            if len(rows) < 2 or any(x is None for x in mids):
                continue
            out[e] = (rows, isotonic_down(mids))
        return out

    def reconcile(self, ctx):
        """Keep pairs balanced, unwind rich pairs, forget settled ones."""
        keep = []
        for pr in ctx.memory.get("pairs", []):
            a, b = pr.get("a"), pr.get("b")
            qa, qb = ctx.pos(a), ctx.pos(b)
            if qa <= 0 and qb <= 0:
                continue
            ma, mb = ctx.get(a), ctx.get(b)
            if ma is None or mb is None:
                keep.append(pr)                     # one leg settled or venue down: let settlement finish
                continue
            if ladder_key(ma) != ladder_key(mb):    # not one ladder: never a lock, close both legs
                for tok, mk_, qq in ((a, ma, qa), (b, mb, qb)):
                    if qq > 0 and mk_.bid(tok[-1]) is not None:
                        ctx.sell(tok, qq, tag="mispair unwind")
                continue
            q = min(qa, qb)
            if qa != qb:                            # partial fill: sell the naked excess at the bid
                big, bq = (a, qa - q) if qa > qb else (b, qb - q)
                if ctx.get(big) is not None and ctx.get(big).bid(big[-1]) is not None:
                    ctx.sell(big, bq, tag="rebalance")
            yb_lo, nb_hi = ma.bid("Y"), mb.bid("N")
            band = pr.get("band", 0.0)
            if q > 0 and yb_lo is not None and nb_hi is not None:
                net = yb_lo + nb_hi - (ctx.fee(ma.id, yb_lo, q) + ctx.fee(mb.id, nb_hi, q)) / q
                if net >= 1.0 + band + self.p.unwind_gain:
                    ctx.sell(a, q, tag="unwind rich")
                    ctx.sell(b, q, tag="unwind rich")   # keep tracking: a partial fill is rebalanced next tick
            pr["q"] = q
            keep.append(pr)
        ctx.memory["pairs"] = keep
        return keep

    def on_tick(self, ctx):
        p = self.p
        fits = self.ladders(ctx)
        pairs = self.reconcile(ctx)
        used = set()
        for pr in pairs:
            used.update((pr["a"][:-2], pr["b"][:-2]))
        equity = ctx.equity or 0.0
        cash = ctx.cash
        if equity <= 0:
            return
        ev_cost = {}
        for tok, pos in ctx.positions.items():
            if pos.ev:
                g = game_key(pos.ev)
                ev_cost[g] = ev_cost.get(g, 0.0) + (pos.q or 0) * (pos.avg or 0)
        best = []
        for e, (rows, fit) in fits.items():
            top = None
            for i in range(len(rows)):
                lo = rows[i][1]
                ya = lo.ask("Y")
                if ya is None or lo.id in used:
                    continue
                for j in range(i + 1, len(rows)):
                    hi = rows[j][1]
                    na = hi.ask("N")
                    if na is None or hi.id in used or rows[j][0] <= rows[i][0]:
                        continue
                    # per-contract fee at a 100-lot as a screen; exact fees are checked at sizing
                    cost = ya + na + (ctx.fee(lo.id, ya, 100) + ctx.fee(hi.id, na, 100)) / 100.0
                    lock = 1.0 - cost
                    band = max(0.0, fit[i] - fit[j])
                    locked = lock >= p.min_lock
                    near = lock >= -p.near_tol and lock + band >= p.min_ev
                    if not (locked or near):
                        continue
                    key = (1 if locked else 0, lock if locked else lock + band)
                    if top is None or key > top[0]:
                        top = (key, lo, hi, ya, na, band, locked)
            if top:
                best.append((e,) + top)
        best.sort(key=lambda r: r[1], reverse=True)
        opened = 0
        for e, key, lo, hi, ya, na, band, locked in best:
            if opened >= p.max_new:
                break
            g = game_key(lo.event)
            room = p.event_frac * equity - ev_cost.get(g, 0.0)
            budget = min((p.lock_frac if locked else p.near_frac) * equity, room, cash)
            # takers get at most half the displayed size; both legs must fill the same amount
            qty = int(min(budget / (ya + na), 0.5 * lo.ask_size("Y"), 0.5 * hi.ask_size("N")))
            if qty < max(p.min_qty, lo.min or 1, hi.min or 1):
                continue
            fees = ctx.fee(lo.id, ya, qty) + ctx.fee(hi.id, na, qty)
            per = ya + na + fees / qty
            if (1.0 - per) < (p.min_lock if locked else -p.near_tol) or qty * per > cash:
                continue
            a, b = lo.token("Y"), hi.token("N")
            ctx.buy(a, qty, limit=ya, tag="ladder lock" if locked else "ladder near")
            ctx.buy(b, qty, limit=na, tag="ladder lock" if locked else "ladder near")
            ctx.memory.setdefault("pairs", []).append({"a": a, "b": b, "q": qty, "c": round(per, 4),
                                                       "band": round(band, 4)})
            used.update((lo.id, hi.id))
            cash -= qty * per
            ev_cost[g] = ev_cost.get(g, 0.0) + qty * per
            opened += 1
        ctx.log(f"ladders={len(fits)} pairs={len(ctx.memory.get('pairs', []))} new={opened}")
