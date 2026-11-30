"""Fee models. All rates live in arena/config.json under "fees" with an as-of date.

Kalshi      fee = round-up-to-cent( rate * mult * C * P * (1-P) ), taker 0.07; maker only on
            designated series (0.0175).
Polymarket  fee = C * rate * (P * (1-P)) ** exponent, takers only, rate by category or from the
            market's own feeSchedule; rounded to 5 dp.
Hyperliquid notional * rate (taker / maker).
Deribit     perps/futures notional * rate; options min(rate * index * qty, cap * premium).
"""
from __future__ import annotations

import math


def binary_fee(cfg, market, px, qty, maker=False):
    f = market.get("fee") or []
    fees = cfg["fees"]
    if qty <= 0 or px is None:
        return 0.0
    pq = max(0.0, px * (1.0 - px))
    if f and f[0] == "k":
        mult = f[1] if len(f) > 1 and f[1] is not None else 1.0
        has_maker = bool(f[2]) if len(f) > 2 else False
        if maker:
            if not has_maker:
                return 0.0
            raw = fees["kalshi"]["maker"] * mult * qty * pq
        else:
            raw = fees["kalshi"]["taker"] * mult * qty * pq
        return math.ceil(raw * 100.0 - 1e-9) / 100.0 if raw > 0 else 0.0
    if f and f[0] == "p":
        if maker:
            return 0.0
        rate = f[1] if len(f) > 1 and f[1] is not None else fees["polymarket"]["default_rate"]
        exp = f[2] if len(f) > 2 and f[2] is not None else fees["polymarket"]["default_exponent"]
        return round(qty * rate * (pq ** exp), 5)
    # unknown venue: be conservative
    return round(0.07 * qty * pq, 4)


def deriv_fee(cfg, inst, px, qty, maker=False):
    fees = cfg["fees"]
    q = abs(qty)
    if q <= 0 or px is None:
        return 0.0
    venue = inst.get("venue")
    kind = inst.get("kind")
    if venue == "hl":
        return q * px * (fees["hl"]["maker"] if maker else fees["hl"]["taker"])
    if kind == "option":
        index = inst.get("index") or inst.get("u") or 0.0
        mult = inst.get("mult") or 1.0
        by_rate = fees["drb"]["option_rate"] * index * q * mult
        by_cap = fees["drb"]["option_cap_frac"] * px * q * mult
        return min(by_rate, by_cap)
    return q * px * (fees["drb"]["perp_maker"] if maker else fees["drb"]["perp_taker"])


def fee(cfg, inst, px, qty, maker=False):
    if inst.get("kind") == "binary":
        return binary_fee(cfg, inst, px, qty, maker)
    return deriv_fee(cfg, inst, px, qty, maker)
