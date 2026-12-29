"""Central supervisor: fixed order, unanimous approval, full audit trail."""

from __future__ import annotations

import time
from collections.abc import Callable

from openjarvis.trading import rules
from openjarvis.trading.analysis import (
    MarketDataAgent,
    Report,
    RiskAgent,
    TechnicalAgent,
    TrendAgent,
    Veto,
)
from openjarvis.trading.execution import ExecutionAgent
from openjarvis.trading.models import Exchange
from openjarvis.trading.monitoring import MonitoringAgent
from openjarvis.trading.store import Store

MAX_SIGNAL_AGE_MS = 90_000
BAR_SETTLE_MS = 3_000  # give the exchange time to publish the closed bar


class Supervisor:
    def __init__(
        self,
        exchange: Exchange,
        store: Store,
        *,
        confirm: bool = True,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.ex, self.store, self.confirm = exchange, store, confirm
        self.market = MarketDataAgent(exchange)
        self.technical = TechnicalAgent()
        self.trend = TrendAgent()
        self.risk = RiskAgent(exchange)
        self.execution = ExecutionAgent(exchange, store, sleep)
        self.monitoring = MonitoringAgent(exchange, store, self.execution)

    def tick(self) -> str:
        """One cycle. Monitoring always runs first and must report clean."""
        if not self.monitoring.run():
            return "beobachten"
        now = self.ex.now_ms()
        bar = now // rules.STEP * rules.STEP - rules.STEP
        settled = now - (bar + rules.STEP) >= BAR_SETTLE_MS
        if self.store.get("last_bar", 0) >= bar or not settled:
            return "warten"
        markets = self.market.snapshot(bar)
        # Consumed before any decision: a crash can skip a signal, not repeat it.
        self.store.put("last_bar", bar)
        candidate = rules.select(markets)
        if candidate is None:
            return "kein Signal"
        symbol, direction = candidate
        if now - (bar + rules.STEP) > MAX_SIGNAL_AGE_MS:
            return self._decide(symbol, direction, bar, [], "Signal zu alt")

        reports = [Report(self.market.name, True)]
        rows = markets[symbol]
        if self.confirm:
            higher = self.market.higher(symbol)
            reports.append(self.technical.assess(direction, rows, higher["1H"]))
            reports.append(self.trend.assess(direction, higher))
            if not all(r.ok for r in reports):
                return self._decide(symbol, direction, bar, reports, "abgelehnt")
        try:
            plan = self.risk.plan(
                symbol, direction, rows[-1][4], bar, self.store.get("wallet_eur")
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
