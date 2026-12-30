"""Regression tests for research-period boundaries and marked equity."""

from __future__ import annotations

import math

from openjarvis.trading import research as rs
from openjarvis.trading import rules
from openjarvis.trading.analysis import WINDOW
from openjarvis.trading.trend import TrendRules

HOUR = 3_600_000
BASE = HOUR // 4
ENTRY = (WINDOW + 1) * HOUR


class OneEntry(TrendRules):
    """One deterministic signal, without any dependence on prices after entry."""

    def select(self, markets):
        if markets["X"][-1][0] == ENTRY - HOUR:
            return ("X", 1)
        return None

    def stop_pct(self, rows):
        return 0.02

    def exit_signal(self, direction, rows):
        return False


def run(extra, end):
    rows = [
        (t, 100.0, 100.0, 100.0, 100.0, 1.0)
        for t in range(0, ENTRY, BASE)
    ]
    rows += [(ENTRY + i * BASE, *bar, 1.0) for i, bar in enumerate(extra)]
    return rs.simulate(
        rs.Market({"X": rows}, BASE),
        OneEntry("1H", 20, 2.0, "keine"),
        0,
        end,
        fx=1.0,
    )


FLAT = (100.0, 100.0, 100.0, 100.0)
UP = (100.0, 101.0, 100.0, 101.0)
DOWN = (100.0, 100.0, 99.0, 99.0)
RECOVER = (99.0, 100.0, 99.0, 100.0)
GAP_UP = (200.0, 200.0, 200.0, 200.0)
GAP_DOWN = (10.0, 10.0, 10.0, 10.0)


def test_period_boundary_uses_last_close_not_future_open():
    prefix = [FLAT, FLAT, FLAT, UP]
    end = ENTRY + HOUR
    one = run(prefix + [GAP_UP] * 4, end)
    two = run(prefix + [GAP_DOWN] * 4, end)
    assert one.trades == two.trades
    assert len(one.trades) == 1
    trade = one.trades[0]
    assert trade["exit_t"] == end
    assert trade["why"] == "zeitraumende"
    assert math.isclose(trade["gross_pct"], 0.01)
    assert math.isclose(one.wallet, trade["net"])
    assert math.isclose(one.max_drawdown, two.max_drawdown)


def test_data_exhaustion_accounts_for_position_in_partial_signal_bar():
    out = run([FLAT, UP], ENTRY + HOUR)
    assert len(out.trades) == 1
    trade = out.trades[0]
    assert trade["exit_t"] == ENTRY + 2 * BASE
    assert trade["why"] == "datenende"
    assert math.isclose(trade["gross_pct"], 0.01)
    assert math.isclose(out.wallet, trade["net"])


def test_partial_period_never_reads_beyond_boundary():
    end = ENTRY + 2 * BASE
    out = run([FLAT, UP] + [GAP_DOWN] * 6, end)
    assert len(out.trades) == 1
    trade = out.trades[0]
    assert trade["exit_t"] == end
    assert trade["why"] == "zeitraumende"
    assert math.isclose(trade["gross_pct"], 0.01)


def test_stop_in_trailing_partial_signal_bar_is_booked():
    stop = (100.0, 100.0, 97.0, 97.0)
    out = run([FLAT, stop], ENTRY + HOUR)
    assert len(out.trades) == 1
    trade = out.trades[0]
    assert trade["why"] == "stop"
    assert trade["exit_t"] == ENTRY + BASE
    assert math.isclose(trade["gross_pct"], -0.02)
    assert math.isclose(out.wallet, trade["net"])
    assert out.max_drawdown >= -trade["net"]


def test_drawdown_includes_mark_between_signal_bar_closes():
    quiet = run([FLAT] * 8, ENTRY + HOUR)
    dip = run([DOWN, RECOVER] + [FLAT] * 6, ENTRY + HOUR)
    # Both close flat; only intermediate equity was exposed to a 1% dip.
    assert quiet.trades == dip.trades
    qty = rules.RISK_EUR / (100.0 * (0.02 + 2 * rules.COST))
    expected = qty * (1.0 + 199.0 * rules.COST)
    assert math.isclose(dip.max_drawdown, expected)
    assert dip.max_drawdown > quiet.max_drawdown
