"""Normalised instruments and accounts.

Everything is a plain dict on disk. In memory the same dicts are wrapped in thin
classes that add attribute access and a few derived properties, so strategy code
reads naturally (m.ya, m.mid, p.fund) and missing fields are None, never KeyError.

Instrument ids
  binary market   K:<kalshi ticker>            P:<polymarket gamma id>
  binary token    <market id>:Y  or  <market id>:N      (what a bot actually holds)
  perp            HL:<coin>                    DRB:<instrument_name>
  option/future   DRB:<instrument_name>
"""
from __future__ import annotations


class Obj(dict):
    """dict with attribute access; a missing key reads as None."""

    __slots__ = ()

    def __getattr__(self, k):
        if k.startswith("__"):
            raise AttributeError(k)
        return self.get(k)

    def __setattr__(self, k, v):
        self[k] = v


class Market(Obj):
    """A binary (yes/no) market on Kalshi or Polymarket.

    Fields (None when unknown):
      id, desk ('kalshi'|'polymarket'), kind='binary', title, event, series, cat,
      close (unix s), yb, ya (yes bid/ask, dollars 0-1), ybs, yas (sizes, contracts),
      nb, na, nbs, nas (no side), last (last yes price), vol (lifetime contracts),
      vol24, oi, liq, fee, tick, min, strike {type,floor,cap}, und ('BTC'...), rules,
      lv {'ya': [[px,sz]...], 'yb': [[px,sz]...]} optional depth, best level first.
    """

    __slots__ = ()

    @property
    def mid(self):
        if self.get("yb") is not None and self.get("ya") is not None:
            return (self["yb"] + self["ya"]) / 2.0
        return self.get("last")

    @property
    def spread(self):
        if self.get("yb") is not None and self.get("ya") is not None:
            return self["ya"] - self["yb"]
        return None

    def bid(self, side="Y"):
        return self.get("yb") if side == "Y" else self.get("nb")

    def ask(self, side="Y"):
        return self.get("ya") if side == "Y" else self.get("na")

    def bid_size(self, side="Y"):
        return (self.get("ybs") if side == "Y" else self.get("nbs")) or 0.0

    def ask_size(self, side="Y"):
        return (self.get("yas") if side == "Y" else self.get("nas")) or 0.0

    def token(self, side="Y"):
        return f"{self['id']}:{side}"

    def hours_left(self, now):
        c = self.get("close")
        return None if c is None else (c - now) / 3600.0


class Deriv(Obj):
    """A crypto derivative: perp, dated future or option.

    Common: id, desk='derivs', kind ('perp'|'future'|'option'), venue ('hl'|'drb'),
            und, title, bid, ask, mark (all USD), index (USD), oi, vol24 (USD notional).
    Perp:   fund (funding rate PER HOUR, longs pay when positive), prev (price 24h ago), maxlev.
    Option: exp (unix s), k (strike), cp ('C'|'P'), iv (annualised, decimal), u (forward used
            for iv), min (min order size, contracts), mult (underlying units per contract).
    Future: exp.
    """

    __slots__ = ()

    @property
    def mid(self):
        if self.get("bid") is not None and self.get("ask") is not None:
            return (self["bid"] + self["ask"]) / 2.0
        return self.get("mark")

    @property
    def spread(self):
        if self.get("bid") is not None and self.get("ask") is not None:
            return self["ask"] - self["bid"]
        return None

    def days_left(self, now):
        e = self.get("exp")
        return None if e is None else (e - now) / 86400.0


def wrap(d):
    if isinstance(d, (Market, Deriv)):
        return d
    return Market(d) if d.get("kind") == "binary" else Deriv(d)


def split_token(tok):
    """'K:ABC:Y' -> ('K:ABC', 'Y'); derivative ids pass through as (id, None)."""
    if tok.endswith(":Y") or tok.endswith(":N"):
        return tok[:-2], tok[-1]
    return tok, None


def is_binary_token(tok):
    return tok.endswith(":Y") or tok.endswith(":N")


def new_account(bot_id, cash, now):
    return Obj(
        bot=bot_id, cash=float(cash), start=float(cash), born=now,
        pos={}, orders=[], real=0.0, fees=0.0, fund=0.0,
        n_fills=0, n_closed=0, n_wins=0, last_fill=None,
        hwm=float(cash), mem={}, errs=0, rej=0, oid=0, last_error=None, notes=[],
    )
