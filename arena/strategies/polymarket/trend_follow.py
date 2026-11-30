"""Volume-backed 1-2 day trend following on liquid Polymarket markets.

Informed flow arrives in waves, so a steady multi-day drift on heavy volume tends to run further
than a spread plus fee. We need at least three daily closes moving the same way, a confirming
24h move in the tick history, and volume that is not fading. Exit on a trailing stop from the peak.
"""
from engine.sdk import Strategy, mean


class TrendFollow(Strategy):
    NAME = "Volume-backed trend follow"
    DESK = "polymarket"
    THESIS = ("Sustained 1-2 day price drifts on high volume reflect slowly diffusing information and continue "
              "past costs. Wrong if entries are reversed by the trailing stop more often than they run, "
              "making average P&L per trade negative.")
    PARAMS = {"min_vol24": 20000, "min_move": 0.05, "min_move_24h": 0.02, "lo": 0.12, "hi": 0.88,
              "max_spread": 0.02, "trail": 0.05, "max_days_held": 6, "min_hours": 48, "risk_frac": 0.004,
              "max_stake_frac": 0.04, "max_positions": 10, "max_new": 2, "min_qty": 5}

    def on_tick(self, ctx):
        p = self.p
        peaks = ctx.memory.setdefault("peak", {})
        # 1) trailing stop on the held-side bid (that is where we are marked and where we exit)
        for tok, pos in ctx.positions.items():
            m = ctx.get(tok)
            if m is None or pos.q <= 0:
                continue
            side = tok[-1]
            bid = m.bid(side)
            if bid is None:
                continue
            peak = max(peaks.get(tok, [bid, ctx.now])[0], bid)
            t0 = peaks.get(tok, [bid, ctx.now])[1]
            peaks[tok] = [peak, t0]
            h = m.hours_left(ctx.now)
            if bid <= peak - p.trail or ctx.now - t0 > p.max_days_held * 86400 or (h is not None and h < 12):
                ctx.sell(tok, pos.q, tag="trail")
        for tok in [t for t in peaks if ctx.pos(t) <= 0]:
            del peaks[tok]
        # 2) entries
        n_pos = len(peaks)
        cands = []
        for m in ctx.markets:
            if (m.vol24 or 0) < p.min_vol24 or m.spread is None or m.spread > p.max_spread:
                continue
            h = m.hours_left(ctx.now)
            if h is not None and h < p.min_hours:
                continue
            d = ctx.daily(m.id, 4)
            if len(d) < 3 or m.mid is None:
                continue
            c = [x[1] for x in d] + [m.mid]
            steps = [b - a for a, b in zip(c, c[1:])]
            move = c[-1] - c[0]
            if abs(move) < p.min_move or not (p.lo <= m.mid <= p.hi):
                continue
            if not (all(s > 0 for s in steps[-2:]) if move > 0 else all(s < 0 for s in steps[-2:])):
                continue                              # the last two steps must agree with the trend
            h24 = ctx.hist(m.id, "mid", 48)
            if len(h24) < 10:
                continue
            d24 = h24[-1][1] - h24[0][1]              # 24h confirmation in the same direction
            if d24 * move <= 0 or abs(d24) < p.min_move_24h:
                continue
            v = [x[1] for x in ctx.hist(m.id, "vol24", 48) if x[1] is not None]
            if v and m.vol24 < 0.8 * mean(v):         # volume must be backing the move, not fading
                continue
            cands.append((abs(move) * m.vol24 ** 0.5, m, 1 if move > 0 else -1))
        cands.sort(key=lambda c: -c[0])
        opened = 0
        for _, m, sign in cands:
            if opened >= p.max_new or n_pos >= p.max_positions:
                break
            side = "Y" if sign > 0 else "N"
            ask = m.ask(side)
            if ask is None or ctx.pos(m.token("Y")) > 0 or ctx.pos(m.token("N")) > 0:
                continue
            fee_c = ctx.fee(m.id, ask, 100) / 100.0
            cost = ask + fee_c
            stake = min(p.risk_frac / p.trail, p.max_stake_frac) * ctx.equity   # risk-based: stop loss ~ risk_frac
            qty = int(min(stake, ctx.cash) / cost)
            qty = min(qty, int(m.ask_size(side) / 2.0))
            if qty >= max(p.min_qty, m.min or 1):
                tok = m.token(side)
                peaks[tok] = [m.bid(side) or ask, ctx.now]
                ctx.buy(tok, qty, limit=ask, tag="trend")
                opened += 1
                n_pos += 1
