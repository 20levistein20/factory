"""Game coherence: cross-series locks inside one sports game.

Kalshi lists a game's moneyline (KX<SPORT>GAME), spread ladder (KX<SPORT>SPREAD) and totals ladder
(KX<SPORT>TOTAL) as separate events quoted by different makers. Their prices obey hard arithmetic:
  * NO(A wins) + NO(B wins) pays >= $1 (at most one side wins; a tie pays $2).
  * YES(A wins) + YES(B wins) pays exactly $1 in sports with no ties (whitelisted series only).
  * "A wins by over k" (k > 0) implies "A wins": YES(A wins) + NO(A by >k) pays >= $1.
  * it also implies "B does not win":            NO(B wins)  + NO(A by >k) pays >= $1.
  * and implies "total > k" (total >= margin):   YES(total > T) + NO(A by >k) pays >= $1 if T <= k.
When a pair's two asks plus taker fees cost less than $1 the pair is a locked profit; we hold to
settlement or sell early when the bids pay more than the pair's expected settlement value.
Every pair spans two different series (or the two-sided moneyline), never one strike ladder.
"""
import re

from engine.sdk import Strategy

SER = re.compile(r"^(KX[A-Z0-9]+?)(GAME|SPREAD|TOTAL)$")


def pay_prob(m, side):
    mid = m.mid if m is not None else None
    if mid is None:
        return None
    return mid if side == "Y" else 1.0 - mid


