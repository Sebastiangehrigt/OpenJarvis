"""Resumable download of public Bitget candles for research.

One compressed file per market and month, so an interrupted run continues
where it stopped. Bars missing at the exchange are filled as flat, zero-volume
bars and counted; they can never create a breakout.
"""

from __future__ import annotations

import csv
import gzip
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from openjarvis.trading.bitget import CATEGORY, INTERVALS, BitgetPublic, check_rows
from openjarvis.trading.models import ExchangeError
from openjarvis.trading.rules import Row

MAX_PER_SECOND = 15  # Bitget allows 20 per second and address


class _Pace:
    def __init__(self, per_second: float) -> None:
        self.gap, self.next, self.lock = 1 / per_second, 0.0, threading.Lock()

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            at = max(now, self.next)
            self.next = at + self.gap
        time.sleep(at - now)


def ms(year: int, month: int = 1) -> int:
    return int(datetime(year, month, 1, tzinfo=UTC).timestamp() * 1000)


def months(start: int, end: int) -> Iterator[tuple[int, int, str]]:
    day = datetime.fromtimestamp(start / 1000, UTC)
    year, month = day.year, day.month
    while ms(year, month) < end:
        following = (year + month // 12, month % 12 + 1)
        yield ms(year, month), ms(*following), f"{year}-{month:02d}"
        year, month = following


def download(
    directory: Path, symbols: tuple[str, ...], interval: str, start: int, end: int
) -> None:
    """Fetch every missing *complete* month in [start, end)."""
    market, pace = BitgetPublic(), _Pace(MAX_PER_SECOND)
    step = INTERVALS[interval]
    now = market.now_ms()
    directory.mkdir(parents=True, exist_ok=True)

    def page(job: tuple[str, int, int]) -> list:
        symbol, low, high = job
        for attempt in range(6):
            pace.wait()
            try:
                return market._public(
                    "history-candles",
                    category=CATEGORY,
                    symbol=symbol,
                    interval=interval,
                    startTime=low,
                    endTime=high,
                    limit=100,
                )
            except ExchangeError:
                time.sleep(2**attempt)
        raise ExchangeError(f"Historie {symbol} nicht ladbar")

    with ThreadPoolExecutor(8) as pool:
        for a, b, name in months(start, end):
            for symbol in symbols:
                path = directory / f"{symbol}-{interval}-{name}.csv.gz"
                if path.exists() or b > now:
                    continue
                jobs = [
                    (symbol, t, min(t + 100 * step, b)) for t in range(a, b, 100 * step)
                ]
                rows = {
                    int(r[0]): r[:6]
                    for chunk in pool.map(page, jobs)
                    for r in chunk or []
                    if a <= int(r[0]) < b
                }
                tmp = path.with_suffix(".tmp")
                with gzip.open(tmp, "wt", newline="") as f:
                    csv.writer(f).writerows(rows[t] for t in sorted(rows))
                tmp.replace(path)


def load(
    directory: Path, symbols: tuple[str, ...], interval: str, start: int, end: int
) -> tuple[dict[str, list[Row]], dict[str, int]]:
    """Return gapless series on one common time axis and the filled bars."""
    step, out, filled = INTERVALS[interval], {}, {}
    for symbol in symbols:
        raw: list[Row] = []
        for _, _, name in months(start, end):
            with gzip.open(directory / f"{symbol}-{interval}-{name}.csv.gz", "rt") as f:
                raw += [(int(r[0]), *map(float, r[1:6])) for r in csv.reader(f)]
        rows: list[Row] = []
        filled[symbol] = 0
        for row in raw:
            while rows and row[0] > rows[-1][0] + step:
                last = rows[-1]
                rows.append((last[0] + step, *(last[4],) * 4, 0.0))
                filled[symbol] += 1
            rows.append(row)
        check_rows(rows, step)
        out[symbol] = rows
    first = max(r[0][0] for r in out.values())
    last_ts = min(r[-1][0] for r in out.values())
    return {
        s: [r for r in rows if first <= r[0] <= last_ts] for s, rows in out.items()
    }, filled
