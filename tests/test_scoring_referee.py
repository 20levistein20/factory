import math

from helpers import cfg

from engine import referee
from engine.scoring import bar_series, bot_stats, deflate, expected_max_sharpe, max_drawdown, psr, returns_from, sharpe

DAY = 86400


T0 = 1_800_000_000 - (1_800_000_000 % DAY)


def series(rets, start=10000.0, t0=T0):
    pts, e = [], start
    for i, r in enumerate(rets):
        e *= 1 + r
        pts.append((t0 + (i + 1) * DAY, e))          # the tick that lands exactly on each UTC day close
    return pts


def noise(seed, n=30, scale=0.01):
    x, out = seed, []
    for _ in range(n):                               # tiny deterministic generator, no randomness in tests
        x = (1103515245 * x + 12345) % (2 ** 31)
        out.append((x / 2 ** 31 - 0.5) * 2 * scale)
    return out


def test_bar_returns_and_sharpe_match_hand_calculation():
    rets = [0.01, -0.005, 0.02, 0.0, 0.003, -0.01, 0.015]
    pts = [(T0, 10000.0)] + series(rets)
    got = returns_from(pts, DAY)
    assert len(got) == len(rets) and all(abs(a - b) < 1e-12 for a, b in zip(got, rets))
    ann, bar, mo = sharpe(got, 365, 5)
    m = sum(rets) / len(rets)
    sd = math.sqrt(sum((x - m) ** 2 for x in rets) / (len(rets) - 1))
    assert abs(bar - m / sd) < 1e-12 and abs(ann - m / sd * math.sqrt(365)) < 1e-9
    assert sharpe(got[:4], 365, 5)[0] is None            # too few bars: no headline Sharpe


def test_idle_bars_count_as_zero_returns():
    t0 = 1_800_000_000 - (1_800_000_000 % DAY)
    pts = [(t0 + 10, 100.0), (t0 + 3 * DAY + 10, 110.0)]
    bars = bar_series(pts, DAY)
    assert [e for _, e in bars] == [100.0, 100.0, 100.0]  # nothing happened for three day-closes


def test_psr_and_deflation_behave():
    good = [0.004, 0.006, 0.003, 0.005, 0.004, 0.007, 0.002, 0.005, 0.006, 0.004]
    _, sr, mo = sharpe(good, 365, 5)
    assert psr(sr, mo) > 0.99
    _, sr2, mo2 = sharpe([-x for x in good], 365, 5)
    assert psr(sr2, mo2) < 0.01
    noisy = [0.02, -0.018, 0.021, -0.02, 0.019, -0.017]
    _, sr3, mo3 = sharpe(noisy, 365, 5)
    assert 0.3 < psr(sr3, mo3) < 0.8                      # a noisy positive mean is not proof of skill
    assert expected_max_sharpe([0.1, -0.1, 0.05, 0.2, -0.2], 60) > expected_max_sharpe([0.1, -0.1, 0.05, 0.2, -0.2], 5) > 0
    c = cfg()
    # one bot with a real edge among twelve coin-flippers
    def population():
        st = {"A": bot_stats(series([0.004 + x for x in noise(99, 30, 0.004)]), c, 10000.0)}
        for i in range(12):
            st[f"N{i}"] = bot_stats(series(noise(i + 1)), c, 10000.0)
        return st
    desk = {k: "kalshi" for k in population()}
    few, many = population(), population()
    deflate(few, desk, {"kalshi": 13})
    deflate(many, desk, {"kalshi": 500})
    assert few["A"]["psr"] > 0.999
    assert few["A"]["dsr"] < few["A"]["psr"]                              # deflation always costs something
    assert many["A"]["dsr"] < few["A"]["dsr"]                             # more strategies tried -> harder to impress
    assert all(few["A"]["dsr"] > few[k]["dsr"] for k in few if k != "A")  # the real edge still ranks first
    assert max(few[k]["dsr"] for k in few if k != "A") < 0.5              # a lucky coin-flipper does not pass


def test_max_drawdown():
    assert abs(max_drawdown([(0, 100), (1, 120), (2, 90), (3, 130), (4, 117)]) - 0.25) < 1e-12


def _stats(pnl, sh, age, last_fill_age=0.1, now=2_000_000_000.0):
    return {"pnl": pnl, "sharpe": sh, "age_days": age, "born": now - age * DAY, "last_fill": now - last_fill_age * DAY}


def test_referee_culls_only_losers_one_per_desk_per_day():
    c = cfg()
    now = 2_000_000_000.0
    roster = {"bots": [{"id": f"K{i}", "desk": "kalshi"} for i in range(5)] + [{"id": "P0", "desk": "polymarket"}]}
    stats = {"K0": _stats(+50, 1.2, 10), "K1": _stats(-80, -2.0, 10), "K2": _stats(-300, -4.0, 10),
             "K3": _stats(-500, -9.0, 3),          # rookie: too young to judge
             "K4": _stats(-20, 0.4, 10),           # losing money but positive Sharpe: kept
             "P0": _stats(+10, -0.5, 10)}          # negative Sharpe but making money: kept
    accounts = {k: {"pos": {"x": 1}, "orders": []} for k in stats}
    out = referee.daily_cull(c, roster, {}, stats, accounts, now)
    assert [(b, r) for b, r, _ in out] == [("K2", "loser")]
    out2 = referee.daily_cull(c, roster, {"K2": {"status": "culled"}}, stats, accounts, now)
    assert [(b, r) for b, r, _ in out2] == [("K1", "loser")]


def test_referee_idle_rule_and_vacancies():
    c = cfg()
    now = 2_000_000_000.0
    roster = {"bots": [{"id": "D0", "desk": "derivs"}, {"id": "D1", "desk": "derivs"}, {"id": "D2", "desk": "derivs"}]}
    stats = {"D0": _stats(0.0, None, 6, last_fill_age=6), "D1": _stats(0.0, None, 6, last_fill_age=6), "D2": _stats(0.0, None, 2, last_fill_age=2)}
    accounts = {"D0": {"pos": {}, "orders": []}, "D1": {"pos": {"HL:BTC": {}}, "orders": []}, "D2": {"pos": {}, "orders": []}}
    out = referee.daily_cull(c, roster, {}, stats, accounts, now)
    assert [(b, r) for b, r, _ in out] == [("D0", "idle")]            # D1 is holding a position, D2 is too young
    # a forecaster that was never briefed (manager outage) is not idle; one briefed 6+ times with no trade is
    roster2 = {"bots": [{"id": "F0", "desk": "kalshi", "species": "forecaster"}, {"id": "F1", "desk": "kalshi", "species": "forecaster"}]}
    stats2 = {"F0": _stats(0.0, None, 6, last_fill_age=6), "F1": _stats(0.0, None, 6, last_fill_age=6)}
    acc2 = {"F0": {"pos": {}, "orders": [], "fc_n": 1}, "F1": {"pos": {}, "orders": [], "fc_n": 9, "fc_at_fill": 2}}
    assert [(b, r) for b, r, _ in referee.daily_cull(c, roster2, {}, stats2, acc2, now)] == [("F1", "idle")]
    v = referee.vacancies(c, roster, {"D0": {"status": "culled"}})
    n = c["desks"]["derivs"]["target_bots"]
    assert v == {"kalshi": c["desks"]["kalshi"]["target_bots"], "polymarket": c["desks"]["polymarket"]["target_bots"], "derivs": n - 2}
