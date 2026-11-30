"""Kalshi crypto threshold markets priced off the Deribit option chain.

The chain is deeper and better arbitraged than Kalshi's BTC/ETH ladders, so its risk-neutral
probability is our fair value. Improvements over the bare example:
  * only liquid options feed the estimate, and only the two expiries bracketing the Kalshi close;
  * a confidence score (how well the listed expiries and strikes bracket the market) scales both
    the edge we demand and the size we take;
  * the edge bar grows with the Kalshi spread and with local sensitivity of the fair value to a
    small spot move (a short-dated at-the-money binary is too twitchy to trust a 30-min snapshot);
  * entries are staged over several ticks, exits fire when the gap closes or flips.
"""
from engine.sdk import Strategy, chain_prob_above, clamp, kelly_binary, strike_prob

TYPES = ("greater", "greater_or_equal", "less", "less_or_equal", "between")


class ChainImpliedThreshold(Strategy):
    NAME = "Kalshi chain-implied thresholds"
    DESK = "kalshi"
    THESIS = ("Deribit options price BTC/ETH distributions more efficiently than Kalshi's retail-driven threshold "
              "ladders, so Kalshi prices that stray from the chain-implied probability by more than costs revert or "
              "settle toward it. Wrong if positions entered with a chain edge settle at or below their average cost "
              "plus fees over a few hundred trades.")
    PARAMS = {"min_hours": 3.0, "max_days": 10, "base_edge": 0.03, "spread_mult": 0.5, "sens_move": 0.004,
              "sens_mult": 0.6, "min_conf": 0.45, "kelly_mult": 0.25, "max_mkt_frac": 0.035, "max_event_frac": 0.10,
              "max_gross_frac": 0.65, "stages": 3, "max_new": 6, "exit_edge": 0.005, "max_fwd_gap": 0.01,
              "max_opt_spread": 0.3, "max_strike_gap": 0.04, "max_positions": 30}

    def on_tick(self, ctx):
        p = self.p
        if not ctx.ref.options or not (ctx.ref.ok or {}).get("derivs", True):
            return                                   # derivatives desk down: no fair values, hold
        chains = self.build_chains(ctx)
        if not chains:
            return
        cache = {}

        def p_above(und, k, t):
            key = (und, round(k, 4), t)
            if key not in cache:
                sub = self.bracket(chains[und], t, ctx.now)
                cache[key] = chain_prob_above(sub, und, k, t, ctx.now) if sub else None
            return cache[key]

        def fair_of(m, shift=0.0):
            return strike_prob(m, lambda k: p_above(m.und, k * (1.0 + shift), m.close))

        gross = sum(x.q * x.avg for x in ctx.positions.values() if x.kind == "binary")
        ev_cost = {}
        for x in ctx.positions.values():
            ev_cost[x.ev] = ev_cost.get(x.ev, 0.0) + x.q * x.avg
        opened, npos = 0, len(ctx.positions)
        for m in sorted(ctx.markets, key=lambda m: -(m.vol24 or 0)):
            s = m.strike or {}
            if m.und not in chains or s.get("type") not in TYPES or not m.close:
                continue
            h = m.hours_left(ctx.now)
            if h is None or h <= 0 or h > 24 * p.max_days:
                continue
            fair = fair_of(m)
            if fair is None:
                continue
            for side in ("Y", "N"):
                tok = m.token(side)
                held = ctx.pos(tok)
                fs = fair if side == "Y" else 1.0 - fair
                bid, ask = m.bid(side), m.ask(side)
                if held > 0:
                    # exit when the bid (after fee) has caught up with fair: the edge is spent
                    if h > p.min_hours and bid is not None:
                        fee = ctx.fee(m.id, bid, held) / held
                        if bid - fee >= fs - p.exit_edge:
                            ctx.sell(tok, held, limit=bid, tag="gap closed")
                    continue
            if h < p.min_hours or opened >= p.max_new or m.spread is None or npos + opened >= p.max_positions:
                continue
            for side in ("Y", "N"):
                tok, other = m.token(side), m.token("N" if side == "Y" else "Y")
                ask = m.ask(side)
                if ask is None or ctx.pos(other) > 0 or not (0.03 <= ask <= 0.97):
                    continue
                fs = fair if side == "Y" else 1.0 - fair
                fee = ctx.fee(m.id, ask, 100) / 100.0
                edge = fs - ask - fee
                if edge < p.base_edge:               # cheap pre-filter before the costlier checks
                    continue
                conf = self.confidence(chains[m.und], m, ctx)
                if conf < p.min_conf:
                    continue
                up, dn = fair_of(m, p.sens_move), fair_of(m, -p.sens_move)
                sens = abs(up - dn) / 2.0 if up is not None and dn is not None else 0.1
                need = p.base_edge / conf + p.spread_mult * m.spread + p.sens_mult * sens
                if edge < need:
                    continue
                # size on a haircut probability: fair minus the sensitivity band, times confidence
                f = kelly_binary(fs - sens, ask + fee) * p.kelly_mult * conf
                target = min(max(f, 0.0), p.max_mkt_frac) * ctx.equity
                have = ctx.pos(tok) * ((ctx.positions.get(tok) or {}).get("avg") or ask)
                room = min(target - have, target / p.stages,
                           p.max_event_frac * ctx.equity - ev_cost.get(m.event or m.id, 0.0),
                           p.max_gross_frac * ctx.equity - gross, ctx.cash * 0.95)
                qty = int(room / (ask + fee))
                if qty >= 5:
                    ctx.buy(tok, qty, limit=ask, tag="chain edge %.3f c%.2f" % (edge, conf))
                    gross += qty * ask
                    ev_cost[m.event or m.id] = ev_cost.get(m.event or m.id, 0.0) + qty * ask
                    opened += 1
                break

    def build_chains(self, ctx):
        """{und: {exp: [liquid options]}} with a forward close to the index (a stale chain is dropped)."""
        p = self.p
        out = {}
        for o in ctx.ref.options:
            b, a, k, e = o.get("bid"), o.get("ask"), o.get("k"), o.get("exp")
            if not b or not a or not k or not e or o.get("iv") is None or e <= ctx.now or a < b:
                continue
            if (a - b) / ((a + b) / 2.0) > p.max_opt_spread:
                continue
            out.setdefault(o.get("und"), {}).setdefault(e, []).append(o)
        good = {}
        for und, by in out.items():
            spot = (ctx.index or {}).get(und)
            near = by[min(by)]
            fwd = next((o.get("u") for o in near if o.get("u")), None)
            if spot and fwd and abs(fwd / spot - 1.0) <= p.max_fwd_gap:
                good[und] = by
        return good

    @staticmethod
    def bracket(by, t, now):
        exps = sorted(by)
        lo = [e for e in exps if e <= t]
        hi = [e for e in exps if e >= t]
        pick = {lo[-1] if lo else None, hi[0] if hi else None} - {None}
        return [o for e in pick for o in by[e]]

    def confidence(self, by, m, ctx):
        """0..1: how well listed expiries bracket the close and listed strikes bracket each level."""
        p = self.p
        exps = sorted(by)
        t, left = m.close, max(m.close - ctx.now, 3600.0)
        lo = [e for e in exps if e <= t]
        hi = [e for e in exps if e >= t]
        if lo and hi:
            gap = hi[0] - lo[-1]
            ct = 1.0 - 0.3 * clamp(gap / (4.0 * left), 0.0, 1.0)     # wide brackets: interpolation risk
        elif hi:
            ct = 0.85 if hi[0] - t < 0.5 * 86400 else 0.6           # close before the first listed expiry
        else:
            ct = clamp(1.0 - (t - lo[-1]) / (7 * 86400.0), 0.0, 0.7)  # extrapolating past the last expiry
        s = m.strike or {}
        levels = [x for x in (s.get("floor"), s.get("cap")) if x]
        ck = 1.0
        for e in {lo[-1] if lo else None, hi[0] if hi else None} - {None}:
            ks = sorted({o["k"] for o in by[e]})
            for k in levels:
                below = [x for x in ks if x <= k]
                above = [x for x in ks if x >= k]
                if not below or not above:
                    ck = min(ck, 0.3)              # strike outside the listed range: smile extrapolated
                    continue
                g = (above[0] - below[-1]) / k
                ck = min(ck, clamp(1.0 - max(0.0, g - 0.01) / p.max_strike_gap, 0.0, 1.0))
        return ct * ck
