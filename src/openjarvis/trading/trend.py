"""Trend-following rules: channel breakout, ATR stop, opposite-channel exit.

Shared by the live supervisor and the research backtest. The exchange always
holds a fixed stop and a distant target; the channel exit is a normal
reduce-only close after a bar has closed.
"""

from __future__ import annotations

from dataclasses import dataclass

from openjarvis.trading import indicators as ind
from openjarvis.trading.analysis import Report, TechnicalAgent, TrendAgent
from openjarvis.trading.bitget import INTERVALS
from openjarvis.trading.rules import Row

HIGHER = {"1H": "4H", "4H": "1D"}
FILTERS = ("keine", "trend", "trend+technik")
TARGET_R = 6.0
MAX_SLIP = 0.0015  # allowed adverse move between bar close and fill


@dataclass(frozen=True)
class TrendRules:
    interval: str = "4H"
    entry_n: int = 20
    stop_atr: float = 2.0
    filter: str = "trend"

    @property
    def exit_n(self) -> int:
        return self.entry_n // 2

    @property
    def step(self) -> int:
        return INTERVALS[self.interval]

    @property
    def higher(self) -> str:
        return HIGHER[self.interval]

    @property
    def name(self) -> str:
        return f"{self.interval}/N{self.entry_n}/{self.stop_atr:g}ATR/{self.filter}"

    @classmethod
    def from_name(cls, name: str) -> TrendRules:
        interval, n, stop, filt = name.split("/")
        out = cls(interval, int(n[1:]), float(stop.removesuffix("ATR")), filt)
        if out.name != name or interval not in HIGHER or filt not in FILTERS:
            raise ValueError(f"Unbekannte Strategie {name!r}")
        return out

    def breakout(self, rows: list[Row]) -> int:
        prev, close = rows[-self.entry_n - 1 : -1], rows[-1][4]
        return (close > max(r[2] for r in prev)) - (close < min(r[3] for r in prev))

    def select(self, markets: dict[str, list[Row]]) -> tuple[str, int] | None:
        """One candidate: the largest last-bar move measured in its own ATR."""
        found = []
        for symbol, rows in markets.items():
            if direction := self.breakout(rows):
                move = abs(rows[-1][4] - rows[-2][4]) / (ind.atr(rows) or 1)
                found.append((move, symbol, direction))
        return max(found)[1:] if found else None

    def stop_pct(self, rows: list[Row]) -> float:
        return self.stop_atr * ind.atr(rows) / rows[-1][4]

    def exit_signal(self, direction: int, rows: list[Row]) -> bool:
        prev, close = rows[-self.exit_n - 1 : -1], rows[-1][4]
        if direction == 1:
            return close < min(r[3] for r in prev)
        return close > max(r[2] for r in prev)

    def reports(
        self, direction: int, rows: list[Row], higher: list[Row]
    ) -> list[Report]:
        out = []
        if self.filter != "keine":
            out.append(TrendAgent().assess(direction, {self.higher: higher}))
        if self.filter == "trend+technik":
            stop = self.stop_pct(rows)
            out.append(TechnicalAgent().assess(direction, rows, rows, stop))
        return out
