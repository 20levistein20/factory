"""Fade statistically extreme perp premiums.

Two kinds of spread, both measured on ctx.hist and z-scored against their own ~24h history:
  * pair:   HL:BTC vs DRB:BTC-PERPETUAL (and ETH). Long the cheap venue, short the rich one, equal
            coins, so the trade is price-neutral and earns only the convergence (plus funding gap).
  * single: a Hyperliquid perp's mid vs its oracle index. Short a rich perp / buy a cheap one;
            unhedged, so it is sized smaller and the book's net direction is capped.
An entry needs |z| above a threshold AND an expected capture (deviation to be recovered plus
funding over the hold) larger than round-trip fees and spread by a margin. Exit on
normalisation, on a z-score stop, or after a time stop.
"""
from engine.sdk import Strategy, mean, stdev


class PremiumFade(Strategy):
    NAME = "Perp premium fade"
    DESK = "derivs"
    THESIS = ("Perp premiums to the oracle and across venues are pinned by arbitrageurs and funding, so extreme "
              "z-score dislocations caused by one-sided liquidation flow revert within hours. Wrong if faded "
              "premiums keep widening often enough that trades lose money after fees, spread and funding.")
    PARAMS = {"z_in": 2.5, "z_out": 0.5, "z_stop": 5.0, "min_obs": 24, "edge_mult": 1.25, "hold_ticks": 16,
              "pair_notional": 0.6, "single_notional": 0.3, "max_singles": 4, "max_net": 0.6,
              "max_gross": 2.6, "min_vol24": 2e7}

    def spread_series(self, ctx, a, fa, b, fb):
        """Aligned [(ts, a/b - 1)] from two history series."""
        bs = {ts: v for ts, v in ctx.hist(b, fb) if v}
        return [(ts, v / bs[ts] - 1.0) for ts, v in ctx.hist(a, fa) if v and bs.get(ts)]

    def stats(self, series):
        """(current value, mean, stdev) with the current point excluded from the baseline."""
        if len(series) < self.p.min_obs + 1:
            return None
        base = [v for _, v in series[:-1]]
        sd = stdev(base)
        return (series[-1][1], mean(base), sd) if sd > 0 else None

    def feefrac(self, ctx, x):
        """Taker fee as a fraction of notional, from the engine's own fee schedule."""
        return ctx.fee(x.id, x.mid, 1.0) / x.mid

    def candidates(self, ctx):
        """Yield (key, legs{id: side}, series, cost_frac, fund_per_hour_for_side(+1 rich short))."""
        out = []
        for und in ("BTC", "ETH"):
            a, b = ctx.get("HL:" + und), ctx.get("DRB:%s-PERPETUAL" % und)
            if a is None or b is None or not (a.bid and a.ask and b.bid and b.ask):
                continue
            ser = self.spread_series(ctx, a.id, "mid", b.id, "mid")
            # Round trip = taker fee twice on both legs + the full spread of both legs (paid half in, half out).
            cost = 2 * (self.feefrac(ctx, a) + self.feefrac(ctx, b)) + a.spread / a.mid + b.spread / b.mid
            # Short HL / long DRB earns HL funding and pays DRB funding (per hour, if known).
            fgap = (a.fund or 0.0) - (b.fund or 0.0)
            out.append(("pair:" + und, {a.id: -1, b.id: +1}, ser, cost, fgap))
        for x in ctx.perps:
            if x.venue != "hl" or not (x.bid and x.ask and x.index) or (x.vol24 or 0) < self.p.min_vol24:
                continue
            ser = self.spread_series(ctx, x.id, "mid", x.id, "index")
            cost = 2 * self.feefrac(ctx, x) + x.spread / x.mid
            out.append(("single:" + x.und, {x.id: -1}, ser, cost, x.fund or 0.0))
        return out

    def on_tick(self, ctx):
        p = self.p
        eq = ctx.equity or 0.0
        if eq <= 0:
            return
        book = ctx.memory.setdefault("book", {})
        cands = {c[0]: c for c in self.candidates(ctx)}
        # ---- manage open trades (a trade flagged for exit keeps closing until all legs are flat)
        for key in list(book):
            tr = book[key]
            if not any(abs(ctx.pos(i)) > 1e-12 for i in tr["legs"]):
                if tr.get("x") or ctx.tick > tr["t"]:      # flat after exit, or entry never filled
                    book.pop(key)
                continue
            why = tr.get("x")
            c = cands.get(key)
            st = self.stats(c[2]) if c else None
            if not why and ctx.tick - tr["t"] >= p.hold_ticks:
                why = "time stop"
            elif not why and st:
                z = (st[0] - tr["mu"]) / tr["sd"]          # judged against the entry baseline
                if z * tr["dir"] <= p.z_out:
                    why = "normalised"
                elif z * tr["dir"] >= p.z_stop:
                    why = "z stop"
            if why:
                tr["x"] = why
                for iid in tr["legs"]:
                    ctx.close(iid, tag=why)
                ctx.log(f"{key} exit: {why}")
        # ---- new entries, inside a gross budget so pair legs are never clipped unevenly
        held = {i for tr in book.values() for i in tr["legs"]}
        singles = sum(1 for k in book if k.startswith("single:"))
        net, gross = 0.0, 0.0
        for k, tr in book.items():
            for i in tr["legs"]:
                x = ctx.get(i)
                v = ctx.pos(i) * (x.mid if x is not None and x.mid else 0.0)
                gross += abs(v)
                net += v if k.startswith("single:") else 0.0
        ranked = []
        for key, legs, ser, cost, fund in cands.values():
            if key in book or any(i in held for i in legs):
                continue
            st = self.stats(ser)
            if not st:
                continue
            now, mu, sd = st
            z = (now - mu) / sd
            if abs(z) < p.z_in:
                continue
            d = 1 if z > 0 else -1                           # +1: spread rich -> sell the first leg
            # Expected capture: move from z back to z_out, plus funding earned over ~half the hold (hours).
            capture = (abs(z) - p.z_out) * sd + d * fund * p.hold_ticks * 0.25
            if capture < p.edge_mult * cost:
                continue
            ranked.append((abs(z), key, legs, d, mu, sd, z))
        ranked.sort(reverse=True)
        for _, key, legs, d, mu, sd, z in ranked:
            single = key.startswith("single:")
            if single and singles >= p.max_singles:
                continue
            frac = p.single_notional if single else p.pair_notional
            if gross + frac * eq * len(legs) > p.max_gross * eq:
                continue
            x0 = ctx.get(next(iter(legs)))
            if single:
                signed = -d * frac * eq                       # dollars, + = long
                if abs(net + signed) > p.max_net * eq:        # cap the unhedged directional book
                    continue
                net += signed
                singles += 1
            gross += frac * eq * len(legs)
            qty = frac * eq / x0.mid
            for iid, s in legs.items():
                ctx.target(iid, s * d * qty, tag="fade")
            book[key] = {"legs": list(legs), "dir": d, "mu": mu, "sd": sd, "t": ctx.tick}
            ctx.log(f"{key} fade z={z:+.1f} dev={(z * sd) * 1e4:+.1f}bp")
