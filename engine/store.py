"""Disk layout and IO.

Two trees:
  ROOT (branch main)   code, arena/roster.json, arena/forecasts/, factory docs. Written by people and managers.
  DATA (branch data)   everything the engine produces. Written only by the engine, every tick.

DATA layout
  accounts/<BOT>.json         cash, positions, resting orders, counters, memory
  equity/<YYYY-MM-DD>.csv     ts,bot,equity,cash,npos      one row per bot per tick
  fills/<YYYY-MM-DD>.jsonl    every fill and settlement
  snaps/<YYYY-MM-DD>/<HHMM>.json.gz   normalised market snapshot (replay / history)
  daily/<YYYY-MM-DD>.json     {instrument id: closing mid}
  hist/hl_daily.json          back-filled daily closes for Hyperliquid perps
  arena/status.json           per-bot lifecycle written by the referee (active / culled / killed)
  meta/rules.json             resolution-rule excerpts for markets in the universe
  cache/kalshi_series.json    series -> category and fee settings
  health.json, ticks.jsonl    engine health
  site/                       built tracker (index.html + data.json)
"""
from __future__ import annotations

import gzip
import json
import os
from pathlib import Path

from .util import day, hhmm


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path, obj, indent=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=indent, separators=None if indent else (",", ":"), sort_keys=False)
        if indent:
            f.write("\n")
    os.replace(tmp, path)


def append_lines(path, lines):
    if not lines:
        return
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for ln in lines:
            f.write(ln if ln.endswith("\n") else ln + "\n")


class Store:
    def __init__(self, root, data):
        self.root = Path(root)
        self.data = Path(data)

    # ---- main tree
    def config(self):
        return read_json(self.root / "arena" / "config.json")

    def roster(self):
        return read_json(self.root / "arena" / "roster.json", {"bots": []})

    def forecast(self, bot_id):
        return read_json(self.root / "arena" / "forecasts" / f"{bot_id}.json")

    # ---- data tree
    def status(self):
        return read_json(self.data / "arena" / "status.json", {})

    def save_status(self, st):
        write_json(self.data / "arena" / "status.json", st, indent=1)

    def account(self, bot_id):
        return read_json(self.data / "accounts" / f"{bot_id}.json")

    def save_account(self, acct):
        write_json(self.data / "accounts" / f"{acct['bot']}.json", acct)

    def append_equity(self, ts, rows):
        append_lines(self.data / "equity" / f"{day(ts)}.csv", [f"{int(ts)},{b},{e:.2f},{c:.2f},{n}" for b, e, c, n in rows])

    def append_fills(self, ts, fills):
        append_lines(self.data / "fills" / f"{day(ts)}.jsonl", [json.dumps(f, separators=(",", ":")) for f in fills])

    def write_snapshot(self, snap):
        p = self.data / "snaps" / day(snap["ts"]) / f"{hhmm(snap['ts'])}.json.gz"
        p.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(p, "wt", encoding="utf-8", compresslevel=6) as f:
            json.dump(snap, f, separators=(",", ":"))
        return p

    def snapshot_paths(self):
        base = self.data / "snaps"
        if not base.exists():
            return []
        return sorted(base.glob("*/*.json.gz"))

    @staticmethod
    def read_snapshot(path):
        try:
            with gzip.open(path, "rt", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError, EOFError):
            return None

    def prune_snapshots(self, now, keep_days):
        base = self.data / "snaps"
        if not base.exists():
            return 0
        cutoff = day(now - keep_days * 86400)
        n = 0
        for d in sorted(base.iterdir()):
            if d.is_dir() and d.name < cutoff:
                for f in d.iterdir():
                    f.unlink()
                    n += 1
                d.rmdir()
        return n

    def equity_rows(self, since_day=None):
        """Yield (ts, bot, equity, cash, npos) across all equity files, oldest first."""
        base = self.data / "equity"
        if not base.exists():
            return
        for p in sorted(base.glob("*.csv")):
            if since_day and p.stem < since_day:
                continue
            with open(p, "r", encoding="utf-8") as f:
                for ln in f:
                    parts = ln.strip().split(",")
                    if len(parts) < 5:
                        continue
                    try:
                        yield int(parts[0]), parts[1], float(parts[2]), float(parts[3]), int(parts[4])
                    except ValueError:
                        continue

    def recent_fills(self, days=3, now=None):
        base = self.data / "fills"
        out = []
        if not base.exists():
            return out
        for p in sorted(base.glob("*.jsonl"))[-days:]:
            with open(p, "r", encoding="utf-8") as f:
                for ln in f:
                    try:
                        out.append(json.loads(ln))
                    except json.JSONDecodeError:
                        continue
        return out

    def daily_closes(self, n=150):
        """{instrument id: [(ts, close), ...]} merged from daily files and the HL back-fill."""
        out = {}
        hl = read_json(self.data / "hist" / "hl_daily.json", {})
        for iid, rows in hl.items():
            out[iid] = [(r[0], r[1]) for r in rows]
        base = self.data / "daily"
        if base.exists():
            from .util import parse_iso
            for p in sorted(base.glob("*.json"))[-n:]:
                ts = parse_iso(p.stem + "T00:00:00Z")
                d = read_json(p, {})
                for iid, px in d.items():
                    s = out.setdefault(iid, [])
                    if not s or s[-1][0] < ts:
                        s.append((ts, px))
        return out
