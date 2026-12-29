"""Bar-by-bar backtest using the live rules, filters, sizing and rounding.

Decisions at the close of bar *i* see rows up to *i* only; the fill happens at
the open of bar *i+1*. If stop and target lie in the same bar, the stop counts.
Parameters are fixed, nothing is fitted; the last 30 % is reported separately.
"""

from __future__ import annotations

import bisect
import csv
import gzip
import random
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from openjarvis.trading import rules
from openjarvis.trading.analysis import (
    TREND_INTERVALS,
    WINDOW,
    TechnicalAgent,
    TrendAgent,
    Veto,
    build_plan,
)
from openjarvis.trading.bitget import CATEGORY, BitgetPublic, check_rows
from openjarvis.trading.indicators import resample
from openjarvis.trading.models import ExchangeError, Instrument
from openjarvis.trading.rules import Row

FEE = 0.0006
FUNDING_STEP = 8 * 3_600_000
FUNDING_RATE = 0.0001  # always charged against the position
WARMUP = WINDOW * 48 + 48  # 100 closed 4h bars


def D(x: float | str) -> Decimal:
    return Decimal(str(x))


# Only for synthetic data; real runs use the live contract data.
SYNTHETIC_INSTRUMENTS = {
    "BTCUSDT": Instrument("BTCUSDT", D("0.1"), D("0.0001"), D("0.0001"), D(5)),
    "ETHUSDT": Instrument("ETHUSDT", D("0.01"), D("0.01"), D("0.01"), D(5)),
    "SOLUSDT": Instrument("SOLUSDT", D("0.001"), D("0.1"), D("0.1"), D(5)),
}


@dataclass
class Result:
    trades: list[dict] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    signals: int = 0
    wallet: float = rules.BUDGET_EUR
    max_drawdown: float = 0.0
    halted: bool = False

    def summary(self) -> dict:
        nets = [t["net"] for t in self.trades]
        wins, losses = [n for n in nets if n > 0], [n for n in nets if n <= 0]
        return {
            "trades": len(nets),
            "net_eur": round(sum(nets), 2),
            "return_pct": round(100 * sum(nets) / rules.BUDGET_EUR, 1),
            "max_drawdown_pct": round(100 * self.max_drawdown, 1),
            "win_rate_pct": round(100 * len(wins) / len(nets), 1) if nets else None,
            "profit_factor": round(sum(wins) / -sum(losses), 2)
            if sum(losses)
            else None,
            "gross_eur": round(sum(t["gross"] for t in self.trades), 2),
            "costs_eur": round(sum(t["costs"] for t in self.trades), 2),
            "signals": self.signals,
            "skipped": dict(self.skipped),
            "halted": self.halted,
        }


def run(
    data: dict[str, list[Row]],
    start: int,
    end: int,
    *,
    confirm: bool,
    instruments: dict[str, Instrument],
    fx: float,
    cost: float = rules.COST,
) -> Result:
    """Backtest bars ``start`` to ``end`` (indexes) with a fresh 20 EUR budget."""
    times = [r[0] for r in data[rules.PAIRS[0]]]
    if any([r[0] for r in data[s]] != times for s in rules.PAIRS):
        raise ValueError("Zeitachsen der Märkte sind nicht identisch")
    higher = {
        s: {
            k: resample(data[s], step, rules.STEP)
            for k, step in TREND_INTERVALS.items()
        }
        for s in rules.PAIRS
    }
    closes_at = {
        s: {k: [r[0] + TREND_INTERVALS[k] for r in rows] for k, rows in v.items()}
        for s, v in higher.items()
    }
    technical, trend = TechnicalAgent(), TrendAgent()
    res, peak, pos = Result(), rules.BUDGET_EUR, None

    for i in range(max(start, WARMUP), end - 1):
        if pos:
            row = data[pos["symbol"]][i]
            exit_price = _exit(pos, row)
            if row[0] % FUNDING_STEP == 0 and row[0] > pos["bar"]:
                pos["funding"] += pos["value"] * FUNDING_RATE
            mark = exit_price or row[4]
            gross = pos["qty"] * pos["d"] * (mark - pos["entry"]) / fx
            costs = cost * (pos["value"] + pos["qty"] * mark / fx) + pos["funding"]
            equity = res.wallet + gross - costs
            peak = max(peak, equity)
            res.max_drawdown = max(res.max_drawdown, 1 - equity / peak)
            if exit_price is None:
                continue
            res.wallet = equity
            res.trades.append(
                {
                    "symbol": pos["symbol"],
                    "d": pos["d"],
                    "bar": pos["bar"],
                    "exit_bar": row[0],
                    "entry": pos["entry"],
                    "exit": exit_price,
                    "gross": gross,
                    "costs": costs,
                    "net": gross - costs,
                }
            )
            pos = None
            if res.wallet <= rules.HALT_EUR:
                res.halted = True
                break
            continue  # as in the original, the exit bar is not scanned

        candidate = rules.select(
            {s: data[s][i - rules.LOOKBACK : i + 1] for s in rules.PAIRS}
        )
        if candidate is None:
            continue
        res.signals += 1
        symbol, d = candidate
        rows = data[symbol][i - WINDOW + 1 : i + 1]
        if confirm:
            now = times[i] + rules.STEP
            view = {}
            for k in TREND_INTERVALS:
                stop = bisect.bisect_right(closes_at[symbol][k], now)
                view[k] = higher[symbol][k][max(0, stop - WINDOW) : stop]
            if not technical.assess(d, rows, view["1H"]).ok:
                res.skipped["technik"] += 1
                continue
            if not trend.assess(d, view).ok:
                res.skipped["trend"] += 1
                continue
        try:
            plan = build_plan(
                symbol,
                d,
                rows[-1][4],
                times[i],
                wallet=res.wallet,
                fee=FEE,
                fx=D(fx),
                inst=instruments[symbol],
            )
        except Veto as veto:
            res.skipped[f"risiko {symbol}: {str(veto).split(' (')[0]}"] += 1
            continue
        entry = data[symbol][i + 1][1]
        if (entry - float(plan.limit)) * d > 0:
            res.skipped["slippage"] += 1
            continue
        qty = float(plan.qty)
        pos = {
            "symbol": symbol,
            "d": d,
            "bar": times[i],
            "entry": entry,
            "qty": qty,
            "value": qty * entry / fx,
            "stop": float(plan.stop),
            "target": float(plan.target),
            "funding": 0.0,
        }
    return res


