"""Exchange-neutral data types. Money and quantities on orders are Decimal."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Protocol

from openjarvis.trading.rules import Row

OID_PREFIX = "jv-"
FINAL = frozenset({"filled", "cancelled"})


class ExchangeError(Exception):
    """Any failed, ambiguous or malformed exchange response."""


class OrderNotFound(ExchangeError):
    """The exchange positively states that the order does not exist."""


def floor_to(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(ROUND_FLOOR) * step


def ceil_to(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(ROUND_CEILING) * step


@dataclass(frozen=True)
class Instrument:
    symbol: str
    tick: Decimal
    qty_step: Decimal
    min_qty: Decimal
    min_amount: Decimal  # USDT
    tradable: bool = True


@dataclass(frozen=True)
class Quote:
    bid: Decimal
    ask: Decimal
    ts: int


@dataclass(frozen=True)
class PublicTicker:
    """Unauthenticated real-market ticker, not a quote for a user's order."""

    last: Decimal
    bid: Decimal
    ask: Decimal
    volume_24h: Decimal
    turnover_24h: Decimal
    ts: int


@dataclass(frozen=True)
class Funding:
    rate: float
    next_ts: int


@dataclass(frozen=True)
class Account:
    """What preflight needs to know about the account and the API key."""

    available_usdt: Decimal
    permissions: frozenset[str]
    unified: bool
    one_way: bool


@dataclass(frozen=True)
class Order:
    client_oid: str
    symbol: str
    status: str
    filled: Decimal
    avg_price: Decimal
    order_id: str = ""


@dataclass(frozen=True)
class Position:
    symbol: str
    direction: int
    qty: Decimal
    avg_price: Decimal
    isolated: bool
    leverage: Decimal


@dataclass(frozen=True)
class Protection:
    """One pending exchange-side TP/SL order."""

    order_id: str
    symbol: str
    direction: int  # direction of the protected position
    qty: Decimal
    stop: Decimal | None
    target: Decimal | None


@dataclass(frozen=True)
class ClosedPosition:
    """Exchange record of a finished position; ``net`` includes all costs."""

    symbol: str
    direction: int
    qty: Decimal
    entry: Decimal
    exit: Decimal
    net: Decimal
    fees: Decimal
    funding: Decimal
    closed_ts: int


@dataclass(frozen=True)
class EntryPlan:
    symbol: str
    direction: int
    qty: Decimal
    limit: Decimal
    stop: Decimal
    target: Decimal
    signal_bar: int
    eur_usdt: Decimal
    strategy: str = "original"

    @property
    def client_oid(self) -> str:
        """Deterministic: the same signal can only ever have one ID."""
        return f"{OID_PREFIX}{self.symbol}-{self.signal_bar}-e"


class Exchange(Protocol):
    def now_ms(self) -> int: ...
    def candles(self, symbol: str, interval: str, limit: int) -> list[Row]: ...
    def quote(self, symbol: str) -> Quote: ...
    def eur_usdt(self) -> Decimal: ...
    def funding(self, symbol: str) -> Funding: ...
    def instrument(self, symbol: str) -> Instrument: ...
    def taker_fee(self, symbol: str) -> float: ...
    def account(self) -> Account: ...
    def isolated_leverage(self, symbol: str) -> Decimal: ...
    def set_leverage(self, symbol: str, leverage: int) -> None: ...
    def positions(self) -> list[Position]: ...
    def open_orders(self) -> list[Order]: ...
    def protections(self) -> list[Protection]: ...
    def order(self, client_oid: str) -> Order: ...
    def closed_positions(self, symbol: str, since_ms: int) -> list[ClosedPosition]: ...
    def place_entry(self, plan: EntryPlan) -> None: ...
    def place_close(
        self, client_oid: str, symbol: str, direction: int, qty: Decimal
    ) -> None: ...
    def cancel(self, client_oid: str) -> None: ...
    def cancel_protection(self, order_id: str) -> None: ...
