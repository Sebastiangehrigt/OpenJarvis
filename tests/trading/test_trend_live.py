"""Trend rules in the live path, and live path versus research backtest."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from openjarvis.trading import research as rs
from openjarvis.trading import rules
from openjarvis.trading.backtest import SYNTHETIC_INSTRUMENTS, synthetic
from openjarvis.trading.bitget import INTERVALS
from openjarvis.trading.indicators import resample
from openjarvis.trading.models import ExchangeError, Funding, Quote
from openjarvis.trading.paper import PaperExchange
from openjarvis.trading.store import Store
from openjarvis.trading.supervisor import Supervisor
from openjarvis.trading.trend import FILTERS, TrendRules

M15 = 900_000


class Replay:
    """Serves recorded bars exactly as they were known at ``now``."""

    def __init__(self, data):
        self.bars = {
            i: {s: resample(r, step, M15) for s, r in data.items()}
            for i, step in INTERVALS.items()
            if step > M15
        }
        self.bars["15m"] = data
        self.now, self.price = 0, {}

    def now_ms(self):
        return self.now

    def candles(self, symbol, interval, limit=100):
        rows, step = self.bars[interval][symbol], INTERVALS[interval]
        end = (self.now - rows[0][0]) // step
        return rows[max(0, end - limit + 1) : end]

    def quote(self, symbol):
        price = D(str(self.price[symbol]))
        return Quote(price, price, self.now)

    def eur_usdt(self):
        return D("1.07")

    def funding(self, symbol):
        step = rs.FUNDING_STEP
        return Funding(0.0, (self.now // step + 1) * step)

    def instrument(self, symbol):
        return SYNTHETIC_INSTRUMENTS[symbol]


@pytest.mark.parametrize("filt", FILTERS)
def test_live_path_matches_backtest(tmp_path, filt):
    """Same data, two implementations: entries and exits must agree."""
    five = synthetic(36_000, seed=21, vol=0.002)
    data = {s: resample(r, M15, rules.STEP) for s, r in five.items()}
    tr = TrendRules("1H", 20, 2.0, filt)
    start, end = data["BTCUSDT"][5_000][0], data["BTCUSDT"][-1][0]
    expected = rs.simulate(
        rs.Market(data, M15), tr, start, end,
        capital=50.0, instruments=SYNTHETIC_INSTRUMENTS,
    ).trades  # fmt: skip

    market = Replay(data)
    ex = PaperExchange(market, balance="53.5")
    store = Store(tmp_path, 50.0)
    store.db.execute("PRAGMA synchronous=OFF")
    sup = Supervisor(ex, store, trend_rules=tr, sleep=lambda _: None)
    store.put("last_bar", start - 2 * tr.step)
    for k in range(5_000, len(data["BTCUSDT"]) - 1):
        opened = data["BTCUSDT"][k][0]
        d = (store.get("position") or {}).get("direction", 1)
        path = [(1, 5_000), *(((3, 300_000), (2, 600_000)) if d == 1 else ())]
        path += [] if d == 1 else [(2, 300_000), (3, 600_000)]
        for column, offset in path:
            if column != 1 and not store.get("position"):
                continue
            market.now = opened + offset
            market.price = {s: rows[k][column] for s, rows in data.items()}
            if column == 1 and opened % tr.step and not store.get("position"):
                continue
            ex.s["seen"] = market.now  # prices are replayed here, not caught up
            sup.tick()
    assert not store.events(5, "ALARM")
    actual = [
        (t["symbol"], t["direction"], int(t["entry_oid"].split("-")[2]) + tr.step)
        for t in store.trades()
    ]
    # The backtest closes its last trade at the end of the data; live does not.
    wanted = [(t["symbol"], t["d"], t["t"]) for t in expected]
    assert len(actual) >= 8
    assert actual == wanted[: len(actual)]
    assert len(wanted) - len(actual) <= 1
    closed = [t["closed"] // tr.step for t in store.trades()]
    assert closed == [t["exit_t"] // tr.step for t in expected[: len(closed)]]
    store.close()


def test_names_round_trip():
    for tr in rs.GRID:
        assert TrendRules.from_name(tr.name) == tr
    for bad in ("5m/N20/2ATR/trend", "4H/N20/2ATR/x", "live"):
        with pytest.raises(ValueError):
            TrendRules.from_name(bad)


@pytest.fixture
def trend(rig):
    from openjarvis.trading.supervisor import Supervisor

    def build():
        rules_ = TrendRules("1H", 20, 2.0, "trend")
        rig.sup = Supervisor(
            rig.ex, rig.store, trend_rules=rules_, sleep=lambda _: None
        )
        return rig

    rig.rebuild = build
    return build()


def test_trend_position_has_no_time_limit(trend):
    assert trend.tick() == "freigegeben"
    pos = trend.store.get("position")
    assert pos["strategy"] == "1H/N20/2ATR/trend" and pos["verified"]
    trend.market.now += 3 * 3_600_000
    trend.ex.s["seen"] = trend.market.now
    trend.market.candles = lambda *a: rising(trend, *a)
    trend.tick()
    assert trend.store.get("position")


def rising(rig, symbol, interval, limit=100):
    step = INTERVALS[interval]
    last = rig.market.now // step * step - step
    return [(last - i * step, *(100.0 - i * 0.1,) * 4, 1.0) for i in range(98, -1, -1)]


def falling(rig, symbol, interval, limit=100):
    rows = rising(rig, symbol, interval)
    return rows[:-2] + [
        (rows[-2][0], *(80.0,) * 4, 1.0),
        (rows[-1][0], *(99.9,) * 4, 1.0),
    ]


def test_missed_channel_exit_is_caught_after_downtime(trend):
    """The exit bar is not the last one; it was missed while we were down."""
    trend.tick()
    trend.market.now += 5 * 3_600_000
    trend.ex.s["seen"] = trend.market.now  # skip price catch-up in this test
    trend.restart()
    trend.rebuild()
    trend.market.candles = lambda *a: falling(trend, *a)
    trend.tick()
    assert trend.store.trades() and trend.ex.s["pos"] is None


def test_channel_exit_failure_is_retried(trend):
    trend.tick()
    trend.market.now += 5 * 3_600_000
    trend.ex.s["seen"] = trend.market.now
    good = trend.market.candles

    def down(*a):
        raise ExchangeError("x")

    trend.market.candles = down
    with pytest.raises(ExchangeError):
        trend.tick()
    assert trend.ex.s["pos"]
    trend.market.candles = good
    trend.market.candles = lambda *a: falling(trend, *a)
    trend.tick()
    assert trend.ex.s["pos"] is None


def test_paper_replays_stop_after_downtime(trend):
    trend.tick()
    trend.market.now += 3 * 3_600_000

    def crash(symbol, interval, limit=100):
        rows = rising(trend, symbol, interval)
        t = rows[-10][0]
        rows[-10] = (t, 100.0, 100.0, 50.0, 100.0, 1.0)
        return rows

    trend.market.candles = crash
    trend.tick()  # the current quote is fine again, the stop was hit meanwhile
    assert trend.ex.s["pos"] is None and trend.store.trades()[0]["net_eur"] < 0


def test_paper_charges_funding(trend):
    trend.tick()
    before = D(trend.ex.s["pos"]["funding"])
    trend.ex.s["pos"]["funding_ts"] = trend.market.now + 1_000
    trend.ex.s["pos"]["funding_rate"] = 0.001
    trend.market.now += 60_000
    trend.ex.positions()
    pos = trend.ex.s["pos"]
    assert before == 0
    assert float(pos["funding"]) == pytest.approx(
        -0.001 * float(pos["qty"]) * float(pos["avg"]), 0.01
    )


def test_capital_account_keeps_reserve(tmp_path):
    from openjarvis.cli.trading_cmd import Account

    account = Account("paper")
    account.capital = 50.0
    assert account.directory.name == "paper-50"
    store = account.store()
    assert store.get("wallet_eur") == 50
    store.close()
