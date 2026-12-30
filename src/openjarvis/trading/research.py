"""Research backtest for ``TrendRules``; protocol: docs/trading/pruefprotokoll.md.

Two modes. *Signal* mode risks a constant 0.25 EUR per trade without rounding,
so results compare in R (multiples of the planned loss). *Account* mode uses the
live sizing with contract steps, minimum orders, budget and reserve.
"""

from __future__ import annotations

import bisect
import random
import statistics
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from openjarvis.trading import rules
from openjarvis.trading.analysis import WINDOW, Veto, build_plan
from openjarvis.trading.indicators import resample
from openjarvis.trading.models import Instrument
from openjarvis.trading.rules import Row
from openjarvis.trading.trend import MAX_SLIP, TARGET_R, TrendRules

FEE = 0.0006
STOP_SLIP = 0.0005  # on top of COST when a stop fires
FUNDING_STEP = 8 * 3_600_000
FUNDING_RATE = 0.0001


@dataclass
class Market:
    """Price data plus everything that is the same for all variants."""

    base: dict[str, list[Row]]
    step: int
    bars: dict[int, dict[str, list[Row]]] = field(default_factory=dict)

    def at(self, step: int) -> dict[str, list[Row]]:
        if step not in self.bars:
            self.bars[step] = {
                s: resample(rows, step, self.step) for s, rows in self.base.items()
            }
        return self.bars[step]


@dataclass
class Outcome:
    trades: list[dict] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    wallet: float = 0.0
    max_drawdown: float = 0.0  # EUR, marked at completed base-bar closes and fills


