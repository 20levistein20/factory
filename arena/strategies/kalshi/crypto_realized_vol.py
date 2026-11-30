"""Crypto realized-vol pricer for Kalshi BTC/ETH threshold markets.

Kalshi crypto ladders ("BTC above $K at 5pm", range buckets) are quoted by flow that anchors on
round numbers and recent moves, not on a volatility model. We price each strike with a driftless
lognormal whose volatility is the REALIZED volatility of the Hyperliquid perp: an EWMA of ~60 daily
closes blended with the last day of 30-minute returns (current regime). We only trade when the
central model beats the ask by a clear margin AND the trade stays positive across a +-20% vol band,
net of fee and spread (vol is estimated, so the edge must not hinge on it).
"""
import math

from engine.sdk import YEAR_S, Strategy, clamp, kelly_binary, prob_above, realized_vol, strike_prob

PRIOR_VOL = {"BTC": 0.55, "ETH": 0.70, "SOL": 0.85}


class CryptoRealizedVol(Strategy):
    NAME = "Crypto realized-vol pricer"
    DESK = "kalshi"
    THESIS = ("Kalshi crypto threshold prices drift away from what the underlying's realized volatility implies, "
              "because takers anchor on spot and round strikes; a lognormal priced off Hyperliquid realized vol "
              "is the better estimate. Wrong if trades with model edge above costs lose money net of fees.")
    PARAMS = {
        "min_edge": 0.04,            # edge vs the central model, after fee and paying the ask
        "min_worst": 0.01,           # edge that must survive the least favourable vol in the band
        "vol_band": 0.20,            # model must agree across vol*(1 +- band)
        "day1_extra": 0.03,          # extra edge demanded when the vol estimate is mostly prior
        "ewma_lambda": 0.94, "daily_n": 60, "intra_weight": 48,
        "min_px": 0.08, "max_px": 0.92,   # tails are where lognormal is weakest (fat tails): stay out
        "max_gap": 0.30,             # model vs mid gap this large means a data mismatch, not an edge
        "min_hours": 1.0, "max_days": 7.0, "min_vol24": 50,
        "kelly_mult": 0.15, "max_stake_frac": 0.03, "event_frac": 0.12, "und_frac": 0.35, "max_new": 5,
    }

    def vol_for(self, ctx, und):
        """(annual vol, confident?) from realized data; None if nothing usable and no prior."""
        pid = "HL:" + und
        dv = None
        closes = [c for _, c in (ctx.daily(pid, self.p.daily_n + 1) or []) if c and c > 0]
        if len(closes) >= 11:
            lam, var = self.p.ewma_lambda, None
            for a, b in zip(closes, closes[1:]):
                r2 = math.log(b / a) ** 2
                var = r2 if var is None else lam * var + (1 - lam) * r2
            dv = math.sqrt(var * 365.0) if var else None
        intra = ctx.hist(pid, "mid") or []
        iv = realized_vol(intra) if len(intra) >= 6 else None
        n = len(intra) - 1
        if dv and iv:
            w = 0.5 * n / (n + self.p.intra_weight)      # at most ~25% on one day of 30-min bars
            return math.sqrt(w * iv * iv + (1 - w) * dv * dv), True
        if dv:
            return dv, True
        prior = PRIOR_VOL.get(und, 0.9)
        if iv:                                           # day one: shrink short intraday vol to a prior
            return math.sqrt((n * iv * iv + 24 * prior * prior) / (n + 24)), n >= 24
        return prior, False

    def spot_for(self, ctx, und):
        s = (ctx.index or {}).get(und)
        if s and s > 0:
            return s
        perp = ctx.get("HL:" + und)
        if perp is not None and perp.mid and perp.mid > 0:
            return perp.mid
        return None

    def fair_range(self, m, spot, vol, now):
        t = (m.close - now) / YEAR_S
        ps = []
        for v in (vol * (1 - self.p.vol_band), vol, vol * (1 + self.p.vol_band)):
            q = strike_prob(m, lambda k, v=v: prob_above(spot, k, t, v))
            if q is None:
                return None
            ps.append(clamp(q, 0.0, 1.0))
        return min(ps), ps[1], max(ps)              # "between" buckets are not monotone in vol

    def on_tick(self, ctx):
        p = self.p
        models = {}
        for m in ctx.markets:
            if m.und and m.und not in models:
                s, (v, ok) = self.spot_for(ctx, m.und), self.vol_for(ctx, m.und)
                models[m.und] = (s, v, ok) if s else None
        # exits: sell when the bid pays at least the central model value (edge harvested or reversed)
        for tok, pos in ctx.positions.items():
            m = ctx.get(tok)
            mod = models.get(m.und) if m is not None and m.und else None
            if not mod or not pos.q or pos.q <= 0 or m.close is None or m.close <= ctx.now:
                continue
            side = tok[-1]
            bid = m.bid(side)
            fr = self.fair_range(m, mod[0], mod[1], ctx.now)
            if bid is None or fr is None:
                continue
            fair = fr[1] if side == "Y" else 1.0 - fr[1]
            if bid - ctx.fee(m.id, bid, pos.q) / pos.q >= fair:
                ctx.sell(tok, pos.q, tag="model fair reached")
        equity, cash = ctx.equity or 0.0, ctx.cash
        if equity <= 0:
            return
        ev_cost, und_cost = {}, {}       # all strikes on one coin are one directional bet: cap both
        for tok, pos in ctx.positions.items():
            c, mk = (pos.q or 0) * (pos.avg or 0), ctx.get(tok)
            if pos.ev:
                ev_cost[pos.ev] = ev_cost.get(pos.ev, 0.0) + c
            if mk is not None and mk.und:
                und_cost[mk.und] = und_cost.get(mk.und, 0.0) + c
        cands = []
        for m in ctx.markets:
            mod = models.get(m.und) if m.und else None
            h = m.hours_left(ctx.now)
            if not mod or not m.strike or h is None or h < p.min_hours or h > 24 * p.max_days or m.mid is None:
                continue
            if (m.vol24 or 0) < p.min_vol24 or ctx.pos(m.token("Y")) > 0 or ctx.pos(m.token("N")) > 0:
                continue
            fr = self.fair_range(m, mod[0], mod[1], ctx.now)
            if fr is None or abs(fr[1] - m.mid) > p.max_gap:
                continue
            need = p.min_edge + (0.0 if mod[2] else p.day1_extra)
            for side, worst, mid in (("Y", fr[0], fr[1]), ("N", 1.0 - fr[2], 1.0 - fr[1])):
                ask = m.ask(side)
                if ask is None or not (p.min_px <= ask <= p.max_px):
                    continue
                cost = ask + ctx.fee(m.id, ask, 100) / 100.0
                if mid - cost >= need and worst - cost >= p.min_worst:
                    cands.append((mid - cost, m, side, ask, worst))
        cands.sort(key=lambda c: -c[0])
        opened = 0
        for edge, m, side, ask, worst in cands:
            if opened >= p.max_new:
                break
            ev = m.event or m.id
            tok = m.token(side)
            if ctx.pos(m.token("Y")) > 0 or ctx.pos(m.token("N")) > 0:
                continue                                # one side per market
            cost = ask + ctx.fee(m.id, ask, 100) / 100.0
            f = kelly_binary(worst, cost) * p.kelly_mult   # Kelly on the conservative probability
            stake = min(f, p.max_stake_frac) * equity
            stake = min(stake, p.event_frac * equity - ev_cost.get(ev, 0.0),
                        p.und_frac * equity - und_cost.get(m.und, 0.0), cash)
            qty = int(min(stake / cost, 0.5 * m.ask_size(side)))
            if qty < max(5, m.min or 1):
                continue
            total = qty * ask + ctx.fee(m.id, ask, qty)
            if worst * qty - total < p.min_worst * qty or total > cash:
                continue
            ctx.buy(tok, qty, limit=ask, tag=f"rv edge {edge:.3f}")
            cash -= total
            ev_cost[ev] = ev_cost.get(ev, 0.0) + total
            und_cost[m.und] = und_cost.get(m.und, 0.0) + total
            opened += 1
        for u, mod in sorted(models.items()):
            if mod:
                ctx.log(f"{u} spot={mod[0]:.0f} rv={mod[1]:.2f} {'ok' if mod[2] else 'prior'}")
        ctx.log(f"cands={len(cands)} new={opened}")
