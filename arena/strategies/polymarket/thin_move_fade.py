"""Short-horizon fade of price jumps that happened on thin volume.

A multi-cent jump in a few ticks with almost no dollars traded is usually one small order walking a
thin book, not information, so part of it tends to retrace. We buy the opposite token, require the
expected retrace to beat spread plus fees, and exit on a retrace target, a price stop or a time stop.
"""
from engine.sdk import Strategy


class ThinMoveFade(Strategy):
    NAME = "Thin-volume move fade"
    DESK = "polymarket"
    THESIS = ("Price jumps on tiny traded volume are mostly noise from thin books and partly retrace within hours. "
              "Wrong if the price keeps going the jump's way, i.e. fades lose on average after costs.")
    PARAMS = {"lookback": 4, "min_jump": 0.04, "max_window_vol": 800, "min_vol24": 3000, "lo": 0.12, "hi": 0.88,
              "max_spread": 0.015, "retrace": 0.5, "edge_mult": 1.5, "stop": 0.04, "max_ticks": 8,
              "cooldown_s": 6 * 3600, "stake_frac": 0.02, "max_positions": 8, "max_new": 2, "min_qty": 5}

    def on_tick(self, ctx):
        p = self.p
        mem = ctx.memory.setdefault("fade", {})
        cool = ctx.memory.setdefault("cool", {})
        for k in [k for k, t in cool.items() if ctx.now - t > p.cooldown_s]:
            del cool[k]
        # 1) exits: target, price stop, time stop
        for tok, pos in ctx.positions.items():
            m = ctx.get(tok)
            info = mem.get(tok)
            if m is None or pos.q <= 0:
                continue
            side = tok[-1]
            bid = m.bid(side)
            if info is None:                      # unknown origin (e.g. memory lost): do not hold forever
                ctx.sell(tok, pos.q, tag="orphan")
                continue
            mid = m.mid if side == "Y" else (None if m.mid is None else 1.0 - m.mid)
            aged = ctx.now - info["t"] >= p.max_ticks * 1800
            hit = mid is not None and mid >= info["target"]
            stopped = bid is not None and bid <= pos.avg - p.stop
            if hit or stopped or aged:
                ctx.sell(tok, pos.q, tag="target" if hit else "stop" if stopped else "time")
        for tok in [t for t in mem if ctx.pos(t) <= 0]:
            del mem[tok]
        # 2) entries
        n_pos = len(mem)
        cands = []
        for m in ctx.markets:
            if (m.vol24 or 0) < p.min_vol24 or m.spread is None or m.spread > p.max_spread or m.id in cool:
                continue
            h = m.hours_left(ctx.now)
            if h is not None and h < 24:           # near resolution moves are information
                continue
            mids = ctx.hist(m.id, "mid", p.lookback + 1)
            vols = ctx.hist(m.id, "vol", p.lookback + 1)
            if len(mids) < p.lookback + 1 or len(vols) < p.lookback + 1:
                continue
            if mids[-1][0] - mids[0][0] > (p.lookback + 2) * 1800 * 1.5:     # gaps in the data: skip
                continue
            jump = mids[-1][1] - mids[0][1]
            wvol = vols[-1][1] - vols[0][1]
            if abs(jump) < p.min_jump or wvol > p.max_window_vol or wvol < 0:
                continue
            if not (p.lo <= mids[-1][1] <= p.hi):
                continue
            cands.append((abs(jump) / (wvol + 100.0), m, jump))
        cands.sort(key=lambda c: -c[0])
        opened = 0
        for _, m, jump in cands:
            if opened >= p.max_new or n_pos >= p.max_positions:
                break
            side = "N" if jump > 0 else "Y"        # fade: bet against the direction of the jump
            ask = m.ask(side)
            if ask is None or ctx.pos(m.token("Y")) > 0 or ctx.pos(m.token("N")) > 0:
                continue
            fee_c = ctx.fee(m.id, ask, 100) / 100.0
            gain = p.retrace * abs(jump)
            if gain < p.edge_mult * (m.spread + 2 * fee_c):      # half-spread in, half-spread out, fee in
                continue
            tok = m.token(side)
            qty = int(min(p.stake_frac * ctx.equity, ctx.cash) / (ask + fee_c))
            qty = min(qty, int(m.ask_size(side) / 2.0))
            if qty >= max(p.min_qty, m.min or 1):
                held_mid = m.mid if side == "Y" else 1.0 - m.mid
                mem[tok] = {"t": ctx.now, "target": held_mid + gain}
                cool[m.id] = ctx.now
                ctx.buy(tok, qty, limit=ask, tag="fade")
                opened += 1
                n_pos += 1
