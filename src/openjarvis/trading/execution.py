"""Agent 5 (Ausführung): the only component that writes orders."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import asdict
from decimal import Decimal

from openjarvis.trading import store as st
from openjarvis.trading.models import (
    FINAL,
    EntryPlan,
    Exchange,
    ExchangeError,
    Order,
    OrderNotFound,
    Position,
)

# The matching engine drops orders older than RECEIVE_WINDOW_MS (5 s). An ID
# that is still unknown long after that can never fill any more.
ENTRY_QUARANTINE_MS = 120_000
CLOSE_QUARANTINE_MS = 15_000
UNVERIFIED_LIMIT_MS = 60_000


class ExecutionAgent:
    name = "ausfuehrung"

    def __init__(
        self,
        exchange: Exchange,
        store: st.Store,
        sleep: Callable[[float], None] = time.sleep,
        polls: int = 5,
    ) -> None:
        self.ex, self.store, self.sleep, self.polls = exchange, store, sleep, polls

    # -- sending ------------------------------------------------------------
    def _send(self, oid: str, action: Callable[[], None]) -> None:
        """Send once. Whatever goes wrong, the ID is queried, never re-sent."""
        try:
            action()
        except ExchangeError as exc:
            now = self.ex.now_ms()
            self.store.set_order(oid, "UNKNOWN", now)
            self.store.event(now, "WARN", "send_unclear", {"oid": oid, "error": exc})
        else:
            self.store.set_order(oid, "ACK", self.ex.now_ms())

    def open(self, plan: EntryPlan) -> bool:
        """Place one entry. False when this signal was already used."""
        if self.store.status != st.RUNNING:
            raise RuntimeError("Einstieg gesperrt")
        if self.store.unresolved() or self.store.get("position"):
            raise RuntimeError("Position oder ungeklärte Order vorhanden")
        now = self.ex.now_ms()
        payload = {k: str(v) for k, v in asdict(plan).items()}
        if not self.store.journal(plan.client_oid, "entry", plan.symbol, payload, now):
            self.store.event(now, "WARN", "duplicate_signal", {"oid": plan.client_oid})
            return False
        self._send(plan.client_oid, lambda: self.ex.place_entry(plan))
        self.settle()
        return True

    def close(self, reason: str) -> None:
        """Close our position reduce-only; one attempt in flight at a time."""
        pos = self.store.get("position")
        if not pos or any(o["purpose"] == "close" for o in self.store.unresolved()):
            return
        actual = self.actual(pos)
        if actual is None:
            return
        base = pos["entry_oid"].removesuffix("-e")
        oid = f"{base}-x{self.store.count_orders(base + '-x%')}"
        now = self.ex.now_ms()
        payload = {"reason": reason, "qty": str(actual.qty)}
        self.store.journal(oid, "close", pos["symbol"], payload, now)
        self.store.event(now, "WARN", "closing", {"oid": oid, **payload})
        self._send(
            oid,
            lambda: self.ex.place_close(
                oid, actual.symbol, actual.direction, actual.qty
            ),
        )
        self.settle()

    # -- settling -----------------------------------------------------------
    def settle(self) -> None:
        """Bring every unresolved order to a proven final state if possible."""
        for row in self.store.unresolved():
            self._settle_one(row)

    def _settle_one(self, row: dict) -> None:
        oid, order = row["client_oid"], None
        for attempt in range(self.polls):
            if attempt:
                self.sleep(0.5)
            try:
                order = self.ex.order(oid)
            except OrderNotFound:
                continue
            except ExchangeError as exc:
                self.store.event(
                    self.ex.now_ms(), "WARN", "order_read_failed", {"error": exc}
                )
                continue
            if row["purpose"] == "entry" and order.filled > 0:
                self._adopt(row, order)
            if order.status in FINAL:
                self.store.set_order(
                    oid, order.status.upper(), self.ex.now_ms(), str(order.filled)
                )
                self.store.event(
                    self.ex.now_ms(),
                    "INFO",
                    "order_final",
                    {"oid": oid, "status": order.status, "filled": order.filled},
                )
                return
        if order is not None:
            # An IOC/market order must not rest. The next cycle re-reads it.
            self.ex.cancel(oid)
            return
        self._expire(row)

    def _expire(self, row: dict) -> None:
        now = self.ex.now_ms()
        entry = row["purpose"] == "entry"
        wait = ENTRY_QUARANTINE_MS if entry else CLOSE_QUARANTINE_MS
        if now - row["created"] < wait:
            return
        # Needs one clean "not found" plus a clean, matching position list.
        try:
            self.ex.order(row["client_oid"])
            return
        except OrderNotFound:
            pass
        if entry and any(p.symbol == row["symbol"] for p in self.ex.positions()):
            self.store.lock("Position ohne auffindbare Einstiegsorder", now)
            return
        self.store.set_order(row["client_oid"], "NEVER_ARRIVED", now)
        self.store.event(now, "WARN", "order_never_arrived", {"oid": row["client_oid"]})

    def _adopt(self, row: dict, order: Order) -> None:
        """Record the (partial) fill, then prove its protection at once."""
        plan = row["payload"]
        previous = self.store.get("position") or {}
        self.store.put(
            "position",
            {
                "entry_oid": row["client_oid"],
                "symbol": row["symbol"],
                "direction": int(plan["direction"]),
                "qty": str(order.filled),
                "entry": str(order.avg_price),
                "stop": plan["stop"],
                "target": plan["target"],
                "signal_bar": int(plan["signal_bar"]),
                "eur_usdt": plan["eur_usdt"],
                "opened": row["created"],
                "strategy": plan.get("strategy", "original"),
                "checked": previous.get("checked", int(plan["signal_bar"])),
                "verified": previous.get("verified", False),
            },
        )
        self.protect()

    # -- protection -----------------------------------------------------------
    def actual(self, pos: dict) -> Position | None:
        found = [p for p in self.ex.positions() if p.symbol == pos["symbol"]]
        if len(found) > 1:
            raise ExchangeError("Mehrere Positionen im selben Kontrakt")
        return found[0] if found else None

    def covered(self, pos: dict, actual: Position) -> bool:
        """SL and TP at the planned levels must each cover the full quantity."""
        stop = target = Decimal(0)
        for p in self.ex.protections():
            if (p.symbol, p.direction) != (actual.symbol, actual.direction):
                continue
            if p.stop == Decimal(pos["stop"]):
                stop += p.qty
            if p.target == Decimal(pos["target"]):
                target += p.qty
        return min(stop, target) >= actual.qty

    def protect(self) -> bool:
        """Close and lock unless exchange-side SL and TP are proven."""
        pos = self.store.get("position")
        try:
            for attempt in range(3):
                if attempt:
                    self.sleep(0.5)
                actual = self.actual(pos)
                if actual is None:
                    return True  # already closed, or the fill is not visible yet
                if (
                    actual.direction == pos["direction"]
                    and actual.isolated
                    and actual.leverage == 2
                    and self.covered(pos, actual)
                ):
                    if not pos["verified"]:
                        self.store.put("position", {**pos, "verified": True})
                    return True
        except ExchangeError:
            now = self.ex.now_ms()
            if pos["verified"] or now - pos["opened"] < UNVERIFIED_LIMIT_MS:
                raise
            reason = "Schutz nicht nachweisbar"
        else:
            reason = "Schutz fehlt oder Position weicht ab"
        self.store.lock(reason, self.ex.now_ms())
        self.close(reason)
        return False
