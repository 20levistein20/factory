"""Volatility-targeted time-series trend on the most liquid Hyperliquid perps.

Each coin gets a trend score in [-1, 1]: the average of moving-average signs (price vs 20/50/100-day
SMA) and Donchian breakout positions (where price sits in its 20/55-day range). The score is
zeroed inside a dead band, then scaled by inverse realised volatility so every coin carries the
same risk budget. Before back-filled daily closes exist, a half-size intraday version runs on
ctx.hist so the book is never idle.
"""
from engine.sdk import Strategy, realized_vol, mean


class TrendMajors(Strategy):
    NAME = "Majors vol-target trend"
    DESK = "derivs"
    THESIS = ("Crypto majors trend over weeks because flows (ETF, leverage cycles, momentum funds) are slow, so "
              "risk-balanced long/short positions on the trend sign earn the persistence. Wrong if trend-sign "
              "positions on BTC/ETH/SOL lose money net of fees and funding over a multi-week window.")
    PARAMS = {"coins": "BTC,ETH,SOL,XRP,BNB,DOGE", "min_vol24": 5e7, "asset_vol": 0.12, "max_inst_lev": 1.0,
              "max_gross": 2.4, "band": 0.2, "tol": 0.3, "min_days": 60, "vol_days": 30,
              "fund_penalty_apr": 0.30, "intraday_scale": 0.5}

    def score_daily(self, closes):
        """Blend of SMA signs and breakout positions; each component in [-1, 1]."""
        px = closes[-1]
        parts = []
        for n in (20, 50, 100):
            if len(closes) >= n:
                parts.append(1.0 if px > mean(closes[-n:]) else -1.0)
        for n in (20, 55):
            if len(closes) >= n:
                lo, hi = min(closes[-n:]), max(closes[-n:])
                if hi > lo:
                    parts.append(2.0 * (px - lo) / (hi - lo) - 1.0)
        return mean(parts) if parts else 0.0

    def score_intraday(self, mids):
        """Fallback on ~24h of half-hour mids: fast/slow EMA-style comparison plus 24h return sign."""
        if len(mids) < 24:
            return 0.0
        fast, slow = mean(mids[-8:]), mean(mids)
        parts = [1.0 if fast > slow else -1.0, 1.0 if mids[-1] > mids[0] else -1.0]
        lo, hi = min(mids), max(mids)
        if hi > lo:
            parts.append(2.0 * (mids[-1] - lo) / (hi - lo) - 1.0)
        return mean(parts)

    def on_tick(self, ctx):
        p = self.p
        eq = ctx.equity or 0.0
        if eq <= 0:
            return
        wanted = [c.strip() for c in str(p.coins).split(",") if c.strip()]
        want = {}
        notes = []
        for coin in wanted:
            iid = "HL:" + coin
            x = ctx.get(iid)
            if x is None or not x.mid or x.mid <= 0 or (x.vol24 or 0) < p.min_vol24:
                continue
            daily = [v for _, v in ctx.daily(iid) if v and v > 0]
            if len(daily) >= p.min_days:
                sc = self.score_daily(daily)
                vol = realized_vol(ctx.daily(iid, p.vol_days + 1))
                scale = 1.0
            else:
                h = ctx.hist(iid, "mid")
                sc = self.score_intraday([v for _, v in h if v and v > 0])
                vol = realized_vol(h)
                scale = p.intraday_scale     # weaker signal, smaller bet
            if vol is None or vol <= 0:
                continue
            vol = max(vol, 0.25)             # floor: a calm spell must not lever up into a regime change
            # Dead band: weak/conflicting signals mean flat. Hysteresis: an existing position on the
            # same side is kept down to half the band, so the book does not flip on noise.
            side = 1.0 if sc > 0 else -1.0
            band = p.band if scale == 1.0 else min(0.9, 2 * p.band)
            if ctx.pos(iid) * side > 0:
                band *= 0.5
            if abs(sc) < band:
                continue
            strength = max(0.25, (abs(sc) - band) / (1.0 - band))
            # Funding drag: if the trend side pays an annualised rate above the penalty, cut size in half.
            f = x.fund
            if f is not None and side * f * 24 * 365 > p.fund_penalty_apr:
                strength *= 0.5
            notional = eq * p.asset_vol / vol * strength * scale
            notional = min(notional, p.max_inst_lev * eq)
            want[iid] = side * notional / x.mid
            notes.append(f"{coin} {sc:+.2f} vol {vol:.0%}")
        # Keep total gross inside the budget by scaling everything down together.
        gross = sum(abs(q) * ctx.get(i).mid for i, q in want.items())
        if gross > p.max_gross * eq:
            k = p.max_gross * eq / gross
            want = {i: q * k for i, q in want.items()}
        for iid, pos in ctx.positions.items():
            if pos.kind == "perp" and iid not in want:
                ctx.close(iid, tag="trend flat")
        for iid, q in want.items():
            ctx.target(iid, q, tol=p.tol, tag="trend")
        for n in notes[:5]:
            ctx.log(n)