def _exit(pos: dict, row: Row) -> float | None:
    t, o, h, low, c, _ = row
    d = pos["d"]
    if d * ((low if d == 1 else h) - pos["stop"]) <= 0:
        return min(o, pos["stop"]) if d == 1 else max(o, pos["stop"])
    if d * ((h if d == 1 else low) - pos["target"]) >= 0:
        return pos["target"]
    if t - pos["bar"] >= rules.MAX_BARS * rules.STEP:
        return c
    return None


def report(
    data: dict[str, list[Row]], instruments: dict[str, Instrument], fx: float
) -> dict:
    """Both variants, development and held-out period, plus doubled costs."""
    n = len(data[rules.PAIRS[0]])
    split = WARMUP + int((n - WARMUP) * 0.7)
    gap = 2 * (rules.MAX_BARS + 1)
    periods = {"entwicklung": (WARMUP, split), "pruefung": (split + gap, n)}
    out: dict = {}
    for variant, confirm in (("original", False), ("mit_agenten", True)):
        for period, (a, b) in periods.items():
            for label, cost in (("", rules.COST), ("_doppelte_kosten", 2 * rules.COST)):
                result = run(
                    data,
                    a,
                    b,
                    confirm=confirm,
                    instruments=instruments,
                    fx=fx,
                    cost=cost,
                )
                out[f"{variant}/{period}{label}"] = result.summary()
    times = [r[0] for r in data[rules.PAIRS[0]]]
    out["zeitraum"] = {k: [times[a], times[b - 1]] for k, (a, b) in periods.items()}
    return out


# -- data ---------------------------------------------------------------------
def download(
    market: BitgetPublic, days: int, sleep: Callable[[float], None] = time.sleep
) -> dict[str, list[Row]]:
    """Public 5m history. Five workers with a pause stay below 20 requests/s."""
    end = market.now_ms() // rules.STEP * rules.STEP
    begin = end - days * 86_400_000
    page = 100 * rules.STEP

    def fetch(job: tuple[str, int]) -> list[Row]:
        symbol, low = job
        for attempt in range(5):
            sleep(0.3)
            try:
                rows = market._public(
                    "history-candles",
                    category=CATEGORY,
                    symbol=symbol,
                    interval="5m",
                    startTime=low,
                    endTime=min(low + page, end),
                    limit=100,
                )
                return [(int(r[0]), *map(float, r[1:6])) for r in rows]
            except ExchangeError:
                sleep(2**attempt)
        raise ExchangeError(f"Historie für {symbol} unvollständig")

    out = {}
    with ThreadPoolExecutor(5) as pool:
        for symbol in rules.PAIRS:
            jobs = [(symbol, low) for low in range(begin, end, page)]
            rows = {
                r[0]: r
                for chunk in pool.map(fetch, jobs)
                for r in chunk
                if begin <= r[0] < end
            }
            out[symbol] = [rows[t] for t in sorted(rows)]
            check_rows(out[symbol], rules.STEP)
    first = max(s[0][0] for s in out.values())
    last = min(s[-1][0] for s in out.values())
    return {k: [r for r in v if first <= r[0] <= last] for k, v in out.items()}


def save(data: dict[str, list[Row]], directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for symbol, rows in data.items():
        with gzip.open(directory / f"{symbol}-5m.csv.gz", "wt", newline="") as f:
            csv.writer(f).writerows(rows)


def load(directory: Path) -> dict[str, list[Row]]:
    out = {}
    for symbol in rules.PAIRS:
        with gzip.open(directory / f"{symbol}-5m.csv.gz", "rt", newline="") as f:
            out[symbol] = [(int(r[0]), *map(float, r[1:6])) for r in csv.reader(f)]
        check_rows(out[symbol], rules.STEP)
    return out


def synthetic(bars: int, seed: int = 1, vol: float = 0.0015) -> dict[str, list[Row]]:
    """Driftless random walk: no strategy can have a true edge on it."""
    rng = random.Random(seed)
    out = {}
    for symbol, price in (
        ("BTCUSDT", 90_000.0),
        ("ETHUSDT", 1_500.0),
        ("SOLUSDT", 120.0),
    ):
        rows, c = [], price
        for i in range(bars):
            o = c
            path = [o]
            for _ in range(6):
                path.append(path[-1] * (1 + rng.gauss(0, vol / 6**0.5)))
            c = path[-1]
            volume = rng.lognormvariate(3, 0.5) * (1 + 200 * abs(c / o - 1))
            rows.append(
                (1_700_006_400_000 + i * rules.STEP, o, max(path), min(path), c, volume)
            )
        out[symbol] = rows
    return out
