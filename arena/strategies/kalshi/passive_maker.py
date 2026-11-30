"""Passive two-sided liquidity on quiet, wide Kalshi markets.

Every maker fill here is adversely selected (we only fill when the market crosses us or a trade
prints through us), so the edge must come from quote noise, not from flow. We therefore quote
only where the spread is persistently wide relative to how much the mid actually moves (spread
>> mid volatility), far from expiry, away from crypto thresholds and live sports, and one market
per event. Both sides are worked with tokens: flat, we bid Y and bid N; holding Y we offer it
back instead of bidding N (frees cash, no locked pairs). Quotes are skewed away from inventory,
inventory is capped, and any leftover position is dumped at the bid on a stop, a time limit or
approaching close.
"""
import math

from engine.sdk import Strategy, clamp, stdev


class QuietSpreadMaker(Strategy):
    NAME = "Kalshi quiet-spread maker"
    DESK = "kalshi"
    THESIS = ("On busy Kalshi markets whose spread is persistently wider than the mid's own movement, quotes one tick "
              "inside on both sides capture part of the spread because fills mostly come from noise that reverts. "
              "Wrong if round trips (entry fill to exit, including stops) lose money on average, i.e. fills are "
              "informed moves that keep going.")
    PARAMS = {"min_spread": 0.04, "max_spread": 0.15, "min_vol24": 1500, "min_hours": 48, "max_days": 30,
              "exit_hours": 18, "lo": 0.12, "hi": 0.88, "min_hist": 8, "vol_frac": 0.35, "max_markets": 8,
              "clip_frac": 0.01, "max_inv_frac": 0.03, "skew_k": 0.5, "min_capture": 0.02, "stop": 0.06,
              "max_hold": 12, "ttl": 2, "exclude": "crypto,sports,mentions"}

    def on_tick(self, ctx):
        p = self.p
        ctx.cancel_all()                               # fresh quotes every tick; no stale orders
        if not (ctx.ref.ok or {}).get("kalshi", True):
            return
        born = ctx.memory.setdefault("born", {})
        inv = {}                                       # market id -> {"Y": pos, "N": pos}
        for tok, pos in ctx.positions.items():
            inv.setdefault(tok[:-2], {})[tok[-1]] = pos
        for mid in list(born):
            if mid not in inv:
                del born[mid]
        n_orders, dumped = 0, set()
        # ---- 1) fast exits on inventory that went wrong or is getting old
        for mid, sides in inv.items():
            born.setdefault(mid, ctx.tick)
            m = ctx.get(mid)
            h = m.hours_left(ctx.now) if m is not None else None
            for side, pos in sides.items():
                bid = m.bid(side) if m is not None else None
                if bid is None:
                    continue                           # no bid to hit: hold (pays out at settlement)
                if (bid <= pos.avg - p.stop or ctx.tick - born[mid] >= p.max_hold
                        or (h is not None and h < p.exit_hours)):
                    ctx.sell(m.token(side), pos.q, tag="dump")
                    dumped.add(mid)
                    n_orders += 1
        # ---- 2) choose markets: wide, busy, and quiet relative to their spread
        picks, events = [], set()
        for m in ctx.markets:
            if m.id in inv:
                picks.append((1e9, m))                 # always keep working existing inventory
                events.add(m.event)
        cands = []
        excl = set((p.exclude or "").split(","))
        for m in ctx.markets:
            h = m.hours_left(ctx.now)
            sp = m.spread
            if m.id in inv or m.und or m.cat in excl or h is None or not (p.min_hours <= h <= 24 * p.max_days):
                continue
            if sp is None or not (p.min_spread <= sp <= p.max_spread) or (m.vol24 or 0) < p.min_vol24:
                continue
            if not (p.lo <= m.mid <= p.hi):
                continue
            mids = [v for _, v in ctx.hist(m.id, "mid", n=16)]
            vols = [v for _, v in ctx.hist(m.id, "vol", n=16)]
            if len(mids) < p.min_hist or len(vols) < 2 or vols[-1] - vols[0] <= 0:
                continue                               # need history, and trades actually printing
            sd = stdev([b - a for a, b in zip(mids, mids[1:])])
            yb_h = sorted(v for _, v in ctx.hist(m.id, "yb", n=16))
            ya_h = sorted(v for _, v in ctx.hist(m.id, "ya", n=16))
            if not yb_h or not ya_h or ya_h[len(ya_h) // 2] - yb_h[len(yb_h) // 2] < p.min_spread:
                continue                               # spread only wide right now: probably news
            if sd > p.vol_frac * sp:
                continue
            cands.append((sp / (sd + 0.005) * math.log(10.0 + m.vol24), m))
        cands.sort(key=lambda c: (-c[0], c[1].id))
        for sc, m in cands:
            if len(picks) >= p.max_markets:
                break
            if m.event not in events:
                picks.append((sc, m))
                events.add(m.event)
        # ---- 3) quote
        for _, m in picks:
            if m.id in dumped or n_orders > 21 or m.yb is None or m.ya is None:
                continue
            tick = m.tick or 0.01
            sp = m.ya - m.yb
            if sp < 2 * tick + p.min_capture:
                continue                               # spread too tight to sit inside profitably
            sides = inv.get(m.id, {})
            qy = sides["Y"].q if "Y" in sides else 0.0
            qn = sides["N"].q if "N" in sides else 0.0
            px = clamp(m.mid, 0.05, 0.95)
            lim = max(1.0, p.max_inv_frac * ctx.equity / px)
            clip = max(1, int(p.clip_frac * ctx.equity / px))
            net = qy - qn                              # long-Y-equivalent contracts
            # microprice leans toward the side with less size; skew pushes quotes away from inventory
            bs, as_ = m.bid_size("Y"), m.ask_size("Y")
            micro = (m.yb * as_ + m.ya * bs) / (bs + as_) if bs + as_ > 0 else m.mid
            r = micro - p.skew_k * sp * clamp(net / lim, -1.0, 1.0)
            half = p.min_capture / 2.0
            bid_y = round(math.floor(min(m.yb + tick, r - half) / tick + 1e-9) * tick, 6)
            ask_y = round(math.ceil(max(m.ya - tick, r + half) / tick - 1e-9) * tick, 6)
            mfee = ctx.fee(m.id, 0.5, 100, maker=True) / 100.0
            if ask_y - bid_y < p.min_capture + 2 * mfee:
                continue
            # buy-Y leg: sell held N if any (frees cash), otherwise bid for Y while under the limit
            if 0 < bid_y < m.ya:
                if qn >= 1:
                    ctx.sell(m.token("N"), min(qn, clip), limit=round(1 - bid_y, 6), tif="gtc", ttl=p.ttl, tag="mk sellN")
                    n_orders += 1
                elif net < lim and bid_y >= 0.02:
                    q = int(min(clip, lim - net))
                    if q >= 1 and q * bid_y < ctx.cash * 0.5:
                        ctx.buy(m.token("Y"), q, limit=bid_y, tif="gtc", ttl=p.ttl, tag="mk bidY")
                        n_orders += 1
            # sell-Y leg: offer held Y if any, otherwise bid for N at the complementary price
            if m.yb < ask_y < 1:
                if qy >= 1:
                    ctx.sell(m.token("Y"), min(qy, clip), limit=ask_y, tif="gtc", ttl=p.ttl, tag="mk sellY")
                    n_orders += 1
                elif -net < lim and 1 - ask_y >= 0.02:
                    q = int(min(clip, lim + net))
                    if q >= 1 and q * (1 - ask_y) < ctx.cash * 0.5:
                        ctx.buy(m.token("N"), q, limit=round(1 - ask_y, 6), tif="gtc", ttl=p.ttl, tag="mk bidN")
                        n_orders += 1
