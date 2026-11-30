"""A deliberately broken strategy, used to prove one bad bot cannot stop the arena."""
from engine.sdk import Strategy


class Broken(Strategy):
    NAME = "broken"
    DESK = "kalshi"

    def on_tick(self, ctx):
        raise ValueError("boom")