class GameCoherence(Strategy):
    NAME = "Game coherence arb"
    DESK = "kalshi"
    CADENCE = "fast"
    THESIS = ("A game's moneyline, spread and totals events are quoted separately, so implied orderings "
              "(win by >k <= win; two moneyline sides sum to 1) sometimes cross; pairs that pay >= $1 in every "
              "outcome bought under $1 after fees are riskless. Wrong if executed locks lose money net of fees, "
              "i.e. the crosses are stale quotes that never fill or partial legs cost more than the locks earn.")
    PARAMS = {
        "min_lock": 0.004,       # profit per pair after fees, dollars per contract
        "lock_frac": 0.08,       # equity per pair trade
        "event_frac": 0.30,      # stay inside the 35% per-event risk limit
        "min_hours": 0.25, "max_new": 6, "min_qty": 5,
        "unwind_gain": 0.005,    # sell early if net bids beat expected settlement by this
        "no_tie": "KXNBA,KXNCAAMB,KXNCAAWB,KXWNBA,KXMLB",   # sports where YES+YES moneyline is exact
    }

    def games(self, ctx):
        g = {}
        for m in ctx.markets:
            try:
                mm = SER.match(m.series or "")
                parts = (m.id or "")[2:].split("-")
                if not mm or len(parts) < 3 or not m.event:
                    continue
                h = m.hours_left(ctx.now)
                if h is None or h < self.p.min_hours:
                    continue
                G = g.setdefault((mm.group(1), parts[1]), {"ml": {}, "sp": [], "tot": []})
                kind, suf, s = mm.group(2), parts[-1], m.strike or {}
                if kind == "GAME":
                    G["ml"][suf] = m
                elif s.get("type") == "greater" and s.get("floor") is not None and float(s["floor"]) > 0:
                    if kind == "SPREAD":
                        G["sp"].append((re.sub(r"\d+$", "", suf), float(s["floor"]), m))
                    else:
                        G["tot"].append((float(s["floor"]), m))
            except (TypeError, ValueError, AttributeError):
                continue
        return g

    def combos(self, sport, G, no_tie):
        """Yield (label, (market, side), (market, side)) pairs that pay >= $1 in every outcome."""
        ml = G["ml"]
        if len(ml) == 2:
            a, b = list(ml.values())
            yield "ml NN", (a, "N"), (b, "N")
            if sport in no_tie:
                yield "ml YY", (a, "Y"), (b, "Y")
        for team, k, sp in G["sp"]:
            if team not in ml:
                continue
            yield "ml>spread", (ml[team], "Y"), (sp, "N")
            for o, om in ml.items():
                if o != team and len(ml) == 2:
                    yield "opp>spread", (om, "N"), (sp, "N")
            for t, tm in G["tot"]:
                if t <= k:
                    yield "total>spread", (tm, "Y"), (sp, "N")

    def reconcile(self, ctx):
        keep = []
        for pr in ctx.memory.get("pairs", []):
            a, b = pr.get("a"), pr.get("b")
            if not a or not b:
                continue
            qa, qb = ctx.pos(a), ctx.pos(b)
            if qa <= 0 and qb <= 0:
                continue
            ma, mb = ctx.get(a), ctx.get(b)
            if ma is None or mb is None:
                keep.append(pr)                      # settled or venue down: let settlement finish
                continue
            q = min(qa, qb)
            if qa != qb:                             # partial fill: sell the naked excess
                big, bq = (a, qa - q) if qa > qb else (b, qb - q)
                mbig = ctx.get(big)
                if mbig is not None and mbig.bid(big[-1]) is not None and bq >= 1:
                    ctx.sell(big, int(bq), tag="rebalance")
            ba, bb = ma.bid(a[-1]), mb.bid(b[-1])
            pa, pb = pay_prob(ma, a[-1]), pay_prob(mb, b[-1])
            if q >= 1 and None not in (ba, bb, pa, pb):
                net = ba + bb - (ctx.fee(ma.id, ba, q) + ctx.fee(mb.id, bb, q)) / q
                if net >= max(1.0, pa + pb) + self.p.unwind_gain:
                    ctx.sell(a, int(q), tag="unwind rich")
                    ctx.sell(b, int(q), tag="unwind rich")
            pr["q"] = q
            keep.append(pr)
        ctx.memory["pairs"] = keep[-60:]
        return keep

    def on_tick(self, ctx):
        p = self.p
        pairs = self.reconcile(ctx)
        equity, cash = ctx.equity or 0.0, ctx.cash or 0.0
        if equity <= 0:
            return
        no_tie = set(x.strip() for x in str(p.no_tie).split(",") if x.strip())
        held = set()
        for pr in pairs:
            held.update((pr["a"][:-2], pr["b"][:-2]))
        ev_cost = {}
        for tok, pos in ctx.positions.items():
            if pos.ev:
                ev_cost[pos.ev] = ev_cost.get(pos.ev, 0.0) + (pos.q or 0) * (pos.avg or 0)
        cands, n_games = [], 0
        for (sport, _), G in self.games(ctx).items():
            n_games += 1
            for label, (ma, sa), (mb, sb) in self.combos(sport, G, no_tie):
                if ma.id == mb.id or ma.id in held or mb.id in held:
                    continue
                xa, xb = ma.ask(sa), mb.ask(sb)
                if xa is None or xb is None or xa <= 0 or xb <= 0:
                    continue
                cost = xa + xb + (ctx.fee(ma.id, xa, 100) + ctx.fee(mb.id, xb, 100)) / 100.0
                if 1.0 - cost >= p.min_lock:
                    cands.append((1.0 - cost, label, ma, sa, xa, mb, sb, xb))
        cands.sort(key=lambda c: c[0], reverse=True)
        opened = 0
        for lock, label, ma, sa, xa, mb, sb, xb in cands:
            if opened >= p.max_new:
                break
            if ma.id in held or mb.id in held:
                continue
            # both legs ride on one game, and the broker caps a game at risk.binary.max_group_frac
            room = p.event_frac * equity - ev_cost.get(ma.event, 0.0) - (
                ev_cost.get(mb.event, 0.0) if mb.event != ma.event else 0.0)
            budget = min(p.lock_frac * equity, room, cash)
            sza, szb = ma.ask_size(sa) or 0, mb.ask_size(sb) or 0
            qty = int(min(budget / (xa + xb), 0.5 * sza, 0.5 * szb))
            if qty < max(p.min_qty, ma.min or 1, mb.min or 1):
                continue
            per = xa + xb + (ctx.fee(ma.id, xa, qty) + ctx.fee(mb.id, xb, qty)) / qty
            if 1.0 - per < p.min_lock or qty * per > cash:
                continue
            a, b = ma.token(sa), mb.token(sb)
            ctx.buy(a, qty, limit=xa, tag=label)
            ctx.buy(b, qty, limit=xb, tag=label)
            ctx.memory.setdefault("pairs", []).append({"a": a, "b": b, "q": qty, "c": round(per, 4)})
            held.update((ma.id, mb.id))
            cash -= qty * per
            ev_cost[ma.event] = ev_cost.get(ma.event, 0.0) + qty * xa
            ev_cost[mb.event] = ev_cost.get(mb.event, 0.0) + qty * xb
            opened += 1
        best = round(cands[0][0], 4) if cands else None
        ctx.log(f"games={n_games} locks={len(cands)} best={best} pairs={len(ctx.memory.get('pairs', []))} new={opened}")
