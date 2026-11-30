"""Status-quo bias: dramatic "will X happen by <date>" markets overprice YES while time remains.

We buy NO on a wide, diversified set of 8-35c YES markets in event-driven categories, one per
event, small clips, and let the time premium decay. Exits: take profit near 96c, stop when the NO
bid falls well below entry (the story is moving), and a pre-resolution exit if YES is still
meaningfully alive in the last day.
"""
from engine.sdk import Strategy, kelly_binary


class NothingHappens(Strategy):
    NAME = "Nothing Happens"
    DESK = "kalshi"
    THESIS = ("Event-driven YES contracts at 8-35c with days left carry a hype premium that decays toward the "
              "status quo; we sell it by buying NO in small diversified clips. Wrong if the realised YES "
              "rate on our entries exceeds the average YES price paid minus fees, i.e. NO baskets lose money.")
    PARAMS = {"cats": ["politics", "geopolitics", "tech", "culture"], "min_yes": 0.08, "max_yes": 0.35,
              "min_hours": 120, "max_spread": 0.04, "min_vol": 100, "overpricing": 0.18, "min_net_edge": 0.012,
              "kelly_mult": 0.25, "stake_frac": 0.02, "max_positions": 30, "max_new": 4,
              "tp_bid": 0.96, "stop": 0.07, "exit_hours": 30, "exit_yes": 0.10, "cooldown_h": 72}

    def on_tick(self, ctx):
        p = self.p
        mem = ctx.memory
        stopped = mem.setdefault("stopped", {})
        for k in [k for k, t in stopped.items() if ctx.now - t > p.cooldown_h * 3600]:
            del stopped[k]
        held_events = set()
        # 1) manage open NO positions
        for tok, pos in ctx.positions.items():
            m = ctx.get(tok)
            if m is None or not tok.endswith(":N") or not pos.q:
                continue
            held_events.add(m.event or m.id)
            nb, yb, h = m.bid("N"), m.bid("Y"), m.hours_left(ctx.now)
            if nb is None:
                continue
            if nb >= p.tp_bid:
                ctx.sell(tok, pos.q, tag="take")
            elif nb <= (pos.avg or 0) - p.stop:
                ctx.sell(tok, pos.q, tag="stop")      # price running against us: respect it, don't average down
                stopped[m.id] = ctx.now
            elif h is not None and 0 < h < p.exit_hours and yb is not None and yb >= p.exit_yes:
                ctx.sell(tok, pos.q, tag="time")      # a live YES right at resolution is a coin-flip tail
        # 2) new entries: best net edge first
        npos = sum(1 for t in ctx.positions if t.endswith(":N"))
        cands = []
        for m in ctx.markets:
            h = m.hours_left(ctx.now)
            if m.cat not in p.cats or h is None or h < p.min_hours or m.id in stopped:
                continue
            if m.yb is None or m.ya is None or m.na is None or m.spread is None or m.spread > p.max_spread:
                continue
            if not (p.min_yes <= m.mid <= p.max_yes) or (m.vol or 0) < p.min_vol:
                continue
            ev = m.event or m.id
            if ev in held_events or ctx.pos(m.token("N")) > 0:
                continue
            ask = m.na
            # assumed fair: YES is overpriced by a fraction of its price (longshot/status-quo premium)
            fair_no = 1.0 - m.mid * (1.0 - p.overpricing)
            cost = ask + ctx.fee(m.id, ask, 100) / 100.0
            edge = fair_no - cost
            if edge >= p.min_net_edge:
                cands.append((edge, m, ask, cost, fair_no, ev))
        cands.sort(key=lambda c: -c[0])
        opened = 0
        for edge, m, ask, cost, fair_no, ev in cands:
            if opened >= p.max_new or npos >= p.max_positions or ev in held_events:
                break
            f = min(max(kelly_binary(fair_no, cost), 0.0) * p.kelly_mult, p.stake_frac)
            qty = int(f * ctx.equity / cost)
            qty = min(qty, int(m.ask_size("N") / 2))   # takers fill at most half the displayed size
            if qty >= max(m.min or 1, 3) and qty * cost <= ctx.cash:
                ctx.buy(m.token("N"), qty, limit=ask, tag="no")
                held_events.add(ev)
                opened += 1
                npos += 1
