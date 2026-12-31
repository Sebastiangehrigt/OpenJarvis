"""Read-only public market analysis: mock HTTP verifies every outbound call."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import httpx
from click.testing import CliRunner

from openjarvis.cli.trading_cmd import trading
from openjarvis.trading.analysis import Report
from openjarvis.trading.bitget import INTERVALS
from openjarvis.trading.manual_analysis import NO_TRADE_REASON, public_market_review
from openjarvis.trading.models import ExchangeError

DAY = 86_400_000
NOW = 1_800_000_000_000 // DAY * DAY + 10_000
PUBLIC_PATHS = {
    "/api/v3/market/time",
    "/api/v3/market/candles",
    "/api/v3/market/tickers",
    "/api/v3/market/current-fund-rate",
}


class PublicServer:
    def __init__(self):
        self.requests = []
        self.ticker = {
            "category": "USDT-FUTURES",
            "symbol": "BTCUSDT",
            "lastPrice": "149.05",
            "bid1Price": "149.04",
            "ask1Price": "149.06",
            "volume24h": "23450.9",
            "turnover24h": "3500000.1",
            "ts": str(NOW),
        }
        self.funding = {
            "symbol": "BTCUSDT",
            "fundingRate": "0.0001",
            "nextUpdate": str(NOW + 3600000),
        }
        self.stale_candle = False
        self.gap = False
        self.error = False

    def __call__(self, request):
        self.requests.append(request)
        assert request.method == "GET"
        assert request.url.host == "api.bitget.com"
        assert request.url.path in PUBLIC_PATHS
        assert not any(
            name.startswith("access-") or name in {"paptrading", "authorization"}
            for name in request.headers
        )
        path = request.url.path
        if self.error:
            return httpx.Response(502, json={"code": "50000", "msg": "RAW_ERROR"})
        if path.endswith("/time"):
            data = {"serverTime": str(NOW)}
        elif path.endswith("/tickers"):
            data = [self.ticker]
        elif path.endswith("/current-fund-rate"):
            data = [self.funding]
        elif path.endswith("/candles"):
            interval = INTERVALS[request.url.params["interval"]]
            last = NOW // interval * interval
            data = []
            for i in range(100):
                if (self.stale_candle and i == 1) or (self.gap and i == 20):
                    continue
                close = 100 + (99 - i) * 0.5
                data.append([
                    str(last - interval * i),
                    str(close - 0.1),
                    str(close + 0.1),
                    str(close - 0.2),
                    str(close),
                    "15" if i == 1 else "10",
                    "1000",
                ])
        else:
            raise AssertionError("Unexpected endpoint")
        return httpx.Response(200, json={"code": "00000", "data": data})


class PublicAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.server = PublicServer()

    def review(self, symbol="BTCUSDT"):
        return public_market_review(
            symbol,
            transport=httpx.MockTransport(self.server),
            clock=lambda: NOW / 1000,
        )

    def invoke(self, *args):
        with patch(
            "openjarvis.trading.manual_analysis.public_market_review",
            side_effect=self.review,
        ):
            return CliRunner().invoke(trading, ["analyze", *args])

    def test_public_data_only_even_with_demo_keys_in_env(self):
        with patch.dict(
            "os.environ",
            {"BITGET_DEMO_API_KEY": "DO_NOT_USE",
             "BITGET_DEMO_API_SECRET": "DO_NOT_USE",
             "BITGET_DEMO_API_PASSPHRASE": "DO_NOT_USE"},
        ):
            result = self.invoke("--symbol", "btcusdt")
        self.assertEqual(result.exit_code, 0, result.output)
        report = json.loads(result.output)
        self.assertEqual(report["bewertung"], "KEINE HANDELSFREIGABE")
        self.assertEqual(report["grund"], NO_TRADE_REASON)
        self.assertEqual(report["marktdaten"]["letzter_kurs_usdt"], "149.05")
        self.assertEqual(report["marktdaten"]["bid_usdt"], "149.04")
        self.assertEqual(report["marktdaten"]["ask_usdt"], "149.06")
        self.assertEqual(report["marktdaten"]["volumen_24h_bitget"], "23450.9")
        self.assertEqual(report["marktdaten"]["volumen_letzte_5m_basiscoin"], 15)
        self.assertAlmostEqual(report["marktdaten"]["funding_prozent"], 0.01)
        self.assertTrue(report["abgerufen_utc"].endswith("+00:00"))
        self.assertEqual({r.url.path for r in self.server.requests}, PUBLIC_PATHS)
        self.assertNotIn("DO_NOT_USE", result.output)

    def test_positive_rule_checks_still_have_no_trade_clearance(self):
        with patch(
            "openjarvis.trading.trend.TrendRules.reports",
            return_value=[Report("trend", True), Report("technik", True)],
        ):
            report = self.review()
        self.assertEqual(
            report["referenzregel_nur_beobachtung"]["kanalausbruch"], "oberhalb"
        )
        self.assertTrue(all(
            r["regel_erfuellt"]
            for r in report["referenzregel_nur_beobachtung"]["zusatzchecks"]
        ))
        self.assertEqual(report["bewertung"], "KEINE HANDELSFREIGABE")

    def test_stale_ticker_fails_closed(self):
        self.server.ticker["ts"] = str(NOW - 16_000)
        result = self.invoke("--symbol", "BTCUSDT")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("KEINE HANDELSFREIGABE", result.output)
        self.assertNotIn("letzter_kurs", result.output)

    def test_future_ticker_fails_closed(self):
        self.server.ticker["ts"] = str(NOW + 2000)
        with self.assertRaises(ExchangeError):
            self.review()

    def test_missing_latest_candle_and_gap_fail_closed(self):
        for attr in ("stale_candle", "gap"):
            with self.subTest(attr=attr):
                setattr(self.server, attr, True)
                with self.assertRaises(ExchangeError):
                    self.review()
                setattr(self.server, attr, False)

    def test_missing_or_malformed_ticker_rejected(self):
        for field, value in (
            ("category", "SPOT"),
            ("lastPrice", "NaN"),
            ("bid1Price", "999999"),
            ("volume24h", "-1"),
        ):
            old = self.server.ticker[field]
            with self.subTest(field=field), self.assertRaises(ExchangeError):
                self.server.ticker[field] = value
                self.review()
            self.server.ticker[field] = old
        del self.server.ticker["lastPrice"]
        with self.assertRaises(ExchangeError):
            self.review()

    def test_invalid_funding_rejected(self):
        self.server.funding["nextUpdate"] = str(NOW - 1000)
        with self.assertRaises(ExchangeError):
            self.review()

    def test_bad_api_response_is_neither_partial_nor_raw(self):
        self.server.error = True
        result = self.invoke("--symbol", "BTCUSDT")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("KEINE HANDELSFREIGABE", result.output)
        self.assertNotIn("RAW_ERROR", result.output)
        self.assertNotIn("letzter_kurs", result.output)

    def test_invalid_symbol_and_execution_options_rejected_before_network(self):
        for args in (
            ("--symbol", "UNKNOWN"),
            ("--symbol", "BTCUSDT", "--mode", "demo"),
            ("--symbol", "BTCUSDT", "--kapital", "60"),
            ("--symbol", "BTCUSDT", "--live"),
        ):
            result = self.invoke(*args)
            self.assertEqual(result.exit_code, 2, result.output)
        self.assertEqual(self.server.requests, [])


if __name__ == "__main__":
    unittest.main()
