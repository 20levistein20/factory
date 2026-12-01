"""Final-hours drift follower for Polymarket.

In the last 3-40 hours before close, a mid that has stepped one way for several ticks while dollar
volume accelerates is usually information being absorbed by a slow book. Follow it with a small taker
position (Y on up-drift, N on down-drift); exit on a stop, a trailing stop, a time limit or before close.
Crypto threshold/touch markets are skipped (they follow spot, not information flow).
"""
from engine.sdk import Strategy


class FinalHoursDrift(Strategy):
    NAME = "Final-hours drift"
    DESK = "polymarket"
    THESIS = ("A steady one-way drift on accelerating dollar volume in the last 3-40 hours keeps going because "
              "late information reaches the book slowly; takers on the other side are stale quotes. Wrong if "
              "followers' average exit is below entry after fees, i.e. late drifts are already priced or revert.")
    PARAMS = {"window": 8, "min_hours": 3.0, "max_hours": 40.0, "min_move": 0.03, "max_move": 0.20,
              "min_dir_frac": 0.7, "vol_accel": 1.3, "min_dvol": 300.0, "max_spread": 0.03,
              "min_mid": 0.2, "max_mid": 0.8, "trail": 0.035, "stop": 0.04, "exit_hours": 1.5,
              "max_hold_ticks": 24, "stake_frac": 0.02, "max_pos": 10, "max_new": 2, "cooldown": 8}

    def on_tick(self, ctx):
        p = self.p
        mem = ctx.memory
        peak = mem.setdefault("peak", {})
        t0 = mem.setdefault("t0", {})
        cd = mem.setdefault("cd", {})
        # 1) exits
        for tok, pos in list(ctx.positions.items()):
            m = ctx.get(tok)
            if m is None or pos.q <= 0:
                continue
            b = m.bid(tok[-1])
            if b is None:
                continue
            h = m.hours_left(ctx.now)
            pk = peak[tok] = max(peak.get(tok, pos.avg), b)
            t0.setdefault(tok, ctx.tick)
            why = None
            if b <= pos.avg - p.stop:
                why = "stop"
            elif pk > pos.avg and pk - b >= p.trail:
                why = "trail"
            elif ctx.tick - t0[tok] >= p.max_hold_ticks:
                why = "time"
            elif h is not None and h < p.exit_hours:
                why = "pre-close"
            if why:
                ctx.sell(tok, pos.q, tag=why)
                peak.pop(tok, None)
                t0.pop(tok, None)
                cd[m.id] = ctx.tick + p.cooldown
        for k in [k for k in peak if ctx.pos(k) <= 0]:
            peak.pop(k, None)
            t0.pop(k, None)
        for k in [k for k, v in cd.items() if v < ctx.tick]:
            cd.pop(k, None)
        # 2) entries
        cands = []
        for m in ctx.markets:
            h = m.hours_left(ctx.now)
            if h is None or not (p.min_hours <= h <= p.max_hours) or m.id in cd:
                continue
            if m.und or m.mid is None or m.spread is None or m.spread > p.max_spread:
                continue
            if not (p.min_mid <= m.mid <= p.max_mid):
                continue
            mids = [v for _, v in ctx.hist(m.id, "mid", p.window + 1) if v is not None]
            vols = [v for _, v in ctx.hist(m.id, "vol", p.window + 1) if v is not None]
            if len(mids) < p.window + 1 or len(vols) < p.window + 1:
                continue
            move = mids[-1] - mids[0]
            if not (p.min_move <= abs(move) <= p.max_move):
                continue
            steps = [b - a for a, b in zip(mids, mids[1:]) if abs(b - a) > 1e-9]
            same = sum(1 for s in steps if s * move > 0)
            if len(steps) < 3 or same < p.min_dir_frac * len(steps):
                continue
            half = len(vols) // 2
            early, late = vols[half] - vols[0], vols[-1] - vols[half]
            if late < p.min_dvol or late < p.vol_accel * max(early, 1.0):
                continue
            side = "Y" if move > 0 else "N"
            ask = m.ask(side)
            if ask is None:
                continue
            fee1 = ctx.fee(m.id, ask, 100) / 100.0
            if abs(move) * 0.5 < m.spread + 2 * fee1:
                continue
            cands.append((abs(move) - m.spread - 2 * fee1, m, side, ask))
        cands.sort(key=lambda c: -c[0])
        n_pos, opened = len(ctx.positions), 0
        for _, m, side, ask in cands:
            if opened >= p.max_new or n_pos >= p.max_pos:
                break
            if ctx.pos(m.token("Y")) > 0 or ctx.pos(m.token("N")) > 0:
                continue
            qty = int(min(p.stake_frac * ctx.equity / ask, (m.ask_size(side) or 0) / 2.0))
            if qty < max(5, m.min or 1) or qty * ask > ctx.cash:
                continue
            tok = m.token(side)
            ctx.buy(tok, qty, limit=ask, tag="drift")
            peak[tok] = ask
            t0[tok] = ctx.tick
            opened += 1
            n_pos += 1
