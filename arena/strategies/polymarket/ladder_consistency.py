"""Logical consistency inside one Polymarket event.

Sibling legs of an event are often nested conditions: "above K" is weaker the lower K is, "reach K"
weaker the closer K is, "by <date>" weaker the later the date. A weaker condition can never be less
likely than a stronger one. When it is priced that way, YES on the weaker leg plus NO on the stronger
leg pays at least $1 in every outcome, so buying both below $1 net of fees is a locked profit.
"""
import re
from datetime import datetime, timezone

from engine.sdk import Strategy

MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
DATE = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?", re.I)
BY = re.compile(r"\b(by|before)\b", re.I)


def deadline(m):
    """Unix time of a 'by <date>' leg, or None. The year is taken from the text or inferred from close."""
    if not BY.search(m.title or "") or m.close is None:
        return None
    for text in (m.leg or "", m.title or ""):
        g = DATE.search(text)
        if not g:
            continue
        mo, d = MONTHS[g.group(1)[:3].lower()], int(g.group(2))
        cy = datetime.fromtimestamp(m.close, timezone.utc).year
        best = None
        for y in ([int(g.group(3))] if g.group(3) else [cy - 1, cy, cy + 1]):
            try:
                ts = datetime(y, mo, d, tzinfo=timezone.utc).timestamp()
            except ValueError:
                continue
            if best is None or abs(ts - m.close) < abs(best - m.close):
                best = ts
        # sanity: the market's own close must sit near its stated deadline, else the parse is suspect
        if best is not None and abs(best - m.close) < 45 * 86400:
            return best
        return None
    return None


def strength(m):
    """(family, key) where a larger key means a STRONGER (less likely) condition, or None."""
    s = m.strike or {}
    t = s.get("type")
    if t in ("greater", "greater_or_equal", "touch_up") and s.get("floor") is not None:
        return ("up:" + str(m.und) + t[:5], s["floor"])
    if t in ("less", "less_or_equal") and s.get("cap") is not None:
        return ("dn:" + str(m.und) + t[:4], -s["cap"])
    if t == "touch_down":
        k = s.get("cap") if s.get("cap") is not None else s.get("floor")
        if k is not None:
            return ("dn:" + str(m.und) + "touch", -k)
    dl = deadline(m)
    if dl is not None:
        return ("date", -dl)                 # earlier deadline = stronger
    return None


class LadderConsistency(Strategy):
    NAME = "PM ladder consistency"
    DESK = "polymarket"
    THESIS = ("Polymarket prices sibling legs of an event in separate books, so nested conditions (strike ladders, "
              "'by <date>' deadlines) are sometimes priced non-monotonically; YES-weaker plus NO-stronger then costs "
              "under $1 but pays at least $1. Wrong if these locked pairs, held to exit or settlement, lose money "
              "after fees (which would mean the legs are not really nested as parsed).")
    PARAMS = {"min_edge": 0.012, "min_hours": 1.0, "stake_frac": 0.06, "max_pairs": 12, "max_new": 3,
              "take_profit": 0.01, "min_qty": 5}

    def on_tick(self, ctx):
        p = self.p
        mem = ctx.memory
        pairs = mem.get("pairs") or []
        pos = ctx.positions
        # ---- manage open pairs: unwind early when selling both legs beats holding to $1
        keep = []
        for pr in pairs:
            wt, st, cost = pr[0], pr[1], pr[2]
            qw, qs = ctx.pos(wt), ctx.pos(st)
            if qw <= 0 and qs <= 0:
                continue                     # settled or fully closed
            mw, ms = ctx.get(wt), ctx.get(st)
            if mw is None or ms is None:
                keep.append(pr)
                continue
            bw, bs = mw.bid(wt[-1]), ms.bid(st[-1])
            q = min(qw, qs)
            if q >= 1 and bw is not None and bs is not None:
                val = bw + bs - (ctx.fee(mw.id, bw, q) + ctx.fee(ms.id, bs, q)) / q
                if val >= cost + p.take_profit:
                    ctx.sell(wt, q, tag="unwind")
                    ctx.sell(st, q, tag="unwind")
                    continue
            # a leg that filled alone is naked: complete the pair if still locked, else sell the excess
            if qw != qs:
                (have, hm, miss, mm, ex) = (wt, mw, st, ms, qw - qs) if qw > qs else (st, ms, wt, mw, qs - qw)
                ask = mm.ask(miss[-1])
                avg = (pos.get(have) or {}).get("avg")
                if ask is not None and avg is not None and avg + ask + ctx.fee(mm.id, ask, ex) / ex < 1.0:
                    ctx.buy(miss, ex, limit=ask, tag="complete")
                else:
                    ctx.sell(have, ex, tag="rebalance")
            keep.append(pr)
        mem["pairs"] = keep
        # ---- find violations
        groups = {}
        for m in ctx.markets:
            h = m.hours_left(ctx.now)
            if m.event is None or h is None or h < p.min_hours:
                continue
            k = strength(m)
            if k is not None:
                groups.setdefault((m.event, k[0]), []).append((k[1], m))
        cands = []
        for legs in groups.values():
            if len(legs) < 2:
                continue
            legs.sort(key=lambda x: x[0])
            for i, (k1, weak) in enumerate(legs):
                ya = weak.ya
                if ya is None:
                    continue
                for k2, strong in legs[i + 1:]:
                    na = strong.na
                    if na is None or k2 <= k1:
                        continue
                    cost = ya + na + ctx.fee(weak.id, ya, 100) / 100.0 + ctx.fee(strong.id, na, 100) / 100.0
                    if 1.0 - cost >= p.min_edge:
                        cands.append((1.0 - cost, weak, strong, ya, na, cost))
        cands.sort(key=lambda c: -c[0])
        used = {t for pr in keep for t in pr[:2]}
        opened = 0
        for edge, weak, strong, ya, na, cost in cands:
            if opened >= p.max_new or len(keep) >= p.max_pairs or len(pos) + 2 * (opened + 1) > 38:
                break
            wt, st = weak.token("Y"), strong.token("N")
            if wt in used or st in used:
                continue
            # both legs must fill in full: stay within half the displayed size of each (the fill cap)
            qty = int(min(p.stake_frac * ctx.equity / cost, 0.5 * weak.ask_size("Y"), 0.5 * strong.ask_size("N"),
                          0.9 * ctx.cash / cost))
            if qty < max(p.min_qty, weak.min or 5, strong.min or 5):
                continue
            ctx.buy(wt, qty, limit=ya, tag="lock weak Y")
            ctx.buy(st, qty, limit=na, tag="lock strong N")
            keep.append([wt, st, round(cost, 4)])
            used.update((wt, st))
            opened += 1
        mem["pairs"] = keep
        ctx.log("pairs=%d cands=%d opened=%d" % (len(keep), len(cands), opened))
