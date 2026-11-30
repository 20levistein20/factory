#!/usr/bin/env python3
"""Fail the build if the factory is not what it claims to be.

  python3 scripts/validate.py [--strict]

A worker counts only if something checks it. So: every worker has a job, an output, a check, a
schedule or a runner, and a card; every seat has runnable code or an agent file; every desk has a
manager file with a step per worker class, a money path with no blanks, and a kill rule.
--strict also requires the schedules to be created and recorded (trigger ids in state.json).
"""
import importlib
import pathlib
import sys

from _common import MODELS, PREFIX, ROOT, roster

from engine.store import read_json

SECTIONS = ("## Clock in", "## Every shift", "## One substantial job", "## Rules", "## Clock out")
WORKER_KEYS = ("id", "name", "role", "model", "job", "output", "check", "reports_to", "runs_in", "card")


def main(strict):
    errs, warns = [], []
    state = read_json(ROOT / "state.json")
    cfg = read_json(ROOT / "arena" / "config.json")
    if not state or not cfg:
        print("FAIL: state.json or arena/config.json missing")
        return 1
    for k in ("review_date", "decision_date", "review_check", "decision_check", "if_fails"):
        if not (state.get("kill_rule") or {}).get(k):
            errs.append(f"kill_rule.{k} is blank")
    for k in ("min_days", "min_closed_trades", "min_sharpe", "min_dsr", "max_drawdown"):
        if cfg.get("paper_bar", {}).get(k) is None:
            errs.append(f"paper_bar.{k} is not set")

    def check_worker(w, where):
        for k in WORKER_KEYS:
            if not w.get(k):
                errs.append(f"{where}: worker field '{k}' is blank")
        if w.get("card") and not (ROOT / w["card"]).exists():
            errs.append(f"{where}: card {w['card']} is missing (run scripts/roster.py)")

    for key, w in (state.get("hq") or {}).items():
        check_worker(w, f"hq.{key}")
        if w.get("file") and not (ROOT / w["file"]).exists():
            errs.append(f"hq.{key}: {w['file']} does not exist")
    sched = [("hq.head", state["hq"]["head"].get("schedule") or {})]
    bots = roster()["bots"]
    ids = [b["id"] for b in bots]
    if len(ids) != len(set(ids)):
        errs.append("duplicate bot ids in the roster")
    for desk, d in (state.get("desks") or {}).items():
        if desk not in cfg["desks"]:
            errs.append(f"desk {desk} is not in arena/config.json")
            continue
        for k, v in (d.get("money_path") or {}).items():
            if not v:
                errs.append(f"{desk}: money_path.{k} is blank (no blanks allowed)")
        for k in ("mission", "manager", "manager_file", "test_command", "data_terms", "never"):
            if not d.get(k):
                errs.append(f"{desk}: {k} is blank")
        for role in ("supervisor", "researcher", "processor"):
            check_worker(d.get(role) or {}, f"{desk}.{role}")
        mf = ROOT / (d.get("manager_file") or "missing")
        if not mf.exists():
            errs.append(f"{desk}: manager file {d.get('manager_file')} is missing")
        else:
            text = mf.read_text(encoding="utf-8")
            for s in SECTIONS:
                if s not in text:
                    errs.append(f"{desk}: {mf.name} has no '{s}' section")
            every = text.split("## Every shift")[1].split("## One substantial job")[0] if "## Every shift" in text and "## One substantial job" in text else ""
            pre = PREFIX[desk]
            for needle, who in ((f"{pre} forecaster seats", "forecaster minions"), ("Fill vacancies", "quant minions (builders)"),
                                (f"{pre}-R researcher", "researcher"), (f"{pre}-P1 processor", "processor"), ("Retire the dead", "the retired")):
                if needle not in every:
                    errs.append(f"{desk}: no shift step for {who} in {mf.name}")
        lab = d.get("lab")
        if lab:
            lf = ROOT / (lab.get("file") or "missing")
            if not lf.exists():
                errs.append(f"{desk}: lab file {lab.get('file')} is missing")
            else:
                lt = lf.read_text(encoding="utf-8")
                for s in ("## Clock in", "## Every shift", "## Rules", "## Clock out", f"{PREFIX[desk]}-R researcher", "Builders", f"{PREFIX[desk]}-P1 processor", "Seat or bench"):
                    if s not in lt:
                        errs.append(f"{desk}: {lf.name} has no '{s}'")
            if strict and not lab.get("trigger_id"):
                errs.append(f"{desk}: the lab has no schedule")
        for f in ("LESSONS.md", "NOTES.md", "verdicts.jsonl"):
            if not (ROOT / "plants" / desk / f).exists():
                errs.append(f"{desk}: plants/{desk}/{f} is missing")
        sched.append((desk, d.get("schedule") or {}))
        mine = [b for b in bots if b["desk"] == desk]
        if len(mine) > cfg["desks"][desk]["target_bots"]:
            errs.append(f"{desk}: {len(mine)} bots seated for {cfg['desks'][desk]['target_bots']} seats")
        if len(mine) < cfg["desks"][desk]["target_bots"]:
            warns.append(f"{desk}: {cfg['desks'][desk]['target_bots'] - len(mine)} seats have no bot in the roster")
        for b in mine:
            where = f"{b['id']}"
            if not b["id"].startswith(pre + "-"):
                errs.append(f"{where}: id does not match desk prefix {pre}")
            if b.get("model") not in MODELS:
                errs.append(f"{where}: model must be one of {MODELS}")
            if not b.get("thesis") or not b.get("name"):
                errs.append(f"{where}: name or thesis is blank")
            if not (ROOT / "workers" / desk / f"{b['id']}.md").exists():
                errs.append(f"{where}: no card (run scripts/roster.py)")
            if b.get("species") == "forecaster":
                if not (ROOT / "arena" / "agents" / f"{b['id']}.md").exists():
                    errs.append(f"{where}: forecaster has no arena/agents/{b['id']}.md")
                if b.get("cls") not in ("ForecastTrader", "ViewTrader"):
                    errs.append(f"{where}: forecaster must use ForecastTrader or ViewTrader")
            else:
                path = ROOT / (b["module"].replace(".", "/") + ".py")
                if not path.exists():
                    errs.append(f"{where}: strategy file {path.relative_to(ROOT)} is missing")
                else:
                    try:
                        from engine.runner import load_strategy
                        s = load_strategy(b)
                        if s.DESK != desk:
                            errs.append(f"{where}: strategy DESK '{s.DESK}' is seated on {desk}")
                    except Exception as e:
                        errs.append(f"{where}: strategy does not load: {type(e).__name__}: {e}")
    for name, s in sched:
        if not s.get("cron"):
            errs.append(f"{name}: no schedule (no schedule, no work)")
        elif not s.get("trigger_id"):
            (errs if strict else warns).append(f"{name}: schedule {s['cron']} is not created yet (trigger_id is blank)")
        elif not s.get("enabled"):
            warns.append(f"{name}: schedule exists but is recorded as disabled")
    for f in (".github/workflows/tick.yml", "site/template.html", "tests", "FACTORY.md", "STRATEGY_GUIDE.md", "SHANNON.md"):
        if not (ROOT / f).exists():
            errs.append(f"{f} is missing")
    if not (state.get("screen") or {}).get("artifact_slug"):
        (errs if strict else warns).append("screen: artifact slug is not recorded in state.json")
    for w in warns:
        print("warn:", w)
    for e in errs:
        print("FAIL:", e)
    print(f"{'FAILED' if errs else 'PASSED'}: {len(bots)} bots, {len(state.get('desks') or {})} desks, {len(errs)} errors, {len(warns)} warnings")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main("--strict" in sys.argv))
