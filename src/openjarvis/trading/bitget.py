"""Bitget v3 (Unified Trading Account) REST client, demo trading only.

Safety properties, all covered by ``tests/trading/test_bitget.py``:

* No code path sends a private request without ``paptrading: 1``. Bitget
  rejects real-money keys on such requests.
* Only the endpoints in ``PRIVATE_PATHS`` can be called. There is no transfer,
  withdrawal, borrow or add-margin call.
* Any unclear answer raises ``ExchangeError``; nothing is retried here.

Field names follow Bitget's v3 definitions as published in the ``bitget-api``
SDK 3.4.1.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import os
import time
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlencode

import httpx

from openjarvis.trading.models import (
    Account,
    ClosedPosition,
    EntryPlan,
    ExchangeError,
    Funding,
    Instrument,
    Order,
    OrderNotFound,
    Position,
    Protection,
    PublicTicker,
    Quote,
)
from openjarvis.trading.rules import Row

HOST = "https://api.bitget.com"
CATEGORY = "USDT-FUTURES"
RECEIVE_WINDOW_MS = 5000
NOT_FOUND = frozenset({"25204"})
KEY_VARS = (
    "BITGET_DEMO_API_KEY",
    "BITGET_DEMO_API_SECRET",
    "BITGET_DEMO_API_PASSPHRASE",
)
INTERVALS = {
    "5m": 300_000,
    "15m": 900_000,
    "1H": 3_600_000,
    "4H": 14_400_000,
    "1D": 86_400_000,
}

PRIVATE_PATHS = frozenset(
    {
        ("GET", "/api/v3/account/info"),
        ("GET", "/api/v3/account/settings"),
        ("GET", "/api/v3/account/assets"),
        ("GET", "/api/v3/position/current-position"),
        ("GET", "/api/v3/position/history-position"),
        ("GET", "/api/v3/trade/order-info"),
        ("GET", "/api/v3/trade/unfilled-orders"),
        ("GET", "/api/v3/trade/unfilled-strategy-orders"),
        ("POST", "/api/v3/trade/place-order"),
        ("POST", "/api/v3/trade/cancel-order"),
        ("POST", "/api/v3/trade/cancel-strategy-order"),
    }
)


class DemoOnlyError(RuntimeError):
    """Raised for anything that would leave demo trading."""


def parse_candles(rows: list, interval_ms: int, now: int, minimum: int) -> list[Row]:
    """Closed, gapless, plausible and current bars, or ``ExchangeError``."""
    try:
        out = sorted(
            (int(r[0]), *map(float, r[1:6]))
            for r in rows
            if int(r[0]) + interval_ms <= now
        )
    except (TypeError, ValueError, IndexError) as exc:
        raise ExchangeError("Unlesbare Kerzen") from exc
    if len(out) < minimum:
        raise ExchangeError(f"Zu wenige Kerzen: {len(out)} < {minimum}")
    if now - out[-1][0] >= 2 * interval_ms:
        raise ExchangeError("Veraltete Kerzen")
    check_rows(out, interval_ms)
    return out


def check_rows(rows: list[Row], interval_ms: int) -> None:
    for i, (t, o, h, low, c, v) in enumerate(rows):
        if i and t - rows[i - 1][0] != interval_ms:
            raise ExchangeError("Lücke in den Kerzen")
        if not all(map(math.isfinite, (o, h, low, c, v))) or not (
            0 < low <= min(o, c) <= max(o, c) <= h and v >= 0
        ):
            raise ExchangeError("Fehlerhafte Kerzen")


def _dec(value: Any) -> Decimal:
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ExchangeError("Ungültige Zahl in der Antwort") from exc
    if not number.is_finite():
        raise ExchangeError("Ungültige Zahl in der Antwort")
    return number


def _opt(value: Any) -> Decimal | None:
    return _dec(value) if value not in (None, "", "0") else None


class BitgetPublic:
    """Unauthenticated market data. Needs no key and cannot trade."""

    market_headers: dict[str, str] | None = None

    def __init__(
        self,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        fx_symbol: str = "USDTEUR",
    ) -> None:
        self.http = httpx.Client(
            base_url=HOST, timeout=7.0, follow_redirects=False, transport=transport
        )
        self.clock = clock
        self.fx_symbol = fx_symbol
        self._offset: int | None = None

    def close(self) -> None:
        self.http.close()

    def _call(
        self, method: str, url: str, body: str | None, headers: dict | None
    ) -> Any:
        try:
            response = self.http.request(method, url, content=body, headers=headers)
            payload = response.json()
            code = str(payload["code"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            # The exception text could contain request headers; name it only.
            raise ExchangeError(
                f"Keine gültige Antwort: {type(exc).__name__}"
            ) from None
        if code in NOT_FOUND:
            raise OrderNotFound(code)
        if response.status_code != 200 or code != "00000":
            # Private error bodies may echo keys, passphrases, signatures or
            # order/account identifiers. Never copy them into logs or CLI output.
            if headers and "ACCESS-KEY" in headers:
                raise ExchangeError(f"Demo-API-Fehler (HTTP {response.status_code})")
            message = str(payload.get("msg", ""))[:200]
            raise ExchangeError(f"HTTP {response.status_code} Code {code}: {message}")
        return payload.get("data")

    def _public(self, path: str, real_market: bool = False, **params: Any) -> Any:
        headers = None if real_market else self.market_headers
        url = f"/api/v3/market/{path}?{urlencode(params)}"
        return self._call("GET", url, None, headers)

    def now_ms(self) -> int:
        """Exchange time; refuses to work with a badly wrong local clock."""
        local = int(self.clock() * 1000)
        if self._offset is None:
            offset = int(self._public("time", real_market=True)["serverTime"]) - local
            if abs(offset) > 30_000:
                raise ExchangeError("Lokale Uhr weicht mehr als 30 s ab")
            self._offset = offset
        return local + self._offset

    def resync_clock(self) -> None:
        self._offset = None

    def candles(self, symbol: str, interval: str, limit: int = 100) -> list[Row]:
        data = self._public(
            "candles", category=CATEGORY, symbol=symbol, interval=interval, limit=limit
        )
        # The newest row is usually still open, and a few may be missing.
        return parse_candles(data, INTERVALS[interval], self.now_ms(), limit - 5)

    def _single(self, rows: Any, symbol: str) -> dict:
        found = [r for r in rows or [] if r.get("symbol") == symbol]
        if len(found) != 1:
            raise ExchangeError(f"Keine eindeutigen Daten für {symbol}")
        return found[0]

    def _quote(self, category: str, symbol: str) -> Quote:
        row = self._single(
            self._public(
                "tickers",
                real_market=category == "SPOT",  # USDTEUR has no demo market
                category=category,
                symbol=symbol,
            ),
            symbol,
        )
        try:
            quote = Quote(
                _dec(row["bid1Price"]), _dec(row["ask1Price"]), int(row["ts"])
            )
        except (KeyError, ValueError) as exc:
            raise ExchangeError("Unvollständiger Kurs") from exc
        if not 0 < quote.bid <= quote.ask:
            raise ExchangeError("Unplausibler Kurs")
        if abs(self.now_ms() - quote.ts) > 15_000:
            raise ExchangeError("Veralteter Kurs")
        return quote

    def quote(self, symbol: str) -> Quote:
        return self._quote(CATEGORY, symbol)

    def public_ticker(self, symbol: str) -> PublicTicker:
        """Real-market ticker from the public endpoint; no authentication."""
        row = self._single(
            self._public(
                "tickers", real_market=True, category=CATEGORY, symbol=symbol
            ),
            symbol,
        )
        try:
            if row["category"] != CATEGORY:
                raise ExchangeError("Ticker aus falscher Produktkategorie")
            ticker = PublicTicker(
                _dec(row["lastPrice"]),
                _dec(row["bid1Price"]),
                _dec(row["ask1Price"]),
                _dec(row["volume24h"]),
                _dec(row["turnover24h"]),
                int(row["ts"]),
            )
        except (KeyError, TypeError, ValueError):
            raise ExchangeError("Unvollständiger öffentlicher Ticker") from None
        if not (
            ticker.last > 0
            and 0 < ticker.bid <= ticker.ask
            and ticker.volume_24h >= 0
            and ticker.turnover_24h >= 0
        ):
            raise ExchangeError("Unplausibler öffentlicher Ticker")
        age = self.now_ms() - ticker.ts
        if not -1000 <= age <= 15_000:
            raise ExchangeError("Veralteter oder zukünftiger öffentlicher Ticker")
        return ticker

    def eur_usdt(self) -> Decimal:
        """USDT per EUR from Bitget's USDT/EUR spot market, cautious side."""
        quote = self._quote("SPOT", self.fx_symbol)
        if (quote.ask - quote.bid) / quote.bid > Decimal("0.01"):
            raise ExchangeError("EUR-Kurs zu ungenau")
        rate = 1 / quote.ask
        if not Decimal("0.8") < rate < Decimal("1.6"):
            raise ExchangeError("Unplausibler EUR-Kurs")
        return rate

    def funding(self, symbol: str) -> Funding:
        row = self._single(
            self._public("current-fund-rate", category=CATEGORY, symbol=symbol), symbol
        )
        try:
            return Funding(float(_dec(row["fundingRate"])), int(row["nextUpdate"]))
        except (KeyError, ValueError) as exc:
            raise ExchangeError("Unvollständige Funding-Daten") from exc

    def taker_fee(self, symbol: str) -> float:
        """From the contract data: demo trading has no fee-rate endpoint."""
        row = self._single(
            self._public("instruments", category=CATEGORY, symbol=symbol), symbol
        )
        return float(_dec(row.get("takerFeeRate")))

    def instrument(self, symbol: str) -> Instrument:
        row = self._single(
            self._public("instruments", category=CATEGORY, symbol=symbol), symbol
        )
        try:
            tick = max(
                _dec(row["priceMultiplier"]),
                Decimal(1).scaleb(-int(row["pricePrecision"])),
            )
            step = max(
                _dec(row["quantityMultiplier"]),
                Decimal(1).scaleb(-int(row["quantityPrecision"])),
            )
            return Instrument(
                symbol,
                tick,
                step,
                _dec(row["minOrderQty"]),
                _dec(row["minOrderAmount"]),
                row["status"] == "online" and row.get("type") == "perpetual",
            )
        except (KeyError, ValueError) as exc:
            raise ExchangeError("Unvollständige Kontraktdaten") from exc


