"""Funding carry, dollar- and beta-neutral, on Hyperliquid perps.

Short the liquid perps whose funding has been persistently positive, long the ones whose funding is
persistently lowest (ideally negative), equal dollars per side. Persistence = a 24h window from
ctx.hist(id, "fund") (mean plus sign consistency) blended with a multi-day EMA kept in memory.
A name enters only if its expected carry over the holding horizon beats the round-trip cost
(2 x taker fee + spread) by a margin, and stays until its carry fades well below that hurdle
(hysteresis keeps turnover low). Residual beta to BTC is hedged in HL:BTC. Legs whose price runs
away from us are cut and put on cooldown, since funding rarely pays for a squeeze.
"""
import math

from engine.sdk import Strategy, mean, realized_vol, clamp


class FundingNeutral(Strategy):
    NAME = "Funding carry, beta-neutral"
    DESK = "derivs"
    THESIS = ("Perp funding is persistent because crowded leveraged longs (or shorts) keep paying to hold, so a "
              "dollar- and beta-neutral basket short persistent payers and long persistent receivers earns the "
              "carry with little market exposure. Wrong if, over two weeks, the basket's price P&L on the shorts "
              "and longs exceeds the funding it collects net of fees (crowded payers keep squeezing higher).")
    PARAMS = {"n_side": 5, "gross": 1.5, "coin_cap": 0.3, "min_vol24": 2.5e7, "max_spread_bps": 20.0,
              "hold_hours": 120, "long_max_fund": 0.0000125, "entry_mult": 1.25, "exit_mult": 0.4, "min_consistency": 0.7,
              "ema_halflife_h": 72.0, "rebalance_h": 2.0, "tol": 0.35, "stop_min": 0.07, "stop_sigma": 2.5,
              "cooldown_h": 48.0, "beta_hedge_min": 0.05, "beta_hedge_cap": 0.3}

    def on_tick(self, ctx):
        p, mem, now = self.p, ctx.memory, ctx.now
        ema = mem.setdefault("ema", {})
        cool = mem.setdefault("cool", {})
        for c in [c for c, t in cool.items() if t < now]:
            del cool[c]
        perps = {}
        for x in ctx.perps or []:
            if x.venue == "hl" and x.und and x.fund is not None and x.bid and x.ask and x.ask > x.bid > 0:
                perps[x.und] = x
        if not perps:
            ctx.log("no Hyperliquid perps this tick; holding")
            return
        # 1. update slow funding EMA (time-weighted, robust to missing ticks)
        dt_h = clamp((now - (mem.get("t") or now - 1800)) / 3600.0, 0.0, 12.0)
        a = 1.0 - 0.5 ** (dt_h / p.ema_halflife_h)
        for c, x in perps.items():
            ema[c] = x.fund if c not in ema else ema[c] + a * (x.fund - ema[c])
        for c in [c for c in ema if c not in perps and c not in ctx.memory.get("held", [])]:
            del ema[c]
        mem["t"] = now
        # 2. cut legs whose price is running away from us (every tick)
        held = {}
        for iid, pos in ctx.positions.items():
            if pos.kind != "perp" or not pos.q:
                continue
            x = ctx.get(iid)
            if x is None or not x.bid or not x.ask or not pos.avg:
                continue
            mid = (x.bid + x.ask) / 2.0
            adverse = (mid / pos.avg - 1.0) * (1 if pos.q < 0 else -1)
            vol = self.coin_vol(ctx, iid)
            days = max(1.0, (now - (pos.open or now)) / 86400.0)
            limit = max(p.stop_min, p.stop_sigma * vol * math.sqrt(days / 365.0))
            if adverse > limit and x.und != "BTC":
                ctx.close(iid, tag="runaway stop")
                cool[x.und] = now + p.cooldown_h * 3600
                ctx.log(f"cut {x.und}: {adverse:+.1%} against")
            else:
                held[x.und] = pos.q
        mem["held"] = list(held)
        if now - (mem.get("rb") or 0) < p.rebalance_h * 3600 - 60:
            return
        mem["rb"] = now
        # 3. persistence score per liquid coin: blend of 24h mean and multi-day EMA, gated by sign consistency
        cand = []
        for c, x in perps.items():
            mid = (x.bid + x.ask) / 2.0
            spread = (x.ask - x.bid) / mid
            if c == "BTC" or (x.vol24 or 0) < p.min_vol24 or spread * 1e4 > p.max_spread_bps or c in cool:
                continue
            fs = [v for _, v in ctx.hist(x.id, "fund") if v is not None]
            hm = mean(fs) if fs else x.fund
            cons = sum(1 for v in fs if v > 0) / len(fs) if len(fs) >= 6 else 0.5   # share of positive prints
            score = 0.5 * hm + 0.5 * ema.get(c, hm)
            cost = 2 * ctx.fee(x.id, mid, 1.0) / mid + spread       # round trip as a fraction of notional
            cand.append((score, cons, cost, c, x, mid))
        if len(cand) < 4:
            return
        want = {}
        shorts, longs = self.pick(cand, held)
        if not shorts or not longs:
            for c, q in held.items():
                if c in perps:
                    ctx.close(perps[c].id, tag="no carry basket")
            return
        # 4. inverse-vol weights per side, per-coin cap, then equalise the two sides (dollar-neutral)
        eq = max(ctx.equity or 0.0, 0.0)
        sides = []
        for group in (shorts, longs):
            inv = {c: 1.0 / max(self.coin_vol(ctx, perps[c].id), 0.2) for c in group}
            tot = sum(inv.values())
            sides.append({c: min(p.coin_cap, 0.5 * p.gross * v / tot) for c, v in inv.items()})
        scale = min(sum(sides[0].values()), sum(sides[1].values()))
        for sgn, side in ((-1, sides[0]), (1, sides[1])):
            s = sum(side.values())
            for c, w in side.items():
                want[c] = sgn * w * scale / s
        # 5. hedge residual BTC beta (betas shrunk toward 1 because 24h of data is noisy)
        net_beta = sum(w * self.beta(ctx, perps[c].id) for c, w in want.items())
        if "BTC" in perps and abs(net_beta) > p.beta_hedge_min:   # BTC is never a carry leg, only the hedge
            want["BTC"] = want.get("BTC", 0.0) - clamp(net_beta, -p.beta_hedge_cap, p.beta_hedge_cap)
        for c, q in held.items():
            if c not in want and c in perps:
                ctx.close(perps[c].id, tag="carry faded")
        for c, w in want.items():
            x = perps[c]
            mid = (x.bid + x.ask) / 2.0
            ctx.target(x.id, w * eq / mid, tol=p.tol, tag="carry")
        ctx.log(f"short {','.join(shorts)} | long {','.join(longs)} | beta {net_beta:+.2f}")

    def pick(self, cand, held):
        """Pair the i-th highest-funding coin (short) with the i-th lowest (long); keep the pair only if the
        funding spread over the holding horizon beats both legs' round-trip costs. Names already held in the
        same direction face the looser exit hurdle (hysteresis), so the basket does not churn."""
        p = self.p
        hi = sorted(cand, key=lambda r: -r[0])
        lo = sorted(cand, key=lambda r: r[0])
        shorts, longs = [], []
        for s, l in zip(hi, lo):
            if len(shorts) >= p.n_side or s[0] <= l[0] or s[3] == l[3] or s[3] in longs:
                break
            m_s = p.exit_mult if held.get(s[3], 0) < 0 else p.entry_mult
            m_l = p.exit_mult if held.get(l[3], 0) > 0 else p.entry_mult
            carry = (s[0] - l[0]) * p.hold_hours
            if s[0] > 0 and s[1] >= p.min_consistency and l[0] <= p.long_max_fund \
                    and carry > 0.5 * (m_s + m_l) * (s[2] + l[2]):
                shorts.append(s[3])
                longs.append(l[3])
        return shorts, longs

    def coin_vol(self, ctx, iid):
        v = realized_vol(ctx.hist(iid, "mid"))
        return clamp(v, 0.2, 3.0) if v else 0.8

    def beta(self, ctx, iid):
        a = {t: v for t, v in ctx.hist(iid, "mid")}
        b = {t: v for t, v in ctx.hist("HL:BTC", "mid")}
        ts = sorted(t for t in a if t in b)
        ra, rb = [], []
        for t0, t1 in zip(ts, ts[1:]):
            if a[t0] and b[t0] and a[t0] > 0 and b[t0] > 0:
                ra.append(a[t1] / a[t0] - 1.0)
                rb.append(b[t1] / b[t0] - 1.0)
        if len(rb) < 12:
            return 1.0
        ma, mb = mean(ra), mean(rb)
        var = sum((r - mb) ** 2 for r in rb)
        if var <= 0:
            return 1.0
        cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
        return 0.5 + 0.5 * clamp(cov / var, 0.0, 3.0)
