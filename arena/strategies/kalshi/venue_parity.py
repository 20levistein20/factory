"""Kalshi vs Polymarket parity: the same event should not trade at two prices.

Twins are found two ways. Crypto threshold markets match on underlying, strike type and levels,
with close times within a few hours; any gap is bridged with the option chain's term structure
(or the pair is skipped if the chain is missing). Everything else needs a careful title match:
IDF-weighted token overlap, identical numbers, identical polarity words, Kalshi's outcome subtitle
contained in the Polymarket title, close times within a day and a clear winner over the runner-up,
because a false twin is a guaranteed loss. We buy the Kalshi side only when its ask plus fee is
below the twin's *bid* (both spreads paid) by a buffer, and sell when Kalshi converges.
"""
import math

from engine.sdk import Strategy, chain_prob_above, clamp, kelly_binary, strike_prob, tokens

STOP = {"will", "the", "a", "an", "of", "in", "on", "by", "be", "to", "at", "for", "and", "or", "is", "who",
        "what", "which", "yes", "this", "than", "before", "after", "end", "market", "price"}
POLAR = {"not", "no", "never", "fail", "above", "below", "over", "under", "less", "more", "fewer", "lose",
         "win", "higher", "lower", "up", "down", "least", "most", "out", "cut", "hike", "raise",
         "increase", "decrease", "pause", "hold"}
KIND = {"greater": "g", "greater_or_equal": "g", "less": "l", "less_or_equal": "l", "between": "b"}


