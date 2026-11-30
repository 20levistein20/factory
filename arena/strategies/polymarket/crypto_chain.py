"""Crypto price markets on Polymarket versus the Deribit option chain.

Threshold markets (greater / less / between) get a fair value from chain_prob_above, which uses
the listed smile and term structure. Barrier markets (touch_up / touch_down) get prob_touch with the
chain's implied vol at the barrier strike and the market's expiry. Crypto is Polymarket's priciest
taker category (7% * p(1-p)), so a trade needs fair - (ask + fee) above a buffer that also grows
with the spread. Positions are sold when the bid, net of fee, exceeds our fair value.
"""
from engine.sdk import YEAR_S, Strategy, chain_prob_above, kelly_binary, prob_touch, strike_prob


def chain_iv(options, und, k, exp, now):
    """Implied vol near strike k for the first listed expiry at or after exp (else the last one)."""
    rows = [o for o in options if o.und == und and o.iv and o.k and o.exp and o.exp > now]
    if not rows:
        return None
    exps = sorted({o.exp for o in rows})
    e = next((x for x in exps if x >= exp), exps[-1])
    if exp > e + 14 * 86400:            # chain does not reach that far: no estimate
        return None
    near = sorted((o for o in rows if o.exp == e), key=lambda o: abs(o.k - k))[:2]
    return sum(o.iv for o in near) / len(near) if near else None


class CryptoChain(Strategy):
    NAME = "Crypto binaries vs Deribit chain"
    DESK = "polymarket"
    THESIS = ("Deribit options are far deeper than Polymarket crypto binaries, so the chain-implied probability "
              "(and chain vol for barrier markets) is the better forecast; trade binaries that stray from it by more "
              "than fee plus spread. Wrong if entries priced against the chain lose money after fees at settlement.")
    PARAMS = {"min_edge": 0.035, "spread_mult": 0.5, "max_gap": 0.2, "min_hours": 3.0, "max_days": 30.0,
              "max_spread": 0.05, "kelly_mult": 0.15, "max_stake_frac": 0.04, "max_event_frac": 0.1, "max_new": 4,
              "touch_buffer": 0.01, "touch_lookback_d": 31, "min_vol24": 1000}

    def fair_yes(self, ctx, m, chain):
        """Chain-implied YES probability, or None when the chain or the market cannot support one."""
        if not chain:
            return None
        s = m.strike or {}
        typ = s.get("type")
        if typ in ("touch_up", "touch_down"):
            bar = s.get("floor") if typ == "touch_up" else s.get("cap")
            spot = (ctx.index or {}).get(m.und)
            if not bar or not spot or spot <= 0:
                return None
            up = typ == "touch_up"
            # already at or near the barrier: the market may have touched already; too ambiguous
            if (spot >= bar * (1 - self.p.touch_buffer)) if up else (spot <= bar * (1 + self.p.touch_buffer)):
                return None
            # the window can start before today: skip if recent daily closes came close to the barrier
            closes = [v for _, v in ctx.daily("HL:" + m.und, self.p.touch_lookback_d) if v]
            if closes and ((max(closes) >= bar * 0.97) if up else (min(closes) <= bar * 1.03)):
                return None
            iv = chain_iv(chain, m.und, bar, m.close, ctx.now)
            if not iv:
                return None
            return prob_touch(spot, bar, (m.close - ctx.now) / YEAR_S, iv)
        return strike_prob(m, lambda k: chain_prob_above(chain, m.und, k, m.close, ctx.now))

    def on_tick(self, ctx):
        p = self.p
        if not ctx.ref.options or not ctx.index:     # derivatives desk down: do nothing at all
            return
        fairs, by_und = {}, {}
        for o in ctx.ref.options:                    # split the chain once per tick: keeps the tick fast
            by_und.setdefault(o.und, []).append(o)
        for m in ctx.markets:
            if not m.und or not m.strike or m.close is None:
                continue
            hl = m.hours_left(ctx.now)
            if hl is None or hl < p.min_hours or hl > p.max_days * 24:
                continue
            f = self.fair_yes(ctx, m, by_und.get(m.und))
            # a huge gap to the market usually means a parsing or rule mismatch, not an edge
            if f is not None and m.mid is not None and abs(f - m.mid) <= p.max_gap:
                fairs[m.id] = (m, f)
        # 1) exits: sell when the bid (net of fee) pays more than our fair value
        ev_exp = {}
        for tok, pos in ctx.positions.items():
            m = ctx.get(tok)
            if m is None or not pos.q or pos.q <= 0:
                continue
            ev_exp[m.event or m.id] = ev_exp.get(m.event or m.id, 0.0) + pos.q * (pos.avg or 0)
            if m.id not in fairs:
                continue                             # no fresh fair: hold to settlement
            side = tok[-1]
            fs = fairs[m.id][1] if side == "Y" else 1.0 - fairs[m.id][1]
            bid = m.bid(side)
            if bid is not None and bid - ctx.fee(m.id, bid, 100) / 100.0 > fs + 0.005:
                ctx.sell(tok, pos.q, limit=bid, tag="fair reached")
        # 2) entries ranked by net edge
        cands = []
        for mid, (m, f) in fairs.items():
            if (m.vol24 or 0) < p.min_vol24 or m.spread is None or m.spread > p.max_spread:
                continue
            if ctx.pos(m.token("Y")) > 0 or ctx.pos(m.token("N")) > 0:
                continue
            for side, fs in (("Y", f), ("N", 1.0 - f)):
                ask = m.ask(side)
                if ask is None or not (0.03 <= ask <= 0.97):
                    continue
                cost = ask + ctx.fee(m.id, ask, 100) / 100.0
                # spread counts too: we are marked at the bid the moment we fill
                edge = fs - cost - p.spread_mult * m.spread
                if edge >= p.min_edge:
                    cands.append((edge, m, side, fs, ask, cost))
        cands.sort(key=lambda c: -c[0])
        opened, cash = 0, (ctx.cash or 0.0) - 0.05 * ctx.equity
        for edge, m, side, fs, ask, cost in cands:
            if opened >= p.max_new or len(ctx.positions) + opened >= 38:
                break
            ev = m.event or m.id
            stake = min(kelly_binary(fs, cost) * p.kelly_mult, p.max_stake_frac) * ctx.equity
            stake = min(stake, p.max_event_frac * ctx.equity - ev_exp.get(ev, 0.0), cash)
            qty = int(min(stake / cost, 0.5 * m.ask_size(side)))
            if qty < max(m.min or 1, 5):
                continue
            ctx.buy(m.token(side), qty, limit=ask, tag="chain edge")
            opened += 1
            cash -= qty * cost
            ev_exp[ev] = ev_exp.get(ev, 0.0) + qty * cost
            ctx.log(f"{side} {m.title[:44]} fair {fs:.3f} ask {ask} edge {edge:.3f}")
