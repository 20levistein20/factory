"""Per-bot statistics shared by the referee, the tracker site and the manager tools."""
from __future__ import annotations

from .scoring import bot_stats, deflate, downsample
from .store import read_json


def load_equity(st):
    """{bot: [(ts, equity)]} from every equity file."""
    series = {}
    for ts, bot, eq, _cash, _n in st.equity_rows():
        series.setdefault(bot, []).append((ts, eq))
    return series


def trials_by_desk(st, roster):
    g = read_json(st.root / "arena" / "graveyard.json", {"bots": []})
    n = {}
    for b in roster.get("bots", []):
        n[b["desk"]] = n.get(b["desk"], 0) + 1
    for b in g.get("bots", []):
        n[b.get("desk")] = n.get(b.get("desk"), 0) + 1
    return n


def compute(st, cfg, roster, now, curve_points=140):
    """Returns {bot_id: stats dict} for every bot in the roster that has an account."""
    series = load_equity(st)
    out, desk_of = {}, {}
    for b in roster.get("bots", []):
        bid = b["id"]
        acct = st.account(bid)
        if acct is None:
            continue
        pts = series.get(bid, [])
        s = bot_stats(pts, cfg, acct["start"])
        eq = pts[-1][1] if pts else acct["start"]
        s.update({
            "equity": eq, "pnl": eq - acct["start"], "pnl_pct": eq / acct["start"] - 1.0,
            "age_days": (now - acct["born"]) / 86400.0, "born": acct["born"],
            "fills": acct.get("n_fills", 0), "closed": acct.get("n_closed", 0),
            "wins": acct.get("n_wins", 0), "fees": acct.get("fees", 0.0), "funding": acct.get("fund", 0.0),
            "last_fill": acct.get("last_fill"), "npos": len(acct.get("pos", {})),
            "nrest": len(acct.get("orders", [])), "errs": acct.get("errs", 0), "rej": acct.get("rej", 0),
            "hwm": acct.get("hwm", acct["start"]),
            "curve": [[t, round(e, 2)] for t, e in downsample([(acct["born"], acct["start"])] + pts, curve_points)],
        })
        s["winrate"] = (s["wins"] / s["closed"]) if s["closed"] else None
        out[bid] = s
        desk_of[bid] = b["desk"]
    deflate(out, desk_of, trials_by_desk(st, roster))
    for s in out.values():
        s.pop("_mo", None)
    return out


def paper_bar(s, cfg):
    """(passes, [failed line...]) against the pre-registered paper bar."""
    pb = cfg["paper_bar"]
    fails = []
    if s["age_days"] < pb["min_days"]:
        fails.append(f"{s['age_days']:.0f} days live (needs {pb['min_days']})")
    if s["closed"] < pb["min_closed_trades"]:
        fails.append(f"{s['closed']} closed trades (needs {pb['min_closed_trades']})")
    if s["sharpe"] is None or s["sharpe"] < pb["min_sharpe"]:
        fails.append(f"Sharpe {'not measurable yet' if s['sharpe'] is None else format(s['sharpe'], '.2f')} (needs {pb['min_sharpe']})")
    if s.get("dsr") is None or s["dsr"] < pb["min_dsr"]:
        fails.append(f"luck-adjusted (deflated) Sharpe probability {'n/a' if s.get('dsr') is None else format(s['dsr'], '.0%')} (needs {pb['min_dsr']:.0%})")
    if s["maxdd"] > pb["max_drawdown"]:
        fails.append(f"max drawdown {s['maxdd']:.1%} (limit {pb['max_drawdown']:.0%})")
    return (not fails), fails