def simulate(
    market: Market,
    tr: TrendRules,
    start: int,
    end: int,
    *,
    cost_factor: float = 1.0,
    capital: float | None = None,
    instruments: dict[str, Instrument] | None = None,
    fx: float = 1.07,
    coin: random.Random | None = None,
) -> Outcome:
    """Trade signals closing in [start, end). ``coin`` randomises directions.

    Mark equity at each completed base-bar close and actual simulated fill,
    including an estimate of exit costs. This is not an intrabar tick-level
    drawdown. Liquidate any remaining position at the last available close
    at or before the period boundary, never at the next period's open.
    """
    bars, higher = market.at(tr.step), market.at(_step(tr.higher))
    symbols = tuple(bars)
    origin = market.base[symbols[0]][0][0]
    first = {s: bars[s][0][0] for s in symbols}
    if len(set(first.values())) != 1:
        raise ValueError("Zeitachsen nicht identisch")
    higher_close = {s: [r[0] + _step(tr.higher) for r in higher[s]] for s in symbols}
    out = Outcome(wallet=capital or 0.0)
    peak, pos, blocked = out.wallet, None, -1

    period_end = origin + (end - origin) // market.step * market.step
    data_end = min(rows[-1][0] + market.step for rows in market.base.values())
    cutoff = min(period_end, data_end)
    terminal_reason = "datenende" if data_end < period_end else "zeitraumende"
    last_checked = origin

    def mark(equity: float) -> None:
        nonlocal peak
        peak = max(peak, equity)
        out.max_drawdown = max(out.max_drawdown, peak - equity)

    def settle(result: tuple[float, int, str]) -> None:
        nonlocal pos, blocked
        assert pos is not None
        price, when, why = result
        pos["stopped"] = why == "stop"
        net = _net(pos, price, cost_factor, fx)
        out.wallet += net
        out.trades.append(
            {
                "symbol": pos["symbol"],
                "d": pos["d"],
                "t": pos["t"],
                "exit_t": when,
                "why": why,
                "net": net,
                "r": net / rules.RISK_EUR,
                "gross_pct": pos["d"] * (price / pos["entry"] - 1),
            }
        )
        blocked = when // tr.step * tr.step
        pos = None
        mark(out.wallet)

    def walk_to(until: int) -> tuple[float, int, str] | None:
        nonlocal last_checked
        assert pos is not None

        def mark_close(price: float) -> None:
            assert pos is not None
            mark(out.wallet + _net(pos, price, cost_factor, fx))

        result = _walk(pos, market, origin, last_checked, until, mark_close)
        last_checked = until
        return result

    def terminal_exit() -> tuple[float, int, str]:
        assert pos is not None
        series = market.base[pos["symbol"]]
        last = (cutoff - origin) // market.step - 1
        return series[last][4], cutoff, terminal_reason

    count = min(len(b) for b in bars.values())
    for j in range(WINDOW, count):
        opened = bars[symbols[0]][j][0]
        now = opened + tr.step
        if pos is None and not start <= now < cutoff:
            continue
        if pos:
            result = walk_to(min(now, cutoff))
            if result is None:
                if now >= cutoff:
                    result = terminal_exit()
                else:
                    rows = bars[pos["symbol"]][: j + 1][-tr.exit_n - 1 :]
                    if tr.exit_signal(pos["d"], rows):
                        k = (now - origin) // market.step
                        series = market.base[pos["symbol"]]
                        result = (series[k][1], now, "kanal")
            if result:
                settle(result)
        if pos or opened <= blocked or not start <= now < cutoff:
            continue

        view = {s: bars[s][j - WINDOW + 2 : j + 1] for s in symbols}
        candidate = tr.select(view)
        if candidate is None:
            continue
        symbol, d = candidate
        rows = view[symbol]
        if tr.filter != "keine":
            stop = bisect.bisect_right(higher_close[symbol], now)
            ctx = higher[symbol][max(0, stop - WINDOW + 1) : stop]
            if len(ctx) < 50:
                out.skipped["vorlauf"] += 1
                continue
            failed = [r.agent for r in tr.reports(d, rows, ctx) if not r.ok]
            if failed:
                out.skipped[failed[0]] += 1
                continue
        if coin:
            d = coin.choice((1, -1))
        k = (now - origin) // market.step
        if k >= len(market.base[symbol]):
            break
        entry, close = market.base[symbol][k][1], rows[-1][4]
        if (entry / close - 1) * d > MAX_SLIP:
            out.skipped["slippage"] += 1
            continue
        stop_pct = tr.stop_pct(rows)
        stop_at, target_at = rules.stop_target(close, d, stop_pct, TARGET_R * stop_pct)
        qty = rules.RISK_EUR * fx / (close * (stop_pct + 2 * rules.COST))
        if capital is not None:
            try:
                plan = build_plan(
                    symbol,
                    d,
                    close,
                    now,
                    wallet=out.wallet,
                    fee=FEE,
                    fx=Decimal(str(fx)),
                    inst=instruments[symbol],
                    stop_pct=stop_pct,
                    target_pct=TARGET_R * stop_pct,
                    max_slip=MAX_SLIP,
                )
            except Veto as veto:
                out.skipped[f"{symbol[:3]}: {str(veto).split(' (')[0]}"] += 1
                continue
            qty = float(plan.qty)
            stop_at, target_at = float(plan.stop), float(plan.target)
            margin = qty * entry / fx * (1 / rules.LEVERAGE + 2 * rules.COST)
            if out.wallet - margin < rules.RESERVE_EUR:
                out.skipped["reserve"] += 1
                continue
        pos = {
            "symbol": symbol,
            "d": d,
            "t": now,
            "entry": entry,
            "qty": qty,
            "stop": stop_at,
            "target": target_at,
            "funding": 0,
            "stopped": False,
        }
        last_checked = now
        mark(out.wallet + _net(pos, entry, cost_factor, fx))

    # Resampling drops the last incomplete signal bar. Its complete base bars
    # still belong to the test and can stop or otherwise revalue a position.
    if pos is not None:
        result = walk_to(cutoff)
        settle(result if result is not None else terminal_exit())
    return out


def _step(interval: str) -> int:
    from openjarvis.trading.bitget import INTERVALS

    return INTERVALS[interval]


