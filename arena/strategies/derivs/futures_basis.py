"""Dated-futures basis carry: short a Deribit dated future, long a perp on the same coin.

A dated future that trades above the index must converge to it at expiry (it settles to the
delivery index), so short future + long perp in equal coins is delta-neutral and earns the basis.
Per underlying we score every expiry by annualised carry net of everything we can see now:
  locked  = future bid - perp ask (spreads paid on entry)
  costs   = future taker fee + Deribit delivery fee at settlement (2.5 bps; the paper engine charges 0,
            counted anyway so paper is a floor on live) + perp taker fee in and out + perp exit spread
  funding = expected perp funding over the hold (half credit when it pays the long)
and choose the perp leg (Deribit or Hyperliquid) with the lowest total cost. Only expiries between
min_days and max_days qualify; a tenor penalty prefers shorter, lower basis-vol contracts. Entry needs
min_ann net; a held structure is kept to settlement unless its remaining carry falls below exit_ann.
The perp leg is re-hedged every tick to exactly offset the futures held, and closed once they expire.
"""
from engine.sdk import Strategy, mean

YEAR_D = 365.0


class FuturesBasis(Strategy):
    NAME = "Futures basis carry"
    DESK = "derivs"
    THESIS = ("Deribit dated futures trade at a 2-5%/yr premium to the index because leveraged longs pay to hold "
              "delivery contracts, and they converge to the index at expiry; short the future, long a perp in equal "
              "coins, and the basis is earned delta-neutral net of fees, spreads and perp funding. Wrong if a "
              "structure held to settlement loses money net of all costs, or the bot's daily P&L after two weeks "
              "is negative while the entry basis it recorded was positive.")
    PARAMS = {"unds": "BTC,ETH", "notional": 0.6, "min_days": 14.0, "max_days": 240.0, "min_ann": 0.02,
              "exit_ann": 0.005, "tenor_pen": 0.025, "settle_days": 3.0, "max_fspread_bps": 15.0,
              "max_pspread_bps": 8.0, "deliv_fee": 0.00025, "min_vol24": 1e6, "fund_w": 0.5, "tol": 0.25, "hedge_tol": 0.02}

    def on_tick(self, ctx):
        p, now, mem = self.p, ctx.now, ctx.memory
        legs = mem.setdefault("perp", {})
        eq = max(ctx.equity or 0.0, 0.0)
        held = {}                                     # und -> {future id: signed qty}, live and expired
        for iid, pos in (ctx.positions or {}).items():
            if pos.kind == "future" and pos.q and pos.und:
                held.setdefault(pos.und, {})[iid] = pos.q
        unds = [u.strip() for u in str(p.unds).split(",") if u.strip()]
        for und in unds:
            try:
                self.manage(ctx, und, held.get(und, {}), legs, eq)
            except (TypeError, ValueError, ZeroDivisionError, KeyError) as e:
                ctx.log(f"{und}: skipped ({e!r:.60})")
        # close perp legs of coins we no longer trade (and nothing else)
        for und in [u for u in legs if u not in unds]:
            ctx.close(legs.pop(und), tag="basis: lane exit")

    # ------------------------------------------------------------------ per underlying
    def manage(self, ctx, und, held, legs, eq):
        p, now = self.p, ctx.now
        idx = (ctx.index or {}).get(und)
        if not idx or idx <= 0:
            ctx.log(f"{und}: no index, holding")
            return
        perps = {x.id: x for x in (ctx.perps or []) if x.und == und and self.ok(x, p.max_pspread_bps)}
        live = {}
        for iid, q in held.items():
            x = ctx.get(iid)
            exp = (x.exp if x is not None else None) or (ctx.positions.get(iid) or {}).get("exp")
            if exp and exp > now:
                live[iid] = (q, x, (exp - now) / 86400.0)
        perp_id = legs.get(und)
        if perp_id and perp_id not in perps and ctx.pos(perp_id):
            ctx.log(f"{und}: perp leg {perp_id} not quoted, holding")
            return
        # 1. held structures: keep to settlement unless the remaining carry is gone
        keep = {}
        for iid, (q, x, days) in live.items():
            px = perps.get(perp_id) if perp_id else None
            if x is None or px is None or not self.ok(x, 1e9) or days <= p.settle_days:
                keep[iid] = q                          # cannot price it, or let it settle: hold
                continue
            remain = (x.ask - px.bid) / idx - p.deliv_fee   # left to earn if kept to expiry, net of delivery fee
            ann = remain * YEAR_D / days - self.fund_cost(ctx, px)
            if ann < p.exit_ann:
                ctx.close(iid, tag="basis: carry gone")
                ctx.log(f"{und}: exit {iid} remaining {ann:+.2%}/yr")
            else:
                keep[iid] = q
        # 2. new structure when nothing live is kept
        if not keep and perps:
            choices = [perps[perp_id]] if perp_id and ctx.pos(perp_id) else list(perps.values())
            best = self.pick(ctx, und, idx, choices)
            if best is not None:
                score, net, fut, px, days = best
                qty = p.notional * eq / idx
                if qty > 0:
                    ctx.target(fut.id, -qty, tol=p.tol, tag="basis: short future")
                    keep[fut.id] = -qty
                    perp_id = px.id
                    legs[und] = perp_id
                    ctx.log(f"{und}: short {fut.id} {days:.0f}d net {net:+.2%}/yr vs {px.id}")
            elif not ctx.pos(perp_id or ""):
                ctx.log(f"{und}: no expiry clears {p.min_ann:.1%}/yr net; standing aside")
        elif keep:
            # resize the kept future toward the target notional (tolerant, so no churn)
            tgt = -p.notional * eq / idx / len(keep)
            for iid, q in list(keep.items()):
                if live.get(iid) and live[iid][2] > p.settle_days and abs(tgt - q) > p.tol * max(abs(tgt), abs(q)):
                    ctx.target(iid, tgt, tag="basis: resize")
                    keep[iid] = tgt
        # 3. perp hedge: long exactly the coins the kept futures are short; flat once they expire
        if perp_id:
            want = -sum(keep.values())
            cur = ctx.pos(perp_id)
            if abs(want) < 1e-9:
                if cur:
                    ctx.close(perp_id, tag="basis: futures settled")
                legs.pop(und, None)
            elif abs(want - cur) > p.hedge_tol * abs(want):
                ctx.target(perp_id, want, tag="basis: hedge")

    def pick(self, ctx, und, idx, perps):
        """Best (score, net_ann, future, perp, days) across expiries and perp legs, or None."""
        p, now = self.p, ctx.now
        best = None
        for f in ctx.futures or []:
            if f.und != und or not f.exp or not self.ok(f, p.max_fspread_bps) or (f.vol24 or 0) < p.min_vol24:
                continue
            days = (f.exp - now) / 86400.0
            if days < p.min_days or days > p.max_days:
                continue
            for px in perps:
                locked = (f.bid - px.ask) / idx
                fee_f = ctx.fee(f.id, f.bid, 1.0) / f.bid
                fee_p = ctx.fee(px.id, px.ask, 1.0) / px.ask
                cost = fee_f + p.deliv_fee + 2.0 * fee_p + (px.ask - px.bid) / px.ask
                net = (locked - cost) * YEAR_D / days - self.fund_cost(ctx, px)
                score = net - p.tenor_pen * days / YEAR_D
                if net >= p.min_ann and (best is None or score > best[0]):
                    best = (score, net, f, px, days)
        return best

    def fund_cost(self, ctx, px):
        """Expected annualised funding paid by a LONG perp (negative = received, counted at fund_w)."""
        cur = px.fund if px.fund is not None else 0.0
        hs = [v for _, v in ctx.hist(px.id, "fund") if v is not None]
        f = 0.5 * cur + 0.5 * (mean(hs) if hs else cur)
        ann = f * 24.0 * YEAR_D
        return ann if ann > 0 else self.p.fund_w * ann

    @staticmethod
    def ok(x, max_bps):
        b, a = x.bid, x.ask
        return bool(b and a and a > b > 0 and (a - b) / b * 1e4 <= max_bps)
