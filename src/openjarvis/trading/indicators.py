"""Pure-Python indicators. Every function uses only the rows it is given."""

from __future__ import annotations

from statistics import median

from openjarvis.trading.rules import Row


def ema_series(values: list[float], period: int) -> list[float]:
    """EMA seeded with the simple average of the first ``period`` values."""
    if len(values) < period:
        raise ValueError(f"EMA{period} needs {period} values, got {len(values)}")
    out = [sum(values[:period]) / period]
    k = 2 / (period + 1)
    for value in values[period:]:
        out.append(out[-1] + k * (value - out[-1]))
    return out


def ema(values: list[float], period: int) -> float:
    return ema_series(values, period)[-1]


def rsi(closes: list[float], period: int = 14) -> float:
    """Wilder RSI."""
    if len(closes) < period + 1:
        raise ValueError("RSI needs more data")
    moves = [b - a for a, b in zip(closes, closes[1:])]
    gain = sum(max(m, 0) for m in moves[:period]) / period
    loss = sum(max(-m, 0) for m in moves[:period]) / period
    for m in moves[period:]:
        gain = (gain * (period - 1) + max(m, 0)) / period
        loss = (loss * (period - 1) + max(-m, 0)) / period
    if loss == 0:
        return 50.0 if gain == 0 else 100.0
    return 100 - 100 / (1 + gain / loss)


def macd(
    closes: list[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[float, float, float]:
    """Return (macd, signal, histogram)."""
    slow_line = ema_series(closes, slow)
    fast_line = ema_series(closes, fast)[-len(slow_line) :]
    line = [f - s for f, s in zip(fast_line, slow_line)]
    sig = ema(line, signal)
    return line[-1], sig, line[-1] - sig


def atr(rows: list[Row], period: int = 14) -> float:
    """Wilder average true range."""
    if len(rows) < period + 1:
        raise ValueError("ATR needs more data")
    ranges = [
        max(r[2] - r[3], abs(r[2] - p[4]), abs(r[3] - p[4]))
        for p, r in zip(rows, rows[1:])
    ]
    value = sum(ranges[:period]) / period
    for tr in ranges[period:]:
        value = (value * (period - 1) + tr) / period
    return value


def volume_ratio(rows: list[Row], period: int = 20) -> float:
    """Last bar's volume relative to the median of the bars before it."""
    base = median(r[5] for r in rows[-period - 1 : -1])
    return rows[-1][5] / base if base > 0 else 0.0


def pivots(rows: list[Row], width: int = 3) -> tuple[list[float], list[float]]:
    """Swing (lows, highs); a pivot needs ``width`` closed bars on both sides."""
    lows, highs = [], []
    for i in range(width, len(rows) - width):
        window = rows[i - width : i + width + 1]
        if rows[i][2] == max(r[2] for r in window):
            highs.append(rows[i][2])
        if rows[i][3] == min(r[3] for r in window):
            lows.append(rows[i][3])
    return lows, highs


def support_resistance(
    rows: list[Row], price: float, width: int = 3
) -> tuple[float | None, float | None]:
    """Nearest swing level below and above ``price`` (None = open space)."""
    lows, highs = pivots(rows, width)
    levels = lows + highs
    return (
        max((x for x in levels if x < price), default=None),
        min((x for x in levels if x > price), default=None),
    )


def resample(rows: list[Row], step: int, base: int) -> list[Row]:
    """Aggregate ``base``-ms bars into complete ``step``-ms bars only."""
    out: list[Row] = []
    need = step // base
    bucket: list[Row] = []
    for row in rows:
        if bucket and row[0] // step != bucket[0][0] // step:
            bucket = []
        bucket.append(row)
        if len(bucket) == need:
            out.append(
                (
                    bucket[0][0] // step * step,
                    bucket[0][1],
                    max(r[2] for r in bucket),
                    min(r[3] for r in bucket),
                    bucket[-1][4],
                    sum(r[5] for r in bucket),
                )
            )
            bucket = []
    return out
