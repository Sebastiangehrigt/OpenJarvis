"""``jarvis trading`` -- supervised demo and paper trading (never real money)."""

from __future__ import annotations

import json
import logging
import sys
import time
from pathlib import Path

import click


def _directory(mode: str) -> Path:
    from openjarvis.core.config import DEFAULT_CONFIG_DIR

    return Path(DEFAULT_CONFIG_DIR) / "trading" / mode


def _store(mode: str):
    from openjarvis.trading.store import Store

    return Store(_directory(mode))


def _log_to_stdout() -> None:
    """Own handler: the service log must not depend on --quiet/--verbose."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    service_log = logging.getLogger("openjarvis.trading")
    service_log.handlers = [handler]
    service_log.setLevel(logging.INFO)
    service_log.propagate = False


mode_option = click.option(
    "--mode",
    type=click.Choice(["paper", "demo"]),
    default="paper",
    show_default=True,
    help="paper: lokale Simulation ohne Konto. demo: Bitget Demo Trading.",
)


@click.group()
def trading() -> None:
    """Bitget-Handel mit Spielgeld: sechs Agenten und ein Supervisor."""


@trading.command()
@mode_option
@click.option("--ohne-filter", is_flag=True, help="Nur die Originalregeln handeln.")
def run(mode: str, ohne_filter: bool) -> None:
    """Handelsdienst im Vordergrund starten (Strg+C beendet ihn)."""
    from openjarvis.trading.bitget import DemoOnlyError
    from openjarvis.trading.service import Service, make_exchange
    from openjarvis.trading.store import AlreadyRunning

    store = _store(mode)
    try:
        exchange = make_exchange(mode, _directory(mode))
        _log_to_stdout()
        Service(exchange, store, confirm=not ohne_filter).run()
    except (DemoOnlyError, AlreadyRunning) as exc:
        raise click.ClickException(str(exc)) from exc


@trading.command()
@mode_option
def check(mode: str) -> None:
    """Zugang, Konto und Kontrakte nur lesend prüfen. Sendet keine Order."""
    from openjarvis.trading import rules
    from openjarvis.trading.bitget import DemoOnlyError
    from openjarvis.trading.models import ExchangeError
    from openjarvis.trading.service import make_exchange

    try:
        ex = make_exchange(mode, _directory(mode))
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
def selftest(mode: str) -> None:
    """Einmal öffnen, SL/TP an der Börse nachweisen, schließen, abrechnen."""
    from openjarvis.trading.bitget import DemoOnlyError
    from openjarvis.trading.models import ExchangeError
    from openjarvis.trading.service import make_exchange, run_selftest
    from openjarvis.trading.store import AlreadyRunning

    try:
        exchange = make_exchange(mode, _directory(mode))
        for line in run_selftest(exchange, _store(mode)):
            click.echo(line)
    except (DemoOnlyError, ExchangeError, AlreadyRunning, RuntimeError) as exc:
        raise click.ClickException(str(exc)) from exc


@trading.command()
@mode_option
def status(mode: str) -> None:
    """Zustand, Budget, Position, Trades und letzte Alarme anzeigen."""
    from openjarvis.trading.service import health

    store = _store(mode)
    trades = store.trades()
    click.echo(f"Status:    {store.status}  {store.get('lock_reason') or ''}")
    click.echo(f"Dienst:    {health(store)[1]}")
    click.echo(f"Budget:    {store.get('wallet_eur'):.2f} EUR (Spielgeld)")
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
def log(mode: str, limit: int) -> None:
    """Entscheidungen und Ereignisse als JSON-Zeilen ausgeben."""
    for e in reversed(_store(mode).events(limit)):
        click.echo(json.dumps(e, ensure_ascii=False))


@trading.command()
@mode_option
@click.argument("reason", default="manuell")
def kill(mode: str, reason: str) -> None:
    """Notabschaltung: Position schließen, keine neuen Einstiege."""
    _store(mode).kill(reason)
    click.echo(
        "Notabschaltung gespeichert. Der laufende Dienst schließt eine offene "
        "Position im nächsten Zyklus; läuft er nicht, beim nächsten Start."
    )


@trading.command()
@mode_option
@click.option("--reason", required=True, help="Begründung für das Protokoll.")
def unlock(mode: str, reason: str) -> None:
    """Sperre nach manueller Prüfung aufheben."""
    try:
        _store(mode).unlock(int(time.time() * 1000), reason)
    except RuntimeError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("Freigegeben.")


@trading.command()
@mode_option
def health(mode: str) -> None:
    """Exit-Code 1, wenn der Dienst nicht gesund ist (für Überwachung)."""
    from openjarvis.trading.service import health as check_health

    ok, text = check_health(_store(mode))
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
            directory = _directory("history") / f"{days}d"
            if refresh or not (directory / f"{rules.PAIRS[-1]}-5m.csv.gz").exists():
                bt.save(bt.download(market, days), directory)
            data = bt.load(directory)
            instruments = {s: market.instrument(s) for s in rules.PAIRS}
            result = bt.report(data, instruments, float(market.eur_usdt()))
    except ExchangeError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))
