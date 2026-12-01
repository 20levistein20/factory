import json
import pathlib
import sys

from helpers import NOW, ROOT, cfg, fake_http, make_root

sys.path.insert(0, str(ROOT / "scripts"))

from engine.runner import run_tick
from engine.sim import SimWorld
from engine.store import Store, read_json

EX = "arena.strategies.examples."
BOTS = [
    {"id": "KA-901", "name": "taker", "desk": "kalshi", "species": "quant", "module": EX + "ex_binary_taker", "model": "opus-5.5"},
    {"id": "KA-902", "name": "chain", "desk": "kalshi", "species": "quant", "module": EX + "ex_cross_desk", "model": "sonnet-5.5"},
    {"id": "PO-901", "name": "maker", "desk": "polymarket", "species": "quant", "module": EX + "ex_binary_maker", "model": "opus-5.5"},
    {"id": "DV-901", "name": "carry", "desk": "derivs", "species": "quant", "module": EX + "ex_perps", "model": "sonnet-5.5", "params": {"min_vol24": 0}},
    {"id": "DV-902", "name": "strangle", "desk": "derivs", "species": "quant", "module": EX + "ex_options", "model": "opus-5.5"},
]


def test_live_tick_with_fixture_http(tmp_path):
    bots = [dict(BOTS[0], params={"max_hours": 300, "min_vol24": 100})] + BOTS[1:]
    root = make_root(tmp_path, bots)
    data = tmp_path / "data"
    s = run_tick(root, data, now=NOW, http=fake_http())
    assert all(h["ok"] for h in s["health"].values()) and s["errors"] == [] and s["bots"] == 5
    st = Store(root, data)
    assert len(st.snapshot_paths()) == 1
    snap = Store.read_snapshot(st.snapshot_paths()[0])
    assert {m["id"] for m in snap["desks"]["kalshi"]["markets"]} >= {"K:KXBTCD-26DEC0217-T95000", "K:KXFED-26DEC-T3.75"}
    assert read_json(data / "health.json")["desks"]["derivs"]["venues"]["drb"]["ok"]
    assert read_json(data / "cache" / "kalshi_series.json")["series"]["KXFED"]["f"] == "quadratic_with_maker_fees"
    assert "HL:BTC" in read_json(data / "hist" / "hl_daily.json")
    site = read_json(data / "site" / "data.json")
    assert site["arena"]["bots_live"] == 5 and site["arena"]["equity"] <= 50000.0 and len(site["bots"]) == 5
    for b in BOTS:
        a = st.account(b["id"])
        assert a["start"] == 10000.0 and a["born"] == NOW
    # the favourite-carry example should have bought the 0.95 Fed favourite at the displayed ask
    fed = st.account("KA-901")["pos"].get("K:KXFED-26DEC-T3.75:Y")
    assert fed and fed["avg"] == 0.95 and fed["q"] <= 750


def test_simulated_arena_keeps_its_books_straight(tmp_path):
    root = make_root(tmp_path, BOTS)
    data = tmp_path / "data"
    w = SimWorld(seed=3)
    (data / "hist").mkdir(parents=True)
    json.dump(w.backfill(), open(data / "hist" / "hl_daily.json", "w"))
    c = cfg()
    fills_total = 0
    for i in range(150):
        s = run_tick(root, data, now=w.now + w.dt, snapshot=w.step(), build_site=(i == 149))
        assert s["errors"] == [], s["errors"]
        fills_total += s["fills"]
    st = Store(root, data)
    assert fills_total > 50
    fills = [json.loads(ln) for p in sorted((data / "fills").glob("*.jsonl")) for ln in open(p)]
    status = st.status()
    for b in BOTS:
        a = st.account(b["id"])
        mine = [f for f in fills if f["bot"] == b["id"]]
        assert abs(sum(f["fee"] for f in mine) - a["fees"]) < 1e-3                       # every fee is in the ledger
        assert a["n_wins"] <= a["n_closed"]
        if b["desk"] != "derivs":
            assert a["cash"] >= -1e-6                                                     # binary desks never borrow
            assert all(p["q"] > 0 for p in a["pos"].values())                             # and never go short
            cost = sum(p["q"] * p["avg"] for p in a["pos"].values())
            # cash + cost of what is still open = start + realised P&L (which is net of fees)
            assert abs(a["cash"] + cost - (a["start"] + a["real"])) < 1e-4, b["id"]
        eq = [float(ln.split(",")[2]) for p in sorted((data / "equity").glob("*.csv")) for ln in open(p) if ln.split(",")[1] == b["id"]]
        assert len(eq) == 150 or status.get(b["id"])
    site = read_json(data / "site" / "data.json")
    assert abs(site["arena"]["pnl"] - sum(x["pnl"] for x in site["bots"])) < 0.05
    assert {x["key"] for x in site["league"]["model"]} == {"opus-5.5", "sonnet-5.5"}
    assert all(len(x["curve"]) >= 2 for x in site["bots"])
    assert len(list((data / "daily").glob("*.json"))) >= 2                               # day rollovers happened


