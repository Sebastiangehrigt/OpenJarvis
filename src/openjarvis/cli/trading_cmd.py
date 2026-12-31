"""``jarvis trading`` -- supervised demo and paper trading (never real money)."""

from __future__ import annotations

import functools
import json
import logging
import re
import sys
import time
from pathlib import Path

import click


class Account(str):
    """``paper`` or ``demo`` plus the capital; each has its own directory."""

    capital: float | None = None
    experiment: str | None = None

    @property
    def directory(self) -> Path:
        from openjarvis.core.config import DEFAULT_CONFIG_DIR

        # Demo always uses one journal, also for the explicit 50-EUR label.
        name = (
            self if self == "demo" or self.capital is None else f"{self}-{self.capital:g}"
        )
        directory = Path(DEFAULT_CONFIG_DIR) / "trading" / name
        if self.experiment is not None:
            if self != "paper" or not re.fullmatch(
                r"[a-z0-9][a-z0-9-]{0,47}", self.experiment
            ):
                raise ValueError("Ungültiges Paper-Experiment")
            directory = directory / "experiments" / self.experiment
        return directory

    def store(self):
        from openjarvis.trading.rules import BUDGET_EUR
        from openjarvis.trading.store import Store

        # The 50-EUR demo total is 20 EUR tradable plus 30 EUR protected.
        # Never reset the demo wallet or create a separate ledger for the label.
        budget = BUDGET_EUR if self == "demo" else self.capital or BUDGET_EUR
        return Store(self.directory, budget)

    def exchange(self):
        from openjarvis.trading.service import make_exchange

        return make_exchange(str(self), self.directory, self.capital)


