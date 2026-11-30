"""Event dispersion: statistical single-leg bets inside neg-risk (mutually exclusive) events.

YES mids of a complete event sum to ~1. We only look at events whose sum was healthy a few
ticks ago (so incomplete events with a structural gap are ignored) and that are now off by
several cents after a leg moved. Siblings tend to catch up, so the leg(s) most likely to
re-price are traded: N on rich legs (sum > 1) or Y on cheap legs (sum < 1). The expected
move per leg is the deviation times a share (mover gets a bigger share, siblings split the
rest pro rata). Entry needs that move to beat spread + both fees. Exit when the sum
normalises, on a stop, or on a time stop.
"""
from engine.sdk import Strategy


def event_rows(ctx, p):
    """{event: [(market, mid_now, mid_then)]} for complete, data-rich neg-risk events."""
    groups = {}
    for m in ctx.markets:
        if m.neg == 1 and m.event:
            groups.setdefault(m.event, []).append(m)
    out = {}
    lb = p.lookback
    for ev, ms in groups.items():
        if not (p.min_legs <= len(ms) <= p.max_legs):
            continue
        rows = []
        for m in ms:
            s = ctx.hist(m.id, "mid")
            if m.mid is None or len(s) < lb + 1 or s[-1 - lb][1] is None:
                rows = None
                break
            rows.append((m, m.mid, s[-1 - lb][1]))
        if rows:
            out[ev] = rows
    return out


class EventDispersion(Strategy):
    NAME = "Event sum dispersion"
    DESK = "polymarket"
    THESIS = ("After one leg of a mutually exclusive event moves, the sum of YES mids is off 1 for a while because "
              "siblings reprice slowly; single legs then drift toward the normalised sum. Wrong if the deviation "
              "persists or widens after entry (no mean reversion of the sum) on average.")
    PARAMS = {"lookback": 4, "base_tol": 0.03, "min_dev": 0.05, "exit_dev": 0.015, "mover_share": 0.5,
              "margin": 1.3, "min_px": 0.06, "max_px": 0.94, "max_spread": 0.03, "min_vol24": 1000,
              "min_hours": 12, "min_legs": 3, "max_legs": 12, "per_event": 2, "time_stop": 10,
              "stop": 0.04, "stake_frac": 0.015, "max_pos": 12, "max_new": 3}

    def on_tick(self, ctx):
        p = self.p
        ent = ctx.memory.get("ent") or {}
        evs = event_rows(ctx, p)
        devs = {ev: sum(r[1] for r in rows) - 1.0 for ev, rows in evs.items()}
        # 1) exits
        for tok, pos in ctx.positions.items():
            m = ctx.get(tok)
            info = ent.get(tok) or {"t": ctx.tick}
            ent.setdefault(tok, info)
            bid = m.bid(tok[-1]) if m is not None else None
            if bid is None or pos.q <= 0:
                continue
            d = devs.get(m.event)
            if (d is not None and abs(d) <= p.exit_dev) or bid <= pos.avg - p.stop or ctx.tick - info["t"] >= p.time_stop:
                ctx.sell(tok, pos.q, tag="exit")
                ent.pop(tok, None)
        for tok in list(ent):
            if ctx.pos(tok) <= 0:
                ent.pop(tok, None)
        # 2) entries
        cands = []
        for ev, rows in evs.items():
            dev = devs[ev]
            then = sum(r[2] for r in rows)
            if abs(then - 1.0) > p.base_tol or abs(dev) < p.min_dev:
                continue
            side = "N" if dev > 0 else "Y"
            top = max(rows, key=lambda r: abs(r[1] - r[2]))
            mover, mover_mid = top[0].id, top[1]
            tot = sum(r[1] for r in rows)
            rest = max(tot - mover_mid, 1e-9)
            for m, now_mid, _ in rows:
                share = p.mover_share if m.id == mover else (1.0 - p.mover_share) * now_mid / rest
                exp_move = abs(dev) * share
                ask, h = m.ask(side), m.hours_left(ctx.now)
                if ask is None or h is None or h < p.min_hours or m.spread is None or m.spread > p.max_spread:
                    continue
                if not (p.min_px <= now_mid <= p.max_px) or (m.vol24 or 0) < p.min_vol24:
                    continue
                cost = m.spread + ctx.fee(m.id, ask, 100) / 100.0 + ctx.fee(m.id, ask + exp_move, 100) / 100.0
                if exp_move >= p.margin * cost:
                    cands.append((exp_move / cost, ev, m, side, ask, exp_move))
        cands.sort(key=lambda c: -c[0])
        n = len(ctx.positions)
        opened = 0
        per = {}
        held_ev = {ctx.get(t).event for t in ctx.positions if ctx.get(t) is not None}
        for _, ev, m, side, ask, exp_move in cands:
            if opened >= p.max_new or n + opened >= p.max_pos:
                break
            if per.get(ev, 0) >= p.per_event or ev in held_ev:
                continue
            if ctx.pos(m.token("Y")) > 0 or ctx.pos(m.token("N")) > 0:
                continue
            qty = int(min(p.stake_frac * ctx.equity, ctx.cash) / ask)
            qty = min(qty, int(m.ask_size(side) * 0.5))
            if qty >= max(m.min or 1, 5):
                ctx.buy(m.token(side), qty, limit=ask, tag="disp")
                ent[m.token(side)] = {"t": ctx.tick}
                per[ev] = per.get(ev, 0) + 1
                opened += 1
        ctx.memory["ent"] = ent
