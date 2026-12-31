"""Public, point-in-time market review; deliberately cannot execute an order."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from datetime import datetime, timezone

import httpx

from openjarvis.trading import indicators as ind
from openjarvis.trading import rules
from openjarvis.trading.analysis import MAX_FUNDING, MAX_SPREAD, WINDOW
from openjarvis.trading.bitget import INTERVALS, BitgetPublic
from openjarvis.trading.models import ExchangeError
from openjarvis.trading.rules import Row
from openjarvis.trading.trend import TrendRules

REFERENCE_RULE = "4H/N55/2ATR/trend+technik"
NO_TRADE_REASON = (
    "Kein nachgewiesener Gewinnvorteil: Die bisherige Referenzstrategie "
    "verlor in beiden unabhängigen historischen Prüfzeiträumen nach Kosten. "
    "Ein aktuelles Regelsignal ist kein Gewinnnachweis."
)


def _utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(
        timespec="seconds"
    )


def _latest_closed(rows: list[Row], interval: str, now: int) -> None:
    step = INTERVALS[interval]
    if not rows or rows[-1][0] != (now // step - 1) * step:
        raise ExchangeError("Neueste geschlossene Kerze fehlt")


def public_market_review(
    symbol: str,
    *,
    transport: httpx.BaseTransport | None = None,
    clock: Callable[[], float] = time.time,
) -> dict:
    """Read public data only. No account, order plan, position or execution."""
    if symbol not in rules.PAIRS:
        raise ValueError("Nur BTCUSDT, ETHUSDT und SOLUSDT werden ausgewertet")
    market = BitgetPublic(transport=transport, clock=clock)
    try:
        # Use the real market, not BitgetDemo. All of these calls are GET.
        short = market.candles(symbol, "5m", WINDOW)
        rows = market.candles(symbol, "4H", WINDOW)
        daily = market.candles(symbol, "1D", WINDOW)
        funding = market.funding(symbol)
        ticker = market.public_ticker(symbol)
        now = market.now_ms()
        for interval, series in (("5m", short), ("4H", rows), ("1D", daily)):
            _latest_closed(series, interval, now)
        if not -1000 <= now - ticker.ts <= 15_000:
            raise ExchangeError("Kursdaten bei Berichtserstellung nicht mehr aktuell")
        if not (
            math.isfinite(funding.rate)
            and abs(funding.rate) <= 1
            and 0 < funding.next_ts - now <= 24 * 3_600_000
        ):
            raise ExchangeError("Ungültige oder veraltete Funding-Daten")

        rule = TrendRules.from_name(REFERENCE_RULE)
        direction = rule.breakout(rows)
        checks = rule.reports(direction, rows, daily) if direction else []
        # The experimental reference rule is evaluated as evidence only.
        # Never construct an EntryPlan, query an account, or invoke a supervisor.
        closes = [r[4] for r in rows]
        daily_closes = [r[4] for r in daily]
        spread = float((ticker.ask - ticker.bid) / ticker.bid)
        warnings = [
            "Momentaufnahme, keine ausführbare Order; Preise können sich ändern.",
            "Kontostand, Positionsrisiko und persönliche Gebühren sind unbekannt.",
        ]
        if spread > MAX_SPREAD:
            warnings.append("Spread liegt über der bisherigen Testgrenze.")
        if abs(funding.rate) > MAX_FUNDING:
            warnings.append("Funding liegt über der bisherigen Testgrenze.")
        if not direction:
            warnings.append("Kein Ausbruch der Referenzregel in der letzten 4H-Kerze.")
        elif not all(report.ok for report in checks):
            warnings.append("Mindestens ein zusätzlicher Regel-Check widerspricht.")

        return {
            "symbol": symbol,
            "quelle": "Bitget öffentliche USDT-FUTURES-Marktdaten (kein Demo-Kurs)",
            "abgerufen_utc": _utc(now),
            "bewertung": "KEINE HANDELSFREIGABE",
            "grund": NO_TRADE_REASON,
            "marktdaten": {
                "ticker_utc": _utc(ticker.ts),
                "letzter_kurs_usdt": str(ticker.last),
                "bid_usdt": str(ticker.bid),
                "ask_usdt": str(ticker.ask),
                "spread_prozent": spread * 100,
                "volumen_24h_bitget": str(ticker.volume_24h),
                "turnover_24h_bitget": str(ticker.turnover_24h),
                "letzte_5m_kerze_geschlossen_utc": _utc(
                    short[-1][0] + INTERVALS["5m"]
                ),
                "volumen_letzte_5m_basiscoin": short[-1][5],
                "funding_prozent": funding.rate * 100,
                "funding_naechstes_update_utc": _utc(funding.next_ts),
            },
            "geschlossene_kerzen": {
                "4h_geschlossen_utc": _utc(rows[-1][0] + INTERVALS["4H"]),
                "1d_geschlossen_utc": _utc(daily[-1][0] + INTERVALS["1D"]),
                "4h_rsi14": ind.rsi(closes),
                "4h_ema20": ind.ema(closes, 20),
                "4h_ema50": ind.ema(closes, 50),
                "4h_atr14": ind.atr(rows),
                "4h_volumenfaktor_zu_median_20": ind.volume_ratio(rows),
                "1d_ema20": ind.ema(daily_closes, 20),
                "1d_ema50": ind.ema(daily_closes, 50),
            },
            "referenzregel_nur_beobachtung": {
                "name": REFERENCE_RULE,
                "kanalausbruch": {
                    -1: "unterhalb", 0: "keiner", 1: "oberhalb"
                }[direction],
                "zusatzchecks": [
                    {"check": r.agent, "regel_erfuellt": r.ok, "hinweise": r.reasons}
                    for r in checks
                ],
            },
            "warnhinweise": warnings,
            "persoenliche_entscheidung": (
                "Nur selbst in der offiziellen Bitget-Oberfläche prüfen und "
                "entscheiden; der Bericht öffnet oder schließt keine Position."
            ),
        }
    finally:
        market.close()