def _log_to_stdout() -> None:
    """Own handler: the service log must not depend on --quiet/--verbose."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    service_log = logging.getLogger("openjarvis.trading")
    service_log.handlers = [handler]
    service_log.setLevel(logging.INFO)
    service_log.propagate = False


def mode_option(command):
    """Add ``--mode`` and ``--kapital`` and pass them on as one ``Account``."""

    @click.option(
        "--mode",
        type=click.Choice(["paper", "demo"]),
        default="paper",
        show_default=True,
        help="paper: lokale Simulation ohne Konto. demo: Bitget Demo Trading.",
    )
    @click.option(
        "--kapital",
        type=click.FloatRange(35, 10_000),
        help="Virtuelles Kapital in EUR. Demo: nur 50 (20 handelbar, 30 Reserve).",
    )
    @click.option(
        "--experiment",
        help="Getrenntes Paper-Journal: Kleinbuchstaben, Zahlen, Bindestrich.",
    )
    @functools.wraps(command)
    def wrapper(mode: str, kapital: float | None, experiment: str | None, **kwargs):
        if experiment is not None and (
            mode != "paper" or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", experiment)
        ):
            raise click.UsageError(
                "--experiment erlaubt nur Paper-Modus und sichere Namen."
            )
        if mode == "demo" and kapital not in (None, 50.0):
            raise click.UsageError("Demo erlaubt nur 50 EUR (20 handelbar, 30 Reserve).")
        account = Account(mode)
        account.capital = kapital
        account.experiment = experiment
        return command(mode=account, **kwargs)

    return wrapper


@click.group()
def trading() -> None:
    """Bitget-Handel mit Spielgeld: sechs Agenten und ein Supervisor."""


@trading.command()
@click.option(
    "--symbol",
    required=True,
    type=click.Choice(["BTCUSDT", "ETHUSDT", "SOLUSDT"], case_sensitive=False),
    help="Nur öffentliche Marktdaten dieses Symbols analysieren.",
)
def analyze(symbol: str) -> None:
    """Aktuelles Marktbild, ohne Konto, Geheimnisse oder Handelsfreigabe."""
    from openjarvis.trading.manual_analysis import public_market_review

    try:
        # Construct the entire report before printing anything. Unreadable or
        # stale data must never leave a partial decision on the console.
        result = public_market_review(symbol.upper())
        report = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False)
    except Exception as exc:  # noqa: BLE001 - malformed market data must fail closed
        raise click.ClickException(
            f"KEINE HANDELSFREIGABE: Marktdaten nicht verifizierbar "
            f"({type(exc).__name__})."
        ) from None
    click.echo(report)


@trading.command()
@mode_option
@click.option("--ohne-filter", is_flag=True, help="Nur die Originalregeln handeln.")
@click.option(
    "--strategie",
    default="original",
    show_default=True,
    help='"original" oder Trendregel, z. B. "4H/N20/2ATR/trend".',
)
def run(mode: Account, ohne_filter: bool, strategie: str) -> None:
    """Handelsdienst im Vordergrund starten (Strg+C beendet ihn)."""
    from openjarvis.trading.bitget import DemoOnlyError
    from openjarvis.trading.models import ExchangeError
    from openjarvis.trading.service import Service
    from openjarvis.trading.store import AlreadyRunning
    from openjarvis.trading.trend import TrendRules

    store = mode.store()
    try:
        trend = None if strategie == "original" else TrendRules.from_name(strategie)
        exchange = mode.exchange()
        _log_to_stdout()
        Service(exchange, store, confirm=not ohne_filter, trend_rules=trend).run()
    except (DemoOnlyError, AlreadyRunning, ExchangeError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc


@trading.command()
@mode_option
def check(mode: Account) -> None:
    """Zugang, Konto und Kontrakte nur lesend prüfen. Sendet keine Order."""
    from openjarvis.trading import rules
    from openjarvis.trading.bitget import DemoOnlyError
    from openjarvis.trading.models import ExchangeError
    from openjarvis.trading.preflight import check_demo_account

    try:
        ex = mode.exchange()
        if str(mode) == "demo":
            check_demo_account(ex)
            click.echo("DEMO-Bereitschaft: OK (nur gelesen, keine Order)")
            click.echo("Als Nächstes: selftest --mode demo")
            return
        account = ex.account()
        click.echo(f"Konto: {account}")
        click.echo(f"USDT je EUR: {ex.eur_usdt()}")
        for symbol in rules.PAIRS:
            click.echo(f"{ex.instrument(symbol)} Gebühr {ex.taker_fee(symbol)}")
            click.echo(f"  {ex.quote(symbol)} {ex.funding(symbol)}")
        click.echo(
            f"Positionen: {ex.positions()} Orders: {ex.open_orders()}"
            f" TP/SL: {ex.protections()}"
        )
    except (DemoOnlyError, ExchangeError) as exc:
        raise click.ClickException(str(exc)) from exc


@trading.command()
@mode_option
@click.confirmation_option(
    prompt="Eine kleine Spielgeld-Position öffnen und schließen?"
)
def selftest(mode: Account) -> None:
    """Einmal öffnen, SL/TP an der Börse nachweisen, schließen, abrechnen."""
    from openjarvis.trading.bitget import DemoOnlyError
    from openjarvis.trading.models import ExchangeError
    from openjarvis.trading.service import run_selftest
    from openjarvis.trading.store import AlreadyRunning

    try:
        exchange = mode.exchange()
        for line in run_selftest(exchange, mode.store()):
            click.echo(line)
    except (DemoOnlyError, ExchangeError, AlreadyRunning, RuntimeError) as exc:
        raise click.ClickException(str(exc)) from exc


@trading.command()
@mode_option
def status(mode: Account) -> None:
    """Zustand, Budget, Position, Trades und letzte Alarme anzeigen."""
    from openjarvis.trading.service import health

    store = mode.store()
    trades = store.trades()
    click.echo(f"Status:    {store.status}  {store.get('lock_reason') or ''}")
    click.echo(f"Dienst:    {health(store)[1]}")
    wallet = store.get("wallet_eur")
    if str(mode) == "demo":
        from openjarvis.trading.rules import RESERVE_EUR

        click.echo(f"Gesamt:    {wallet + RESERVE_EUR:.2f} EUR (virtuell)")
        click.echo(
            f"Budget:    {wallet:.2f} EUR (Spielgeld, ohne {RESERVE_EUR:g} EUR Reserve)"
        )
    else:
        click.echo(f"Budget:    {wallet:.2f} EUR (Spielgeld)")
    click.echo(f"Position:  {store.get('position') or 'keine'}")
    click.echo(f"Ungeklärt: {len(store.unresolved())} Orders")
    click.echo(
        f"Trades:    {len(trades)}, netto {sum(t['net_eur'] for t in trades):.2f}"
    )
    for e in store.events(5, "ALARM"):
        stamp = time.strftime("%F %T", time.localtime(e["ts"] / 1000))
        click.echo(f"ALARM {stamp} {e['kind']} {e['data']}")


@trading.command()
@mode_option
@click.option("--limit", default=20, show_default=True)
def log(mode: Account, limit: int) -> None:
    """Entscheidungen und Ereignisse als JSON-Zeilen ausgeben."""
    for e in reversed(mode.store().events(limit)):
        click.echo(json.dumps(e, ensure_ascii=False))


@trading.command()
@mode_option
@click.argument("reason", default="manuell")
def kill(mode: Account, reason: str) -> None:
    """Notabschaltung: Position schließen, keine neuen Einstiege."""
    mode.store().kill(reason)
    click.echo(
        "Notabschaltung gespeichert. Der laufende Dienst schließt eine offene "
        "Position im nächsten Zyklus; läuft er nicht, beim nächsten Start."
    )


@trading.command()
@mode_option
@click.option("--reason", required=True, help="Begründung für das Protokoll.")
def unlock(mode: Account, reason: str) -> None:
    """Sperre nach manueller Prüfung aufheben."""
    try:
        mode.store().unlock(int(time.time() * 1000), reason)
    except RuntimeError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("Freigegeben.")


@trading.command()
@mode_option
def health(mode: Account) -> None:
    """Exit-Code 1, wenn der Dienst nicht gesund ist (für Überwachung)."""
    from openjarvis.trading.service import health as check_health

    ok, text = check_health(mode.store())
    click.echo(text)
    sys.exit(0 if ok else 1)


@trading.command()
@click.option("--days", default=180, show_default=True, help="Länge der Historie.")
@click.option("--synthetic", is_flag=True, help="Zufallsdaten statt Bitget-Historie.")
@click.option("--refresh", is_flag=True, help="Historie neu laden.")
def backtest(days: int, synthetic: bool, refresh: bool) -> None:
    """Backtest mit separatem Prüfzeitraum; Ergebnis als JSON."""
    from openjarvis.trading import backtest as bt
    from openjarvis.trading import rules
    from openjarvis.trading.bitget import BitgetPublic
    from openjarvis.trading.models import ExchangeError

    if days < 40:
        raise click.ClickException("Mindestens 40 Tage nötig (17 Tage Vorlauf).")
    try:
        if synthetic:
            data = bt.synthetic(days * 288)
            result = bt.report(data, bt.SYNTHETIC_INSTRUMENTS, 1.17)
        else:
            market = BitgetPublic()
            directory = Account("history").directory / f"{days}d"
            if refresh or not (directory / f"{rules.PAIRS[-1]}-5m.csv.gz").exists():
                bt.save(bt.download(market, days), directory)
            data = bt.load(directory)
            instruments = {s: market.instrument(s) for s in rules.PAIRS}
            result = bt.report(data, instruments, float(market.eur_usdt()))
    except ExchangeError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))
