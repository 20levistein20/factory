"""Carry + momentum on Hyperliquid perps.

Each liquid perp gets a score = z(vol-adjusted 14d momentum) + z(-funding). Longs need an uptrend
and cheap/negative funding; shorts need a downtrend and positive funding (they are paid to hold).
Both sides are sized by inverse volatility (equal risk per leg), equal dollars per side, once a day.
"""
from engine.sdk import Strategy, mean, stdev, returns

DAY = 86400


class CarryMomentum(Strategy):
    NAME = "Carry+momentum L/S"
    DESK = "derivs"
    THESIS = ("Coins in a multi-day trend that also pay (or cost little) to hold have both drift and carry on "
              "their side; the crowd paying funding against the trend is the counterparty. "
              "Wrong if the long-minus-short basket loses money net of funding and fees over several weeks.")
    PARAMS = {"n_side": 4, "gross": 1.2, "min_vol24": 2e7, "mom_days": 14, "vol_days": 20,
              "w_fund": 1.0, "min_mom": 0.02, "rebalance_h": 22, "tol": 0.3, "max_leg": 0.4,
              "dd_stop": 0.12, "pause_days": 2}

    def on_tick(self, ctx):
        p, mem = self.p, ctx.memory
        peak = max(mem.get("peak", 0.0), ctx.equity)
        mem["peak"] = peak
        if ctx.now < mem.get("pause_until", 0):
            return
        if peak > 0 and ctx.equity < peak * (1 - p.dd_stop):   # stop well before the 30% removal line
            self.flatten(ctx)
            mem["pause_until"] = ctx.now + p.pause_days * DAY
            mem["peak"] = ctx.equity
            return
        if ctx.now - mem.get("last", 0) < p.rebalance_h * 3600:
            return
        rows = []
        for x in ctx.perps:
            if x.venue != "hl" or x.fund is None or not x.mark or (x.vol24 or 0) < p.min_vol24:
                continue
            px = [c for _, c in ctx.daily(x.id, p.vol_days + 1) if c]
            if len(px) < p.mom_days + 1:                      # no history yet: cannot score
                continue
            rets = returns([(0, c) for c in px])
            vol = stdev(rets)
            if vol <= 0.002:
                continue
            mom = px[-1] / px[-1 - p.mom_days] - 1.0
            rows.append([x, mom / (vol * p.mom_days ** 0.5), -x.fund * 24 * 30, vol, mom])
        if len(rows) < 2 * p.n_side + 2:
            return
        for j in (1, 2):                                      # cross-sectional z-scores
            m, s = mean(r[j] for r in rows), stdev([r[j] for r in rows]) or 1.0
            for r in rows:
                r[j] = (r[j] - m) / s
        for r in rows:
            r.append(r[1] + p.w_fund * r[2])
        rows.sort(key=lambda r: r[5])
        longs = [r for r in rows[-p.n_side:] if r[4] > p.min_mom and r[2] > -1.0]
        shorts = [r for r in rows[:p.n_side] if r[4] < -p.min_mom and r[2] > -1.0]
        want = {}
        for side, grp in ((1, longs), (-1, shorts)):
            if not grp:
                continue
            inv = [1.0 / r[3] for r in grp]
            budget = p.gross * ctx.equity / 2
            for r, w in zip(grp, inv):
                usd = min(budget * w / sum(inv), p.max_leg * ctx.equity)
                want[r[0].id] = side * usd / r[0].mark
        if not longs or not shorts:                           # stay dollar-neutral or stay flat
            want = {}
        for iid, pos in ctx.positions.items():
            if pos.kind == "perp" and iid not in want:
                ctx.close(iid, tag="rotate out")
        for iid, q in want.items():
            ctx.target(iid, q, tol=p.tol, tag="carry+mom")
        mem["last"] = ctx.now

    def flatten(self, ctx):
        for iid, pos in ctx.positions.items():
            if pos.kind == "perp":
                ctx.close(iid, tag="dd stop")
