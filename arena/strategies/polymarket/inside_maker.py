"""Inside-spread liquidity provision on Polymarket (makers pay no fee).

On busy, slow-moving markets with wide spreads we rest a bid one tick inside on the Y token and one
tick inside on the N token (the N bid is our offer on Y). Every fill here is adversely selected, so
we only quote where (a) the spread is several times the recent per-tick mid move, (b) the book behind
our quote has real depth (m.lv) and is not leaning against us, and (c) close is days away. Once
filled we stop adding to that market, offer the inventory back inside the spread, decay the offer
toward the bid with age, and cut quickly on a stop or a time limit.
"""
from engine.sdk import Strategy


def depth(levels, best, ticks, tick):
    """Dollar size within `ticks` ticks of the best price on one side of the Y book."""
    tot = 0.0
    for px, sz in levels or []:
        if px is not None and sz and abs(px - best) <= ticks * tick + 1e-9:
            tot += px * sz
    return tot


class InsideMaker(Strategy):
    NAME = "PM inside maker"
    DESK = "polymarket"
    THESIS = ("Wide Polymarket spreads on liquid, slow markets overpay for immediacy, and fee-free maker orders one "
              "tick inside can earn part of that spread when fills are filtered by stability and book depth. Wrong if "
              "round trips (maker entry, exit inside the spread or at stop) average a loss, i.e. adverse selection "
              "exceeds the captured spread.")
    PARAMS = {"min_spread": 0.03, "min_vol24": 10000, "min_hours": 72, "lo": 0.10, "hi": 0.90, "move_mult": 3.0,
              "min_support": 150.0, "max_lean": 0.35, "clip_frac": 0.012, "max_gross_frac": 0.30, "max_markets": 10,
              "take": 0.01, "decay": 0.0025, "stop": 0.04, "max_hold": 16, "ttl": 3}

    def on_tick(self, ctx):
        p = self.p
        mem = ctx.memory
        age = mem.get("age") or {}
        ctx.cancel_all()                     # re-quote from scratch every tick at current prices
        held = ctx.positions
        age = {t: a for t, a in age.items() if t in held}
        n_orders, gross = 0, 0.0
        busy = set()
        # ---- inventory: offer it back inside the spread, decaying with age; stop or time out fast
        for tok, pos in held.items():
            m = ctx.get(tok)
            side = tok[-1]
            age.setdefault(tok, ctx.tick or 0)
            if m is None or pos.q <= 0:
                continue
            busy.add(m.id)
            gross += pos.q * pos.avg
            bid, ask = m.bid(side), m.ask(side)
            if bid is None or n_orders >= 24:
                continue
            held_for = (ctx.tick or 0) - age[tok]
            tick = m.tick or 0.01
            hl = m.hours_left(ctx.now)
            if bid <= pos.avg - p.stop or held_for >= p.max_hold or (hl is not None and hl < 12):
                ctx.sell(tok, pos.q, limit=bid, tag="cut")
                n_orders += 1
                continue
            target = pos.avg + p.take - p.decay * held_for
            if ask is not None:
                target = max(target, ask - tick)  # never sell below what the book would pay us inside
            target = round(min(target, 0.99), 4)
            if target <= bid:
                ctx.sell(tok, pos.q, limit=bid, tag="exit at bid")
            else:
                ctx.sell(tok, pos.q, limit=target, tif="gtc", ttl=p.ttl, tag="offer")
            n_orders += 1
        mem["age"] = age
        # ---- new quotes
        cands = []
        for m in ctx.markets:
            h = m.hours_left(ctx.now)
            sp = m.spread
            if m.id in busy or sp is None or h is None or h < p.min_hours or (m.vol24 or 0) < p.min_vol24:
                continue
            if m.strike or m.und or m.cat == "sports":   # spot-driven or in-play: informed flow runs makers over
                continue
            tick = m.tick or 0.01
            if sp < max(p.min_spread, 3 * tick - 1e-9) or not (p.lo <= m.mid <= p.hi):
                continue
            hs = [v for _, v in ctx.hist(m.id, "mid", 9) if v is not None]
            if len(hs) < 4:
                continue                     # no history yet: cannot judge how fast this book moves
            move = sum(abs(b - a) for a, b in zip(hs, hs[1:])) / (len(hs) - 1)
            if move * p.move_mult > sp / 2.0:
                continue
            lv = m.lv or {}
            bd = depth(lv.get("yb"), m.yb, 2, tick) or m.yb * m.bid_size("Y")
            ad = depth(lv.get("ya"), m.ya, 2, tick) or m.ya * m.ask_size("Y")
            if bd + ad <= 0:
                continue
            cands.append((sp / max(move, tick / 4.0), m, bd, ad, (bd - ad) / (bd + ad), tick))
        cands.sort(key=lambda c: -c[0])
        quoted = 0
        for score, m, bd, ad, lean, tick in cands:
            if quoted >= p.max_markets or n_orders >= 23 or gross >= p.max_gross_frac * ctx.equity:
                break
            placed = False
            # Y bid needs real bids behind it and no heavy ask-side lean; N bid (our Y offer) the mirror
            for side, support, ok in (("Y", bd, lean > -p.max_lean), ("N", ad, lean < p.max_lean)):
                if not ok or support < p.min_support:
                    continue
                if m.bid(side) is None or m.ask(side) is None:
                    continue
                px = round(m.bid(side) + tick, 4)
                if px >= m.ask(side) - tick or px <= 0.02:
                    continue
                qty = int(p.clip_frac * ctx.equity / px)
                if qty < (m.min or 5) or qty * px > ctx.cash:
                    continue
                ctx.buy(m.token(side), qty, limit=px, tif="gtc", ttl=p.ttl, tag="quote " + side)
                n_orders += 1
                gross += qty * px
                placed = True
            quoted += placed
        ctx.log("held=%d quoted=%d cands=%d" % (len(held), quoted, len(cands)))
