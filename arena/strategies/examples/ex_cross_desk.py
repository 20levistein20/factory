"""EXAMPLE (not in the arena): reading another desk's data.

Crypto threshold markets ("BTC above $X on <date>") have a fair value implied by the Deribit option
chain. Trade the binary when it disagrees with the chain by more than fees plus a buffer.
"""
from engine.sdk import Strategy, chain_prob_above, kelly_binary, strike_prob


class ChainVsBinary(Strategy):
    NAME = "Example: chain vs binary"
    DESK = "kalshi"
    THESIS = ("Option markets are deeper than prediction markets, so the chain-implied probability is the better "
              "estimate of a crypto threshold. Wrong if the binary leads the options market.")
    PARAMS = {"min_edge": 0.05, "kelly_mult": 0.2, "max_stake_frac": 0.05, "max_days": 10, "max_new": 3}

    def on_tick(self, ctx):
        p = self.p
        if not ctx.ref.options:            # derivatives data missing this tick: do nothing
            return
        opened = 0
        for m in ctx.markets:
            if not m.und or not m.strike or m.close is None:
                continue
            days = (m.close - ctx.now) / 86400.0
            if days <= 0.05 or days > p.max_days:
                continue
            fair = strike_prob(m, lambda k: chain_prob_above(ctx.ref.options, m.und, k, m.close, ctx.now))
            if fair is None:
                continue
            for side, ps in (("Y", fair), ("N", 1.0 - fair)):
                tok = m.token(side)
                ask, bid = m.ask(side), m.bid(side)
                held = ctx.pos(tok)
                if held > 0 and bid is not None and ps - bid < 0:       # market has moved past fair: exit
                    ctx.sell(tok, held, tag="fair reached")
                    continue
                if ask is None or opened >= p.max_new or held > 0:
                    continue
                cost = ask + ctx.fee(m.id, ask, 100) / 100.0
                if ps - cost < p.min_edge:
                    continue
                stake = min(kelly_binary(ps, cost) * p.kelly_mult, p.max_stake_frac) * ctx.equity
                qty = int(stake / cost)
                if qty >= 5:
                    ctx.buy(tok, qty, limit=ask, tag="chain edge")
                    opened += 1
