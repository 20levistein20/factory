"""The screen's data.json: readable in pages, capped, and never worth a tick."""
import json

from helpers import make_root

from engine import sitegen
from engine.runner import run_tick
from engine.sim import SimWorld
from engine.store import Store

EX = "arena.strategies.examples."
BOTS = [
    {"id": "KA-901", "name": "taker", "desk": "kalshi", "species": "quant", "module": EX + "ex_binary_taker", "model": "opus-5.5"},
    {"id": "PO-901", "name": "maker", "desk": "polymarket", "species": "quant", "module": EX + "ex_binary_maker", "model": "opus-5.5"},
    {"id": "DV-901", "name": "carry", "desk": "derivs", "species": "quant", "module": EX + "ex_perps", "model": "sonnet-5.5", "params": {"min_vol24": 0}},
    {"id": "DV-902", "name": "strangle", "desk": "derivs", "species": "quant", "module": EX + "ex_options", "model": "opus-5.5"},
]


def _arena(tmp_path, ticks=60):
    root = make_root(tmp_path, BOTS)
    data = tmp_path / "data"
    w = SimWorld(seed=3)
    (data / "hist").mkdir(parents=True)
    json.dump(w.backfill(), open(data / "hist" / "hl_daily.json", "w"))
    fills = 0
    for i in range(ticks):
        s = run_tick(root, data, now=w.now + w.dt, snapshot=w.step(), build_site=(i == ticks - 1))
        assert s["errors"] == [], s["errors"]
        fills += s["fills"]
    return root, data, w, fills


def test_data_json_is_one_bot_per_line_and_capped(tmp_path):
    root, data, _w, fills = _arena(tmp_path)
    assert fills > sitegen.RECENT_FILLS                       # enough fills for the cap to bite somewhere
    text = (data / "site" / "data.json").read_text(encoding="utf-8")
    site = json.loads(text)                                   # still plain JSON: the page reads it with r.json()
    lines = text.splitlines()
    # every bot sits alone on its own line, in order, and that line is the whole bot
    start = lines.index('"bots":[')
    for i, b in enumerate(site["bots"]):
        assert json.loads(lines[start + 1 + i].rstrip(",")) == b
    assert lines[start + 1 + len(site["bots"])].startswith("]")
    # every top-level key starts a line, so no line holds more than one section or one bot
    for k in site:
        assert sum(1 for ln in lines if ln.startswith(json.dumps(k) + ":")) == 1, k
    assert max(len(ln) for ln in lines) < 20000               # a line must fit in one page of a line reader
    # the two heavy fields are capped, and the caps keep what the page draws
    st = Store(root, data)
    for b in site["bots"]:
        assert 2 <= len(b["curve"]) <= sitegen.CURVE_POINTS
        assert len(b["recent"]) <= sitegen.RECENT_FILLS
        assert all(isinstance(t, int) for t, _e in b["curve"])
        assert b["curve"][-1][1] == b["equity"]               # the last point is the equity on the row
        mine = [f for f in st.recent_fills(days=4, now=site["generated"]) if f["bot"] == b["id"]]
        assert [f["ts"] for f in b["recent"]] == [int(f["ts"]) for f in mine[-sitegen.RECENT_FILLS:]][::-1]   # newest first
    assert any(len(b["recent"]) == sitegen.RECENT_FILLS for b in site["bots"])
    assert not (data / "site" / "data.json.tmp").exists()


def test_dump_lines_round_trips_any_shape():
    for d in ({"a": 1, "bots": [], "graveyard": [{"id": "x"}]},
              {"bots": [{"id": "A", "why": "line\nbreak, \"quotes\" and a ],\n{ inside"}, {"id": "B"}], "z": [1, 2]},
              {}):
        text = sitegen.dump_lines(d)
        assert json.loads(text) == d
        assert text.count("\n") >= len(d) and text.endswith("\n")
    two = sitegen.dump_lines({"bots": [{"id": "A", "t": "x\ny"}, {"id": "B"}]}).splitlines()
    assert two[1] == '"bots":[' and json.loads(two[2].rstrip(",")) == {"id": "A", "t": "x\ny"} and json.loads(two[3]) == {"id": "B"}


def test_a_failing_site_build_does_not_fail_the_tick(tmp_path, monkeypatch, capsys):
    root, data, w, _fills = _arena(tmp_path, ticks=3)
    before = (data / "site" / "data.json").read_text(encoding="utf-8")
    n_before = Store(root, data).account("DV-901")["born"]

    def boom(_text):
        raise ValueError("no screen today")
    monkeypatch.setattr(sitegen, "dump_lines", boom)
    s = run_tick(root, data, now=w.now + w.dt, snapshot=w.step(), build_site=True)
    assert s["errors"] == [] and s["tick"] == 4               # the tick landed and counted
    assert s["site_error"].startswith("ValueError: no screen today")
    assert "sitegen failed" in capsys.readouterr().err
    assert (data / "site" / "data.json").read_text(encoding="utf-8") == before     # the old screen file is untouched
    assert len(open(data / "ticks.jsonl").readlines()) == 4
    assert Store(root, data).account("DV-901")["born"] == n_before
    monkeypatch.undo()
    s = run_tick(root, data, now=w.now + w.dt, snapshot=w.step(), build_site=True)
    assert "site_error" not in s and json.loads((data / "site" / "data.json").read_text())["arena"]["tick_no"] == 5
