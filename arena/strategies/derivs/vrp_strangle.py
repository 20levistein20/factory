"""Short ~1-week OTM strangles on BTC and ETH when implied volatility is clearly rich to realised.

Entry needs ATM implied vol to beat the larger of 20-day (ctx.daily) and 24h (ctx.hist) realised vol
by both a ratio and an absolute gap, and no vol spike in progress. Strikes are ~0.15 delta, size is
the minimum lot (or a small multiple) capped by notional and by the short-option margin budget.
Residual delta is hedged with the perp only when it drifts past a band, so hedge fees stay small.
Exits: take profit when most of the credit has decayed, a hard stop at a loss equal to the credit,
a hard stop when short-term realised vol spikes above the vol we sold, and a time exit before
expiry so we never hold the gamma of the last day.
"""
import math

from engine.sdk import Strategy, bs_delta, realized_vol, YEAR_S

LOT = {"BTC": 0.1, "ETH": 1.0}


class VrpStrangle(Strategy):
    NAME = "VRP short strangle, delta-hedged"
    DESK = "derivs"
    THESIS = ("Option buyers overpay for crash and squeeze insurance, so BTC/ETH implied vol usually exceeds the "
              "vol that is later realised; selling hedged OTM strangles only when implied is clearly above realised "
              "harvests that premium. Wrong if, over a month, stop-outs and hedging costs exceed the credit kept "
              "on profitable expiries, i.e. realised vol after entry is not below the implied vol we sold.")
    PARAMS = {"unds": "BTC,ETH", "target_delta": 0.15, "min_days": 4.0, "max_days": 10.0, "target_days": 7.0,
              "iv_rv_ratio": 1.2, "min_gap": 0.07, "spike_ratio": 1.6, "notional_frac": 0.7, "margin_frac": 0.45,
              "take": 0.55, "stop": 1.0, "spike_stop": 1.5, "exit_days": 1.0, "hedge_band": 0.15,
              "max_leg_spread": 0.3, "cooldown_h": 24.0}

    def on_tick(self, ctx):
        p, mem, now = self.p, ctx.memory, ctx.now
        st, cool = mem.setdefault("st", {}), mem.setdefault("cool", {})
        eq = ctx.equity or 0.0
        legs = {}
        for iid, pos in ctx.positions.items():
            if pos.kind == "option" and pos.q:
                o = ctx.get(iid)
                und = pos.und or (o.und if o else None)
                legs.setdefault(und, []).append((iid, pos, o))
        for und in [u.strip() for u in str(p.unds).split(",") if u.strip() in LOT]:
            perp = self.hedge_perp(ctx, und)
            spot = ctx.index.get(und) if ctx.index else None
            spot = spot or (perp.mark if perp else None)
            if not spot:
                continue
            if legs.get(und):
                self.manage(ctx, und, legs[und], perp, spot, eq, st.setdefault(und, {}), cool)
            else:
                st.pop(und, None)
                self.unhedge(ctx, und, "unhedge")
                if cool.get(und, 0) <= now:
                    self.enter(ctx, und, perp, spot, eq, st)

    def hedge_perp(self, ctx, und):
        for iid in ("HL:" + und, "DRB:" + und + "-PERPETUAL"):
            x = ctx.get(iid)
            if x is not None and x.bid and x.ask:
                return x
        return None

    def unhedge(self, ctx, und, tag):
        for iid in ("HL:" + und, "DRB:" + und + "-PERPETUAL"):
            if ctx.pos(iid):
                ctx.close(iid, tag=tag)

    def rv(self, ctx, und, perp):
        """(conservative realised vol, short-term realised vol): 20d daily and 24h half-hour series; short-term = last 6h."""
        d = realized_vol([(t, c) for t, c in ctx.daily("HL:" + und, 21) if c]) if ctx.daily("HL:" + und) else None
        h = realized_vol([(t, v) for t, v in ctx.hist(perp.id, "mid") if v]) if perp is not None else None
        s = realized_vol([(t, v) for t, v in ctx.hist(perp.id, "mid", 13) if v]) if perp is not None else None
        base = max(d or 0.0, h or 0.0)
        return (base or None), s

    def enter(self, ctx, und, perp, spot, eq, st):
        p, now = self.p, ctx.now
        chain = [o for o in ctx.options if o.und == und and o.iv and o.u and o.k and o.bid and o.ask and o.exp
                 and o.cp in ("C", "P") and p.min_days <= o.days_left(now) <= p.max_days]
        if not chain or eq <= 0:
            return
        exp = min({o.exp for o in chain}, key=lambda e: abs((e - now) / 86400.0 - p.target_days))
        chain = [o for o in chain if o.exp == exp]
        t = (exp - now) / YEAR_S
        fwd = chain[0].u
        atm = sorted(chain, key=lambda o: abs(o.k - fwd))[:2]
        iv = sum(o.iv for o in atm) / len(atm)
        rv, rv_short = self.rv(ctx, und, perp)
        if rv is None:
            return
        if iv < p.iv_rv_ratio * rv or iv - rv < p.min_gap:
            return                                          # no clear variance premium
        if rv_short and rv_short > p.spike_ratio * iv:
            return                                          # a vol spike is under way; do not sell into it
        pick = {}
        for cp in ("C", "P"):
            side = [o for o in chain if (o.k > fwd if cp == "C" else o.k < fwd) and o.cp == cp]
            if side:
                pick[cp] = min(side, key=lambda o: abs(abs(bs_delta(o.u, o.k, t, o.iv, cp)) - p.target_delta))
        if len(pick) < 2:
            return
        lot = LOT[und]
        units = math.floor(p.notional_frac * eq / (lot * spot))
        if units < 1 and lot * spot <= 1.2 * eq:
            units = 1                                       # the minimum lot is allowed if not absurdly large
        margin_per = sum(self.margin(o, spot) * lot for o in pick.values())
        used = 0.0                                          # margin already posted by other short options
        for iid2, q2 in ctx.positions.items():
            o2 = ctx.get(iid2) if q2.kind == "option" and q2.q < 0 else None
            if o2 is not None:
                used += self.margin(o2, o2.index or spot) * abs(q2.q)
        units = min(units, math.floor((p.margin_frac * eq - used) / margin_per)) if margin_per > 0 else 0
        if units < 1:
            return
        qty = round(units * lot, 6)
        for o in pick.values():
            mid = (o.bid + o.ask) / 2.0
            if (o.ask - o.bid) / mid > p.max_leg_spread or o.bid * qty < 4.0 * ctx.fee(o.id, o.bid, qty):
                return                                      # spread or fee would eat the premium
        for o in pick.values():
            ctx.sell(o.id, qty, limit=o.bid, tag="sell strangle")
        st[und] = {"iv": iv, "t": now}
        ctx.log(f"{und} sell {qty} {int(pick['P'].k)}P/{int(pick['C'].k)}C iv {iv:.0%} rv {rv:.0%}")

    def margin(self, o, spot):
        """Mirror of the broker's short-option margin: 15% of index less OTM amount, floor 10%."""
        otm = max(0.0, (o.k or spot) - spot) if o.cp == "C" else max(0.0, spot - (o.k or spot))
        return max(0.15 * spot - otm, 0.10 * spot)

    def manage(self, ctx, und, legs, perp, spot, eq, s, cool):
        p, now = self.p, ctx.now
        credit = sum(-pos.q * pos.avg for _, pos, _ in legs if pos.q < 0)
        cost, delta, days = 0.0, 0.0, 99.0
        for iid, pos, o in legs:
            if o is None or not o.ask:
                cost = None
                break
            cost += abs(pos.q) * o.ask
            days = min(days, o.days_left(now) if o.exp else 99.0)
            if o.u and o.k and o.exp:
                vol = o.iv or s.get("iv") or 0.6
                delta += pos.q * bs_delta(o.u, o.k, max(o.exp - now, 60) / YEAR_S, vol, o.cp)
        _, rv_short = self.rv(ctx, und, perp)
        why = s.get("closing")
        if not why and days < p.exit_days:
            why = "time exit"
        elif not why and cost is not None and credit > 0 and cost <= (1 - p.take) * credit:
            why = "take profit"
        elif not why and cost is not None and credit > 0 and cost >= (1 + p.stop) * credit:
            why = "loss stop"
        elif not why and rv_short and s.get("iv") and rv_short > p.spike_stop * s["iv"] \
                and cost is not None and cost > credit:     # spike AND underwater: get out before gamma compounds
            why = "vol spike stop"
        if why:
            s["closing"] = why                              # keep closing on later ticks if fills are partial
            if why != "take profit" and why != "time exit":
                cool[und] = now + p.cooldown_h * 3600
            for iid, pos, o in legs:
                ctx.buy(iid, -pos.q, limit=o.ask if o is not None else None, tag=why)
            self.unhedge(ctx, und, why)
            ctx.log(f"{und} {why}")
            return
        if perp is None or cost is None:
            return
        other = "DRB:" + und + "-PERPETUAL" if perp.venue == "hl" else "HL:" + und
        if ctx.pos(other):
            ctx.close(other, tag="move hedge")              # keep the hedge on one venue only
        hq = ctx.pos(perp.id) + ctx.pos(other)
        if abs(delta + hq) * spot > p.hedge_band * eq:     # hedge only when residual delta drifts past the band
            ctx.target(perp.id, -delta, tag="delta hedge")