def _walk(
    pos: dict,
    market: Market,
    origin: int,
    opened: int,
    now: int,
    on_close: Callable[[float], None] | None = None,
) -> tuple[float, int, str] | None:
    """Follow the position through completed base bars, optionally mark equity."""
    d, step = pos["d"], market.step
    series = market.base[pos["symbol"]]
    for k in range((opened - origin) // step, (now - origin) // step):
        t, o, h, low, close, _ = series[k]
        if t % FUNDING_STEP == 0 and t > pos["t"]:
            pos["funding"] += 1
        if d * ((low if d == 1 else h) - pos["stop"]) <= 0:
            price = min(o, pos["stop"]) if d == 1 else max(o, pos["stop"])
            return price, t, "stop"
        if d * ((h if d == 1 else low) - pos["target"]) >= 0:
            return pos["target"], t, "ziel"
        if on_close is not None:
            on_close(close)
    return None


def _net(pos: dict, price: float, factor: float, fx: float) -> float:
    entry_value, exit_value = pos["qty"] * pos["entry"], pos["qty"] * price
    costs = rules.COST * (entry_value + exit_value)
    costs += FUNDING_RATE * pos["funding"] * entry_value
    if pos["stopped"]:
        costs += STOP_SLIP * exit_value
    return (pos["d"] * (exit_value - entry_value) - factor * costs) / fx


# -- statistics -----------------------------------------------------------------
def t_value(values: list[float]) -> float:
    if len(values) < 2 or not (sd := statistics.stdev(values)):
        return 0.0
    return statistics.mean(values) / sd * len(values) ** 0.5


def interval90(trades: list[dict], draws: int = 4000, seed: int = 1) -> list[float]:
    """90 % bootstrap interval of mean R, resampling whole months."""
    groups = defaultdict(list)
    for t in trades:
        groups[datetime.fromtimestamp(t["t"] / 1000, UTC).strftime("%Y-%m")].append(
            t["r"]
        )
    if len(groups) < 3:
        return [float("nan")] * 2
    pool, rng, means = list(groups.values()), random.Random(seed), []
    for _ in range(draws):
        pick = [r for g in rng.choices(pool, k=len(pool)) for r in g]
        means.append(statistics.mean(pick))
    means.sort()
    return [round(means[int(draws * q)], 3) for q in (0.05, 0.95)]


def describe(trades: list[dict]) -> dict:
    r = [t["r"] for t in trades]
    if not r:
        return {"trades": 0}
    wins, losses = sum(x for x in r if x > 0), -sum(x for x in r if x <= 0)
    total = peak = dd = 0.0
    for x in r:
        total += x
        peak = max(peak, total)
        dd = max(dd, peak - total)
    return {
        "trades": len(r),
        "mittel_r": round(statistics.mean(r), 3),
        "t": round(t_value(r), 2),
        "summe_r": round(total, 1),
        "profit_factor": round(wins / losses, 2) if losses else None,
        "trefferquote": round(100 * sum(x > 0 for x in r) / len(r), 1),
        "drawdown_r": round(dd, 1),
    }


def phases(trades: list[dict], reference: list[Row]) -> dict[str, dict]:
    """Group by the BTC move over the 60 days *before* each entry."""
    times = [r[0] for r in reference]
    span = 60 * 86_400_000
    groups = defaultdict(list)
    for t in trades:
        i = bisect.bisect_left(times, t["t"]) - 1
        k = bisect.bisect_left(times, t["t"] - span)
        move = reference[i][4] / reference[k][4] - 1
        name = (
            "aufwaerts" if move > 0.15 else "abwaerts" if move < -0.15 else "seitwaerts"
        )
        groups[name].append(t)
    return {k: describe(v) for k, v in sorted(groups.items())}


# -- protocol -------------------------------------------------------------------
GRID = [
    TrendRules(i, n, s, f)
    for i in ("1H", "4H")
    for n in (20, 55)
    for s in (2.0, 3.0)
    for f in ("keine", "trend", "trend+technik")
]


def neighbours(a: TrendRules) -> list[TrendRules]:
    fields = ("interval", "entry_n", "stop_atr", "filter")
    return [b for b in GRID if sum(getattr(a, x) != getattr(b, x) for x in fields) <= 1]


def choose(scores: dict[TrendRules, tuple[dict, dict]]) -> TrendRules | None:
    """Protocol rules 1-3 applied to (development, selection) statistics."""

    def low(tr: TrendRules) -> float:
        return min(x.get("t", 0.0) for x in scores[tr])

    valid = [
        tr for tr, pair in scores.items() if all(x.get("mittel_r", 0) > 0 for x in pair)
    ]
    return max(
        valid,
        key=lambda tr: statistics.mean(low(n) for n in neighbours(tr)),
        default=None,
    )
