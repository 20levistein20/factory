"""Depth imbalance: trade order-book pressure on liquid markets with a short time stop.

Compare dollar depth on the bid and ask side over the top 5 levels. A book much heavier on the
bid (thin asks) tends to drift up over the next few hours; heavy asks drift down (we buy N).
The imbalance must persist for two ticks (spoof/flicker filter), and the assumed move,
scaled by imbalance, must clear spread + entry fee + exit fee with a margin. Exits: target,
stop, or a time stop of a few ticks; the signal is short-lived so we never hold long.
"""
from engine.sdk import Strategy


def _depth(levels, n=5):
    tot = 0.0
    for lv in (levels or [])[:n]:
        try:
            tot += float(lv[0]) * float(lv[1])
        except (TypeError, ValueError, IndexError):
            continue
    return tot


class DepthImbalance(Strategy):
    NAME = "Depth imbalance drift"
    DESK = "polymarket"
    THESIS = ("Depth far heavier on one side of the book than the other predicts a short-horizon drift toward the "
              "thin side, as the thin side gets cleared first. Wrong if the mid after 3 ticks does not move in the "
              "imbalance direction by more than fee plus spread on average.")
    PARAMS = {"min_imb": 0.55, "move_coef": 0.06, "margin": 1.3, "min_depth": 400, "min_vol24": 5000,
              "max_spread": 0.03, "lo": 0.12, "hi": 0.88, "min_hours": 12, "time_stop": 5,
              "stop": 0.03, "stake_frac": 0.02, "max_pos": 8, "max_new": 3}

    def on_tick(self, ctx):
        p = self.p
        mem = ctx.memory
        ent = mem.get("ent") or {}
        prev = mem.get("imb") or {}
        # 1) exits
        for tok, pos in ctx.positions.items():
            m = ctx.get(tok)
            info = ent.get(tok) or {"t": ctx.tick, "tgt": 0.03}
            ent.setdefault(tok, info)
            bid = m.bid(tok[-1]) if m is not None else None
            if bid is None or pos.q <= 0:
                continue
            h = m.hours_left(ctx.now)
            if (bid >= pos.avg + info["tgt"] or bid <= pos.avg - p.stop
                    or ctx.tick - info["t"] >= p.time_stop or (h is not None and h < 2)):
                ctx.sell(tok, pos.q, tag="exit")
                ent.pop(tok, None)
        for tok in list(ent):
            if ctx.pos(tok) <= 0 and tok not in {o.inst for o in ctx.resting}:
                ent.pop(tok, None)
        # 2) signals
        cur = {}
        cands = []
        for m in ctx.markets:
            lv = m.lv
            if not lv or m.mid is None or m.spread is None or m.spread > p.max_spread:
                continue
            h = m.hours_left(ctx.now)
            if h is None or h < p.min_hours or (m.vol24 or 0) < p.min_vol24:
                continue
            if not (p.lo <= m.mid <= p.hi):
                continue
            b, a = _depth(lv.get("yb")), _depth(lv.get("ya"))
            if b + a < p.min_depth:
                continue
            imb = (b - a) / (b + a)
            if abs(imb) < p.min_imb:
                continue
            sgn = 1 if imb > 0 else -1
            cur[m.id] = sgn
            if prev.get(m.id) != sgn:                      # need the same signal on 2 consecutive ticks
                continue
            side = "Y" if sgn > 0 else "N"
            ask = m.ask(side)
            if ask is None or ask <= 0.02 or ask >= 0.98:
                continue
            exp_move = p.move_coef * abs(imb)
            cost = m.spread + ctx.fee(m.id, ask, 100) / 100.0 + ctx.fee(m.id, ask + exp_move, 100) / 100.0
            if exp_move >= p.margin * cost:
                cands.append((exp_move / cost, m, side, ask, exp_move))
        mem["imb"] = cur
        cands.sort(key=lambda c: -c[0])
        n = len(ctx.positions)
        opened = 0
        for _, m, side, ask, exp_move in cands:
            tok = m.token(side)
            if opened >= p.max_new or n + opened >= p.max_pos:
                break
            if ctx.pos(m.token("Y")) > 0 or ctx.pos(m.token("N")) > 0:
                continue
            qty = int(min(p.stake_frac * ctx.equity, ctx.cash) / ask)
            qty = min(qty, int(m.ask_size(side) * 0.5))
            if qty >= max(m.min or 1, 5):
                ctx.buy(tok, qty, limit=ask, tag="imb")
                ent[tok] = {"t": ctx.tick, "tgt": round(exp_move, 4)}
                opened += 1
        mem["ent"] = ent
