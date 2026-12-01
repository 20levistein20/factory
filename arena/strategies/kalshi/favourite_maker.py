"""Maker-entry favourite book: rest one-sided GTC bids on the 70c+ side and hold fills to settlement.

Burgi, Deng and Whelan (UCD WP25/19) find Kalshi contracts above 70c earn small positive returns after
fees, and larger ones for resting orders than for takers. We bid the favourite token (YES or NO) one tick
inside the spread where room exists, only where the maker fee (zero on most series) leaves a modelled edge,
spread across unrelated games/dates, categories and series, and hold every fill to settlement.
Unlike KA-003 / KA-006 we never take; unlike KA-010 we bid one side only and do not exit for the spread.
"""
from engine.sdk import Strategy

# pre-fee profit slope on price by category (study), shrunk ~0.62x toward its 2025 value (0.021 vs 0.034)
SLOPE = {"crypto": 0.036, "economics": 0.021, "finance": 0.020, "weather": 0.019, "politics": 0.010}


class FavouriteMaker(Strategy):
    NAME = "Favourite maker book"
    DESK = "kalshi"
    THESIS = ("Takers overpay for longshots, so patient bids on 70-90c favourites, filled at our price with no or "
              "small maker fees, settle at 1 more often than the price paid. Wrong if, after 150 settled fills, "
              "the win rate is below the average fill price plus fees per contract, i.e. realised P&L is negative.")
    PARAMS = {"min_px": 0.70, "max_px": 0.90, "min_hours": 3.0, "max_hours": 336.0, "min_vol24": 200,
              "max_spread": 0.04, "max_jump": 0.04, "lookback": 4, "default_slope": 0.013, "min_net": 0.0015,
              "stake_frac": 0.02, "max_pos": 30, "max_quotes": 10, "max_per_cat": 8, "max_per_series": 3,
              "group_frac": 0.06, "ttl": 4, "crack": 0.30, "floor": 0.35}

    @staticmethod
    def group_of(m):
        # one game / date across series: KXNFLSPREAD-26NOV30CARTB and KXNFLTD-26NOV30CARTB share a key;
        # price-threshold markets group by underlying, so BTC ladders on different dates count once
        if m.und:
            return "und:" + str(m.und)
        ev = (m.event or m.id or "")
        parts = ev.split("-", 1)
        return parts[1] if len(parts) > 1 and parts[1] else ev

    def edge(self, m, px):
        slope = SLOPE.get(m.cat, self.p.default_slope)
        return slope * (px - 0.5)          # expected profit per dollar staked, before fee

    def on_tick(self, ctx):
        p = self.p
        eq = ctx.equity or 0.0
        if eq <= 0:
            return
        grp_usd, cat_n, ser_n, held = {}, {}, {}, set()

        def add(m, usd):
            g = self.group_of(m)
            grp_usd[g] = grp_usd.get(g, 0.0) + usd
            cat_n[m.cat] = cat_n.get(m.cat, 0) + 1
            ser_n[m.series] = ser_n.get(m.series, 0) + 1
            held.add(m.event or m.id)     # one favourite per event: siblings are the same bet

        # 1) positions: hold to settlement; only cut a favourite that has clearly flipped
        n_pos = 0
        for tok, pos in list(ctx.positions.items()):
            m = ctx.get(tok)
            if m is None or (pos.q or 0) <= 0:
                continue
            n_pos += 1
            add(m, pos.q * (pos.avg or 0.0))
            b = m.bid(tok[-1])
            if b is not None and pos.avg is not None and (b <= pos.avg - p.crack or b < p.floor):
                ctx.cancel_all(tok)
                ctx.sell(tok, pos.q, tag="flip")

        # 2) resting bids: keep, reprice or drop
        quotes = {}
        for o in ctx.resting:
            if o.side != "buy":
                continue
            m = ctx.get(o.inst)
            want = self.quote_px(ctx, m, o.inst[-1]) if m is not None else None
            if want is None or abs(want - (o.limit or 0)) > 1e-6:
                ctx.cancel(o.id)
                continue
            quotes[o.inst] = o
            add(m, o.qty * o.limit)

        # 3) new quotes, best net edge per day of capital first
        cands = []
        for m in ctx.markets:
            if (m.event or m.id) in held:
                continue
            h = m.hours_left(ctx.now)
            if h is None or h < p.min_hours or h > p.max_hours or (m.vol24 or 0) < p.min_vol24:
                continue
            for side in ("Y", "N"):
                px = self.quote_px(ctx, m, side)
                if px is None:
                    continue
                qty = int(p.stake_frac * eq / px)
                if qty < max(5, m.min or 1):
                    continue
                fee = ctx.fee(m.token(side), px, qty, maker=True) or 0.0
                net = self.edge(m, px) - fee / (qty * px)
                if net < p.min_net:
                    continue
                cands.append((net / max(h / 24.0, 0.5), net, m, side, px, qty))
        cands.sort(key=lambda c: -c[0])
        n_q = len(quotes)
        for score, net, m, side, px, qty in cands:
            if n_q >= p.max_quotes or n_pos + n_q >= p.max_pos:
                break
            g = self.group_of(m)
            if (m.event or m.id) in held or cat_n.get(m.cat, 0) >= p.max_per_cat or ser_n.get(m.series, 0) >= p.max_per_series:
                continue
            room = p.group_frac * eq - grp_usd.get(g, 0.0)
            qty = int(min(qty, room / px, (ctx.cash or 0.0) / px))
            if qty < max(5, m.min or 1):
                continue
            ctx.buy(m.token(side), qty, limit=px, tif="gtc", ttl=p.ttl, tag="fav%.0f" % (net * 1e4))
            add(m, qty * px)
            n_q += 1
        ctx.log("pos %d quotes %d cands %d" % (n_pos, n_q, len(cands)))

    def quote_px(self, ctx, m, side):
        """Maker bid for the favourite token, or None if the market is not a calm 70-90c favourite."""
        p = self.p
        try:
            b, a = m.bid(side), m.ask(side)
        except Exception:
            return None
        if b is None or a is None or a <= b or a - b > p.max_spread:
            return None
        tick = m.tick or 0.01
        px = b + tick if a - b >= 2 * tick - 1e-9 else b     # improve by a tick only if it stays below the ask
        px = round(px, 4)
        if not (p.min_px <= px <= p.max_px) or px >= a:
            return None
        mids = [v for _, v in (ctx.hist(m.id, "mid", p.lookback) or []) if v is not None]
        if len(mids) < 2:
            return None
        if side == "N":
            mids = [1.0 - v for v in mids]
        if max(mids) - min(mids) > p.max_jump or mids[-1] < mids[0] - p.max_jump / 2:
            return None                                       # moving market: fills would be the bad ones
        return px