class BitgetDemo(BitgetPublic):
    """Private demo-trading calls.

    Demo trading is a separate market with its own prices and spreads, so the
    futures data must come from there too, not from the real market.
    """

    market_headers = {"paptrading": "1"}

    def __init__(
        self,
        key: str,
        secret: str,
        passphrase: str,
        *,
        demo: bool = True,
        **kwargs: Any,
    ) -> None:
        if demo is not True:
            raise DemoOnlyError("Echtgeldhandel ist nicht implementiert.")
        if not (key and secret and passphrase):
            raise DemoOnlyError("Unvollständige Demo-Zugangsdaten.")
        super().__init__(**kwargs)
        self.__key, self.__secret, self.__pass = key, secret, passphrase

    @classmethod
    def from_env(cls, **kwargs: Any) -> BitgetDemo:
        missing = [name for name in KEY_VARS if not os.environ.get(name)]
        if missing:
            raise DemoOnlyError("Umgebungsvariablen fehlen: " + ", ".join(missing))
        return cls(*(os.environ[name] for name in KEY_VARS), **kwargs)

    def selftest_identity(self) -> str:
        """Local receipt identity, never displayed or transmitted."""
        data = json.dumps([self.__key, self.__secret, self.__pass]).encode()
        return hashlib.sha256(data).hexdigest()

    def __repr__(self) -> str:
        return "<BitgetDemo>"

    def _private(self, method: str, path: str, params: dict | None = None) -> Any:
        if (method, path) not in PRIVATE_PATHS:
            raise DemoOnlyError(f"Nicht freigegebener Endpunkt: {method} {path}")
        params = params or {}
        body = json.dumps(params, separators=(",", ":")) if method == "POST" else ""
        url = path + (f"?{urlencode(params)}" if method == "GET" and params else "")
        stamp = str(self.now_ms())
        digest = hmac.new(
            self.__secret.encode(),
            f"{stamp}{method}{url}{body}".encode(),
            hashlib.sha256,
        ).digest()
        headers = {
            "ACCESS-KEY": self.__key,
            "ACCESS-PASSPHRASE": self.__pass,
            "ACCESS-TIMESTAMP": stamp,
            "ACCESS-SIGN": base64.b64encode(digest).decode(),
            "Content-Type": "application/json",
            "locale": "en-US",
            "paptrading": "1",
        }
        return self._call(method, url, body or None, headers)

    def _list(self, path: str, **params: Any) -> list[dict]:
        """Read a list; refuse a truncated one instead of missing entries."""
        data = self._private("GET", path, params)
        rows = data if isinstance(data, list) else (data or {}).get("list")
        rows = rows or []
        if len(rows) >= 100:
            raise ExchangeError("Liste möglicherweise unvollständig")
        return rows

    # -- account ------------------------------------------------------------
    def account(self) -> Account:
        info = self._private("GET", "/api/v3/account/info")
        settings = self._private("GET", "/api/v3/account/settings")
        assets = self._private("GET", "/api/v3/account/assets")
        try:
            usdt = [a for a in assets["assets"] if a["coin"] == "USDT"]
            return Account(
                _dec(usdt[0]["available"]) if usdt else Decimal(0),
                frozenset(info["permissions"]),
                settings["accountMode"] == "unified",
                settings["holdMode"] == "one_way_mode",
            )
        except (KeyError, TypeError) as exc:
            raise ExchangeError("Unvollständige Kontodaten") from exc

    def isolated_leverage(self, symbol: str) -> Decimal:
        settings = self._private("GET", "/api/v3/account/settings")
        for row in settings.get("symbolConfigList") or []:
            if (
                row.get("category") == CATEGORY
                and row.get("symbol") == symbol
                and row.get("marginMode") == "isolated"
            ):
                return _dec(row.get("leverage"))
        return Decimal(0)

    def set_leverage(self, symbol: str, leverage: int) -> None:
        raise DemoOnlyError("Demo-Hebel ausschließlich im Bitget-Demo-Konto einstellen")

    # -- reads --------------------------------------------------------------
    @staticmethod
    def _direction(side: Any) -> int:
        try:
            return {"long": 1, "short": -1}[side]
        except KeyError as exc:
            raise ExchangeError("Unklare Positionsrichtung") from exc

    def positions(self) -> list[Position]:
        out = []
        for r in self._list("/api/v3/position/current-position", category=CATEGORY):
            qty = _dec(r.get("total"))
            if qty:
                out.append(
                    Position(
                        r["symbol"],
                        self._direction(r.get("posSide")),
                        qty,
                        _dec(r.get("avgPrice")),
                        r.get("marginMode") == "isolated",
                        _dec(r.get("leverage")),
                    )
                )
        return out

    @staticmethod
    def _order(r: dict) -> Order:
        return Order(
            r.get("clientOid") or "",
            r.get("symbol", ""),
            r.get("orderStatus", ""),
            _dec(r.get("cumExecQty") or 0),
            _dec(r.get("avgPrice") or 0),
            r.get("orderId") or "",
        )

    def open_orders(self) -> list[Order]:
        rows = self._list(
            "/api/v3/trade/unfilled-orders", category=CATEGORY, limit="100"
        )
        return [self._order(r) for r in rows]

    def order(self, client_oid: str) -> Order:
        data = self._private(
            "GET", "/api/v3/trade/order-info", {"clientOid": client_oid}
        )
        if not data or data.get("clientOid") != client_oid:
            raise ExchangeError("Order-Antwort passt nicht zur Anfrage")
        return self._order(data)

    def protections(self) -> list[Protection]:
        """All pending strategy orders; non-TP/SL ones show up unprotected."""
        out = []
        for r in self._list(
            "/api/v3/trade/unfilled-strategy-orders", category=CATEGORY
        ):
            side = r.get("posSide")
            if side not in ("long", "short"):  # the field may be null
                side = {"sell": "long", "buy": "short"}.get(r.get("side"))
            usable = r.get("status") == "pending" and r.get("marginMode") == "isolated"
            market = r.get("slOrderType", "market") in ("market", "", None)
            out.append(
                Protection(
                    r.get("orderId") or "",
                    r.get("symbol", ""),
                    {"long": 1, "short": -1}.get(side, 0),
                    _dec(r.get("qty") or 0),
                    _opt(r.get("stopLoss")) if usable and market else None,
                    _opt(r.get("takeProfit")) if usable else None,
                )
            )
        return out

    def closed_positions(self, symbol: str, since_ms: int) -> list[ClosedPosition]:
        rows = self._list(
            "/api/v3/position/history-position",
            category=CATEGORY,
            symbol=symbol,
            startTime=str(since_ms),
            limit="100",
        )
        out = []
        for r in rows:
            try:
                out.append(
                    ClosedPosition(
                        r["symbol"],
                        self._direction(r["posSide"]),
                        _dec(r["closeTotalPos"]),
                        _dec(r["openPriceAvg"]),
                        _dec(r["closePriceAvg"]),
                        _dec(r["netProfit"]),
                        abs(_dec(r["openFeeTotal"])) + abs(_dec(r["closeFeeTotal"])),
                        _dec(r["totalFunding"] or 0),
                        int(r["updatedTime"]),
                    )
                )
            except (KeyError, ValueError) as exc:
                raise ExchangeError("Unvollständige Positionshistorie") from exc
        return out

    # -- writes -------------------------------------------------------------
    def _place(self, params: dict) -> None:
        # requestTime + receiveWindow: the matching engine drops late arrivals,
        # so a timed-out request cannot fill minutes later.
        self._private(
            "POST",
            "/api/v3/trade/place-order",
            {
                "category": CATEGORY,
                "marginMode": "isolated",
                "requestTime": str(self.now_ms()),
                "receiveWindow": str(RECEIVE_WINDOW_MS),
                **params,
            },
        )

    def place_entry(self, plan: EntryPlan) -> None:
        self._place(
            {
                "symbol": plan.symbol,
                "side": "buy" if plan.direction == 1 else "sell",
                "orderType": "limit",
                "timeInForce": "ioc",
                "qty": f"{plan.qty:f}",
                "price": f"{plan.limit:f}",
                "clientOid": plan.client_oid,
                "stopLoss": f"{plan.stop:f}",
                "takeProfit": f"{plan.target:f}",
                "slTriggerBy": "market",
                "tpTriggerBy": "market",
                "slOrderType": "market",
                "tpOrderType": "market",
            }
        )

    def place_close(
        self, client_oid: str, symbol: str, direction: int, qty: Decimal
    ) -> None:
        self._place(
            {
                "symbol": symbol,
                "side": "sell" if direction == 1 else "buy",
                "orderType": "market",
                "qty": f"{qty:f}",
                "clientOid": client_oid,
                "reduceOnly": "yes",
            }
        )

    def cancel(self, client_oid: str) -> None:
        self._private(
            "POST",
            "/api/v3/trade/cancel-order",
            {"clientOid": client_oid, "category": CATEGORY},
        )

    def cancel_protection(self, order_id: str) -> None:
        self._private(
            "POST", "/api/v3/trade/cancel-strategy-order", {"orderId": order_id}
        )