def test_broken_strategy_is_contained_and_then_removed(tmp_path):
    bad = tmp_path / "root" / "x"
    root = make_root(tmp_path, [BOTS[0], {"id": "KA-999", "name": "broken", "desk": "kalshi", "module": "tests.broken_bot"}])
    data = tmp_path / "data"
    w = SimWorld(seed=5)
    limit = cfg()["referee"]["max_consecutive_errors"]
    for i in range(limit + 1):
        s = run_tick(root, data, now=w.now + w.dt, snapshot=w.step(), build_site=False)
        if i < limit - 1:
            assert [e["bot"] for e in s["errors"]] == ["KA-999"] and s["culled"] == [] and s["killed"] == []
    st = Store(root, data).status()
    assert st["KA-999"]["reason"] == "faulted" and "KA-901" not in st
    assert s["bots"] == 1                                                                  # the arena carried on without it


def test_forecast_trader_follows_and_abandons_forecasts(tmp_path):
    bot = {"id": "KA-F1", "name": "fc", "desk": "kalshi", "species": "forecaster", "module": "engine.forecast_trader", "cls": "ForecastTrader"}
    w = SimWorld(seed=9)
    snap = w.step()
    target = next(m for m in snap["desks"]["kalshi"]["markets"] if 0.3 < m["ya"] < 0.6 and m["yas"] > 200)
    fc = {"asof": w.now, "forecasts": [{"id": target["id"], "p": min(0.95, target["ya"] + 0.25), "conf": 0.9, "expires": w.now + 86400, "why": "t", "src": ["https://example.org"]}]}
    root = make_root(tmp_path, [bot], {"KA-F1": fc})
    data = tmp_path / "data"
    run_tick(root, data, now=w.now, snapshot=snap, build_site=False)
    st = Store(root, data)
    pos = st.account("KA-F1")["pos"]
    assert list(pos) == [target["id"] + ":Y"] and pos[target["id"] + ":Y"]["q"] >= 5
    assert pos[target["id"] + ":Y"]["q"] * target["ya"] <= 0.08 * 10000 + 1                # max_stake_frac
    # the forecaster now says the opposite: the engine must get out of the Y token
    fc["forecasts"][0]["p"] = 0.05
    fc["asof"] = w.now + 1800
    json.dump(fc, open(root / "arena" / "forecasts" / "KA-F1.json", "w"))
    snap2 = w.step()
    run_tick(root, data, now=w.now, snapshot=snap2, build_site=False)
    assert target["id"] + ":Y" not in st.account("KA-F1")["pos"]


def test_admit_policy_blocks_unsafe_code():
    import admit
    ok = "from engine.sdk import Strategy\nimport math\n\nclass A(Strategy):\n    NAME='a'\n    def on_tick(self, ctx):\n        return None\n"
    assert admit.policy(ok, pathlib.Path("x.py")) == []
    for bad in ("import os\n", "import urllib.request\n", "from engine.broker import Broker\n", "x = open('f')\n",
                "def f(c):\n    return c._acct\n", "def f():\n    eval('1')\n", "import random\n", "print('hi')\n",
                "def f():\n    while True:\n        pass\n"):
        assert admit.policy(bad, pathlib.Path("x.py")), bad


