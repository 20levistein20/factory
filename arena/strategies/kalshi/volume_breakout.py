"""Breakout with volume confirmation: follow range breaks that come with a surge in traded volume.

A mid that exits its trailing range (plus a buffer) while the latest volume increment is several
times the usual increment suggests informed flow; we buy the YES or NO token in the break direction.
Exits: stop under entry, profit target, and a hard time limit. Volume is lifetime contracts, so we
difference it.
"""
from engine.sdk import Strategy, kelly_binary
import statistics


class VolumeBreakout(Strategy):
    NAME = "Volume Breakout"
    DESK = "kalshi"
    THESIS = ("A price break out of its 24-tick range on a volume surge reflects informed flow that keeps "
              "drifting for a few hours, more than the spread and fee cost. Wrong if post-break returns at "
              "our exits average below zero after costs, i.e. breaks mean-revert.")
    PARAMS = {"lookback": 24, "min_hist": 12, "buffer": 0.02, "vol_mult": 4.0, "min_surge": 40, "max_spread": 0.03,
              "min_px": 0.12, "max_px": 0.88, "stake_frac": 0.02, "max_positions": 12, "max_new": 3,
              "stop": 0.04, "target": 0.07, "max_hold_h": 6, "assumed_edge": 0.025, "cooldown_h": 6}

    def on_tick(self, ctx):
        p = self.p
        ent = ctx.memory.setdefault("ent", {})
        cool = ctx.memory.setdefault("cool", {})
        for k in [k for k, t in cool.items() if ctx.now - t > p.cooldown_h * 3600]:
            del cool[k]
        held = {t for t in ctx.positions if ctx.pos(t) > 0}
        for k in [k for k in ent if k not in held]:
            del ent[k]
        # 1) exits
        for tok in held:
            m = ctx.get(tok)
            pos = ctx.positions[tok]
            bid = m.bid(tok[-1]) if m is not None else None
            if bid is None:
                continue
            t0 = ent.get(tok, ctx.now)
            ent.setdefault(tok, ctx.now)
            why = None
            if bid <= pos.avg - p.stop:
                why = "stop"
            elif bid >= pos.avg + p.target:
                why = "target"
            elif ctx.now - t0 >= p.max_hold_h * 3600:
                why = "time"
            if why:
                ctx.sell(tok, pos.q, tag=why)
                cool[tok[:-2]] = ctx.now
        # 2) entries
        n = len(held)
        cands = []
        for m in ctx.markets:
            if m.id in cool or m.yb is None or m.ya is None or m.spread is None or m.spread > p.max_spread:
                continue
            h = m.hours_left(ctx.now)
            if h is None or h < 12:
                continue
            mid = ctx.hist(m.id, "mid", p.lookback + 1)
            vol = ctx.hist(m.id, "vol", p.lookback + 1)
            if len(mid) < p.min_hist or len(vol) < p.min_hist:
                continue
            prior = [v for _, v in mid[:-1]]
            cur = mid[-1][1]
            dv = [b[1] - a[1] for a, b in zip(vol, vol[1:]) if a[1] is not None and b[1] is not None and b[1] >= a[1]]
            if len(dv) < p.min_hist - 2:
                continue
            surge, base = dv[-1], statistics.median(dv[:-1])
            if surge < p.min_surge or surge < p.vol_mult * max(base, 1.0):
                continue
            if cur > max(prior) + p.buffer:
                side = "Y"
            elif cur < min(prior) - p.buffer:
                side = "N"
            else:
                continue
            ask = m.ask(side)
            if ask is None or not (p.min_px <= ask <= p.max_px) or ctx.pos(m.token(side)) > 0:
                continue
            cands.append((surge / max(base, 1.0), m, side, ask))
        cands.sort(key=lambda c: -c[0])
        opened = 0
        for _, m, side, ask in cands:
            if opened >= p.max_new or n >= p.max_positions:
                break
            cost = ask + ctx.fee(m.id, ask, 100) / 100.0
            f = min(max(kelly_binary(ask + p.assumed_edge, cost), 0.0) * 0.5, p.stake_frac)
            qty = min(int(f * ctx.equity / cost), int(m.ask_size(side) / 2))
            if qty >= max(m.min or 1, 3) and qty * cost <= ctx.cash:
                ctx.buy(m.token(side), qty, limit=ask, tag="brk")
                ent[m.token(side)] = ctx.now
                opened += 1
                n += 1
