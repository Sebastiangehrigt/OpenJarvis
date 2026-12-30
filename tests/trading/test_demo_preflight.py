"""Demo readiness is read-only and new entries require successful selftest."""

from __future__ import annotations

import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx

from openjarvis.trading import rules
from openjarvis.trading.bitget import BitgetDemo
from openjarvis.trading.models import Account, ExchangeError
from openjarvis.trading.preflight import check_demo_account
from openjarvis.trading.service import run_selftest
from openjarvis.trading.supervisor import Supervisor


class DemoPreflightTests(unittest.TestCase):
    def setUp(self):
        self.ex = Mock()
        self.ex.account.return_value = Account(
            Decimal("100"), frozenset({"uta_trade"}), True, True
        )
        self.ex.positions.return_value = []
        self.ex.open_orders.return_value = []
        self.ex.protections.return_value = []
        self.ex.eur_usdt.return_value = Decimal("1.2")
        self.ex.instrument.return_value = SimpleNamespace(tradable=True)
        self.ex.isolated_leverage.return_value = Decimal("2")
        self.ex.taker_fee.return_value = 0.0006

    def assert_no_writes(self):
        for method in (
            "place_entry", "place_close", "set_leverage", "cancel", "cancel_protection"
        ):
            getattr(self.ex, method).assert_not_called()

    def test_ready_read_only(self):
        check_demo_account(self.ex)
        self.assertEqual(self.ex.quote.call_count, len(rules.PAIRS))
        self.assert_no_writes()

    def test_rejects_bad_permissions_modes_and_balance(self):
        bad = (
            Account(Decimal(100), frozenset(), True, True),
            Account(Decimal(100), frozenset({"uta_trade", "withdraw"}), True, True),
            Account(Decimal(100), frozenset({"uta_trade"}), False, True),
            Account(Decimal(100), frozenset({"uta_trade"}), True, False),
            Account(Decimal(36), frozenset({"uta_trade"}), True, True),
        )
        for account in bad:
            with self.subTest(account=account):
                self.ex.account.return_value = account
                with self.assertRaises(ExchangeError):
                    check_demo_account(self.ex)
                self.assert_no_writes()

    def test_rejects_open_items_wrong_leverage_and_untradable_market(self):
        for method in ("positions", "open_orders", "protections"):
            m = getattr(self.ex, method)
            m.return_value = [object()]
            with self.subTest(method=method), self.assertRaises(ExchangeError):
                check_demo_account(self.ex)
            m.return_value = []
        self.ex.isolated_leverage.return_value = Decimal("5")
        with self.assertRaises(ExchangeError):
            check_demo_account(self.ex)
        self.ex.isolated_leverage.return_value = Decimal("2")
        self.ex.instrument.return_value = SimpleNamespace(tradable=False)
        with self.assertRaises(ExchangeError):
            check_demo_account(self.ex)
        self.assert_no_writes()

    def test_rejects_bad_fee_and_market_data_error(self):
        self.ex.taker_fee.return_value = float("nan")
        with self.assertRaises(ExchangeError):
            check_demo_account(self.ex)
        self.ex.taker_fee.return_value = 0.0006
        self.ex.quote.side_effect = ExchangeError("stale")
        with self.assertRaises(ExchangeError):
            check_demo_account(self.ex)
        self.assert_no_writes()


class DemoReceiptTests(unittest.TestCase):
    def setUp(self):
        # No network access is possible: even unintended requests fail.
        self.ex = BitgetDemo(
            "test-key", "test-secret", "test-pass",
            transport=httpx.MockTransport(self.reject_request),
        )
        self.addCleanup(self.ex.close)

    @staticmethod
    def reject_request(request):
        raise AssertionError(f"Unexpected {request.method} {request.url.path}")

    def supervisor(self, state):
        sup = object.__new__(Supervisor)
        sup.ex = self.ex
        sup.store = Mock()
        sup.store.get.side_effect = state.get
        sup.monitoring = Mock()
        sup.monitoring.run.return_value = True
        return sup

    def test_unbound_or_mismatched_account_never_reconciles(self):
        for state in ({}, {"demo_account_identity": "another-key"}):
            sup = self.supervisor(state)
            self.assertIn("nicht gebunden", sup.tick())
            sup.monitoring.run.assert_not_called()

    def test_bound_interrupted_selftest_reconciles_without_opening(self):
        state = {"demo_account_identity": self.ex.selftest_identity()}
        sup = self.supervisor(state)
        self.assertIn("Selbsttest fehlt", sup.tick())
        sup.monitoring.run.assert_called_once()

    def test_matching_receipt_allows_normal_signal_path(self):
        identity = self.ex.selftest_identity()
        sup = self.supervisor(
            {"demo_account_identity": identity, "demo_selftest_identity": identity}
        )
        sup.trend_rules = None
        with patch.object(self.ex, "now_ms", side_effect=RuntimeError("signal path")):
            with self.assertRaisesRegex(RuntimeError, "signal path"):
                sup.tick()
        sup.monitoring.run.assert_called_once()

    def test_failed_preflight_revokes_previous_receipt(self):
        identity = self.ex.selftest_identity()
        state = {"demo_account_identity": identity, "demo_selftest_identity": identity}
        store = Mock()
        store.get.side_effect = state.get
        store.put.side_effect = state.__setitem__
        store.unresolved.return_value = []
        with patch(
            "openjarvis.trading.preflight.check_demo_account",
            side_effect=ExchangeError("not ready"),
        ):
            with self.assertRaises(ExchangeError):
                list(run_selftest(self.ex, store))
        self.assertIsNone(state["demo_selftest_identity"])
        store.release.assert_called_once()

    def test_private_api_error_does_not_echo_credentials(self):
        def answer(request):
            if request.url.path.endswith("/market/time"):
                return httpx.Response(200, json={
                    "code": "00000", "data": {"serverTime": "1800000000000"}
                })
            assert request.headers["paptrading"] == "1"
            return httpx.Response(401, json={
                "code": "test-key", "msg": "test-secret test-pass"
            })

        ex = BitgetDemo(
            "test-key", "test-secret", "test-pass",
            clock=lambda: 1800000000,
            transport=httpx.MockTransport(answer),
        )
        self.addCleanup(ex.close)
        with self.assertRaises(ExchangeError) as err:
            ex.account()
        for value in ("test-key", "test-secret", "test-pass"):
            self.assertNotIn(value, str(err.exception))


if __name__ == "__main__":
    unittest.main()
