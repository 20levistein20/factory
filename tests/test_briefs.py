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


# ---- the market sheet ranks what a forecast can trade ahead of what it cannot (scripts/sheet.py)

def _sheet():
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import sheet
    return sheet


def test_sheet_limits_match_the_submit_check_and_the_engine():
    sheet = _sheet()
    sub = (ROOT / "scripts" / "submit_forecast.py").read_text()
    lo, hi = re.search(r"\((\d\.\d+) <= p <= (\d\.\d+)\)", sub).groups()
    assert (float(lo), float(hi)) == (sheet.P_MIN, sheet.P_MAX)
    eng = (ROOT / "engine" / "forecast_trader.py").read_text()
    lo, hi = re.search(r"ask <= (\d\.\d+) or ask >= (\d\.\d+)", eng).groups()
    assert (float(lo), float(hi)) == (sheet.ASK_MIN, sheet.ASK_MAX)


def test_sides_open_follows_the_engine_bar():
    sheet = _sheet()
    top = sheet.P_MAX - ForecastTrader.PARAMS["min_edge"]          # 0.94 while min_edge is 0.04
    q = lambda yb, ya: {"yb": yb, "ya": ya, "na": None if yb is None else round(1 - yb, 4)}
    assert sheet.sides_open(q(0.575, 0.595)) == 2
    assert sheet.sides_open(q(0.951, 0.952)) == 1                  # only NO: YES would need p above 0.98
    assert sheet.sides_open(q(0.024, 0.025)) == 1                  # only YES
    assert sheet.sides_open(q(0.001, 0.002)) == 0                  # YES ask under the engine floor, NO ask 0.999
    assert sheet.sides_open(q(None, 0.001)) == 0
    assert sheet.sides_open(q(round(1 - top, 4), top)) == 2        # exactly at the bar still counts
    assert sheet.sides_open(q(round(1 - top - 0.01, 4), round(top + 0.01, 4))) == 0
    assert sheet.sides_open({"yb": 0.5, "ya": 0.52}) == 2          # NO ask derived from the YES bid when missing


def test_sheet_puts_tradable_markets_ahead_of_dead_ones(tmp_path, monkeypatch):
    # the failure this guards: 24 rows by volume alone, 17 of them at 2 cents or under or 95 and over,
    # so two forecasters filed nothing for eight shifts (plants/polymarket/shifts, 2026-12-01 02:54 on)
    sheet = _sheet()

    def mk(i, yb, ya, vol):
        return {"id": f"P:{i}", "title": f"Market {i}", "cat": "politics", "kind": "binary", "desk": "polymarket",
                "yb": yb, "ya": ya, "na": None if yb is None else round(1 - yb, 4), "last": ya, "vol24": vol,
                "close": 1796126820.0 + 5 * 86400}

    markets = [mk(1, 0.001, 0.002, 9e6), mk(2, 0.951, 0.952, 8e6), mk(3, None, 0.001, 7e6), mk(4, 0.40, 0.42, 100.0),
               mk(5, 0.024, 0.025, 6e6), mk(6, 0.60, 0.62, 5000.0), mk(7, 0.001, 0.002, 5e6)]
    snap = {"ts": 1796126820.0, "desks": {"polymarket": {"markets": markets}}}

    class St:
        data = tmp_path

        def account(self, _):
            return {"pos": {"P:7:Y": {"q": 10, "avg": 0.002}}}

        def forecast(self, _):
            return {"forecasts": [{"id": "P:3", "p": 0.02, "conf": 0.5, "why": "x"}]}

    monkeypatch.setattr(sheet, "latest_snapshot", lambda st: snap)
    bot = {"id": "PO-999", "name": "t", "desk": "polymarket", "beat": {"cats": ["politics"]}}
    text, err = sheet.build(bot, St(), 5, 1796126820.0)
    assert err is None
    order = re.findall(r"^## (P:\d+)$", text, re.M)
    # held (7) and previously forecast (3) keep their place at the top, by volume; then two-sided by volume
    # (6 before 4), then one-sided by volume (2); the dead, highest-volume row (1) and row 5 fall off a 5-row sheet
    assert order == ["P:3", "P:7", "P:6", "P:4", "P:2"], order
    assert "2 can be opened on both sides" in text and "2 on one side only" in text and "3 on neither" in text
    full, _ = sheet.build(bot, St(), 24, 1796126820.0)
    assert len(re.findall(r"^## P:\d+$", full, re.M)) == 7        # nothing is dropped, only reordered
