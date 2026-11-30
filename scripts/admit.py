#!/usr/bin/env python3
"""Admission gate for a strategy file. This is the processor's check: nothing enters the arena
without a `ship` verdict from this script.

  python3 scripts/admit.py arena/strategies/kalshi/my_bot.py [--ticks 160] [--data data] [--json]

Checks
  1. policy    static scan: only whitelisted imports, no file/network/eval, no private (_x) access
  2. shape     exactly one Strategy subclass with NAME, DESK, THESIS (must say what proves it wrong), PARAMS
  3. smoke     runs alone in the synthetic world: zero exceptions, deterministic, fast enough
  4. replay    if recorded live snapshots exist (--data), runs over the most recent ones with zero exceptions
Exit code 0 = ship, 1 = rework.
"""
import argparse
import ast
import importlib.util
import json
import pathlib
import shutil
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

ALLOWED_IMPORTS = {"math", "statistics", "re", "collections", "itertools", "functools", "bisect", "heapq",
                   "datetime", "typing", "dataclasses", "engine.sdk"}
FORBIDDEN_NAMES = {"open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars", "input",
                   "breakpoint", "getattr", "setattr", "delattr", "exit", "quit", "print"}
DESKS = ("kalshi", "polymarket", "derivs")


def policy(src, path):
    errs = []
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return [f"syntax error: {e}"]
    if len(src.splitlines()) > 400:
        errs.append("file longer than 400 lines")
    for node in tree.body:
        ok = isinstance(node, (ast.Import, ast.ImportFrom, ast.ClassDef, ast.FunctionDef))
        ok = ok or (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))
        ok = ok or (isinstance(node, (ast.Assign, ast.AnnAssign)))
        if not ok:
            errs.append(f"line {node.lineno}: only imports, constants, functions and classes at module level")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name not in ALLOWED_IMPORTS:
                    errs.append(f"line {node.lineno}: import {a.name} is not allowed")
        elif isinstance(node, ast.ImportFrom):
            if node.level or (node.module or "") not in ALLOWED_IMPORTS:
                errs.append(f"line {node.lineno}: from {node.module} import ... is not allowed")
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            errs.append(f"line {node.lineno}: use of {node.id} is not allowed")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("_") and node.attr != "__init__":
            errs.append(f"line {node.lineno}: private attribute .{node.attr} is not allowed")
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            errs.append(f"line {node.lineno}: global/nonlocal state is not allowed (use ctx.memory)")
        elif isinstance(node, (ast.While,)) and isinstance(node.test, ast.Constant) and node.test.value is True:
            errs.append(f"line {node.lineno}: while True is not allowed")
    return errs


def load(path):
    rel = path.resolve().relative_to(ROOT)
    modname = ".".join(rel.with_suffix("").parts)
    mod = importlib.import_module(modname)
    from engine.sdk import Strategy
    found = [v for v in vars(mod).values()
             if isinstance(v, type) and issubclass(v, Strategy) and v is not Strategy and v.__module__ == mod.__name__]
    return modname, found


def shape(path, found):
    errs = []
    if len(found) != 1:
        return [f"must define exactly one Strategy subclass (found {len(found)})"]
    c = found[0]
    desk_dir = path.resolve().parent.name
    if not c.NAME or len(c.NAME) > 40:
        errs.append("NAME must be 1-40 characters")
    if c.DESK not in DESKS:
        errs.append(f"DESK must be one of {DESKS}")
    elif desk_dir in DESKS and c.DESK != desk_dir:
        errs.append(f"DESK '{c.DESK}' does not match folder '{desk_dir}'")
    th = c.THESIS or ""
    if len(th) < 60:
        errs.append("THESIS must be at least 60 characters")
    if "wrong if" not in th.lower():
        errs.append("THESIS must contain a 'Wrong if ...' sentence (what would prove the idea false)")
    if not isinstance(c.PARAMS, dict):
        errs.append("PARAMS must be a dict")
    else:
        try:
            json.dumps(c.PARAMS)
        except (TypeError, ValueError):
            errs.append("PARAMS must be JSON-serialisable")
    return errs