class VenueParity(Strategy):
    NAME = "Kalshi-Polymarket parity"
    DESK = "kalshi"
    THESIS = ("Identical contracts on Kalshi and Polymarket are priced by different crowds, and when Kalshi's ask is "
              "below Polymarket's bid (net of fees) it is the stale side and converges or settles toward the twin. "
              "Wrong if trades entered on a cross-venue gap lose money on average after fees, i.e. Kalshi was right.")
    PARAMS = {"buffer": 0.015, "min_title_sim": 0.65, "sim_margin": 0.15, "max_gap_h_crypto": 6.0,
              "max_gap_h_text": 24.0, "max_twin_spread": 0.05, "min_twin_vol24": 5000, "min_hours": 2.0,
              "kelly_mult": 0.3, "max_mkt_frac": 0.04, "max_event_frac": 0.10, "max_gross_frac": 0.7,
              "max_new": 5, "exit_buf": 0.0, "min_px": 0.04, "max_positions": 30}

    def on_tick(self, ctx):
        p = self.p
        poly = [x for x in (ctx.ref.polymarket or []) if x.yb is not None and x.ya is not None and x.close
                and x.ya - x.yb <= p.max_twin_spread and (x.vol24 or 0) >= p.min_twin_vol24]
        if not poly or not (ctx.ref.ok or {}).get("polymarket", True):
            return                                     # twin venue down: do nothing, hold what we have
        pairs = ctx.memory.setdefault("pairs", {})
        crypto, text = self.index(poly)
        gross = sum(x.q * x.avg for x in ctx.positions.values() if x.kind == "binary")
        ev_cost = {}
        for x in ctx.positions.values():
            ev_cost[x.ev] = ev_cost.get(x.ev, 0.0) + x.q * x.avg
        # ---- exits: Kalshi bid has converged to the twin (or the gap has flipped)
        for tok, pos in ctx.positions.items():
            mid = tok[:-2]
            m, tw = ctx.get(mid), ctx.get(pairs.get(mid) or "")
            if m is None or tw is None or tw.yb is None or tw.ya is None:
                continue                               # twin gone: hold to settlement
            fy = self.twin_fair(ctx, m, tw)
            side, bid = tok[-1], m.bid(tok[-1])
            if fy is None or bid is None:
                continue
            fs = fy if side == "Y" else 1.0 - fy
            if bid - ctx.fee(mid, bid, pos.q) / pos.q >= fs - p.exit_buf:
                ctx.sell(tok, pos.q, limit=bid, tag="converged")
        live = {k for k in (t[:-2] for t in ctx.positions)}
        ctx.memory["pairs"] = {k: v for k, v in pairs.items() if k in live}
        # ---- entries
        opened, npos = 0, len(ctx.positions)
        for m in sorted(ctx.markets, key=lambda m: -(m.vol24 or 0)):
            h = m.hours_left(ctx.now)
            if opened >= p.max_new or npos + opened >= p.max_positions:
                break
            if h is None or h < p.min_hours or m.yb is None or m.ya is None:
                continue
            tw = self.match(m, crypto, text, ctx.now)
            if tw is None:
                continue
            fy = self.twin_fair(ctx, m, tw)
            if fy is None:
                continue
            gap_h = abs(m.close - tw.close) / 3600.0
            for side in ("Y", "N"):
                tok, other = m.token(side), m.token("N" if side == "Y" else "Y")
                ask = m.ask(side)
                if ask is None or ask < p.min_px or ask > 1 - p.min_px or ctx.pos(other) > 0 or ctx.pos(tok) > 0:
                    continue
                # twin bid on this side, shifted by the close-time adjustment
                adj = fy - (tw.yb + tw.ya) / 2.0
                tbid = (tw.yb + adj) if side == "Y" else (1.0 - tw.ya - adj)
                fee = ctx.fee(m.id, ask, 100) / 100.0
                edge = tbid - ask - fee
                if edge < p.buffer + 0.002 * gap_h:
                    continue
                fs = fy if side == "Y" else 1.0 - fy
                f = kelly_binary(tbid, ask + fee) * p.kelly_mult    # size on the conservative twin bid
                room = min(f * ctx.equity, p.max_mkt_frac * ctx.equity,
                           p.max_event_frac * ctx.equity - ev_cost.get(m.event or m.id, 0.0),
                           p.max_gross_frac * ctx.equity - gross, ctx.cash * 0.95)
                qty = int(room / (ask + fee))
                if qty >= 5:
                    ctx.buy(tok, qty, limit=ask, tag="parity %.3f fair %.2f" % (edge, fs))
                    ctx.memory["pairs"][m.id] = tw.id
                    gross += qty * ask
                    ev_cost[m.event or m.id] = ev_cost.get(m.event or m.id, 0.0) + qty * ask
                    opened += 1
                break

    def index(self, poly):
        crypto, text = {}, {"by_tok": {}, "df": {}, "n": len(poly), "toks": {}}
        for x in poly:
            s = x.strike or {}
            if x.und and KIND.get(s.get("type")):
                crypto.setdefault((x.und, KIND[s["type"]]), []).append(x)
            elif x.und or "[Y=" in (x.title or ""):
                continue                               # crypto without a usable strike, or not a yes/no market
            else:
                tk = tokens(x.title) - STOP
                text["toks"][x.id] = tk
                for t in tk:
                    text["by_tok"].setdefault(t, []).append(x)
                    text["df"][t] = text["df"].get(t, 0) + 1
        return crypto, text

    def match(self, m, crypto, text, now):
        p = self.p
        s = m.strike or {}
        if m.und:                                      # crypto: structural match only, never by title
            kind = KIND.get(s.get("type"))
            if not kind:
                return None
            best = None
            for x in crypto.get((m.und, kind), []):
                xs = x.strike or {}
                if not (same(s.get("floor"), xs.get("floor")) and same(s.get("cap"), xs.get("cap"))):
                    continue
                gap = abs(x.close - m.close) / 3600.0
                if gap <= p.max_gap_h_crypto and (best is None or gap < best[0]):
                    best = (gap, x)
            return best[1] if best else None
        title = m.title or ""
        mk = tokens(title) - STOP
        sub = tokens(title[title.find("["):]) - STOP if "[" in title else set()
        nums = {t for t in mk if t[0].isdigit()}
        cands = {}
        for t in mk:
            for x in text["by_tok"].get(t, []):
                cands[x.id] = x
        scored = []
        for x in cands.values():
            xk = text["toks"][x.id]
            if abs(x.close - m.close) > p.max_gap_h_text * 3600 or {t for t in xk if t[0].isdigit()} != nums:
                continue
            if (xk & POLAR) != (mk & POLAR) or not sub <= xk:
                continue
            w = lambda ts: sum(math.log(1.0 + text["n"] / text["df"].get(t, 1)) for t in ts)
            scored.append((w(mk & xk) / max(w(mk | xk), 1e-9), x.id, x))
        scored.sort(key=lambda z: (-z[0], z[1]))
        if not scored or scored[0][0] < p.min_title_sim:
            return None
        if len(scored) > 1 and scored[0][0] - scored[1][0] < p.sim_margin:
            return None                                # ambiguous: two plausible twins
        return scored[0][2]

    def twin_fair(self, ctx, m, tw):
        """Twin YES mid, shifted to the Kalshi close with the option chain when closes differ by >1h."""
        mid = (tw.yb + tw.ya) / 2.0
        if not m.und or abs(m.close - tw.close) <= 3600:
            return mid
        opts = [o for o in (ctx.ref.options or []) if o.get("und") == m.und]
        if not opts:
            return None
        pk = strike_prob(m, lambda k: chain_prob_above(opts, m.und, k, m.close, ctx.now))
        pt = strike_prob(m, lambda k: chain_prob_above(opts, m.und, k, tw.close, ctx.now))
        if pk is None or pt is None:
            return None
        return clamp(mid + pk - pt, 0.01, 0.99)


def same(a, b):
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= max(0.0006 * abs(a), 0.011)
