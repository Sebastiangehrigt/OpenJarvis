"""The research backtest: causality, accounting, statistics, selection."""

from __future__ import annotations

import random
import statistics

import pytest

from openjarvis.trading import research as rs
from openjarvis.trading import rules
from openjarvis.trading.backtest import SYNTHETIC_INSTRUMENTS, synthetic
from openjarvis.trading.indicators import resample
from openjarvis.trading.trend import TrendRules

HOUR = 3_600_000


@pytest.fixture(scope="module")
def data():
    five = synthetic(80_000, seed=11, vol=0.002)
    return {s: resample(rows, 900_000, rules.STEP) for s, rows in five.items()}


def run(data, tr, **kw):
    end = data["BTCUSDT"][-1][0]
    return rs.simulate(rs.Market(data, 900_000), tr, 0, end, **kw)


@pytest.mark.parametrize("filt", ["keine", "trend", "trend+technik"])
def test_no_lookahead(data, filt):
    """Decisions up to a cut are identical when the future is distorted."""
    tr = TrendRules("1H", 20, 2.0, filt)
    cut = 16_000
    limit = data["BTCUSDT"][cut][0]
    k = random.Random(1)
    changed = {
        s: rows[:cut] + [(t, *(x * f for x in p), v) for t, *p, v in rows[cut:]]
        for s, rows in data.items()
        for f in [k.choice((0.3, 3.0))]
    }
    a, b = (
        [t for t in run(x, tr).trades if t["exit_t"] < limit] for x in (data, changed)
    )
    assert len(a) > 5 and a == b


def test_no_edge_on_random_walk(data):
    trades = run(data, TrendRules("1H", 20, 2.0, "keine")).trades
    gross = [t["gross_pct"] for t in trades]
    assert len(trades) > 60
    assert abs(rs.t_value(gross)) < 2.5


def test_costs_reduce_every_result(data):
    tr = TrendRules("1H", 20, 2.0, "keine")
    one, two = run(data, tr).trades, run(data, tr, cost_factor=2).trades
    assert len(one) == len(two)
    assert all(b["net"] < a["net"] for a, b in zip(one, two))


def test_accounting_by_hand():
    pos = dict(qty=0.1, entry=100.0, d=-1, funding=2, stopped=True)
    # short 100 -> 103: -0.3; costs 0.1 % of 20.3, funding 2 x 0.001, slip 0.05 %
    expected = -0.3 - 0.0203 - 0.002 - 0.00515
    assert rs._net(pos, 103.0, 1.0, 1.0) == pytest.approx(expected)


def test_planned_loss_is_respected(data):
    trades = run(data, TrendRules("1H", 20, 2.0, "keine")).trades
    stops = [t["r"] for t in trades if t["why"] == "stop"]
    assert stops and statistics.median(stops) == pytest.approx(-1, abs=0.15)


def test_account_mode_keeps_the_reserve(data):
    res = run(
        data, TrendRules("1H", 20, 2.0, "keine"),
        capital=50.0, instruments=SYNTHETIC_INSTRUMENTS,
    )  # fmt: skip
    assert res.trades
    assert res.wallet == pytest.approx(50 + sum(t["net"] for t in res.trades))
    assert res.wallet > rules.RESERVE_EUR - 1
    low = run(
        data, TrendRules("1H", 20, 2.0, "keine"),
        capital=31.0, instruments=SYNTHETIC_INSTRUMENTS,
    )  # fmt: skip
    assert low.skipped["reserve"] > 0


def test_grid_and_selection_rule():
    assert len(rs.GRID) == len(set(rs.GRID)) == 24
    assert all(len(rs.neighbours(tr)) == 6 for tr in rs.GRID)
    good = {"mittel_r": 0.1, "t": 1.0}
    scores = {tr: (good, good) for tr in rs.GRID}
    lone = rs.GRID[0]
    scores[lone] = ({"mittel_r": 0.5, "t": 3.0}, {"mittel_r": 0.5, "t": 3.0})
    for n in rs.neighbours(lone)[1:]:
        scores[n] = ({"mittel_r": -0.1, "t": -2.0}, good)
    assert rs.choose(scores) not in (None, lone)  # an isolated peak loses
    bad = {"mittel_r": -0.1, "t": -1.0}
    assert rs.choose({tr: (good, bad) for tr in rs.GRID}) is None


def test_bootstrap_interval():
    trades = [{"t": m * 31 * 24 * HOUR, "r": r} for m in range(20) for r in (1.0, -0.5)]
    assert rs.interval90(trades) == [0.25, 0.25]


@pytest.mark.parametrize("d,opened,fill", [(1, 90.0, 90.0), (-1, 110.0, 110.0)])
def test_gap_beyond_stop_fills_at_the_open(d, opened, fill):
    row = (HOUR, opened, opened + 1, opened - 1, opened, 1.0)
    market = rs.Market({"X": [(0, *(100.0,) * 4, 1.0), row]}, HOUR)
    pos = dict(
        symbol="X", d=d, t=0, stop=100.0 - 3 * d, target=100.0 + 20 * d, funding=0
    )
    assert rs._walk(pos, market, 0, 0, 2 * HOUR) == (fill, HOUR, "stop")
