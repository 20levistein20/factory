"""Cross-venue parity: Polymarket vs its Kalshi twin.

The same proposition listed on both venues should trade at (nearly) the same probability. We find
twins (crypto: same underlying, strike type and level, close within a few hours, with a lognormal
correction for the close-time gap; otherwise strict fuzzy title matching), buy the Polymarket token
that is cheap versus the twin's conservative side of the book, and sell it back once it converges.
"""
from engine.sdk import Strategy, YEAR_S, jaccard, prob_above, strike_prob, tokens

STOP = {"will", "the", "a", "an", "of", "in", "on", "by", "be", "to", "at", "for", "and", "or", "is", "yes", "no", "s"}
NEG = {"not", "no", "without", "fail", "fails", "lose", "loses"}


def num_tokens(ts):
    return {t for t in ts if any(c.isdigit() for c in t)}


def same_level(a, b):
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= 0.001 * max(abs(a), abs(b), 1e-9)


def norm_type(t):
    return {"greater_or_equal": "greater", "less_or_equal": "less"}.get(t, t)


class KalshiParity(Strategy):
    NAME = "PM Kalshi parity"
    DESK = "polymarket"
    THESIS = ("Kalshi and Polymarket list identical propositions to largely separate user bases, so their prices "
              "drift apart by more than fees and both spreads, and arbitrage flow pulls them back together. "
              "Wrong if Polymarket entries bought below the Kalshi bid do not exit at or settle above their cost "
              "plus fees on average, i.e. if Polymarket rather than Kalshi leads the twin.")
    PARAMS = {"min_edge": 0.025, "max_spread": 0.06, "max_gap_h": 6.0, "jac_min": 0.62, "fuzzy_gap_h": 36.0,
              "max_diff": 0.20, "min_hours": 2.0, "stake_frac": 0.03, "max_pos": 20, "max_new": 4,
              "exit_tol": 0.005, "stop": 0.15, "default_vol": 0.6}

    def vol_for(self, ctx, und, spot):
        # ATM implied vol from Deribit when available, else a conservative default
        ivs = [o.iv for o in ctx.options if o.und == und and o.iv and o.k and spot and abs(o.k / spot - 1) < 0.05]
        return sorted(ivs)[len(ivs) // 2] if ivs else self.p.default_vol

    def crypto_fair(self, ctx, pm, km):
        """Kalshi bid/ask for pm's Y proposition, shifted for the close-time gap. None if no twin."""
        ps, ks = pm.strike or {}, km.strike or {}
        if km.und != pm.und or norm_type(ks.get("type")) != norm_type(ps.get("type")):
            return None
        if norm_type(ps.get("type")) not in ("greater", "less", "between"):
            return None
        if not (same_level(ps.get("floor"), ks.get("floor")) and same_level(ps.get("cap"), ks.get("cap"))):
            return None
        gap = abs(pm.close - km.close) / 3600.0
        if gap > self.p.max_gap_h:
            return None
        adj = 0.0
        if gap > 0.25:
            spot = ctx.index.get(pm.und) if ctx.index else None
            if not spot:
                return None
            vol = self.vol_for(ctx, pm.und, spot)

            def at(ts):
                return strike_prob(pm, lambda k: prob_above(spot, k, max(ts - ctx.now, 60.0) / YEAR_S, vol))
            a, b = at(pm.close), at(km.close)
            if a is None or b is None:
                return None
            adj = a - b
        return km.yb + adj, km.ya + adj

    def find_twins(self, ctx, kal):
        """{poly id: (bid, ask) of the twin in Poly-Y terms, plus twin id}."""
        p = self.p
        crypto, index = {}, {}
        for km in kal:
            if km.yb is None or km.ya is None or km.close is None or (km.ya - km.yb) > p.max_spread:
                continue
            if km.und and km.strike:
                crypto.setdefault(km.und, []).append(km)
                continue
            ts = tokens(km.title) - STOP
            for t in ts:
                index.setdefault(t, []).append((km, ts))
        out = {}
        for pm in ctx.markets:
            if pm.close is None or pm.yb is None or pm.ya is None:
                continue
            if pm.und and pm.strike:
                for km in crypto.get(pm.und, []):
                    f = self.crypto_fair(ctx, pm, km)
                    if f is not None:
                        out[pm.id] = (f[0], f[1], km.id)
                        break
                continue
            if "[Y=" in (pm.title or ""):          # non yes/no outcomes: orientation is ambiguous, skip
                continue
            pt = tokens(pm.title) - STOP
            seen, scores = set(), []
            for t in pt:
                for km, kt in index.get(t, []):
                    if km.id in seen:
                        continue
                    seen.add(km.id)
                    # numbers and negations must agree exactly: "above 3%" vs "above 4%" is a different bet
                    if num_tokens(kt) != num_tokens(pt) or (kt & NEG) != (pt & NEG):
                        continue
                    if abs(km.close - pm.close) / 3600.0 > p.fuzzy_gap_h:
                        continue
                    scores.append((jaccard(pt, kt), km))
            scores.sort(key=lambda s: -s[0])
            # demand a clear, unique winner: a false match is a guaranteed loss
            if scores and scores[0][0] >= p.jac_min and (len(scores) == 1 or scores[0][0] - scores[1][0] >= 0.15):
                km = scores[0][1]
                if abs(km.mid - pm.mid) <= p.max_diff:
                    out[pm.id] = (km.yb, km.ya, km.id)
        return out

    def on_tick(self, ctx):
        p = self.p
        ok = ctx.ref.ok or {}
        if not ok.get("kalshi") or not ok.get("polymarket") or not ctx.ref.kalshi or not ctx.markets:
            return                                   # a venue is down: no twin, no trade
        twins = self.find_twins(ctx, ctx.ref.kalshi)
        # ---- exits: convergence, or both venues moved against us
        for tok, pos in ctx.positions.items():
            m = ctx.get(tok)
            side = tok[-1]
            if m is None or pos.q <= 0 or m.bid(side) is None or m.id not in twins:
                continue                             # twin gone: hold to settlement
            kb, ka, _ = twins[m.id]
            fair = (kb + ka) / 2.0 if side == "Y" else 1.0 - (kb + ka) / 2.0
            bid = m.bid(side)
            net = bid - ctx.fee(m.id, bid, pos.q) / pos.q
            if net >= fair - p.exit_tol and net > pos.avg:
                ctx.sell(tok, pos.q, tag="converged")
            elif fair < pos.avg - p.stop:
                ctx.sell(tok, pos.q, tag="stop")
        # ---- entries: Poly ask + fee below the twin's conservative side by min_edge
        held = ctx.positions
        cands = []
        for m in ctx.markets:
            tw = twins.get(m.id)
            h = m.hours_left(ctx.now)
            if tw is None or h is None or h < p.min_hours or m.spread is None or m.spread > p.max_spread:
                continue
            kb, ka, kid = tw
            for side, fair in (("Y", kb), ("N", 1.0 - ka)):
                ask = m.ask(side)
                if ask is None or not (0.02 <= ask <= 0.98):
                    continue
                cost = ask + ctx.fee(m.id, ask, 100) / 100.0
                if fair - cost >= p.min_edge:
                    cands.append((fair - cost, m, side, ask, cost))
        cands.sort(key=lambda c: -c[0])
        opened = 0
        for edge, m, side, ask, cost in cands:
            if opened >= p.max_new or len(held) + opened >= p.max_pos:
                break
            if m.token("Y") in held or m.token("N") in held:
                continue
            # size grows with edge but stays small: many independent twins beat one big bet
            stake = min(p.stake_frac, p.stake_frac * edge / 0.05) * ctx.equity
            qty = int(min(stake / cost, 0.5 * m.ask_size(side)))
            if qty >= max(m.min or 5, 5) and qty * cost <= ctx.cash:
                ctx.buy(m.token(side), qty, limit=ask, tag="parity %.3f" % edge)
                opened += 1
        ctx.log("twins=%d cands=%d opened=%d" % (len(twins), len(cands), opened))
