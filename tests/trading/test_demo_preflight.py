"""Demo readiness is read-only and new entries require successful selftest."""

from __future__ import annotations

import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
from click.testing import CliRunner

from openjarvis.cli.trading_cmd import Account as CliAccount
from openjarvis.cli.trading_cmd import trading

from openjarvis.trading import rules
from openjarvis.trading.analysis import RiskAgent, Veto
from openjarvis.trading.bitget import BitgetDemo, DemoOnlyError
from openjarvis.trading.models import Account, ExchangeError, Funding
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

    def test_cli_fails_closed_and_reports_ready_without_orders(self):
        with patch.object(CliAccount, "exchange", return_value=self.ex):
            runner = CliRunner()
            result = runner.invoke(trading, ["check", "--mode", "demo"])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("keine Order", result.output)
            self.ex.account.return_value = Account(
                Decimal(100), frozenset({"withdraw"}), True, True
            )
            result = runner.invoke(trading, ["check", "--mode", "demo"])
            self.assertEqual(result.exit_code, 1, result.output)
            self.assertNotIn("Bereitschaft: OK", result.output)
            self.assert_no_writes()

    def test_demo_total_is_50_but_order_budget_stays_20(self):
        default, explicit = CliAccount("demo"), CliAccount("demo")
        explicit.capital = 50
        self.assertEqual(default.directory, explicit.directory)
        with patch("openjarvis.trading.store.Store") as factory:
            default.store()
            explicit.store()
            self.assertEqual(factory.call_count, 2)
            for call in factory.call_args_list:
                self.assertEqual(call.args, (default.directory, 20.0))
        with patch.object(CliAccount, "exchange", return_value=self.ex) as factory:
            runner = CliRunner()
            bad = runner.invoke(
                trading, ["check", "--mode", "demo", "--kapital", "100"]
            )
            self.assertEqual(bad.exit_code, 2, bad.output)
            factory.assert_not_called()
            good = runner.invoke(
                trading, ["check", "--mode", "demo", "--kapital", "50"]
            )
            self.assertEqual(good.exit_code, 0, good.output)
        store = Mock(status="RUNNING")
        store.get.side_effect = {"wallet_eur": 20}.get
        store.trades.return_value = []
        store.unresolved.return_value = []
        store.events.return_value = []
        with (
            patch.object(CliAccount, "store", return_value=store),
            patch("openjarvis.trading.service.health", return_value=(True, "ready")),
        ):
            status = CliRunner().invoke(
                trading, ["status", "--mode", "demo", "--kapital", "50"]
            )
        self.assertEqual(status.exit_code, 0, status.output)
        self.assertIn("50.00 EUR (virtuell)", status.output)
        self.assertIn("20.00 EUR (Spielgeld, ohne 30 EUR Reserve)", status.output)

    def test_paper_experiments_have_distinct_journals(self):
        default, first, second = [CliAccount("paper") for _ in range(3)]
        for account in (default, first, second):
            account.capital = 50
        first.experiment, second.experiment = "candidate-a", "candidate-b"
        self.assertEqual(
            first.directory, default.directory / "experiments" / "candidate-a"
        )
        self.assertEqual(
            second.directory, default.directory / "experiments" / "candidate-b"
        )
        self.assertEqual(len({default.directory, first.directory, second.directory}), 3)

    def test_experiments_refuse_demo_and_path_traversal(self):
        runner = CliRunner()
        with patch.object(CliAccount, "exchange", return_value=self.ex) as factory:
            for mode, slug in (("demo", "candidate-a"), ("paper", "../outside")):
                result = runner.invoke(
                    trading, ["check", "--mode", mode, "--experiment", slug]
                )
                self.assertEqual(result.exit_code, 2, result.output)
            factory.assert_not_called()
        for mode, slug in (("demo", "candidate-a"), ("paper", "../outside")):
            account = CliAccount(mode)
            account.experiment = slug
            with self.assertRaises(ValueError):
                _ = account.directory

    def test_trend_funding_veto_extends_beyond_legacy_hour(self):
        now = 1800000000000
        self.ex.now_ms.return_value = now
        self.ex.funding.return_value = Funding(0.001, now + 8 * 3_600_000)
        risk = RiskAgent(self.ex)
        with self.assertRaisesRegex(Veto, "Funding"):
            risk.plan("SOLUSDT", 1, 100, now, 20, strategy="4H/N55/2ATR/trend+technik")
        self.ex.quote.assert_not_called()
        self.ex.quote.side_effect = ExchangeError("original reached quote")
        with self.assertRaisesRegex(ExchangeError, "original reached quote"):
            risk.plan("SOLUSDT", 1, 100, now, 20)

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

    def test_no_api_account_settings_mutation(self):
        with self.assertRaises(DemoOnlyError):
            self.ex.set_leverage("BTCUSDT", 2)
        with self.assertRaises(DemoOnlyError):
            self.ex._private("POST", "/api/v3/account/set-leverage")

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

    def test_selftest_receipt_requires_verified_and_closed_position(self):
        for verified in (False, True):
            with self.subTest(verified=verified):
                state = {"wallet_eur": 20}
                store = Mock(status="RUNNING")
                store.get.side_effect = state.get
                store.put.side_effect = state.__setitem__
                store.unresolved.return_value = []
                store.trades.return_value = [{"net_eur": -0.01}]
                sup = Mock()
                sup.monitoring.run.return_value = True
                sup.execution.open.side_effect = lambda plan: state.__setitem__(
                    "position", {"qty": "0.01", "symbol": "SOLUSDT",
                                 "entry": "100", "verified": verified}
                )
                sup.execution.close.side_effect = lambda reason: state.__setitem__(
                    "position", None
                )
                with (
                    patch("openjarvis.trading.preflight.check_demo_account"),
                    patch("openjarvis.trading.service.Supervisor", return_value=sup),
                    patch.object(self.ex, "now_ms", return_value=1800000000000),
                    patch.object(self.ex, "quote", return_value=SimpleNamespace(
                        ask=Decimal("100")
                    )),
                ):
                    if verified:
                        list(run_selftest(self.ex, store))
                        self.assertEqual(
                            state["demo_selftest_identity"], self.ex.selftest_identity()
                        )
                    else:
                        with self.assertRaises(RuntimeError):
                            list(run_selftest(self.ex, store))
                        self.assertIsNone(state["demo_selftest_identity"])
                self.assertEqual(
                    state["demo_account_identity"], self.ex.selftest_identity()
                )
                self.assertIsNone(state["position"])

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
