"""Central supervisor: fixed order, unanimous approval, full audit trail."""

from __future__ import annotations

import time
from collections.abc import Callable

from openjarvis.trading import rules
from openjarvis.trading.analysis import (
    WINDOW,
    MarketDataAgent,
    Report,
    RiskAgent,
    TechnicalAgent,
    TrendAgent,
    Veto,
)
from openjarvis.trading.bitget import BitgetDemo
from openjarvis.trading.execution import ExecutionAgent
from openjarvis.trading.models import Exchange
from openjarvis.trading.monitoring import BAR_SETTLE_MS, MonitoringAgent
from openjarvis.trading.store import Store
from openjarvis.trading.trend import MAX_SLIP, TARGET_R, TrendRules

MAX_SIGNAL_AGE_MS = 90_000
TREND_SIGNAL_AGE_MS = 300_000


class Supervisor:
    def __init__(
        self,
        exchange: Exchange,
        store: Store,
        *,
        confirm: bool = True,
        trend_rules: TrendRules | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.ex, self.store, self.confirm = exchange, store, confirm
        self.trend_rules = trend_rules
        self.market = MarketDataAgent(exchange)
        self.technical = TechnicalAgent()
        self.trend = TrendAgent()
        self.risk = RiskAgent(exchange)
        self.execution = ExecutionAgent(exchange, store, sleep)
        self.monitoring = MonitoringAgent(exchange, store, self.execution)

    def tick(self) -> str:
        """One cycle. Monitoring always runs first and must report clean."""
        demo = isinstance(self.ex, BitgetDemo)
        if (
            demo
            and self.store.get("demo_account_identity") != self.ex.selftest_identity()
        ):
            # Never reconcile an existing journal against an unbound/different account.
            return "Demo-Zugang nicht gebunden; zuerst Selbsttest"
        if not self.monitoring.run():
            return "beobachten"
        if (
            demo
            and self.store.get("demo_selftest_identity") != self.ex.selftest_identity()
        ):
            # An interrupted selftest can be reconciled, but cannot open new positions.
            return "Demo-Selbsttest fehlt; keine neuen Positionen"
        tr = self.trend_rules
        step = tr.step if tr else rules.STEP
        now = self.ex.now_ms()
        bar = now // step * step - step
        settled = now - (bar + step) >= BAR_SETTLE_MS
        if self.store.get("last_bar", 0) >= bar or not settled:
            return "warten"
        markets = self.market.snapshot(bar, tr.interval if tr else "5m")
        # Consumed before any decision: a crash can skip a signal, not repeat it.
        self.store.put("last_bar", bar)
        candidate = tr.select(markets) if tr else rules.select(markets)
        if candidate is None:
            return "kein Signal"
        symbol, direction = candidate
        limit = TREND_SIGNAL_AGE_MS if tr else MAX_SIGNAL_AGE_MS
        if now - (bar + step) > limit:
            return self._decide(symbol, direction, bar, [], "Signal zu alt")

        reports = [Report(self.market.name, True)]
        rows = markets[symbol]
        levels: dict = {}
        if tr:
            stop = tr.stop_pct(rows)
            levels = {
                "stop_pct": stop,
                "target_pct": TARGET_R * stop,
                "max_slip": MAX_SLIP,
                "strategy": tr.name,
            }
            higher = self.ex.candles(symbol, tr.higher, WINDOW)
            reports += tr.reports(direction, rows, higher)
            if not all(r.ok for r in reports):
                return self._decide(symbol, direction, bar, reports, "abgelehnt")
        elif self.confirm:
            higher = self.market.higher(symbol)
            reports.append(self.technical.assess(direction, rows, higher["1H"]))
            reports.append(self.trend.assess(direction, higher))
            if not all(r.ok for r in reports):
                return self._decide(symbol, direction, bar, reports, "abgelehnt")
        try:
            plan = self.risk.plan(
                symbol,
                direction,
                rows[-1][4],
                bar,
                self.store.get("wallet_eur"),
                **levels,
            )
        except Veto as veto:
            reports.append(Report(self.risk.name, False, [str(veto)]))
            return self._decide(symbol, direction, bar, reports, "abgelehnt")
        reports.append(Report(self.risk.name, True, data={"qty": str(plan.qty)}))
        # Before sending, so the reasoning survives a crash during the order.
        self._decide(symbol, direction, bar, reports, "freigegeben")
        self.execution.open(plan)
        return "freigegeben"

    def _decide(
        self, symbol: str, direction: int, bar: int, reports: list[Report], result: str
    ) -> str:
        self.store.event(
            self.ex.now_ms(),
            "INFO",
            "decision",
            {
                "symbol": symbol,
                "direction": direction,
                "bar": bar,
                "result": result,
                "reports": [vars(r) for r in reports],
            },
        )
        return result