def smoke(modname, desk, ticks, seed):
    from engine.runner import run_tick
    from engine.sim import SimWorld
    from engine.store import read_json
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="admit_"))
    try:
        (tmp / "root" / "arena").mkdir(parents=True)
        shutil.copy(ROOT / "arena" / "config.json", tmp / "root" / "arena" / "config.json")
        json.dump({"bots": [{"id": "TEST-1", "name": "candidate", "desk": desk, "module": modname}]},
                  open(tmp / "root" / "arena" / "roster.json", "w"))
        w = SimWorld(seed=seed)
        (tmp / "data" / "hist").mkdir(parents=True)
        json.dump(w.backfill(), open(tmp / "data" / "hist" / "hl_daily.json", "w"))
        errors = []
        t0 = time.time()
        for _ in range(ticks):
            snap = w.step()
            s = run_tick(tmp / "root", tmp / "data", now=w.now, snapshot=snap, build_site=False)
            if s["errors"]:
                errors.extend(e["err"] for e in s["errors"])
                if len(errors) > 5:
                    break
        acct = read_json(tmp / "data" / "accounts" / "TEST-1.json", {})
        status = read_json(tmp / "data" / "arena" / "status.json", {})
        eq_rows = [ln.strip().split(",") for p in sorted((tmp / "data" / "equity").glob("*.csv")) for ln in open(p)]
        final = float(eq_rows[-1][2]) if eq_rows else None
        return {"errors": errors[:5], "final_equity": final, "fills": acct.get("n_fills", 0), "closed": acct.get("n_closed", 0),
                "rejects": acct.get("rej", 0), "last_reject": acct.get("last_reject"), "ms_per_tick": acct.get("ms"),
                "killed": status.get("TEST-1", {}).get("reason"), "seconds": round(time.time() - t0, 1),
                "min_cash": min((float(r[3]) for r in eq_rows), default=None)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def replay(modname, desk, data, n):
    from engine.runner import run_tick
    from engine.store import Store
    paths = Store(ROOT, data).snapshot_paths()[-n:]
    if not paths:
        return None
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="admit_rp_"))
    try:
        (tmp / "root" / "arena").mkdir(parents=True)
        shutil.copy(ROOT / "arena" / "config.json", tmp / "root" / "arena" / "config.json")
        json.dump({"bots": [{"id": "TEST-1", "name": "candidate", "desk": desk, "module": modname}]},
                  open(tmp / "root" / "arena" / "roster.json", "w"))
        errors, fills = [], 0
        for p in paths:
            snap = Store.read_snapshot(p)
            if not snap:
                continue
            for d in snap["desks"].values():
                d.setdefault("resolved", {})
            s = run_tick(tmp / "root", tmp / "data", now=snap["ts"], snapshot=snap, build_site=False)
            fills += s["fills"]
            errors.extend(e["err"] for e in s["errors"])
        return {"snapshots": len(paths), "errors": errors[:5], "fills": fills}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def admit(path, ticks=160, data=None, seed=11):
    path = pathlib.Path(path)
    out = {"file": str(path), "verdict": "rework", "problems": [], "warnings": []}
    if not path.exists():
        out["problems"].append("file not found")
        return out
    src = path.read_text(encoding="utf-8")
    out["problems"] += policy(src, path)
    if out["problems"]:
        return out
    try:
        modname, found = load(path)
    except Exception as e:
        out["problems"].append(f"import failed: {type(e).__name__}: {e}")
        return out
    out["problems"] += shape(path, found)
    if out["problems"]:
        return out
    cls = found[0]
    out.update({"module": modname, "name": cls.NAME, "desk": cls.DESK})
    a = smoke(modname, cls.DESK, ticks, seed)
    b = smoke(modname, cls.DESK, min(ticks, 60), seed)
    a2 = smoke(modname, cls.DESK, min(ticks, 60), seed)
    out["smoke"] = a
    if a["errors"]:
        out["problems"].append("exceptions in the synthetic world: " + " | ".join(a["errors"][:3]))
    if b["final_equity"] != a2["final_equity"]:
        out["problems"].append("not deterministic: two identical runs ended with different equity")
    if a["ms_per_tick"] is not None and a["ms_per_tick"] > 400:
        out["problems"].append(f"too slow: {a['ms_per_tick']} ms per tick (limit 400)")
    if a["killed"]:
        out["warnings"].append(f"killed by the referee in the synthetic world ({a['killed']}); check sizing and stops")
    if a["fills"] == 0:
        out["warnings"].append("never traded in the synthetic world; confirm the entry conditions can occur live")
    if a["rejects"] > max(20, 2 * a["fills"]):
        out["warnings"].append(f"{a['rejects']} rejected orders (last: {a['last_reject']}); orders are malformed or ignore limits")
    if data:
        rp = replay(modname, cls.DESK, data, 96)
        if rp:
            out["replay"] = rp
            if rp["errors"]:
                out["problems"].append("exceptions on recorded live snapshots: " + " | ".join(rp["errors"][:3]))
    if not out["problems"]:
        out["verdict"] = "ship"
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--ticks", type=int, default=160)
    ap.add_argument("--data", default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    data = a.data if a.data else (str(ROOT / "data") if (ROOT / "data" / "snaps").exists() else None)
    bad = 0
    for f in a.files:
        r = admit(f, a.ticks, data)
        bad += r["verdict"] != "ship"
        if a.json:
            sys.stdout.write(json.dumps(r) + "\n")
        else:
            sm = r.get("smoke") or {}
            sys.stdout.write(f"{r['verdict'].upper():7s} {f}\n")
            for p in r["problems"]:
                sys.stdout.write(f"   problem: {p}\n")
            for w in r["warnings"]:
                sys.stdout.write(f"   warning: {w}\n")
            if sm:
                sys.stdout.write(f"   smoke: fills={sm['fills']} closed={sm['closed']} final={sm['final_equity']} "
                                 f"rejects={sm['rejects']} ms/tick={sm['ms_per_tick']} ({sm['seconds']}s)\n")
            if r.get("replay"):
                sys.stdout.write(f"   replay: {r['replay']}\n")
    sys.exit(1 if bad else 0)
