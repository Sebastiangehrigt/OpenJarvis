"""Agent 6 (Überwachung): reconciles the exchange with the local journal."""

from __future__ import annotations

from decimal import Decimal

from openjarvis.trading import rules
from openjarvis.trading import store as st
from openjarvis.trading.execution import ExecutionAgent
from openjarvis.trading.models import Exchange, ExchangeError, Protection

RESULT_WAIT_MS = 300_000


class MonitoringAgent:
    name = "ueberwachung"

    def __init__(
        self, exchange: Exchange, store: st.Store, execution: ExecutionAgent
    ) -> None:
        self.ex, self.store, self.execution = exchange, store, execution

    def run(self) -> bool:
        """One full comparison. True only when flat, clean and unlocked."""
        self.execution.settle()
        pos = self.store.get("position")
        positions = self.ex.positions()
        now = self.ex.now_ms()
        pending = {o["client_oid"]: o["symbol"] for o in self.store.unresolved()}

        for p in positions:
            if not (pos and p.symbol == pos["symbol"]) and (
                p.symbol not in pending.values()
            ):
                self.store.lock(f"Fremde Position in {p.symbol}", now)
        for order in self.ex.open_orders():
            if order.client_oid in pending:
                continue
            if self.store.known(order.client_oid):
                self.store.event(now, "WARN", "orphan_order", {"o": order.client_oid})
                self.ex.cancel(order.client_oid)
            else:
                self.store.lock(f"Fremde Order in {order.symbol}", now)

        if pos:
            self._watch(pos, any(p.symbol == pos["symbol"] for p in positions))
        elif not pending and not positions:
            self._sweep(self.ex.protections(), now)
        return (
            self.store.status == st.RUNNING
            and not self.store.unresolved()
            and not self.store.get("position")
        )

    def _watch(self, pos: dict, is_open: bool) -> None:
        if not is_open:
            self._finish(pos)
        elif self.store.status == st.KILLED:
            self.execution.close("Notabschaltung")
        elif rules.time_exit_due(pos["signal_bar"], self.ex.now_ms()):
            self.execution.close("Zeitlimit")
        else:
            actual = self.execution.actual(pos)
            if actual and actual.qty < Decimal(pos["qty"]):
                self.execution.close("Rest nach Teilschließung")
            elif actual and actual.qty > Decimal(pos["qty"]):
                self.store.lock("Position größer als eigene Order", self.ex.now_ms())
                self.execution.close("Position größer als eigene Order")
            else:
                self.execution.protect()
        pos = self.store.get("position")
        if pos and self.execution.actual(pos) is None:
            self._finish(pos)

    def _finish(self, pos: dict) -> None:
        """Book the exchange's own net result once the position is gone."""
        now = self.ex.now_ms()
        if self.store.unresolved():
            return
        matches = [
            c
            for c in self.ex.closed_positions(pos["symbol"], pos["opened"] - 5000)
            if c.direction == pos["direction"]
            and c.qty == Decimal(pos["qty"])
            and c.closed_ts >= pos["opened"]
        ]
        if len(matches) != 1:
            flat_since = pos.get("flat_since")
            if flat_since is None:
                self.store.put("position", {**pos, "flat_since": now})
            elif now - flat_since > RESULT_WAIT_MS:
                self.store.lock("Ergebnis nicht eindeutig belegbar", now)
            return
        closed = matches[0]
        gross = closed.direction * (closed.exit - closed.entry) * closed.qty
        gap = abs(gross - closed.fees - closed.net)
        if gap > abs(closed.funding) + closed.entry * closed.qty * Decimal("0.0005"):
            self.store.lock("Abrechnung der Börse nicht plausibel", now)
        try:
            fx = self.ex.eur_usdt()
        except ExchangeError:
            fx = Decimal(pos["eur_usdt"])
        net = float(closed.net / fx)
        wallet = self.store.book_trade(
            pos["entry_oid"],
            net,
            {
                "symbol": pos["symbol"],
                "direction": pos["direction"],
                "qty": pos["qty"],
                "entry": str(closed.entry),
                "exit": str(closed.exit),
                "net_usdt": str(closed.net),
                "fees_usdt": str(closed.fees),
                "funding_usdt": str(closed.funding),
                "eur_usdt": str(fx),
            },
            now,
        )
        # As in the original, the bar of the exit is not scanned for signals.
        exit_bar = closed.closed_ts // rules.STEP * rules.STEP
        self.store.put("last_bar", max(self.store.get("last_bar", 0), exit_bar))
        self.store.event(now, "INFO", "trade", {"net_eur": net, "wallet": wallet})
        if wallet <= rules.HALT_EUR:
            self.store.lock("Verlustgrenze erreicht", now)

    def _sweep(self, leftovers: list[Protection], now: int) -> None:
        """Flat account: remove our stale TP/SL orders, lock on foreign ones."""
        if not leftovers:
            return
        ours = {
            (r[0], Decimal(level))
            for r in self.store.db.execute(
                "SELECT symbol, json_extract(payload,'$.stop'),"
                " json_extract(payload,'$.target') FROM orders"
                " WHERE purpose='entry' ORDER BY created DESC LIMIT 50"
            )
            for level in r[1:]
        }
        for p in leftovers:
            levels = {(p.symbol, x) for x in (p.stop, p.target) if x is not None}
            if levels and levels <= ours:
                self.store.event(now, "WARN", "orphan_protection", {"id": p.order_id})
                self.ex.cancel_protection(p.order_id)
            else:
                self.store.lock(f"Fremde Strategie-Order in {p.symbol}", now)
