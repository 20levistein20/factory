"""Shared helpers for the manager scripts."""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.store import Store, read_json, write_json  # noqa: E402

PREFIX = {"kalshi": "KA", "polymarket": "PO", "derivs": "DV"}
DESK_OF_PREFIX = {v: k for k, v in PREFIX.items()}
MODELS = ("opus-5.5", "sonnet-5.5")
AGENT_MODEL = {"opus-5.5": "opus", "sonnet-5.5": "sonnet"}   # value to pass as the Agent tool's `model`


def store(data=None):
    return Store(ROOT, data or ROOT / "data")


def roster():
    return read_json(ROOT / "arena" / "roster.json", {"bots": []})


def save_roster(r):
    write_json(ROOT / "arena" / "roster.json", r, indent=1)


def graveyard():
    return read_json(ROOT / "arena" / "graveyard.json", {"bots": []})


def save_graveyard(g):
    write_json(ROOT / "arena" / "graveyard.json", g, indent=1)


def latest_snapshot(st):
    paths = st.snapshot_paths()
    return Store.read_snapshot(paths[-1]) if paths else None


def next_id(desk, r=None, g=None, status=None):
    pre = PREFIX[desk]
    used = [0]
    for src in ((r or roster())["bots"], (g or graveyard())["bots"]):
        for b in src:
            if b["id"].startswith(pre + "-"):
                try:
                    used.append(int(b["id"].split("-")[1]))
                except ValueError:
                    pass
    for k in status or {}:
        if k.startswith(pre + "-"):
            try:
                used.append(int(k.split("-")[1]))
            except ValueError:
                pass
    return f"{pre}-{max(used) + 1:03d}"


def out(obj):
    sys.stdout.write(json.dumps(obj, indent=1, default=str) + "\n")
