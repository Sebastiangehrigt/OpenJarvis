"""Local paper exchange with real (or scripted) prices and no account."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from openjarvis.trading.models import (
    Account,
    ClosedPosition,
    EntryPlan,
    ExchangeError,
    Order,
    OrderNotFound,
    Position,
    Protection,
)

FEE = Decimal("0.0006")
D = Decimal
FUNDING_MS = 8 * 3_600_000
GAP_MS = 180_000


class PaperExchange:
    """Implements ``Exchange``; market data comes from ``market``."""

    def __init__(
        self, market: Any, path: Path | None = None, balance: str = "1000"
    ) -> None:
        self.market, self.path = market, path
        self.liquidity: Decimal | None = None  # None = unlimited
        self.s: dict = {
            "balance": balance,
            "leverage": {},
            "orders": {},
            "pos": None,
            "prot": [],
            "closed": [],
            "seq": 0,
        }
        if path and path.exists():
            self.s = json.loads(path.read_text())

    def __getattr__(self, name: str) -> Any:
        if name in {"now_ms", "candles", "quote", "eur_usdt", "funding", "instrument"}:
            return getattr(self.market, name)
        raise AttributeError(name)

    def _save(self) -> None:
        if self.path:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.s))
            tmp.replace(self.path)

    # -- matching -------------------------------------------------------------
    def _touch(self, symbol: str, side: int) -> Decimal:
        quote = self.market.quote(symbol)
        return quote.ask if side == 1 else quote.bid

    def step(self) -> None:
        """Charge funding, then trigger TP/SL at the current quote."""
        self._funding()
        self._catch_up()
        for prot in list(self.s["prot"]):
            pos = self.s["pos"]
            if not pos or prot not in self.s["prot"]:
                continue
            d = pos["d"]
            price = self._touch(pos["symbol"], -d)
            stop, target = prot.get("stop"), prot.get("target")
            if (stop and (price - D(stop)) * d <= 0) or (
                target and (price - D(target)) * d >= 0
            ):
                self.s["prot"].remove(prot)
                self._reduce(D(prot["qty"]), price)

    def _funding(self) -> None:
        pos, now = self.s["pos"], self.now_ms()
        if not pos or now < pos["funding_ts"]:
            return
        fresh = self.market.funding(pos["symbol"])
        events = 1 + (now - pos["funding_ts"]) // FUNDING_MS
        price = self._touch(pos["symbol"], -pos["d"])
        cost = pos["d"] * D(str(pos["funding_rate"])) * D(pos["qty"]) * price * events
        pos["funding"] = str(D(pos["funding"]) - cost)
        pos["funding_ts"], pos["funding_rate"] = fresh.next_ts, fresh.rate
        self.s["balance"] = str(D(self.s["balance"]) - cost)
        self._save()

    def _catch_up(self) -> None:
        """After downtime, replay missed bars; the stop wins within a bar."""
        now, last = self.now_ms(), self.s.get("seen", 0)
        self.s["seen"] = now
        pos = self.s["pos"]
        if not pos or not last or now - last < GAP_MS:
            return
        interval, step = (
            ("5m", 300_000) if now - last < 8 * 3_600_000 else ("1H", 3_600_000)
        )
        rows = self.market.candles(pos["symbol"], interval, 100)
        if rows[0][0] > last:
            raise ExchangeError("Ausfall zu lang für lückenloses Nachholen")
        d, prot = pos["d"], self.s["prot"]
        for t, o, high, low, _, _ in rows:
            if t + step <= last or not self.s["prot"]:
                continue
            stop, target = D(prot[0]["stop"]), D(prot[0]["target"])
            worst, best = (low, high) if d == 1 else (high, low)
            if (D(str(worst)) - stop) * d <= 0:
                gap = D(str(o)) if t > last else stop
                self._reduce(
                    D(pos["qty"]), min(gap, stop) if d == 1 else max(gap, stop)
                )
                return
            if t > last and (D(str(best)) - target) * d >= 0:
                self._reduce(D(pos["qty"]), target)
                return

    def _reduce(self, qty: Decimal, price: Decimal) -> Decimal:
        pos = self.s["pos"]
        qty = min(qty, D(pos["qty"]))
        fee = qty * price * FEE
        gross = pos["d"] * (price - D(pos["avg"])) * qty
        for key, value in (
            ("exit_value", qty * price),
            ("fees", fee),
            ("gross", gross),
        ):
            pos[key] = str(D(pos[key]) + value)
        pos["qty"] = str(D(pos["qty"]) - qty)
        self.s["balance"] = str(D(self.s["balance"]) + gross - fee)
        if D(pos["qty"]) == 0:
            size = D(pos["size"])
            self.s["closed"].append(
                [
                    pos["symbol"],
                    pos["d"],
                    str(size),
                    pos["avg"],
                    str(D(pos["exit_value"]) / size),
                    str(D(pos["gross"]) - D(pos["fees"]) + D(pos["funding"])),
                    pos["fees"],
                    self.now_ms(),
                    pos["funding"],
                ]
            )
            self.s["pos"], self.s["prot"] = None, []
        self._save()
        return qty

    # -- account --------------------------------------------------------------
    def account(self) -> Account:
        return Account(D(self.s["balance"]), frozenset({"uta_trade"}), True, True)

    def taker_fee(self, symbol: str) -> float:
        return float(FEE)

    def isolated_leverage(self, symbol: str) -> Decimal:
        return D(self.s["leverage"].get(symbol, 0))

    def set_leverage(self, symbol: str, leverage: int) -> None:
        self.s["leverage"][symbol] = leverage
        self._save()

    # -- reads ------------------------------------------------------------------
    def positions(self) -> list[Position]:
        self.step()
        p = self.s["pos"]
        if not p:
            return []
        lev = self.isolated_leverage(p["symbol"])
        return [Position(p["symbol"], p["d"], D(p["qty"]), D(p["avg"]), True, lev)]

    @staticmethod
    def _order(oid: str, o: dict) -> Order:
        return Order(oid, o["symbol"], o["status"], D(o["filled"]), D(o["avg"]), oid)

    def open_orders(self) -> list[Order]:
        return [
            self._order(k, o)
            for k, o in self.s["orders"].items()
            if o["status"] == "new"
        ]

    def order(self, client_oid: str) -> Order:
        if client_oid not in self.s["orders"]:
            raise OrderNotFound(client_oid)
        return self._order(client_oid, self.s["orders"][client_oid])

    def protections(self) -> list[Protection]:
        self.step()
        return [
            Protection(
                p["id"],
                p["symbol"],
                p["d"],
                D(p["qty"]),
                D(p["stop"]) if p.get("stop") else None,
                D(p["target"]) if p.get("target") else None,
            )
            for p in self.s["prot"]
        ]

    def closed_positions(self, symbol: str, since_ms: int) -> list[ClosedPosition]:
        return [
            ClosedPosition(c[0], c[1], *map(D, c[2:7]), D(c[8]), c[7])
            for c in self.s["closed"]
            if c[0] == symbol and c[7] >= since_ms
        ]

    # -- writes -----------------------------------------------------------------
    def _record(self, oid: str, symbol: str, qty: Decimal, filled, price) -> None:
        self.s["orders"][oid] = {
            "symbol": symbol,
            "status": "filled" if filled == qty else "cancelled",
            "filled": str(filled),
            "avg": str(price),
        }

    def place_entry(self, plan: EntryPlan) -> None:
        if plan.client_oid in self.s["orders"]:
            raise ExchangeError("duplicate clientOid")
        price = self._touch(plan.symbol, plan.direction)
        funding = self.market.funding(plan.symbol)
        qty = plan.qty
        if (price - plan.limit) * plan.direction > 0:
            qty = D(0)
        elif self.liquidity is not None:
            qty = min(qty, self.liquidity)
        self._record(plan.client_oid, plan.symbol, plan.qty, qty, price)
        if qty:
            fee = qty * price * FEE
            self.s["balance"] = str(D(self.s["balance"]) - fee)
            self.s["pos"] = {
                "symbol": plan.symbol,
                "d": plan.direction,
                "qty": str(qty),
                "size": str(qty),
                "avg": str(price),
                "exit_value": "0",
                "gross": "0",
                "funding": "0",
                "funding_ts": funding.next_ts,
                "funding_rate": funding.rate,
                "fees": str(fee),
            }
            self.s["seq"] += 1
            self.s["prot"].append(
                {
                    "id": f"p{self.s['seq']}",
                    "symbol": plan.symbol,
                    "d": plan.direction,
                    "qty": str(qty),
                    "stop": str(plan.stop),
                    "target": str(plan.target),
                }
            )
        self._save()

    def place_close(
        self, client_oid: str, symbol: str, direction: int, qty: Decimal
    ) -> None:
        if client_oid in self.s["orders"]:
            raise ExchangeError("duplicate clientOid")
        pos = self.s["pos"]
        if not pos or pos["symbol"] != symbol or pos["d"] != direction:
            raise ExchangeError("reduce-only without position")
        price = self._touch(symbol, -direction)
        done = qty if self.liquidity is None else min(qty, self.liquidity)
        filled = self._reduce(done, price) if done else D(0)
        self._record(client_oid, symbol, qty, filled, price)
        self._save()

    def cancel(self, client_oid: str) -> None:
        self.s["orders"][client_oid]["status"] = "cancelled"
        self._save()

    def cancel_protection(self, order_id: str) -> None:
        self.s["prot"] = [p for p in self.s["prot"] if p["id"] != order_id]
        self._save()
