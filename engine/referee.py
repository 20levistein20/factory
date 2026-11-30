"""The Referee. Code, not an LLM, decides who stays: selection must be mechanical and identical for
every bot. Managers only fill the vacancies it creates.

Daily (first tick of each UTC day), per desk:
  idle     a bot at least idle_days old with no fill in idle_days and nothing open is removed
           (a forecaster only if it was also briefed idle_min_forecasts times since its last fill:
           a manager outage must not cost a forecaster its seat)
  loser    among bots at least min_eval_days old, the ones with negative P&L AND a Sharpe that is
           negative or not yet measurable are losers; the worst max_culls_per_day_per_desk go.
           A bot with positive P&L or positive Sharpe is a winner and is never culled here.
Every tick (in the runner): drawdown and bust kills, and repeated code faults.
"""
from __future__ import annotations


def daily_cull(cfg, roster, status, stats, accounts, now):
    """Returns [(bot_id, reason, detail)] to remove today. Pure function."""
    rf = cfg["referee"]
    out = []
    by_desk = {}
    species = {b["id"]: b.get("species", "quant") for b in roster.get("bots", [])}
    for b in roster.get("bots", []):
        bid = b["id"]
        if status.get(bid, {}).get("status", "active") != "active" or bid not in stats:
            continue
        by_desk.setdefault(b["desk"], []).append(bid)
    for desk, ids in by_desk.items():
        gone = set()
        for bid in ids:
            s = stats[bid]
            acct = accounts.get(bid) or {}
            last = s.get("last_fill") or s["born"]
            if species.get(bid) == "forecaster" and acct.get("fc_n", 0) - acct.get("fc_at_fill", 0) < rf.get("idle_min_forecasts", 6):
                continue       # a forecaster is only idle if it was briefed repeatedly and still never traded
            if s["age_days"] >= rf["idle_days"] and (now - last) >= rf["idle_days"] * 86400 and not acct.get("pos") and not acct.get("orders"):
                out.append((bid, "idle", f"no fills for {(now - last) / 86400:.1f} days and nothing open"))
                gone.add(bid)
        losers = []
        for bid in ids:
            if bid in gone:
                continue
            s = stats[bid]
            if s["age_days"] < rf["min_eval_days"]:
                continue
            if s["pnl"] < 0 and (s["sharpe"] is None or s["sharpe"] < 0):
                losers.append((s["sharpe"] if s["sharpe"] is not None else -1e9, s["pnl"], bid))
        losers.sort()
        for sh, pnl, bid in losers[: rf["max_culls_per_day_per_desk"]]:
            sh_txt = "n/a" if sh <= -1e8 else f"{sh:.2f}"
            out.append((bid, "loser", f"P&L {pnl:+.2f}, Sharpe {sh_txt} after {stats[bid]['age_days']:.1f} days"))
    return out


def vacancies(cfg, roster, status):
    """{desk: open seats} = target - active bots."""
    active = {}
    for b in roster.get("bots", []):
        if status.get(b["id"], {}).get("status", "active") == "active":
            active[b["desk"]] = active.get(b["desk"], 0) + 1
    return {d: max(0, v["target_bots"] - active.get(d, 0)) for d, v in cfg["desks"].items()}
