#!/usr/bin/env python3
"""Write one card per worker under workers/. Generated lines are refreshed; anything below the marker is kept.

  python3 scripts/roster.py
"""
import pathlib

from _common import ROOT, graveyard, roster

from engine.store import read_json

MARK = "<!-- notes below this line are hand-written and kept -->"
MODEL = {"opus-5.5": "Opus 5.5", "sonnet-5.5": "Sonnet 5.5", "fable": "Fable", "code": "code"}


def write(path, lines):
    path = ROOT / path
    path.parent.mkdir(parents=True, exist_ok=True)
    tail = ""
    if path.exists():
        old = path.read_text(encoding="utf-8")
        if MARK in old:
            tail = old.split(MARK, 1)[1]
    path.write_text("\n".join(lines) + "\n\n" + MARK + (tail if tail.strip() else "\n"), encoding="utf-8")


def worker_card(w, desk=None):
    return [f"# {w['id']} {w['name']}", "",
            f"- role: {w['role']}" + (f" on the {desk} desk" if desk else ""), f"- model: {MODEL.get(w['model'], w['model'])}",
            f"- job: {w['job']}", f"- output each run: {w['output']}", f"- acceptance check: {w['check']}",
            f"- reports to: {w['reports_to']}", f"- runs in: {w['runs_in']}"]


if __name__ == "__main__":
    state = read_json(ROOT / "state.json")
    n = 0
    for w in state["hq"].values():
        write(w["card"], worker_card(w))
        n += 1
    live = set()
    for desk, d in state["desks"].items():
        for key in ("supervisor", "researcher", "processor"):
            write(d[key]["card"], worker_card(d[key], desk))
            n += 1
        for b in roster()["bots"]:
            if b["desk"] != desk:
                continue
            live.add(f"workers/{desk}/{b['id']}.md")
            fc = b.get("species") == "forecaster"
            lines = [f"# {b['id']} {b['name']}", "",
                     f"- role: minion ({'live ' + ('strategist' if desk == 'derivs' else 'forecaster') if fc else 'quant bot'}) on the {desk} desk",
                     f"- model: {MODEL.get(b['model'], b['model'])}" + (f" · generation {b['gen']}, parent {b['parent']}" if b.get("parent") else ""),
                     f"- job: {b.get('thesis', '')}",
                     f"- output each run: " + (f"arena/forecasts/{b['id']}.json when briefed; positions follow from it every tick" if fc
                                               else "orders on every tick, recorded in data/fills and one equity row"),
                     f"- acceptance check: " + ("scripts/submit_forecast.py prints ACCEPTED; then the Referee, daily" if fc
                                                else "scripts/admit.py SHIP before seating; then the Referee, daily (P&L and Sharpe after 7 days, drawdown, idle)"),
                     f"- reports to: {d['manager']}",
                     f"- runs in: " + ("agent spawned by the manager each refresh; execution in the tick" if fc else "the tick (GitHub Actions)"),
                     f"- source: " + (f"arena/agents/{b['id']}.md" if fc else b["module"].replace(".", "/") + ".py")]
            write(f"workers/{desk}/{b['id']}.md", lines)
            n += 1
        # cards of bots that have left the roster move to workers/<desk>/retired/
        folder = ROOT / "workers" / desk
        gone = {g["id"] for g in graveyard()["bots"]}
        for p in folder.glob("*.md"):
            if p.stem in gone and f"workers/{desk}/{p.name}" not in live:
                (folder / "retired").mkdir(exist_ok=True)
                p.rename(folder / "retired" / p.name)
    print(f"{n} cards written")
