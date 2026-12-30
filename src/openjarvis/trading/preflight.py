"""Read-only checks before a dedicated Bitget demo account may be self-tested."""

from __future__ import annotations

from decimal import Decimal

from openjarvis.trading import rules
from openjarvis.trading.analysis import ALLOWED_PERMISSIONS
from openjarvis.trading.models import Exchange, ExchangeError


def check_demo_account(exchange: Exchange) -> None:
    """Fail closed on a wrongly configured account; never place an order."""
    account = exchange.account()
    if account.permissions != ALLOWED_PERMISSIONS:
        raise ExchangeError("Der Demo-Schlüssel muss ausschließlich uta_trade haben")
    if not (account.unified and account.one_way):
        raise ExchangeError("Demo-Konto muss Unified und One-Way sein")
    if exchange.positions() or exchange.open_orders() or exchange.protections():
        raise ExchangeError("Demo-Konto muss frei von Positionen und Orders sein")
    fx = exchange.eur_usdt()
    if account.available_usdt <= Decimal(str(rules.RESERVE_EUR)) * fx:
        raise ExchangeError("Freier Demo-Saldo muss über der 30-EUR-Reserve liegen")
    for symbol in rules.PAIRS:
        if not exchange.instrument(symbol).tradable:
            raise ExchangeError(f"{symbol}: Demo-Kontrakt nicht handelbar")
        if exchange.isolated_leverage(symbol) != rules.LEVERAGE:
            raise ExchangeError(f"{symbol}: Isolierter 2x-Hebel nicht bestätigt")
        exchange.quote(symbol)  # refuses stale or malformed quotes
        exchange.funding(symbol)
        fee = exchange.taker_fee(symbol)
        if not 0 <= fee < rules.COST:
            raise ExchangeError(f"{symbol}: Gebühr außerhalb der Kostenannahme")
