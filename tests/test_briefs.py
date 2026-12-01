"""The forecaster brief must state the trade bar the engine really applies.

Until 2026-12-01 the brief said "about 4 cents" while engine/forecast_trader.py asked for
min_edge / max(conf, 0.3), so forecasts filed at conf 0.3 to 0.4 could not trade (Keynes 03:14Z,
Bayes 00:54Z). This test ties the numbers in the brief to the engine's parameters.
"""
import re

from tests.helpers import ROOT
from engine.forecast_trader import ForecastTrader

BRIEF = (ROOT / "prompts" / "forecaster.md").read_text()


def _bar_cents(conf):
    p = ForecastTrader.PARAMS
    return 100.0 * p["min_edge"] / max(conf, 0.3)


def test_brief_quotes_the_engine_trade_bar():
    rule = BRIEF.split("6. Costs:")[1].split("7. Set")[0]
    pairs = [(float(c), float(k)) for c, k in re.findall(r"(\d+(?:\.\d+)?)(?: cents)? at conf (\d+(?:\.\d+)?)", rule)]
    assert len(pairs) >= 4, pairs
    for cents, conf in pairs:
        assert abs(cents - _bar_cents(conf)) < 0.05, (cents, conf, _bar_cents(conf))
    floor = re.search(r"Below conf (\d+(?:\.\d+)?) it opens\s+nothing", rule)
    assert floor and float(floor.group(1)) == ForecastTrader.PARAMS["min_conf"]
    assert "about 4 cents" not in BRIEF


def test_engine_bar_is_min_edge_over_conf():
    # the formula the brief describes: 4c at conf 1, and it rises as conf falls
    assert abs(_bar_cents(1.0) - 4.0) < 1e-9
    assert _bar_cents(0.4) > _bar_cents(0.5) > _bar_cents(1.0)
    assert ForecastTrader.PARAMS["min_conf"] == 0.3   # the engine's entry test hard-codes max(conf, 0.3)
