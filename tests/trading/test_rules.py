"""The ported rules must behave exactly like the original file."""

from __future__ import annotations

import importlib.util
import random
from decimal import Decimal
from pathlib import Path

import pytest

from openjarvis.trading import backtest, rules
from openjarvis.trading import indicators as ind
from openjarvis.trading.analysis import Veto, build_plan

spec = importlib.util.spec_from_file_location(
    "original", Path(__file__).parent / "fixtures" / "Jarvis_Bitget.py"
)
original = importlib.util.module_from_spec(spec)
spec.loader.exec_module(original)


def test_original_self_test_still_passes():
    original.test()


def test_constants_match():
    for name in ("STEP", "PAIRS", "COST"):
        assert getattr(original, name) == getattr(rules, name)
    assert original.initial()["wallet"] == rules.BUDGET_EUR


def test_signals_match_original():
    data = backtest.synthetic(3000)
    hits = 0
    for i in range(21, 3000):
        window = {s: r[i - 21 : i + 1] for s, r in data.items()}
        for rows in window.values():
            assert rules.breakout(rows) == original.signal([r[:5] for r in rows])
        choices = [
            (abs(r[-1][4] / r[-2][4] - 1), k, original.signal([x[:5] for x in r]))
            for k, r in window.items()
            if original.signal([x[:5] for x in r])
        ]
        expected = max(choices)[1:] if choices else None
        assert rules.select(window) == expected
        hits += expected is not None
    assert hits > 100


@pytest.mark.parametrize("wallet", [0.5, 2.5, 4, 5.5, 12, 20, 50])
def test_size_matches_original(wallet):
    s = {**original.initial(), "wallet": wallet}
    original.enter(s, "BTCUSDT", 1, (0, 100, 100, 100, 100))
    assert rules.notional_eur(wallet) == (s["pos"][3] if s["pos"] else 0)


def test_exits_match_original():
    rng = random.Random(3)
    kinds = set()
    for _ in range(400):
        d = rng.choice((1, -1))
        price, rows = 100.0, []
        for i in range(1, 16):
            o = price * (1 + rng.gauss(0, 0.002))
            c = o * (1 + rng.gauss(0, 0.005))
            h, low = max(o, c) * 1.001, min(o, c) * 0.999
            rows.append((i * rules.STEP, o, h, low, c, 1.0))
            price = c
        s = original.initial()
        original.enter(s, "BTCUSDT", d, (0, 100, 100, 100, 100.0))
        n = s["pos"][3]
        original.monitor(s, [r[:5] for r in rows])
        stop, target = rules.stop_target(100.0, d)
        pos = {"d": d, "stop": stop, "target": target, "bar": 0}
        fill = next(x for r in rows if (x := backtest._exit(pos, r)) is not None)
        gross = n * d * (fill / 100 - 1)
        wallet = 20 - n * rules.COST + gross - n * rules.COST * fill / 100
        assert wallet == pytest.approx(s["wallet"])
        kinds.add("stop" if fill == stop else "target" if fill == target else "x")
    assert kinds == {"stop", "target", "x"}


def test_plan_never_exceeds_limits():
    """Fuzz: planned loss, margin, rounding and protective side always hold."""
    rng = random.Random(7)
    accepted = 0
    for _ in range(3000):
        symbol = rng.choice(rules.PAIRS)
        inst = backtest.SYNTHETIC_INSTRUMENTS[symbol]
        close = {"BTCUSDT": 9e4, "ETHUSDT": 9e2, "SOLUSDT": 1e2}[symbol]
        close *= rng.uniform(0.5, 1.5)
        d, wallet = rng.choice((1, -1)), rng.uniform(2, 60)
        fx = Decimal(str(round(rng.uniform(0.9, 1.4), 4)))
        try:
            p = build_plan(
                symbol, d, close, 0, wallet=wallet, fee=0.0006, fx=fx, inst=inst
            )
        except Veto:
            continue
        accepted += 1
        loss = p.qty * (
            abs(p.limit - p.stop)
            + p.limit * Decimal("0.0006")
            + p.stop * Decimal("0.001")
        )
        assert loss / fx <= Decimal("0.25")
        assert p.qty * p.limit / fx <= Decimal(str(wallet)) * Decimal("1.0001")
        assert p.qty % inst.qty_step == 0
        assert all(x % inst.tick == 0 for x in (p.limit, p.stop, p.target))
        assert abs(p.stop - Decimal(str(close))) <= Decimal(str(close * 0.01000001))
        assert len(p.client_oid) <= 32
    assert accepted > 300


