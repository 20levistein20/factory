"""Short-horizon mean reversion on thin jumps.

A sharp move in a market far from expiry that was not backed by traded volume is more likely noise
(one thin order) than information. We fade it by buying the opposite token, aiming for a partial
retrace, with a time stop and a price stop. Entry needs the expected retrace to beat spread + fees.
"""
from engine.sdk import Strategy


class OverreactionFade(Strategy):
    NAME = "Thin-jump fade"
    DESK = "kalshi"
    THESIS = ("A price jump over a few ticks with almost no volume behind it partly reverses as the book refills. "
              "Wrong if faded positions on average exit below their entry after costs, i.e. jumps without "
              "volume continue as often as they revert.")
    PARAMS = {"window": 5, "min_jump": 0.07, "max_jump": 0.25, "max_vol_frac": 0.01, "min_hours": 72.0,
              "max_spread": 0.03, "min_mid": 0.12, "max_mid": 0.88, "retrace": 0.4, "stop": 0.05,
              "max_ticks": 10, "cooldown": 12, "stake_frac": 0.02, "max_pos": 10, "max_new": 2}

    def on_tick(self, ctx):
        p = self.p
        mem = ctx.memory
        ent = mem.setdefault("ent", {})   # token -> [entry tick, target bid]
        cd = mem.setdefault("cd", {})     # market id -> tick when allowed again
        # 1) exits: target, price stop, time stop
        for tok, pos in list(ctx.positions.items()):
            m = ctx.get(tok)
            e = ent.get(tok)
            if m is None or pos.q <= 0:
                continue
            b = m.bid(tok[-1])
            if e is None:
                e = ent[tok] = [ctx.tick, pos.avg + p.stop]
            why = None
            if b is None:
                why = "time" if ctx.tick - e[0] >= p.max_ticks else None
            elif b >= e[1]:
                why = "target"
            elif b <= pos.avg - p.stop:
                why = "stop"
            elif ctx.tick - e[0] >= p.max_ticks:
                why = "time"
            if why:
                ctx.sell(tok, pos.q, tag=why)
                ent.pop(tok, None)
                cd[m.id] = ctx.tick + p.cooldown
        for k in [k for k, v in cd.items() if v < ctx.tick]:
            cd.pop(k, None)
        # 2) entries
        n_pos, opened = len(ctx.positions), 0
        for m in ctx.markets:
            if opened >= p.max_new or n_pos >= p.max_pos:
                break
            h = m.hours_left(ctx.now)
            if h is None or h < p.min_hours or m.id in cd or m.spread is None or m.spread > p.max_spread:
                continue
            if ctx.pos(m.token("Y")) > 0 or ctx.pos(m.token("N")) > 0:
                continue
            mids = ctx.hist(m.id, "mid", p.window + 1)
            vols = ctx.hist(m.id, "vol", p.window + 1)
            if len(mids) < p.window + 1 or len(vols) < 2 or m.mid is None:
                continue
            if not (p.min_mid <= m.mid <= p.max_mid):
                continue
            jump = mids[-1][1] - mids[0][1]
            if not (p.min_jump <= abs(jump) <= p.max_jump):
                continue
            dv, v0 = vols[-1][1] - vols[0][1], vols[0][1]
            if dv > p.max_vol_frac * max(v0, 1.0) + 5:   # volume confirms the move: do not fade
                continue
            side = "N" if jump > 0 else "Y"             # fade: bet against the jump
            ask = m.ask(side)
            if ask is None:
                continue
            fee1 = ctx.fee(m.id, ask, 100) / 100.0
            if p.retrace * abs(jump) < m.spread + 2 * fee1 + 0.01:
                continue
            qty = int(min(p.stake_frac * ctx.equity / ask, (m.ask_size(side) or 0) / 2.0))
            if qty < max(3, m.min or 1) or qty * ask > ctx.cash:
                continue
            tok = m.token(side)
            ctx.buy(tok, qty, limit=ask, tag="fade")
            ent[tok] = [ctx.tick, ask + p.retrace * abs(jump) - m.spread / 2.0]
            opened += 1
            n_pos += 1
