"""Agents 1-4: Marktdaten, Technik, Trend, Risiko.

All are deterministic and read-only. The original breakout rule alone creates
signals; Technik and Trend can only reject one, never create or enlarge it.
Their thresholds are textbook values fixed before the first backtest.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from openjarvis.trading import indicators as ind
from openjarvis.trading import rules
from openjarvis.trading.bitget import BitgetDemo
from openjarvis.trading.models import (
    EntryPlan,
    Exchange,
    ExchangeError,
    Instrument,
    ceil_to,
    floor_to,
)
from openjarvis.trading.rules import Row

WINDOW = 100  # bars per interval, live and in the backtest
TREND_INTERVALS = {"15m": 900_000, "1H": 3_600_000, "4H": 14_400_000}
MAX_SPREAD = 0.0005
MAX_FUNDING = 0.0005
ALLOWED_PERMISSIONS = frozenset({"uta_trade"})


@dataclass
class Report:
    agent: str
    ok: bool
    reasons: list[str] = field(default_factory=list)
    data: dict = field(default_factory=dict)


class Veto(Exception):
    pass


class MarketDataAgent:
    """Agent 1: complete, synchronous, closed bars or nothing."""

    name = "marktdaten"

    def __init__(self, exchange: Exchange) -> None:
        self.ex = exchange

    def snapshot(self, bar: int, interval: str = "5m") -> dict[str, list[Row]]:
        markets = {s: self.ex.candles(s, interval, WINDOW) for s in rules.PAIRS}
        if {rows[-1][0] for rows in markets.values()} != {bar}:
            raise ExchangeError("Kerzen noch nicht synchron")
        return markets

    def higher(self, symbol: str) -> dict[str, list[Row]]:
        return {i: self.ex.candles(symbol, i, WINDOW) for i in TREND_INTERVALS}


class TechnicalAgent:
    """Agent 2: RSI, MACD, EMA, ATR, volume, support and resistance."""

    name = "technik"

    def assess(
        self,
        direction: int,
        rows: list[Row],
        levels: list[Row],
        stop_pct: float = rules.STOP_PCT,
    ) -> Report:
        closes = [r[4] for r in rows]
        price = closes[-1]
        rsi = ind.rsi(closes)
        hist = ind.macd(closes)[2]
        fast, slow = ind.ema(closes, 20), ind.ema(closes, 50)
        atr_pct = ind.atr(rows) / price
        volume = ind.volume_ratio(rows)
        support, resistance = ind.support_resistance(levels, price)
        barrier = resistance if direction == 1 else support
        room = abs(barrier / price - 1) if barrier else None

        reasons = []
        if (rsi > 80) if direction == 1 else (rsi < 20):
            reasons.append(f"RSI überdehnt ({rsi:.0f})")
        if atr_pct > stop_pct:
            reasons.append(f"ATR {atr_pct:.2%} größer als Stop-Abstand")
        if room is not None and room < stop_pct:
            reasons.append(f"Nur {room:.2%} Platz bis zur nächsten Marke")
        votes = {
            "macd": hist * direction > 0,
            "ema": (fast - slow) * direction > 0,
            "volumen": volume >= 1.2,
        }
        if sum(votes.values()) < 2:
            missing = ", ".join(k for k, v in votes.items() if not v)
            reasons.append(f"Zu wenig Bestätigung (fehlt: {missing})")
        return Report(
            self.name,
            not reasons,
            reasons,
            {
                "rsi": rsi,
                "macd_hist": hist,
                "ema20": fast,
                "ema50": slow,
                "atr_pct": atr_pct,
                "volumen_ratio": volume,
                "support": support,
                "resistance": resistance,
            },
        )


class TrendAgent:
    """Agent 3: EMA20/EMA50 direction on every higher interval given.

    At least two of three must agree; a single interval must agree itself.
    """

    name = "trend"

    def assess(self, direction: int, higher: dict[str, list[Row]]) -> Report:
        trends = {}
        for interval in higher:
            closes = [r[4] for r in higher[interval]]
            gap = ind.ema(closes, 20) - ind.ema(closes, 50)
            trends[interval] = (gap > 0) - (gap < 0)
        agree = sum(t == direction for t in trends.values())
        ok = agree >= min(2, len(trends))
        reasons = (
            [] if ok else [f"Nur {agree} von {len(trends)} Zeitebenen gleichgerichtet"]
        )
        return Report(self.name, ok, reasons, trends)


def build_plan(
    symbol: str,
    direction: int,
    close: float,
    signal_bar: int,
    *,
    wallet: float,
    fee: float,
    fx: Decimal,
    inst: Instrument,
    worst_price: Decimal | None = None,
    stop_pct: float = rules.STOP_PCT,
    target_pct: float = rules.TARGET_PCT,
    max_slip: float | None = None,
    strategy: str = "original",
) -> EntryPlan:
    """Size and round one trade, always towards less risk; ``Veto`` if unfit."""
    notional = Decimal(str(rules.notional_eur(wallet, stop_pct))) * fx
    if not notional:
        raise Veto("Budget oder Position unter 5 EUR bei diesem Stop-Abstand")
    if fee < 0 or fee >= rules.COST:
        raise Veto("Gebühr über der Kostenannahme")
    slip = rules.COST - fee if max_slip is None else max_slip
    stop_f, target_f = rules.stop_target(close, direction, stop_pct, target_pct)
    better, worse = (floor_to, ceil_to) if direction == 1 else (ceil_to, floor_to)
    limit = better(Decimal(str(close * (1 + direction * slip))), inst.tick)
    stop = worse(Decimal(str(stop_f)), inst.tick)
    target = better(Decimal(str(target_f)), inst.tick)
    if not (stop - limit) * direction < 0 < (target - limit) * direction:
        raise Veto("Tick zu grob für Stop und Ziel")

    price = max(limit, Decimal(str(close)), worst_price or Decimal(0))
    fee_d, cost_d = Decimal(str(fee)), Decimal(str(rules.COST))
    unit_loss = abs(limit - stop) + limit * fee_d + stop * cost_d
    risk = Decimal(str(rules.RISK_EUR)) * fx
    qty = floor_to(min(notional / price, risk / unit_loss), inst.qty_step)
    value = qty * price
    if qty < inst.min_qty or value < inst.min_amount:
        raise Veto(f"Unter Mindestorder ({qty} {symbol})")
    if value / fx < Decimal(str(rules.MIN_NOTIONAL_EUR)):
        raise Veto("Unter 5 EUR nach Rundung")
    return EntryPlan(
        symbol, direction, qty, limit, stop, target, signal_bar, fx, strategy
    )


class RiskAgent:
    """Agent 4: every precondition for an entry, checked with live data."""

    name = "risiko"

    def __init__(self, exchange: Exchange) -> None:
        self.ex = exchange

    def plan(
        self,
        symbol: str,
        direction: int,
        close: float,
        bar: int,
        wallet: float,
        **levels: Any,
    ) -> EntryPlan:
        """``levels`` (stop, target, slippage) go to ``build_plan`` unchanged."""
        ex = self.ex
        account = ex.account()
        extra = account.permissions - ALLOWED_PERMISSIONS
        if extra or "uta_trade" not in account.permissions:
            raise Veto(f"API-Schlüssel darf nur uta_trade haben, zu viel: {set(extra)}")
        if not (account.unified and account.one_way):
            raise Veto("Konto muss Unified und One-Way sein")
        if ex.positions() or ex.open_orders() or ex.protections():
            raise Veto("Testkonto ist nicht leer")

        inst = ex.instrument(symbol)
        if not inst.tradable:
            raise Veto("Kontrakt nicht handelbar")
        fee, fx, funding = ex.taker_fee(symbol), ex.eur_usdt(), ex.funding(symbol)
        horizon = (rules.MAX_BARS + 1) * rules.STEP
        # Trend positions are not subject to the original 65-minute time exit.
        # Assume the next funding occurs during any trend position; a
        # currently expensive adverse rate must veto the entry.
        # Future funding can still change, so this is not a loss guarantee.
        due = (
            levels.get("strategy", "original") != "original"
            or funding.next_ts <= ex.now_ms() + horizon
        )
        if due and funding.rate * direction > MAX_FUNDING:
            raise Veto(f"Funding {funding.rate:.4%} fällt in die Haltedauer")

        quote = ex.quote(symbol)
        spread = float((quote.ask - quote.bid) / quote.bid)
        if spread > MAX_SPREAD:
            raise Veto(f"Spread {spread:.3%} zu groß")
        plan = build_plan(
            symbol,
            direction,
            close,
            bar,
            wallet=wallet,
            fee=fee,
            fx=fx,
            inst=inst,
            worst_price=quote.ask,
            **levels,
        )
        touch = quote.ask if direction == 1 else quote.bid
        if (touch - plan.limit) * direction > 0:
            raise Veto("Kurs bereits außerhalb der erlaubten Slippage")

        value = plan.qty * max(plan.limit, quote.ask)
        need = value / rules.LEVERAGE + value * 2 * Decimal(str(rules.COST))
        if need / fx > Decimal(str(wallet)):
            raise Veto("Margin übersteigt das Budget")
        if account.available_usdt - need < Decimal(str(rules.RESERVE_EUR)) * fx:
            raise Veto("Freier Saldo würde die 30-EUR-Reserve berühren")

        if ex.isolated_leverage(symbol) != rules.LEVERAGE:
            if isinstance(ex, BitgetDemo):
                raise Veto("Isolierten 2x-Hebel im Demo-Konto manuell einstellen")
            ex.set_leverage(symbol, rules.LEVERAGE)
            if ex.isolated_leverage(symbol) != rules.LEVERAGE:
                raise Veto("Isolierter 2x-Hebel nicht bestätigt")
        return plan
