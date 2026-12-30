"""Long-running local service: process lock, heartbeat, watchdog, clean stop."""

from __future__ import annotations

import logging
import os
import signal
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from decimal import Decimal
from pathlib import Path

from openjarvis.trading import rules
from openjarvis.trading.analysis import Veto
from openjarvis.trading.bitget import BitgetDemo, BitgetPublic, DemoOnlyError
from openjarvis.trading.models import Exchange, ExchangeError
from openjarvis.trading.paper import PaperExchange
from openjarvis.trading.store import Store
from openjarvis.trading.supervisor import Supervisor
from openjarvis.trading.trend import TrendRules

logger = logging.getLogger("openjarvis.trading")
POLL_SECONDS = 30
STALL_SECONDS = 300
EXIT_STALLED = 70


def make_exchange(mode: str, directory: Path, capital: float | None = None) -> Exchange:
    """``capital`` (EUR) sets the whole paper account; default 1000 USDT."""
    if mode == "paper":
        market, path = BitgetPublic(), directory / "paper.json"
        if capital is None or path.exists():
            return PaperExchange(market, path)
        balance = Decimal(str(capital)) * market.eur_usdt()
        return PaperExchange(market, path, str(balance.quantize(Decimal("0.01"))))
    if mode == "demo":
        return BitgetDemo.from_env()
    raise DemoOnlyError(f"Modus {mode!r} ist nicht verfügbar.")


def health(store: Store, max_age: int = 180) -> tuple[bool, str]:
    beat = store.read_heartbeat()
    if beat is None:
        return False, "Kein Heartbeat"
    age = time.time() - beat["ts"] / 1000
    if age > max_age:
        return False, f"Heartbeat {age:.0f} s alt"
    if beat.get("errors", 0) >= 5:
        return False, f"{beat['errors']} Fehler in Folge"
    return True, f"{beat['status']}, Heartbeat {age:.0f} s alt"


def run_selftest(
    exchange: Exchange, store: Store, sleep: Callable[[float], None] = time.sleep
) -> Iterator[str]:
    """Drive the real execution path once, without waiting for a signal."""
    store.acquire()
    try:
        if isinstance(exchange, BitgetDemo):
            from openjarvis.trading.preflight import check_demo_account

            identity = exchange.selftest_identity()
            bound = store.get("demo_account_identity")
            if bound is not None and bound != identity:
                raise RuntimeError("Demo-Zugang passt nicht zum vorhandenen Journal")
            # A failed or interrupted re-test invalidates the old receipt.
            store.put("demo_selftest_identity", None)
            if store.get("position") or store.unresolved():
                raise RuntimeError("Erst offene Demo-Positionen und Orders abgleichen")
            check_demo_account(exchange)
            # Binding precedes the first order so this account can be reconciled
            # even if the demo selftest is interrupted before the receipt exists.
            store.put("demo_account_identity", identity)
        sup = Supervisor(exchange, store, sleep=sleep)
        if not sup.monitoring.run():
            raise RuntimeError("Konto nicht leer oder Handel gesperrt (siehe status)")
        yield "1/4 Abgleich sauber"
        bar = exchange.now_ms() // rules.STEP * rules.STEP
        plan = None
        for symbol in rules.PAIRS:
            price = float(exchange.quote(symbol).ask)
            try:
                plan = sup.risk.plan(symbol, 1, price, bar, store.get("wallet_eur"))
                break
            except Veto as veto:
                yield f"    {symbol}: {veto}"
        if plan is None:
            raise RuntimeError("Risikoprüfung hat alle Kontrakte abgelehnt")
        sup.execution.open(plan)
        pos = store.get("position")
        if not pos:
            raise RuntimeError("Keine Ausführung (IOC) oder ungeklärt, siehe log")
        yield f"2/4 Geöffnet: {pos['qty']} {pos['symbol']} zu {pos['entry']}"
        proven = pos["verified"] and store.status == "RUNNING"
        verdict = "nachgewiesen" if proven else "NICHT nachweisbar"
        yield f"3/4 SL/TP an der Börse {verdict}"
        for _ in range(15):
            sup.execution.close("Selbsttest")
            sup.monitoring.run()
            if store.get("position") is None:
                break
            sleep(2)
        else:
            raise RuntimeError(
                "Abrechnung fehlt – Dienst starten, er gleicht weiter ab"
            )
        yield f"4/4 Geschlossen, netto {store.trades()[-1]['net_eur']:.4f} EUR"
        if not proven or store.status != "RUNNING" or store.unresolved():
            raise RuntimeError("Schutz nicht nachgewiesen – Handel bleibt gesperrt")
        if isinstance(exchange, BitgetDemo):
            store.put("demo_selftest_identity", exchange.selftest_identity())
            yield "Demo-Selbsttest bestätigt. Nur dieser Zugang ist freigegeben."
    finally:
        store.release()


class Service:
    def __init__(
        self,
        exchange: Exchange,
        store: Store,
        *,
        confirm: bool = True,
        trend_rules: TrendRules | None = None,
        poll: float = POLL_SECONDS,
        abort: Callable[[int], None] = os._exit,
        stall: float = STALL_SECONDS,
    ) -> None:
        self.store, self.poll, self.abort, self.stall = store, poll, abort, stall
        self.exchange = exchange
        self.supervisor = Supervisor(
            exchange, store, confirm=confirm, trend_rules=trend_rules
        )
        self.stop = threading.Event()
        self.errors = 0
        self._progress = time.monotonic()

    def once(self) -> str:
        """One guarded cycle; errors never open risk and never end the loop."""
        try:
            result = self.supervisor.tick()
            self.errors = 0
        except (ExchangeError, sqlite3.Error, RuntimeError) as exc:
            self.errors += 1
            result = f"Fehler: {exc}"
        except Exception as exc:  # noqa: BLE001 - unknown state: lock, keep watching
            self.errors += 1
            result = f"Interner Fehler: {type(exc).__name__}"
            logger.exception("Interner Fehler")
            self.store.lock(result, int(time.time() * 1000))
        if self.errors in (1, 5) or (self.errors and self.errors % 100 == 0):
            level = "ALARM" if self.errors >= 5 else "WARN"
            try:
                self.store.event(
                    int(time.time() * 1000),
                    level,
                    "cycle_failed",
                    {"errors": self.errors, "detail": result},
                )
            except sqlite3.Error:
                logger.critical("Journal nicht beschreibbar: %s", result)
        if self.errors and hasattr(self.exchange, "resync_clock"):
            self.exchange.resync_clock()
        return result

    def _watchdog(self) -> None:
        """Hard exit when the loop hangs; the service manager restarts it."""
        while not self.stop.wait(min(10, self.stall / 4)):
            if time.monotonic() - self._progress > self.stall:
                logger.critical("Handelsschleife hängt – Prozess wird beendet")
                self.abort(EXIT_STALLED)
                return

    def run(self) -> None:
        self.store.acquire()
        try:
            for sig in (signal.SIGTERM, signal.SIGINT):
                if threading.current_thread() is threading.main_thread():
                    signal.signal(sig, lambda *_: self.stop.set())
            threading.Thread(target=self._watchdog, daemon=True).start()
            while not self.stop.is_set():
                result = self.once()
                self._progress = time.monotonic()
                self.store.heartbeat(
                    int(time.time() * 1000), errors=self.errors, last=result
                )
                logger.info("%s", result)
                self.stop.wait(
                    min(self.poll * 2 ** min(max(self.errors - 1, 0), 2), 120)
                )
        finally:
            # An open position keeps its exchange-side SL/TP while we are down.
            self.store.release()
