"""Execution for FORECASTER bots.

A forecaster bot is an LLM agent (Opus 5.5 or Sonnet 5.5) with a beat and a method. Every manager
shift it researches its markets and writes arena/forecasts/<BOT>.json. This module is the only part
that trades: it turns those probabilities into fee-aware, fractional-Kelly positions, mechanically
and identically for every forecaster, so the scoreboard compares forecasting skill and nothing else.

Binary desks  -> ForecastTrader   file: {"asof": ts, "forecasts": [{"id","p","conf","expires","why","src"}]}
Derivatives   -> ViewTrader       file: {"asof": ts, "views":     [{"id","w","stop","expires","why","src"}]}
"""
from __future__ import annotations

from .sdk import Strategy, kelly_binary


class ForecastTrader(Strategy):
    NAME = "Forecast trader"
    DESK = ""
    THESIS = "Trades an LLM forecaster's probabilities against the market, fractional Kelly net of fees."
    PARAMS = {
        "kelly_mult": 0.25,        # fraction of full Kelly
        "min_edge": 0.04,          # required edge per contract after fees, at conf = 1
        "max_stake_frac": 0.08,    # of equity per market
        "max_new_per_tick": 4,
        "exit_edge": -0.01,        # sell when the remaining edge on the held side falls below this
        "stale_hours": 36,         # forecasts older than this stop opening and positions are closed
        "min_conf": 0.3,
    }

    def on_tick(self, ctx):
        fc = ctx.forecast or {}
        items = fc.get("forecasts") or []
        asof = fc.get("asof") or 0
        stale = (ctx.now - asof) > self.p.stale_hours * 3600
        by_id = {}
        for it in items:
            try:
                p = float(it.get("p"))
            except (TypeError, ValueError):
                continue
            if not (0.0 < p < 1.0) or not isinstance(it.get("id"), str):
                continue
            by_id[it["id"]] = it
        held = ctx.positions
        # ---- exits first
        for tok, pos in held.items():
            mid, side = tok[:-2], tok[-1]
            m = ctx.get(mid)
            if m is None:
                continue
            it = by_id.get(mid)
            expired = it is None or stale or (it.get("expires") and ctx.now > it["expires"])
            bid = m.bid(side)
            if bid is None:
                continue
            if expired:
                ctx.sell(tok, pos.q, tag="thesis expired")
                continue
            p_side = float(it["p"]) if side == "Y" else 1.0 - float(it["p"])
            fee = ctx.fee(mid, bid, 1)
            if p_side - bid + fee < self.p.exit_edge:     # market now prices it above our view
                ctx.sell(tok, pos.q, tag="edge gone")
        if stale:
            return
        # ---- entries
        opened = 0
        ranked = []
        for mid, it in by_id.items():
            if it.get("expires") and ctx.now > it["expires"]:
                continue
            m = ctx.get(mid)
            if m is None or m.desk != ctx.desk:
                continue
            conf = max(0.0, min(1.0, float(it.get("conf", 0.6) or 0.6)))
            if conf < self.p.min_conf:
                continue
            p = float(it["p"])
            for side, ps in (("Y", p), ("N", 1.0 - p)):
                ask = m.ask(side)
                if ask is None or ask <= 0.01 or ask >= 0.99:
                    continue
                cost = ask + ctx.fee(mid, ask, 100) / 100.0
                edge = ps - cost
                if edge < self.p.min_edge / max(conf, 0.3):
                    continue
                ranked.append((edge * conf, mid, side, ps, cost, ask, conf))
        ranked.sort(reverse=True)
        for _, mid, side, ps, cost, ask, conf in ranked:
            if opened >= self.p.max_new_per_tick:
                break
            tok = f"{mid}:{side}"
            other = f"{mid}:{'N' if side == 'Y' else 'Y'}"
            if ctx.pos(other) > 0:
                ctx.sell(other, ctx.pos(other), tag="view flipped")
                continue
            f = kelly_binary(ps, cost) * self.p.kelly_mult * conf
            stake = min(max(0.0, f), self.p.max_stake_frac) * ctx.equity
            want = int(stake / cost)
            have = ctx.pos(tok)
            if want - have >= 5:
                ctx.buy(tok, want - have, limit=ask, tag="forecast")
                opened += 1


class ViewTrader(Strategy):
    NAME = "View trader"
    DESK = "derivs"
    THESIS = "Holds an LLM strategist's directional views on perps at a fixed risk budget, with stops."
    PARAMS = {
        "gross_leverage": 1.5,     # sum of |w| = 1 maps to this much gross notional / equity
        "rebalance_tol": 0.2,
        "default_stop": 0.08,      # adverse move from entry that closes the position
        "stale_hours": 36,
    }

    def on_tick(self, ctx):
        fc = ctx.forecast or {}
        views = fc.get("views") or []
        asof = fc.get("asof") or 0
        stale = (ctx.now - asof) > self.p.stale_hours * 3600
        want = {}
        tot = 0.0
        for v in views:
            try:
                w = float(v.get("w"))
            except (TypeError, ValueError):
                continue
            iid = v.get("id")
            inst = ctx.get(iid) if isinstance(iid, str) else None
            if inst is None or inst.kind != "perp" or stale or (v.get("expires") and ctx.now > v["expires"]):
                continue
            w = max(-1.0, min(1.0, w))
            want[iid] = (w, float(v.get("stop") or self.p.default_stop))
            tot += abs(w)
        scale = 1.0 / tot if tot > 1.0 else 1.0
        stopped = ctx.memory.setdefault("stopped", {})
        for iid, pos in ctx.positions.items():
            if pos.kind != "perp":
                continue
            inst = ctx.get(iid)
            if iid not in want:
                ctx.close(iid, tag="view expired")
                continue
            if inst is None or not inst.mark:
                continue
            w, stop = want[iid]
            adverse = (pos.avg - inst.mark) / pos.avg if pos.q > 0 else (inst.mark - pos.avg) / pos.avg
            if adverse > stop:
                ctx.close(iid, tag="stop")
                stopped[iid] = asof          # do not re-enter until the view is refreshed
        for iid, (w, stop) in want.items():
            if stopped.get(iid) == asof:
                continue
            inst = ctx.get(iid)
            if not inst.mark:
                continue
            tgt = w * scale * self.p.gross_leverage * ctx.equity / inst.mark
            ctx.target(iid, tgt, tol=self.p.rebalance_tol, tag="view")
        for k in [k for k, v in stopped.items() if v != asof]:
            del stopped[k]
