"""Scripted market plus a paper exchange with fault injection."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from openjarvis.trading.backtest import SYNTHETIC_INSTRUMENTS
from openjarvis.trading.bitget import INTERVALS
from openjarvis.trading.models import ExchangeError, Funding, Quote
from openjarvis.trading.paper import PaperExchange
from openjarvis.trading.rules import PAIRS, STEP
from openjarvis.trading.store import Store
from openjarvis.trading.supervisor import Supervisor

T0 = 1_800_000_000_000 // 14_400_000 * 14_400_000


class Market:
    """A steady uptrend whose last SOL bar breaks out upwards."""

    def __init__(self) -> None:
        self.now = T0 + 5_000
        self.price = {"BTCUSDT": D(90000), "ETHUSDT": D(1500), "SOLUSDT": D(100)}
        self.half_spread = D("0.0001")
        self.rate = Funding(0.0001, T0 + 10 * 3_600_000)
        self.fx = D("1.17")
        self.breakout = "SOLUSDT"

    def now_ms(self):
        return self.now

    def candles(self, symbol, interval, limit=100):
        step = INTERVALS[interval]
        last = self.now // step * step - step
        base = float(self.price[symbol])
        rows = []
        for i in range(limit - 1, -1, -1):
            wave = 0.0008 * (1 if i % 2 else -1)
            if step == STEP and symbol != self.breakout:
                c = base * (1 + wave)
            else:
                c = base * (1 - 0.0005 * i - 0.003 * (i > 0) + (wave if i else 0))
            o, spread = c, c * 0.0002
            volume = 30.0 if i == 0 else 10.0
            rows.append((last - i * step, o, c + spread, c - spread, c, volume))
        return rows

    def quote(self, symbol):
        p = self.price[symbol]
        return Quote(p * (1 - self.half_spread), p * (1 + self.half_spread), self.now)

    def eur_usdt(self):
        return self.fx

    def funding(self, symbol):
        return self.rate

    def instrument(self, symbol):
        return SYNTHETIC_INSTRUMENTS[symbol]


class FaultyExchange(PaperExchange):
    """``faults[method]`` is a list consumed one entry per call.

    ``lost``: the request never arrives. ``late``: it is executed, but the
    answer is lost. ``None``: works normally.
    """

    def __init__(self, market, path=None):
        super().__init__(market, path)
        self.faults: dict[str, list] = {}
        self.calls: list[str] = []

    def __getattribute__(self, name):
        value = super().__getattribute__(name)
        wrapped = {
            "place_entry", "place_close", "order", "positions", "protections",
            "open_orders", "account", "closed_positions", "cancel",
        }  # fmt: skip
        if name not in wrapped:
            return value

        def call(*args):
            self.calls.append(name)
            queue = self.faults.get(name) or []
            fault = queue.pop(0) if queue else None
            if fault == "lost":
                raise ExchangeError("timeout")
            result = value(*args)
            if fault == "late":
                raise ExchangeError("timeout")
            return result

        return call


class Rig:
    def __init__(self, path):
        self.path = path
        self.market = Market()
        self.ex = FaultyExchange(self.market, path / "paper.json")
        self.start()

    def start(self):
        self.store = Store(self.path)
        self.sup = Supervisor(self.ex, self.store, sleep=lambda _: None)

    def restart(self):
        """New process: only what is on disk survives on our side."""
        self.store.close()
        self.start()

    def move(self, percent, ms=30_000):
        self.market.price["SOLUSDT"] = D(100) * (1 + D(str(percent)) / 100)
        self.market.now += ms

    def tick(self):
        return self.sup.tick()

    def entries(self):
        return self.ex.calls.count("place_entry")

    def alarms(self):
        return [e["data"].get("reason") for e in self.store.events(50, "ALARM")]


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.store.close()


assert set(SYNTHETIC_INSTRUMENTS) == set(PAIRS)
