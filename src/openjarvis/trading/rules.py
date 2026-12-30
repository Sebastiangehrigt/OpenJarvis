"""Scan and risk rules carried over unchanged from ``Jarvis_Bitget.py``.

``tests/trading/test_rules.py`` runs these against the original file.
"""

from __future__ import annotations

STEP = 300_000  # 5-minute bars, in milliseconds
PAIRS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
COST = 0.001  # fees plus slippage, per side
BUDGET_EUR = 20.0
RESERVE_EUR = 30.0  # never touched
LEVERAGE = 2
RISK_EUR = 0.25  # largest planned loss per trade
STOP_PCT = 0.01
TARGET_PCT = 0.02
MAX_BARS = 12  # time exit after one hour
HALT_EUR = 2.5
MIN_NOTIONAL_EUR = 5.0
LOOKBACK = 20

Row = tuple[int, float, float, float, float, float]  # ts, o, h, l, c, volume


def breakout(rows: list[Row]) -> int:
    """Return +1/-1 when the last close leaves the previous 20-bar range."""
    prev = rows[-LOOKBACK - 1 : -1]
    close = rows[-1][4]
    return (close > max(r[2] for r in prev)) - (close < min(r[3] for r in prev))


def select(markets: dict[str, list[Row]]) -> tuple[str, int] | None:
    """Pick the breakout with the largest last-bar move (one candidate only)."""
    choices = [
        (abs(rows[-1][4] / rows[-2][4] - 1), symbol, direction)
        for symbol, rows in markets.items()
        if (direction := breakout(rows))
    ]
    if not choices:
        return None
    _, symbol, direction = max(choices)
    return symbol, direction


def notional_eur(wallet: float, stop_pct: float = STOP_PCT) -> float:
    """Position size: at most 2x half the wallet and 0.25 EUR planned loss."""
    if wallet <= max(1, HALT_EUR):
        return 0.0
    n = min(LEVERAGE * wallet * 0.5, RISK_EUR / (stop_pct + 2 * COST))
    return n if n >= MIN_NOTIONAL_EUR else 0.0


def stop_target(
    price: float,
    direction: int,
    stop_pct: float = STOP_PCT,
    target_pct: float = TARGET_PCT,
) -> tuple[float, float]:
    return (
        price * (1 - direction * stop_pct),
        price * (1 + direction * target_pct),
    )


def time_exit_due(signal_bar: int, now_ms: int) -> bool:
    """The original exits at the *close* of the 12th bar after the signal."""
    return now_ms >= signal_bar + (MAX_BARS + 1) * STEP
