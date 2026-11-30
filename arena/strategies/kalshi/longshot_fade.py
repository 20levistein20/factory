"""Longshot fade: sell the favourite-longshot bias across many unrelated Kalshi markets.

Retail takers overpay for lottery-ticket YES contracts priced at a few cents; on Kalshi the realised
hit rate of 2-12c contracts sits well below the price. We buy the NO side of such longshots, one per
event and a handful per category, each stake small enough that a single surprise costs ~2% of equity.
Positions are held to settlement; we cut when a longshot comes alive, and recycle capital once NO
trades at 99c with days left.
"""
from engine.sdk import Strategy, clamp


class LongshotFade(Strategy):
    NAME = "Longshot NO harvester"
    DESK = "kalshi"
    THESIS = ("Cheap YES contracts are bought for their lottery appeal, so contracts priced 2-12c settle YES less "
              "often than their price; buying NO across many unrelated events collects that premium. Wrong if the "
              "basket's realised YES rate is at or above the average YES price paid plus fees.")
    PARAMS = {
        "min_yes": 0.02, "max_yes": 0.12,      # YES mid window that defines a longshot
        "max_spread": 0.04,                     # wide books eat the whole edge
        "min_edge": 0.005,                      # per-contract edge after fee, at the NO ask
        "min_hours": 2.0, "max_days": 21.0,
        "min_vol24": 100, "min_oi": 200,
        "risk_frac": 0.025,                     # max loss on one position (stake) as fraction of equity
        "max_positions": 32, "max_per_cat": 7, "max_new": 6,
        "stop_drop": 0.15,                      # cut if NO bid falls this far below entry
        "stop_yes": 0.30,                       # ...or if the YES bid reaches this level
        "recycle_px": 0.99, "recycle_hours": 48.0,
        "cash_buffer": 0.05,
    }

    @staticmethod
    def fair_yes(ymid):
        # Shrink the quoted YES price: the cheaper the contract, the more it is overpriced.
        # Ratio 0.62 at 2c rising to ~0.97 at 12c, a conservative reading of published Kalshi hit rates.
        return ymid * clamp(0.55 + 3.5 * ymid, 0.55, 0.97)

    def manage(self, ctx):
        p = self.p
        for tok, pos in ctx.positions.items():
            if not tok.endswith(":N") or not pos.q or pos.q <= 0:
                continue
            m = ctx.get(tok)
            if m is None:
                continue
            nb, yb = m.bid("N"), m.bid("Y")
            h = m.hours_left(ctx.now)
            avg = pos.avg or 0.0
            if nb is None:
                continue
            # Stop: the longshot is now a live contender; our fair-value edge no longer applies.
            if nb <= avg - p.stop_drop or (yb is not None and yb >= p.stop_yes):
                ctx.sell(tok, pos.q, tag="stop: longshot alive")
                ctx.memory.setdefault("stops", 0)
                ctx.memory["stops"] += 1
            # Recycle: at 99c the last cent is not worth days of tied-up capital.
            elif nb >= p.recycle_px and h is not None and h > p.recycle_hours and nb > avg:
                ctx.sell(tok, pos.q, tag="recycle")

    def on_tick(self, ctx):
        p = self.p
        self.manage(ctx)
        held = ctx.positions
        held_ev, cat_n = set(), {}
        for tok, pos in held.items():
            m = ctx.get(tok)
            ev = pos.ev or (m.event if m is not None else None)
            if ev:
                held_ev.add(ev)
            c = (m.cat if m is not None else None) or "other"
            cat_n[c] = cat_n.get(c, 0) + 1
        n_pos = len(held)
        if n_pos >= p.max_positions:
            return
        equity = ctx.equity or 0.0
        if equity <= 0:
            return
        cands = []
        for m in ctx.markets:
            yb, ya, na = m.bid("Y"), m.ask("Y"), m.ask("N")
            if yb is None or ya is None or na is None or m.id is None:
                continue
            h = m.hours_left(ctx.now)
            if h is None or h < p.min_hours or h > 24.0 * p.max_days:
                continue
            if (m.vol24 or 0) < p.min_vol24 or (m.oi or 0) < p.min_oi:
                continue
            ymid = 0.5 * (yb + ya)
            if not (p.min_yes <= ymid <= p.max_yes) or (ya - yb) > p.max_spread or not (0.5 < na < 1.0):
                continue
            if m.und:                      # crypto thresholds are model-priced elsewhere; stay in lane
                continue
            fair_no = 1.0 - self.fair_yes(ymid)
            fee1 = ctx.fee(m.id, na, 100) / 100.0
            edge = fair_no - na - fee1
            if edge < p.min_edge:
                continue
            # Prefer edge per dollar per day: short-dated longshots recycle capital fastest.
            score = edge / na / max(1.0, h / 24.0) ** 0.5
            cands.append((score, m, na, fair_no))
        cands.sort(key=lambda c: -c[0])
        opened = 0
        cash = ctx.cash - p.cash_buffer * equity
        for score, m, na, fair_no in cands:
            if opened >= p.max_new or n_pos >= p.max_positions:
                break
            ev, cat = m.event or m.id, m.cat or "other"
            tok = m.token("N")
            if ev in held_ev or cat_n.get(cat, 0) >= p.max_per_cat or ctx.pos(tok) > 0 or ctx.pos(m.token("Y")) > 0:
                continue
            # Fixed risk: the stake is the most we can lose if YES hits.
            stake = min(p.risk_frac * equity, cash)
            qty = int(min(stake / na, 0.5 * m.ask_size("N")))
            if qty < max(5, m.min or 1):
                continue
            cost = qty * na + ctx.fee(m.id, na, qty)
            if fair_no * qty - cost < p.min_edge * qty or cost > cash:
                continue                     # per-order fee rounding can kill small tickets
            ctx.buy(tok, qty, limit=na, tag="fade longshot")
            cash -= cost
            held_ev.add(ev)
            cat_n[cat] = cat_n.get(cat, 0) + 1
            n_pos += 1
            opened += 1
        ctx.log(f"pos={n_pos} cands={len(cands)} new={opened} stops={ctx.memory.get('stops', 0)}")
