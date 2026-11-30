"""Cross-sectional momentum on liquid Hyperliquid perps, dollar-neutral and volatility-scaled.

Once a day, rank the liquid perps by risk-adjusted multi-day return from ctx.daily (a blend of a
~1-week and ~4-week lookback, both ending one day ago to skip the short-term reversal), go long the
strongest and short the weakest. Each leg is sized to an equal risk budget (inverse volatility),
the two sides are equalised in dollars, and a rank buffer keeps winners that slip only a little,
so turnover stays low. Before daily history exists the bot ranks on the ~24h of half-hour history
at a fraction of the size. A drawdown brake halves risk after a losing streak.
"""
import math

from engine.sdk import Strategy, mean, realized_vol, clamp, YEAR_S


class XsMomentum(Strategy):
    NAME = "XS momentum, vol-scaled"
    DESK = "derivs"
    THESIS = ("Crypto perps trend relative to each other over weeks because capital and attention rotate slowly "
              "into narratives, so long the strongest and short the weakest, dollar-neutral, earns a premium "
              "over the losers' holders. Wrong if, over a month, the long-short basket's return net of fees and "
              "funding is negative while the dispersion between winners and losers persists (momentum reverses).")
    PARAMS = {"lb_short": 7, "lb_long": 28, "skip": 1, "n_max": 6, "frac": 0.2, "buffer": 2.0,
              "leg_risk": 0.09, "gross": 1.5, "coin_cap": 0.3, "min_vol24": 3e7, "max_spread_bps": 20.0,
              "min_coins": 10, "fallback_frac": 0.4, "fallback_ticks": 24, "rebalance_hour": 1,
              "tol": 0.3, "stop_sigma": 4.0, "dd_brake": 0.12}

    def on_tick(self, ctx):
        p, mem, now = self.p, ctx.memory, ctx.now
        eq = ctx.equity or 0.0
        mem["hwm"] = max(mem.get("hwm") or eq, eq)
        perps = {}
        for x in ctx.perps or []:
            if x.venue == "hl" and x.und and x.bid and x.ask and x.ask > x.bid > 0:
                perps[x.id] = x
        if not perps:
            ctx.log("no Hyperliquid perps; holding")
            return
        vols = mem.setdefault("vol", {})
        # intraday: cut a leg that moved many daily sigmas against us since entry; it sits out until rebalance
        for iid, pos in ctx.positions.items():
            x = perps.get(iid)
            if pos.kind != "perp" or not pos.q or x is None or not pos.avg:
                continue
            adverse = ((x.bid + x.ask) / 2.0 / pos.avg - 1.0) * (1 if pos.q < 0 else -1)
            sd = (vols.get(iid) or 0.8) / math.sqrt(365.0)
            if adverse > max(0.08, p.stop_sigma * sd):
                ctx.close(iid, tag="leg stop")
                ctx.log(f"stop {x.und} {adverse:+.1%}")
        day = int((now - p.rebalance_hour * 3600) // 86400)   # rebalance shortly after the daily close
        if mem.get("day") == day:
            return
        scores, mode = self.rank_daily(ctx, perps, vols)
        if len(scores) < p.min_coins:
            scores, mode = self.rank_hist(ctx, perps, vols)
        if len(scores) < p.min_coins:
            ctx.log(f"only {len(scores)} coins with history; waiting")
            return
        mem["day"] = day
        held = {iid: pos.q for iid, pos in ctx.positions.items() if pos.kind == "perp" and pos.q}
        ranked = sorted(scores, key=lambda i: -scores[i])
        n = int(clamp(round(p.frac * len(ranked)), 2, p.n_max))
        keep = int(n * p.buffer)                     # held names survive while still within the wider buffer
        longs = [i for i in ranked[:keep] if held.get(i, 0) > 0][:n]
        longs += [i for i in ranked[:n] if i not in longs][: n - len(longs)]
        shorts = [i for i in ranked[-keep:] if held.get(i, 0) < 0][:n]
        shorts += [i for i in reversed(ranked[-n:]) if i not in shorts and i not in longs][: n - len(shorts)]
        # equal risk per leg, capped, then equalise the two sides so the basket is dollar-neutral
        scale = p.fallback_frac if mode == "hist" else 1.0
        if eq < mem["hwm"] * (1.0 - p.dd_brake):
            scale *= 0.5
        side_w = []
        for group in (longs, shorts):
            w = {i: min(p.coin_cap, p.leg_risk / max(vols.get(i) or 0.8, 0.25)) for i in group}
            s = sum(w.values())
            if s > p.gross / 2.0:
                w = {i: v * p.gross / 2.0 / s for i, v in w.items()}
            side_w.append(w)
        tot = min(sum(side_w[0].values()), sum(side_w[1].values()))
        want = {}
        for sgn, w in ((1, side_w[0]), (-1, side_w[1])):
            s = sum(w.values())
            for i, v in w.items():
                want[i] = sgn * v * tot / s * scale if s > 0 else 0.0
        for iid in held:
            if iid not in want:
                ctx.close(iid, tag="drop from ranks")
        for iid, w in want.items():
            x = perps[iid]
            ctx.target(iid, w * eq / ((x.bid + x.ask) / 2.0), tol=p.tol, tag="momentum")
        ctx.log(f"{mode}: long {','.join(perps[i].und for i in longs)} | short {','.join(perps[i].und for i in shorts)}")

    def liquid(self, x):
        mid = (x.bid + x.ask) / 2.0
        return (x.vol24 or 0) >= self.p.min_vol24 and (x.ask - x.bid) / mid * 1e4 <= self.p.max_spread_bps

    def rank_daily(self, ctx, perps, vols):
        """Risk-adjusted return over two lookbacks ending `skip` days ago, averaged."""
        p = self.p
        scores = {}
        for iid, x in perps.items():
            if not self.liquid(x):
                continue
            closes = [c for _, c in ctx.daily(iid) if c and c > 0]
            if len(closes) < p.lb_short + p.skip + 3:
                continue
            series = ctx.daily(iid, 31)
            v = realized_vol([(t, c) for t, c in series if c and c > 0])
            if not v:
                continue
            v = clamp(v, 0.25, 3.0)
            vols[iid] = v
            end = closes[-1 - p.skip]
            parts = []
            for lb in (p.lb_short, p.lb_long):
                lb = min(lb, len(closes) - 1 - p.skip)
                parts.append(math.log(end / closes[-1 - p.skip - lb]) / (v * math.sqrt(lb / 365.0)))
            scores[iid] = mean(parts)
        return scores, "daily"

    def rank_hist(self, ctx, perps, vols):
        """Day-one fallback: return over the half-hour history, skipping the last two hours."""
        scores = {}
        for iid, x in perps.items():
            h = [(t, v) for t, v in ctx.hist(iid, "mid") if v and v > 0]
            if not self.liquid(x) or len(h) < self.p.fallback_ticks:
                continue
            v = realized_vol(h)
            if not v:
                continue
            v = clamp(v, 0.25, 3.0)
            vols[iid] = v
            span = max((h[-5][0] - h[0][0]) / YEAR_S, 1e-4)
            scores[iid] = math.log(h[-5][1] / h[0][1]) / (v * math.sqrt(span))
        return scores, "hist"