def test_plan_vetoes():
    inst = backtest.SYNTHETIC_INSTRUMENTS["ETHUSDT"]
    base = dict(wallet=20.0, fee=0.0006, fx=Decimal("1.17"), inst=inst)
    with pytest.raises(Veto, match="Mindestorder"):
        build_plan("ETHUSDT", 1, 4000.0, 0, **base)
    with pytest.raises(Veto, match="Gebühr"):
        build_plan("ETHUSDT", 1, 1500.0, 0, **{**base, "fee": 0.001})
    with pytest.raises(Veto, match="Budget"):
        build_plan("ETHUSDT", 1, 1500.0, 0, **{**base, "wallet": 2.5})


def test_indicators_known_values():
    assert ind.ema([1.0, 2.0, 3.0, 4.0], 3) == 3.0
    assert ind.rsi([float(i) for i in range(20)]) == 100
    assert ind.rsi([5.0] * 20) == 50
    # Wilder's published 14-period example.
    closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42,
              45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28]  # fmt: skip
    assert ind.rsi(closes) == pytest.approx(70.46, abs=0.1)
    assert ind.macd([100.0] * 60) == (0, 0, 0)
    assert ind.macd([100.0 * 1.01**i for i in range(60)])[0] > 0
    flat = [(i, 10.0, 11.0, 9.0, 10.0, 5.0) for i in range(30)]
    assert ind.atr(flat) == 2
    assert ind.volume_ratio(flat[:-1] + [(30, 10.0, 11.0, 9.0, 10.0, 15.0)]) == 3
    peak = [(i, 10.0, 11.0 + (i == 10), 9.0 - (i == 20), 10.0, 5.0) for i in range(30)]
    assert ind.support_resistance(peak, 10.0) == (9.0, 11.0)
    assert 12.0 in ind.pivots(peak)[1] and 8.0 in ind.pivots(peak)[0]


def test_resample_only_complete_bars():
    rows = [(i * 300, 1.0 + i, 5.0 + i, 0.5, 2.0 + i, 1.0) for i in range(2, 11)]
    out = ind.resample(rows, 900, 300)
    assert [r[0] for r in out] == [900, 1800]
    assert out[0] == (900, 4.0, 10.0, 0.5, 7.0, 3.0)


def test_backtest_has_no_lookahead():
    """Changing the future must not change any earlier trade."""
    data = backtest.synthetic(9000, seed=5)
    cut = 7500
    changed = {
        s: rows[:cut]
        + [
            (t, o * 3, h * 3, low * 3, c * 3, v * 9)
            for t, o, h, low, c, v in rows[cut:]
        ]
        for s, rows in data.items()
    }
    for confirm in (False, True):
        kw = dict(confirm=confirm, instruments=backtest.SYNTHETIC_INSTRUMENTS, fx=1.17)
        limit = data["BTCUSDT"][cut][0]
        a, b = (
            [t for t in backtest.run(x, 0, 9000, **kw).trades if t["exit_bar"] < limit]
            for x in (data, changed)
        )
        assert a and a == b


def test_random_walk_loses_costs():
    """Without an edge the backtest must not show a profit before costs."""
    gross = costs = trades = 0.0
    for seed in range(4):
        data = backtest.synthetic(12000, seed=seed)
        r = backtest.run(
            data, 0, 12000, confirm=False,
            instruments=backtest.SYNTHETIC_INSTRUMENTS, fx=1.17,
        )  # fmt: skip
        gross += sum(t["gross"] for t in r.trades)
        costs += sum(t["costs"] for t in r.trades)
        trades += len(r.trades)
    assert trades > 200
    assert abs(gross) < costs and gross - costs < 0


def test_backtest_fills_at_next_open_with_past_data_only():
    """Reversing everything after the fill bar must not undo the decision."""
    data = backtest.synthetic(9000, seed=5)
    kw = dict(confirm=True, instruments=backtest.SYNTHETIC_INSTRUMENTS, fx=1.17)
    trades = backtest.run(data, 0, 9000, **kw).trades
    assert len(trades) > 20
    index = {row[0]: i for i, row in enumerate(data["BTCUSDT"])}
    for trade in trades[::4]:
        i = index[trade["bar"]]
        assert trade["entry"] == data[trade["symbol"]][i + 1][1]
        k = 0.2 if trade["d"] == 1 else 5.0
        changed = {
            s: rows[: i + 2]
            + [(t, *(x * k for x in prices), v) for t, *prices, v in rows[i + 2 :]]
            for s, rows in data.items()
        }
        again = backtest.run(changed, i, min(i + 60, 9000), **kw)
        assert again.trades[0]["bar"] == trade["bar"]
