"""Performance statistics: bar returns, Sharpe, probabilistic and deflated Sharpe, drawdown.

Sharpe is computed on fixed UTC bars of equity (24h by default), annualised by sqrt(365 * 24 / bar_hours)
because every market here trades 7 days a week. With few bars a Sharpe is mostly noise, so:
  * the headline Sharpe needs scoring.min_bars_sharpe daily bars;
  * a provisional Sharpe on 4h bars is shown for young bots and never used for culling;
  * PSR is the probability the true Sharpe is above zero given sample length, skew and kurtosis
    (Bailey & Lopez de Prado 2012);
  * DSR deflates that for the number of strategies tried on the desk (Bailey & Lopez de Prado 2014),
    which is what the paper bar uses, because the best of 60 random bots also looks good.
"""
from __future__ import annotations

import math

from .util import norm_cdf, norm_ppf

EULER = 0.5772156649015329


def bar_series(points, bar_s, start_ts=None):
    """Equity at each bar boundary (UTC-aligned). points: [(ts, equity)] sorted. Returns [(bar_end_ts, equity)]."""
    if not points:
        return []
    out = []
    first = points[0][0] if start_ts is None else start_ts
    b = (int(first) // bar_s + 1) * bar_s
    last_ts = points[-1][0]
    i = 0
    cur = points[0][1]
    while b <= last_ts:
        while i < len(points) and points[i][0] <= b:
            cur = points[i][1]
            i += 1
        out.append((b, cur))
        b += bar_s
    return out


def returns_from(points, bar_s):
    bars = bar_series(points, bar_s)
    if not bars:
        return []
    prev = points[0][1]
    rets = []
    for _, e in bars:
        if prev > 0:
            rets.append(e / prev - 1.0)
        prev = e
    return rets


def moments(xs):
    n = len(xs)
    if n < 2:
        return None
    m = sum(xs) / n
    var = sum((x - m) ** 2 for x in xs) / (n - 1)
    if var <= 0:
        return {"n": n, "mean": m, "sd": 0.0, "skew": 0.0, "kurt": 3.0}
    sd = math.sqrt(var)
    pop = math.sqrt(sum((x - m) ** 2 for x in xs) / n)
    skew = (sum((x - m) ** 3 for x in xs) / n) / (pop ** 3) if pop > 0 else 0.0
    kurt = (sum((x - m) ** 4 for x in xs) / n) / (pop ** 4) if pop > 0 else 3.0
    return {"n": n, "mean": m, "sd": sd, "skew": skew, "kurt": kurt}


def sharpe(rets, bars_per_year, min_bars):
    """(annualised sharpe, per-bar sharpe, moments) or (None, None, moments)."""
    mo = moments(rets)
    if mo is None or mo["n"] < min_bars or mo["sd"] <= 0:
        return None, None, mo
    sr = mo["mean"] / mo["sd"]
    return sr * math.sqrt(bars_per_year), sr, mo


def psr(sr_bar, mo, benchmark_bar=0.0):
    """Probability that the true per-bar Sharpe exceeds benchmark_bar."""
    if sr_bar is None or mo is None or mo["n"] < 3:
        return None
    denom = 1.0 - mo["skew"] * sr_bar + (mo["kurt"] - 1.0) / 4.0 * sr_bar * sr_bar
    if denom <= 0:
        return None
    return norm_cdf((sr_bar - benchmark_bar) * math.sqrt(mo["n"] - 1) / math.sqrt(denom))


def expected_max_sharpe(sr_bars, n_trials):
    """Expected maximum per-bar Sharpe among n_trials skill-less strategies, given the cross-sectional
    variance of the observed Sharpe estimates."""
    xs = [x for x in sr_bars if x is not None]
    if len(xs) < 2 or n_trials < 2:
        return 0.0
    m = sum(xs) / len(xs)
    var = sum((x - m) ** 2 for x in xs) / (len(xs) - 1)
    if var <= 0:
        return 0.0
    return math.sqrt(var) * ((1 - EULER) * norm_ppf(1 - 1.0 / n_trials) + EULER * norm_ppf(1 - 1.0 / (n_trials * math.e)))


def max_drawdown(points):
    peak = None
    mdd = 0.0
    for _, e in points:
        if peak is None or e > peak:
            peak = e
        if peak and peak > 0:
            mdd = max(mdd, 1.0 - e / peak)
    return mdd


def bot_stats(points, cfg, start_cash):
    """All per-bot statistics from its tick-level equity series [(ts, equity)]."""
    sc = cfg["scoring"]
    out = {"n_ticks": len(points), "sharpe": None, "sharpe_prov": None, "sr_bar": None, "psr": None,
           "maxdd": 0.0, "bars": 0, "vol": None}
    if not points:
        return out
    pts = [(points[0][0] - 1, start_cash)] + list(points)
    bar_s = int(sc["bar_hours"] * 3600)
    rets = returns_from(pts, bar_s)
    bpy = sc["annualization_days"] * 24.0 / sc["bar_hours"]
    s_ann, s_bar, mo = sharpe(rets, bpy, sc["min_bars_sharpe"])
    out["bars"] = len(rets)
    out["sharpe"], out["sr_bar"] = s_ann, s_bar
    out["psr"] = psr(s_bar, mo)
    if mo and mo["sd"] > 0:
        out["vol"] = mo["sd"] * math.sqrt(bpy)
    pbar = int(sc["prov_bar_hours"] * 3600)
    prets = returns_from(pts, pbar)
    p_ann, _, _ = sharpe(prets, sc["annualization_days"] * 24.0 / sc["prov_bar_hours"], sc["min_bars_prov"])
    out["sharpe_prov"] = p_ann
    out["maxdd"] = max_drawdown(pts)
    out["_mo"] = mo
    return out


def deflate(stats_by_bot, desk_of, n_trials_by_desk):
    """Adds 'dsr' to each bot's stats: PSR against the expected best Sharpe among all trials on its desk."""
    by_desk = {}
    for b, s in stats_by_bot.items():
        by_desk.setdefault(desk_of[b], []).append(s.get("sr_bar"))
    for b, s in stats_by_bot.items():
        d = desk_of[b]
        bench = expected_max_sharpe(by_desk[d], max(n_trials_by_desk.get(d, 1), len(by_desk[d])))
        s["dsr"] = psr(s.get("sr_bar"), s.get("_mo"), bench)
    return stats_by_bot


def downsample(points, n):
    if len(points) <= n:
        return points
    step = (len(points) - 1) / (n - 1)
    return [points[int(round(i * step))] for i in range(n)]