def test_fast_ticks_keep_the_slow_clock_and_only_fast_bots_act(tmp_path):
    fc_bot = {"id": "KA-F1", "name": "fc", "desk": "kalshi", "species": "forecaster", "module": "engine.forecast_trader", "cls": "ForecastTrader"}
    root = make_root(tmp_path, [BOTS[0], dict(BOTS[3], cadence="fast"), fc_bot])
    data = tmp_path / "data"
    w = SimWorld(seed=4, tick_min=2)
    (data / "hist").mkdir(parents=True)
    json.dump(w.backfill(), open(data / "hist" / "hl_daily.json", "w"))
    carry, ticks, slow = {}, [], 0
    for i in range(46):                                  # 92 simulated minutes of 2-minute ticks
        s = run_tick(root, data, now=w.now + w.dt, snapshot=w.step(), build_site=False, fast="auto", carry=carry)
        assert s["errors"] == []
        ticks.append(s["tick"])
        slow += s["slow"]
    assert slow == 4 and ticks[0] == 1 and ticks[-1] == 4      # the slow clock moved once per 30 minutes
    st = Store(root, data)
    assert len(st.snapshot_paths()) == 4                       # snapshots (history frames) only on slow ticks
    lines = [json.loads(ln) for ln in open(data / "ticks.jsonl")]
    assert sum(1 for x in lines if x.get("f")) == 42
    eq = [ln.split(",") for p in sorted((data / "equity").glob("*.csv")) for ln in open(p)]
    assert 8 <= len({r[0] for r in eq}) <= 14                   # equity rows every ~10 minutes, not every tick
    assert st.account("KA-901").get("ms") is not None           # the slow bot did run, on slow ticks


def test_live_fast_tick_requotes_the_last_universe(tmp_path):
    root = make_root(tmp_path, BOTS)
    data = tmp_path / "data"
    http = fake_http()
    carry = {}
    run_tick(root, data, now=NOW, http=http, fast="auto", carry=carry, build_site=False)
    n_full = len(http.calls)
    assert "universe" in carry
    s = run_tick(root, data, now=NOW + 120, http=http, fast="auto", carry=carry, build_site=False)
    light = http.calls[n_full:]
    assert not s["slow"] and s["errors"] == [] and all(h["ok"] for h in s["health"].values())
    assert any("tickers=" in u for u in light) and any("/books" in u for u in light)
    assert not any("gamma-api" in u for u in light)            # no metadata scan on a fast tick
    assert not any("min_close_ts" in u for u in light)         # and no forty-page Kalshi scan
    assert s["health"]["kalshi"]["n"] >= 4 and s["health"]["polymarket"]["n"] >= 5


def test_sheet_gives_a_beat_that_excludes_the_majors_its_hedge_legs(tmp_path):
    import sheet
    bot = {"id": "DV-F1", "name": "alts", "desk": "derivs", "species": "forecaster", "module": "engine.forecast_trader",
           "cls": "ForecastTrader", "model": "opus-5.5", "beat": {"exclude_unds": ["BTC", "ETH"]}}
    root = make_root(tmp_path, [bot])
    data = tmp_path / "data"
    run_tick(root, data, now=NOW, http=fake_http(), build_site=False)
    st = Store(root, data)
    text, err = sheet.build(bot, st, 24, NOW)
    assert err is None
    body, _, hedge = text.partition("Hedge legs")
    assert "HL:BTC |" not in body and "HL:ETH |" not in body     # the beat's own table stays off the majors
    assert "HL:BTC |" in hedge and "HL:ETH |" in hedge           # but the pair legs its method asks for are on the sheet
    plain, _ = sheet.build(dict(bot, beat={}), st, 24, NOW)
    assert "Hedge legs" not in plain and "HL:BTC |" in plain     # a beat with no exclusion is unchanged


def test_sheet_prints_the_reason_of_each_held_view(tmp_path):
    import sheet
    bot = {"id": "DV-F2", "name": "events", "desk": "derivs", "species": "forecaster", "module": "engine.forecast_trader",
           "cls": "ForecastTrader", "model": "sonnet-5.5", "beat": {}}
    why = "Long into the 4 Dec payrolls: funding is negative and the skew is bid for puts; wrong if the print is hot."
    fc = {"bot": "DV-F2", "asof": NOW - 3600, "views": [
        {"id": "HL:BTC", "w": 0.2, "stop": 0.05, "why": why, "src": ["https://example.org/a"], "expires": NOW + 40000},
        {"id": "HL:ETH", "w": 0, "stop": 0.05, "why": "a zero weight is not a held view", "src": [], "expires": NOW + 40000}]}
    root = make_root(tmp_path, [bot], forecasts={"DV-F2": fc})
    data = tmp_path / "data"
    run_tick(root, data, now=NOW, http=fake_http(), build_site=False)
    text, err = sheet.build(bot, Store(root, data), 24, NOW)
    assert err is None
    assert "- HL:BTC w=+0.2 stop=0.05: " + why in text           # a new agent reads why the view was opened
    assert "a zero weight is not a held view" not in text
    bare = make_root(tmp_path / "bare", [bot])                   # a seat with no forecast yet gets no such section
    plain, _ = sheet.build(bot, Store(bare, data), 24, NOW)
    assert "with the reason for each" not in plain
