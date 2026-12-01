"""Paper broker: realistic fills, fees, risk limits, resting orders, funding and settlement.

Realism rules (all deliberately conservative, so paper results are a floor, not a ceiling):
  * Taker orders fill only against quotes that were actually displayed this tick, and only up
    to execution.fill_fraction of the displayed size per price level.
  * Longs are marked at the bid and shorts at the ask (liquidation value), never at mid.
  * Resting (maker) orders fill only when the market crosses them, or when a trade printed
    strictly through their price while they rested. Trades AT the price do not fill them.
  * Fees are charged on every fill using the venue's own formula.
  * Binary desks are fully cash-funded (no leverage, no naked shorts: "short yes" = buy NO).
  * Derivatives are leverage-capped; short options post margin.
"""
from __future__ import annotations

import math

from .fees import fee as calc_fee
from .model import Obj, split_token
from .sdk import game_key
from .util import day

EPS = 1e-9


class Broker:
    def __init__(self, cfg, now, tick_no, book, prev=None, index=None, dlv=None):
        self.cfg = cfg
        self.now = now
        self.tick_no = tick_no
        self.book = book            # id -> Market | Deriv, every desk
        self.prev = prev or {}      # id -> previous tick's instrument (trade-through detection)
        self.index = index or {}    # und -> index price
        self.dlv = dlv or {}        # und -> {YYYY-MM-DD: delivery price}
        self.fills = []
        self.ex = cfg["execution"]

    # ------------------------------------------------------------------ quotes
    def inst_of(self, tok):
        mid, side = split_token(tok)
        return self.book.get(mid), side

    def levels(self, inst, side, want):
        """Price levels for taking liquidity. want='ask' (to buy) or 'bid' (to sell). Best first."""
        if inst.get("kind") == "binary":
            lv = inst.get("lv") or {}
            if side == "Y":
                raw = lv.get("ya" if want == "ask" else "yb")
                if raw:
                    return [(float(p), float(s)) for p, s in raw if s and s > 0]
                px = inst.ask("Y") if want == "ask" else inst.bid("Y")
                sz = inst.ask_size("Y") if want == "ask" else inst.bid_size("Y")
            else:
                raw = lv.get("yb" if want == "ask" else "ya")
                if raw:
                    return [(round(1.0 - float(p), 6), float(s)) for p, s in raw if s and s > 0]
                px = inst.ask("N") if want == "ask" else inst.bid("N")
                sz = inst.ask_size("N") if want == "ask" else inst.bid_size("N")
            if px is None or px <= 0 or px >= 1 or not sz or sz <= 0:
                return []
            return [(float(px), float(sz))]
        px = inst.get("ask") if want == "ask" else inst.get("bid")
        if px is None or px <= 0:
            return []
        sz = inst.get("ask_sz") if want == "ask" else inst.get("bid_sz")
        if not sz or sz <= 0:
            if inst.get("kind") == "option":
                sz = self.ex["default_option_top_size"]
            else:
                sz = 50000.0 / px
        return [(float(px), float(sz))]

    def mark(self, tok, p):
        """Liquidation mark for a held position (bid for longs, ask for shorts)."""
        inst, side = self.inst_of(tok)
        if inst is None:
            return p.get("mk", p["avg"])
        if side:
            b = inst.bid(side)
            if b is not None and b > 0:
                return b
            last = inst.get("last")
            if last is not None:
                lt = last if side == "Y" else 1.0 - last
                return max(0.0, lt * 0.9)       # no bid: haircut the last trade
            return p.get("mk", p["avg"] * 0.9)
        if p["q"] >= 0:
            px = inst.get("bid") or inst.get("mark")
        else:
            px = inst.get("ask") or inst.get("mark")
        return px if px is not None else p.get("mk", p["avg"])

    def equity(self, acct):
        eq = acct["cash"]
        for tok, p in acct["pos"].items():
            mk = self.mark(tok, p)
            p["mk"] = mk
            mult = p.get("mult", 1.0)
            if p["kind"] in ("binary", "option"):
                eq += p["q"] * mk * mult
            else:
                eq += p["q"] * (mk - p["avg"]) * mult
        return eq

    # ------------------------------------------------------------- bookkeeping
    @staticmethod
    def reserved_cash(acct):
        r = 0.0
        for o in acct["orders"]:
            if o["side"] == "buy" and o.get("bin"):
                r += o["qty"] * o["limit"]
        return r

    @staticmethod
    def resting_sell_qty(acct, tok):
        return sum(o["qty"] for o in acct["orders"] if o["side"] == "sell" and o["inst"] == tok)

    def _record(self, acct, tok, inst, side, qty, px, fee, maker, tag, kind):
        acct["n_fills"] += 1
        acct["last_fill"] = self.now
        f = {
            "ts": self.now, "bot": acct["bot"], "inst": tok, "side": side, "qty": round(qty, 6),
            "px": round(px, 6), "fee": round(fee, 5), "maker": bool(maker), "tag": (tag or "")[:40],
            "kind": kind, "title": ((inst.get("title") if inst else None) or tok)[:90],
        }
        self.fills.append(f)
        return f

    def _close_pos(self, acct, tok, p):
        acct["n_closed"] += 1
        if p.get("real", 0.0) > 0:
            acct["n_wins"] += 1
        del acct["pos"][tok]

    def _apply(self, acct, tok, inst, dq, px, fee, maker, tag):
        """Apply a signed fill dq (>0 buy, <0 sell) at px. Returns the fill record."""
        kind = inst.get("kind")
        mult = inst.get("mult") or 1.0
        pos = acct["pos"]
        p = pos.get(tok)
        if p is None:
            p = {"q": 0.0, "avg": 0.0, "kind": kind, "open": self.now, "real": 0.0, "mk": px,
                 "t": (inst.get("title") or tok)[:70]}
            if kind == "binary":
                p["m"] = inst["id"]
                p["ev"] = inst.get("event") or inst["id"]
                if inst.get("close"):
                    p["close"] = inst["close"]
            else:
                p["und"] = inst.get("und")
                p["mult"] = mult
                if kind in ("option", "future"):
                    p["exp"] = inst.get("exp")
                if kind == "option":
                    p["k"] = inst.get("k")
                    p["cp"] = inst.get("cp")
            pos[tok] = p
        q0 = p["q"]
        realized = 0.0
        if q0 == 0 or (q0 > 0) == (dq > 0):
            tot = abs(q0) + abs(dq)
            p["avg"] = (abs(q0) * p["avg"] + abs(dq) * px) / tot
            p["q"] = q0 + dq
        else:
            closed = min(abs(dq), abs(q0))
            realized = (px - p["avg"]) * closed * (1.0 if q0 > 0 else -1.0) * mult
            p["q"] = q0 + dq
            if abs(dq) > abs(q0) + EPS:      # flipped through zero: remainder opens at px
                p["avg"] = px
                p["open"] = self.now
        if kind in ("binary", "option"):
            acct["cash"] -= dq * px * mult + fee
        else:
            acct["cash"] += realized - fee
        p["real"] = p.get("real", 0.0) + realized - fee
        acct["real"] += realized - fee
        acct["fees"] += fee
        rec = self._record(acct, tok, inst, "buy" if dq > 0 else "sell", abs(dq), px, fee, maker, tag, kind)
        if abs(p["q"]) < 1e-9:
            self._close_pos(acct, tok, p)
        return rec

    # ------------------------------------------------------------ risk budgets
    def _binary_budget(self, acct, inst, equity, own_reservation=0.0):
        r = self.cfg["risk"]["binary"]
        avail = acct["cash"] - self.reserved_cash(acct) + own_reservation
        cost_m = cost_e = cost_g = 0.0
        ev = inst.get("event") or inst["id"]
        grp = game_key(ev)
        for p in acct["pos"].values():
            if p["kind"] != "binary":
                continue
            c = p["q"] * p["avg"]
            if p.get("m") == inst["id"]:
                cost_m += c
            if p.get("ev") == ev:
                cost_e += c
            if game_key(p.get("ev")) == grp:
                cost_g += c
        # one game's props, spread, totals and moneyline are separate Kalshi events but one risk
        return max(0.0, min(avail, r["max_market_frac"] * equity - cost_m, r["max_event_frac"] * equity - cost_e,
                            r.get("max_group_frac", r["max_event_frac"]) * equity - cost_g))

    def _deriv_open_cap(self, acct, tok, inst, px, sign, equity):
        """Max quantity that may be OPENED (beyond any reducing part) in direction sign."""
        r = self.cfg["risk"]["derivs"]
        if equity <= 0:
            return 0.0
        mult = inst.get("mult") or 1.0
        kind = inst.get("kind")
        p = acct["pos"].get(tok)
        q0 = p["q"] if p else 0.0
        if kind == "option":
            if sign > 0:   # long premium budget
                spent = sum(x["q"] * x["avg"] * x.get("mult", 1.0) for x in acct["pos"].values()
                            if x["kind"] == "option" and x["q"] > 0)
                budget = min(r["max_long_option_premium_frac"] * equity - spent,
                             acct["cash"] - self.reserved_cash(acct))
                return max(0.0, budget / (px * mult * 1.02)) if px > 0 else 0.0
            per = self._short_margin(inst)
            used = 0.0
            for t2, x in acct["pos"].items():
                if x["kind"] == "option" and x["q"] < 0:
                    i2 = self.book.get(t2)
                    used += abs(x["q"]) * (self._short_margin(i2) if i2 else 0.15 * (self.index.get(x.get("und")) or 0.0))
            room = r["max_short_option_margin_frac"] * equity - used
            return max(0.0, room / per) if per > 0 else 0.0
        gross = 0.0
        for t2, x in acct["pos"].items():
            if x["kind"] in ("perp", "future"):
                gross += abs(x["q"]) * (x.get("mk") or x["avg"]) * x.get("mult", 1.0)
        this = abs(q0) * px * mult if (q0 == 0 or (q0 > 0) == (sign > 0)) else 0.0
        other = gross - (abs(q0) * (p.get("mk") or p["avg"]) * mult if p else 0.0)
        room_gross = r["max_gross_leverage"] * equity - other - this
        room_inst = r["max_inst_leverage"] * equity - this
        return max(0.0, min(room_gross, room_inst) / (px * mult)) if px > 0 else 0.0

    def _short_margin(self, inst):
        r = self.cfg["risk"]["derivs"]
        idx = inst.get("index") or inst.get("u") or self.index.get(inst.get("und")) or 0.0
        k = inst.get("k") or idx
        otm = max(0.0, k - idx) if inst.get("cp") == "C" else max(0.0, idx - k)
        return max(r["short_option_margin_pct"] * idx - otm, r["short_option_min_margin_pct"] * idx) * (inst.get("mult") or 1.0)

    # --------------------------------------------------------------- execution
    def _reject(self, acct, why):
        acct["rej"] = acct.get("rej", 0) + 1
        acct["last_reject"] = why[:120]
        return []

    def execute(self, acct, order, desk, equity):
        """Execute one order. Returns the list of fill records (possibly empty)."""
        tok = order.get("inst")
        side = order.get("side")
        qty = order.get("qty")
        limit = order.get("limit")
        tif = order.get("tif") or "ioc"
        if not isinstance(tok, str) or side not in ("buy", "sell"):
            return self._reject(acct, "malformed order")
        try:
            qty = float(qty)
            limit = None if limit is None else float(limit)
        except (TypeError, ValueError):
            return self._reject(acct, "non-numeric qty/limit")
        if not (qty > 0) or math.isinf(qty) or (limit is not None and (math.isnan(limit) or limit <= 0)):
            return self._reject(acct, "bad qty/limit")
        inst, bside = self.inst_of(tok)
        if inst is None:
            return self._reject(acct, f"unknown instrument {tok}")
        if inst.get("desk") != desk:
            return self._reject(acct, f"{tok} is not on desk {desk}")
        is_bin = inst.get("kind") == "binary"
        if is_bin != (bside is not None):
            return self._reject(acct, "binary orders need a :Y or :N token id")
        if inst.get("ref_only"):
            return self._reject(acct, f"{tok} is reference-only")
        fills = []
        rem = self._taker(acct, tok, inst, bside, side, qty, limit, order.get("tag"), equity, fills)
        if tif == "gtc" and limit is not None and rem > EPS:
            self._rest(acct, tok, inst, bside, side, rem, limit, order.get("ttl"), order.get("tag"), equity)
        return fills

    def _round_qty(self, inst, q):
        if inst.get("kind") == "binary":
            return float(math.floor(q + 1e-9))
        step = inst.get("min") if inst.get("kind") == "option" else None
        if step:
            return math.floor(q / step + 1e-9) * step
        return math.floor(q * 1e6) / 1e6

    def _taker(self, acct, tok, inst, bside, side, qty, limit, tag, equity, fills):
        """Take displayed liquidity. Returns the unfilled remainder."""
        ff = self.ex["fill_fraction"]
        is_bin = inst.get("kind") == "binary"
        min_q = inst.get("min") or (1.0 if is_bin else 0.0)
        rem = qty
        if is_bin:
            if side == "buy":
                if tok not in acct["pos"] and sum(1 for p in acct["pos"].values() if p["kind"] == "binary") >= self.cfg["risk"]["binary"]["max_positions"]:
                    self._reject(acct, "max positions")
                    return 0.0
                budget = self._binary_budget(acct, inst, equity)
                for px, sz in self.levels(inst, bside, "ask"):
                    if limit is not None and px > limit + EPS:
                        break
                    per = px + calc_fee(self.cfg, inst, px, 100.0, False) / 100.0     # price + fee per contract
                    take = self._round_qty(inst, min(rem, ff * sz, budget / per if per > 0 else 0.0))
                    while take >= max(min_q, 1.0):
                        fee = calc_fee(self.cfg, inst, px, take, False)
                        if take * px + fee <= budget + 1e-9:
                            break
                        take -= 1.0
                    if take < max(min_q, 1.0):
                        break
                    fee = calc_fee(self.cfg, inst, px, take, False)
                    fills.append(self._apply(acct, tok, inst, take, px, fee, False, tag))
                    budget -= take * px + fee
                    rem -= take
                    if rem < 1.0 - EPS:
                        break
                return rem
            held = (acct["pos"].get(tok) or {}).get("q", 0.0) - self.resting_sell_qty(acct, tok)
            rem = min(rem, max(0.0, held))
            if rem < 1.0 - EPS:
                return 0.0
            for px, sz in self.levels(inst, bside, "bid"):
                if limit is not None and px < limit - EPS:
                    break
                take = self._round_qty(inst, min(rem, ff * sz))
                if take < 1.0:
                    break
                fee = calc_fee(self.cfg, inst, px, take, False)
                fills.append(self._apply(acct, tok, inst, -take, px, fee, False, tag))
                rem -= take
                if rem < 1.0 - EPS:
                    break
            return rem
        # ---- derivatives
        sign = 1.0 if side == "buy" else -1.0
        lv = self.levels(inst, None, "ask" if side == "buy" else "bid")
        if not lv:
            return rem
        px, sz = lv[0]
        if limit is not None and ((side == "buy" and px > limit + EPS) or (side == "sell" and px < limit - EPS)):
            return rem
        p = acct["pos"].get(tok)
        q0 = p["q"] if p else 0.0
        reducing = min(rem, abs(q0)) if (q0 != 0 and (q0 > 0) != (sign > 0)) else 0.0
        opening = rem - reducing
        if opening > EPS:
            if tok not in acct["pos"] and len([1 for x in acct["pos"].values() if x["kind"] != "binary"]) >= self.cfg["risk"]["derivs"]["max_positions"]:
                opening = 0.0
            else:
                opening = min(opening, self._deriv_open_cap(acct, tok, inst, px, sign, equity))
        take = self._round_qty(inst, min(reducing + opening, max(reducing, ff * sz)))
        if take <= EPS or (min_q and take < min_q - EPS):
            return rem
        fee = calc_fee(self.cfg, inst, px, take, False)
        fills.append(self._apply(acct, tok, inst, sign * take, px, fee, False, tag))
        return rem - take

    def _rest(self, acct, tok, inst, bside, side, qty, limit, ttl, tag, equity):
        if len(acct["orders"]) >= self.ex["max_resting_orders"]:
            return self._reject(acct, "too many resting orders")
        is_bin = inst.get("kind") == "binary"
        if is_bin:
            if not (0.0 < limit < 1.0):
                return self._reject(acct, "limit out of range")
            tick = inst.get("tick") or 0.01
            limit = round(round(limit / tick) * tick, 6)
            if not (0.0 < limit < 1.0):
                return
            if side == "buy":
                budget = self._binary_budget(acct, inst, equity)
                qty = min(qty, math.floor(budget / limit + 1e-9))
            else:
                held = (acct["pos"].get(tok) or {}).get("q", 0.0) - self.resting_sell_qty(acct, tok)
                qty = min(qty, max(0.0, held))
        qty = self._round_qty(inst, qty)
        min_q = inst.get("min") or (1.0 if is_bin else 0.0)
        if qty <= EPS or qty < min_q - EPS:
            return
        ttl = int(ttl) if ttl else self.ex["max_order_ttl_ticks"]
        ttl = max(1, min(ttl, self.ex["max_order_ttl_ticks"]))
        acct["oid"] = acct.get("oid", 0) + 1
        acct["orders"].append({
            "id": acct["oid"], "inst": tok, "side": side, "qty": qty, "limit": limit,
            "exp": self.tick_no + ttl, "ts": self.now, "tag": (tag or "")[:40], "bin": is_bin,
        })

    def process_resting(self, acct, desk, equity):
        """Fill or expire resting orders against this tick's book. Run before the strategy."""
        ff = self.ex["fill_fraction"]
        tt = self.ex["maker_trade_through_fraction"]
        keep = []
        fills = []
        for o in acct["orders"]:
            if self.tick_no >= o["exp"]:
                continue
            tok = o["inst"]
            inst, bside = self.inst_of(tok)
            if inst is None:
                keep.append(o)       # not quoted this tick: leave it resting
                continue
            is_bin = inst.get("kind") == "binary"
            L = o["limit"]
            want = "ask" if o["side"] == "buy" else "bid"
            lv = self.levels(inst, bside, want)
            cap = 0.0
            if lv:
                px, sz = lv[0]
                if (o["side"] == "buy" and px <= L + EPS) or (o["side"] == "sell" and px >= L - EPS):
                    cap = ff * sz
            if cap <= 0 and is_bin:
                pv = self.prev.get(inst["id"])
                last = inst.get("last")
                if pv is not None and last is not None and inst.get("vol") is not None and pv.get("vol") is not None:
                    dvol = inst["vol"] - pv["vol"]
                    tick = inst.get("tick") or 0.01
                    lt = last if bside == "Y" else 1.0 - last
                    if dvol > 0 and ((o["side"] == "buy" and lt <= L - tick + EPS) or (o["side"] == "sell" and lt >= L + tick - EPS)):
                        cap = tt * dvol
            take = min(o["qty"], cap)
            if take > EPS:
                if o["side"] == "buy":
                    if is_bin:
                        budget = self._binary_budget(acct, inst, equity, own_reservation=o["qty"] * L)
                        take = min(take, budget / L)
                    else:
                        p = acct["pos"].get(tok)
                        q0 = p["q"] if p else 0.0
                        red = min(take, abs(q0)) if q0 < 0 else 0.0
                        take = red + min(take - red, self._deriv_open_cap(acct, tok, inst, L, 1.0, equity))
                else:
                    if is_bin:
                        take = min(take, (acct["pos"].get(tok) or {}).get("q", 0.0))
                    else:
                        p = acct["pos"].get(tok)
                        q0 = p["q"] if p else 0.0
                        red = min(take, abs(q0)) if q0 > 0 else 0.0
                        take = red + min(take - red, self._deriv_open_cap(acct, tok, inst, L, -1.0, equity))
                take = self._round_qty(inst, take)
                min_q = inst.get("min") or (1.0 if is_bin else 0.0)
                if take > EPS and take >= min_q - EPS:
                    fee = calc_fee(self.cfg, inst, L, take, True)
                    if is_bin and o["side"] == "buy":
                        while take >= 1.0 and take * L + fee > acct["cash"] + 1e-9:
                            take -= 1.0
                            fee = calc_fee(self.cfg, inst, L, take, True)
                    if take > EPS:
                        o["qty"] -= take      # release the reservation before booking the fill
                        fills.append(self._apply(acct, tok, inst, take if o["side"] == "buy" else -take, L, fee, True, o.get("tag")))
            if o["qty"] > EPS and o["qty"] >= (inst.get("min") or (1.0 if is_bin else 0.0)) - EPS:
                keep.append(o)
        acct["orders"] = keep
        return fills

    # --------------------------------------------------- funding and settlement
    def accrue_funding(self, acct, hours):
        if hours <= 0:
            return
        for tok, p in acct["pos"].items():
            if p["kind"] != "perp":
                continue
            inst = self.book.get(tok)
            if inst is None or inst.get("fund") is None:
                continue
            px = inst.get("mark") or p.get("mk") or p["avg"]
            pay = p["q"] * px * inst["fund"] * hours * p.get("mult", 1.0)
            acct["cash"] -= pay
            acct["fund"] -= pay
            acct["real"] -= pay
            p["real"] = p.get("real", 0.0) - pay

    def settle(self, acct, resolved):
        """Pay out resolved binaries and expired options/futures. resolved: market id -> yes payout."""
        out = []
        for tok, p in list(acct["pos"].items()):
            kind = p["kind"]
            if kind == "binary":
                m, side = split_token(tok)
                if m not in resolved:
                    continue
                pay_yes = resolved[m]
                pay = pay_yes if side == "Y" else 1.0 - pay_yes
                q = p["q"]
                acct["cash"] += q * pay
                realized = (pay - p["avg"]) * q
            elif kind in ("option", "future") and p.get("exp") and self.now >= p["exp"]:
                und = p.get("und")
                S = (self.dlv.get(und) or {}).get(day(p["exp"]))
                if S is None:
                    if self.now - p["exp"] < 3 * 3600:
                        continue           # wait a few ticks for the official delivery price
                    S = self.index.get(und)
                    if S is None:
                        continue
                q = p["q"]
                mult = p.get("mult", 1.0)
                if kind == "option":
                    k = p.get("k") or 0.0
                    pay = max(0.0, S - k) if p.get("cp") == "C" else max(0.0, k - S)
                    acct["cash"] += q * pay * mult
                    realized = (pay - p["avg"]) * q * mult
                else:
                    pay = S
                    realized = (S - p["avg"]) * q * mult
                    acct["cash"] += realized
            else:
                continue
            p["real"] = p.get("real", 0.0) + realized
            acct["real"] += realized
            inst = self.book.get(split_token(tok)[0])
            acct["last_fill"] = self.now
            rec = {"ts": self.now, "bot": acct["bot"], "inst": tok, "side": "settle", "qty": round(abs(p["q"]), 6),
                   "px": round(pay, 6), "fee": 0.0, "maker": False, "tag": "settlement", "kind": kind,
                   "title": ((inst.get("title") if inst else None) or p.get("t") or tok)[:90],
                   "pnl": round(p["real"], 4)}
            self.fills.append(rec)
            out.append(rec)
            self._close_pos(acct, tok, p)
            acct["orders"] = [o for o in acct["orders"] if o["inst"] != tok]
        return out

    def liquidate(self, acct, tag="liquidation"):
        """Close everything at liquidation marks (used when a bot is killed or culled)."""
        acct["orders"] = []
        for tok, p in list(acct["pos"].items()):
            inst, bside = self.inst_of(tok)
            mk = self.mark(tok, p)
            q = p["q"]
            mult = p.get("mult", 1.0)
            fee = calc_fee(self.cfg, inst, mk, abs(q), False) if inst is not None and 0 < mk else 0.0
            if p["kind"] in ("binary", "option"):
                acct["cash"] += q * mk * mult - fee
                realized = (mk - p["avg"]) * q * mult
            else:
                realized = (mk - p["avg"]) * q * mult
                acct["cash"] += realized - fee
            p["real"] = p.get("real", 0.0) + realized - fee
            acct["real"] += realized - fee
            acct["fees"] += fee
            self.fills.append({"ts": self.now, "bot": acct["bot"], "inst": tok, "side": "sell" if q > 0 else "buy",
                               "qty": round(abs(q), 6), "px": round(mk, 6), "fee": round(fee, 5), "maker": False,
                               "tag": tag, "kind": p["kind"], "title": (p.get("t") or tok)[:90]})
            self._close_pos(acct, tok, p)
