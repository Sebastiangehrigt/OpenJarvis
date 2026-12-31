"""Offline route and exchange contract tests for the Bitget display."""

import base64
import hashlib
import hmac
import unittest

import httpx
from fastapi.testclient import TestClient

from app import create_app, scope_from_env
from reader import (
    ACCOUNT_PATH,
    CATEGORY,
    POSITIONS_PATH,
    PREFIX,
    PROTECTION_PATH,
    TICKERS_PATH,
    Credentials,
    Reader,
)

ORIGIN = "https://dashboard.example.test"
KEY = "oj_positions_" + base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
ADMIN = "synthetic-admin"
INBOX = "oj_inbox_" + "y" * 64
CREDS = Credentials("test-key", "test-secret", "test-passphrase")
BASE = PREFIX + "/positions"
STAMP = 1_800_000_000_000
AUTH = {"Origin": ORIGIN, "Authorization": "Bearer " + KEY}
ENV = {
    "OPENJARVIS_BITGET_POSITIONS_ENABLED": "1",
    "OPENJARVIS_BITGET_POSITIONS_ORIGIN": ORIGIN,
    "OPENJARVIS_BITGET_POSITIONS_TOKEN": KEY,
}


def response(data, status=200, stamp=STAMP):
    return httpx.Response(
        status,
        json={"code": "00000", "requestTime": stamp, "data": data},
    )


def position(**changes):
    return {
        "category": CATEGORY,
        "symbol": "SYNTHETICUSDT",
        "posSide": "short",
        "marginMode": "isolated",
        "marginCoin": "USDT",
        "total": "3.5",
        "leverage": "2",
        "avgPrice": "10",
        "markPrice": "8",
        "unrealisedPnl": "7",
        "profitRate": "0.4",
        "liquidationPrice": "15",
        "private_unknown_field": "NEVER-RETURN",
        **changes,
    }


def order(**changes):
    return {
        "category": CATEGORY,
        "symbol": "SYNTHETICUSDT",
        "marginMode": "isolated",
        "posSide": "short",
        "status": "pending",
        "qty": "3.5",
        "takeProfit": "6",
        "stopLoss": "11",
        "tpTriggerBy": "mark",
        "slTriggerBy": "market",
        "orderId": "PRIVATE-ID",
        **changes,
    }


class DashboardPositionsTest(unittest.TestCase):
    def make_client(self, overrides=None, creds=CREDS):
        routes = {
            ACCOUNT_PATH: response(
                {
                    "userId": "PRIVATE-USER",
                    "ips": "PRIVATE-IP",
                    "permType": "read-only",
                    "permissions": ["uta_trade"],
                }
            ),
            POSITIONS_PATH: response({"list": [position()]}),
            PROTECTION_PATH: response([order()]),
            TICKERS_PATH: response(
                [
                    {
                        "category": CATEGORY,
                        "symbol": "SYNTHETICUSDT",
                        "lastPrice": "7.9",
                        "ts": str(STAMP),
                    }
                ]
            ),
        }
        routes.update(overrides or {})
        self.calls = []

        def handler(req):
            self.calls.append(req)
            return routes[req.url.path]

        def factory(credentials):
            return Reader(
                credentials,
                transport=httpx.MockTransport(handler),
                clock=lambda: STAMP,
            )

        env = dict(ENV)
        if creds:
            env.update(
                BITGET_READONLY_API_KEY=creds.key,
                BITGET_READONLY_API_SECRET=creds.secret,
                BITGET_READONLY_API_PASSPHRASE=creds.passphrase,
            )
        return TestClient(create_app(env, reader_factory=factory))

    def test_scope_and_exact_origin(self):
        self.assertEqual(scope_from_env(ENV), (ORIGIN, KEY))
        self.assertIsNone(scope_from_env({}))
        for name in (
            "OPENJARVIS_API_KEY",
            "OPENJARVIS_DASHBOARD_INBOX_TOKEN",
            "OPENJARVIS_DASHBOARD_INBOX_ENABLED",
        ):
            self.assertIsNone(scope_from_env({**ENV, name: "shared"}))
        for bad in (
            "*",
            "http://dashboard.example.test",
            ORIGIN + "/",
            ORIGIN + "?x=1",
        ):
            self.assertIsNone(
                scope_from_env({**ENV, "OPENJARVIS_BITGET_POSITIONS_ORIGIN": bad})
            )
        for bad in (
            "oj_positions_" + "x" * 32,
            "oj_positions_" + "x" * 64,
            "oj_positions_" + "x" * 42 + "!",
        ):
            self.assertIsNone(
                scope_from_env({**ENV, "OPENJARVIS_BITGET_POSITIONS_TOKEN": bad})
            )
        self.assertIsNone(
            scope_from_env({**ENV, "BITGET_READONLY_API_SECRET": KEY})
        )

    def test_only_health_and_scope_route_no_other_runtime(self):
        for env in ({}, ENV, {**ENV, "OPENJARVIS_API_KEY": ADMIN}):
            candidate = create_app(env)
            paths = {getattr(route, "path", None) for route in candidate.routes}
            # FastAPI version differences may list an included-router wrapper;
            # exact HTTP responses below enforce the public surface regardless.
            self.assertIn("/health", paths)
            client = TestClient(candidate)
            self.assertEqual(client.get("/health").json(), {"status": "ok"})
            self.assertIn("no-store", client.get("/health").headers["Cache-Control"])
            for path in (
                "/docs",
                "/redoc",
                "/openapi.json",
                "/api/private",
                "/v1/models",
                "/dashboard-inbox/v1/capabilities",
                "/",
            ):
                self.assertEqual(client.get(path, headers=AUTH).status_code, 404)
            if env is ENV:
                self.assertEqual(client.get(BASE).status_code, 401)
                self.assertEqual(
                    client.get(BASE, headers=AUTH).json()["status"], "unconfigured"
                )
            else:
                self.assertEqual(client.get(BASE, headers=AUTH).status_code, 404)

    def test_unauthorized_no_upstream(self):
        client = self.make_client()
        for headers in (
            {},
            {"Origin": ORIGIN},
            {"Origin": ORIGIN, "Authorization": "Bearer " + ADMIN},
            {"Origin": ORIGIN, "Authorization": "Bearer " + INBOX},
            {**AUTH, "Origin": "https://wrong.example.test"},
            {"Authorization": "Bearer " + KEY},
        ):
            r = client.get(BASE, headers=headers)
            self.assertEqual(r.status_code, 401)
            self.assertIn("no-store", r.headers["Cache-Control"])
            self.assertEqual(r.json(), {"error": "unauthorized"})
        self.assertEqual(self.calls, [])
        self.assertEqual(client.get("/api/private", headers=AUTH).status_code, 404)
        self.assertEqual(
            client.get(
                "/api/private",
                headers={**AUTH, "Authorization": "Bearer " + ADMIN},
            ).status_code,
            404,
        )
        self.assertEqual(client.get(BASE + "?symbol=X", headers=AUTH).status_code, 400)
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            self.assertEqual(
                client.request(method, BASE, headers=AUTH).status_code, 405
            )
        self.assertEqual(self.calls, [])

    def test_cors_preflight_no_upstream(self):
        client = self.make_client()
        r = client.options(
            BASE,
            headers={
                "Origin": ORIGIN,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization",
            },
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["access-control-allow-origin"], ORIGIN)
        self.assertNotIn("access-control-allow-credentials", r.headers)
        write = client.options(
            BASE,
            headers={
                "Origin": ORIGIN,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization",
            },
        )
        self.assertEqual(write.status_code, 400)
        wrong = client.options(
            BASE,
            headers={
                "Origin": "https://wrong.example.test",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization",
            },
        )
        self.assertEqual(wrong.status_code, 400)
        self.assertNotIn("access-control-allow-origin", wrong.headers)
        denied = client.get(
            BASE, headers={**AUTH, "Origin": "https://wrong.example.test"}
        )
        self.assertEqual(denied.status_code, 401)
        self.assertNotIn("access-control-allow-origin", denied.headers)
        self.assertNotIn("positions", denied.json())
        self.assertEqual(self.calls, [])

    def test_unconfigured_never_calls_bitget(self):
        client = self.make_client(creds=None)
        r = client.get(BASE, headers=AUTH)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "unconfigured")
        self.assertEqual(r.json()["positions"], [])
        self.assertIsNone(r.json()["positions_as_of"])
        self.assertEqual(self.calls, [])

    def test_ready_readonly_signed_get_only_and_sanitized(self):
        client = self.make_client()
        r = client.get(BASE, headers=AUTH)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ready")
        self.assertEqual(r.headers["access-control-allow-origin"], ORIGIN)
        self.assertIn("no-store", r.headers["Cache-Control"])
        p = r.json()["positions"][0]
        self.assertEqual(p["symbol"], "SYNTHETICUSDT")
        self.assertEqual(p["size"], "3.5")
        self.assertEqual(p["mark_price"], "8")
        self.assertEqual(p["last_price"], "7.9")
        self.assertEqual(p["unrealized_pnl"], "7")
        self.assertEqual(p["liquidation_price"], "15")
        self.assertEqual(p["protective_orders"][0]["stop_loss"], "11")
        self.assertEqual(p["protection_status"], "reported")
        self.assertIsNotNone(r.json()["positions_as_of"])
        self.assertIsNotNone(r.json()["orders_as_of"])
        for secret in ("PRIVATE", "NEVER-RETURN", "test-secret", KEY):
            self.assertNotIn(secret, r.text)
        self.assertEqual(
            [x.url.path for x in self.calls],
            [ACCOUNT_PATH, POSITIONS_PATH, PROTECTION_PATH, TICKERS_PATH],
        )
        for req in self.calls:
            self.assertEqual(req.method, "GET")
            self.assertEqual(req.url.host, "api.bitget.com")
            self.assertFalse(req.content)
            if req.url.path == TICKERS_PATH:
                self.assertNotIn("ACCESS-KEY", req.headers)
                self.assertNotIn("ACCESS-SIGN", req.headers)
            else:
                message = str(STAMP).encode() + b"GET" + req.url.raw_path
                expected = base64.b64encode(
                    hmac.digest(CREDS.secret.encode(), message, hashlib.sha256)
                ).decode()
                self.assertEqual(req.headers["ACCESS-SIGN"], expected)
                self.assertEqual(req.headers["ACCESS-KEY"], CREDS.key)
                self.assertEqual(req.headers["ACCESS-PASSPHRASE"], CREDS.passphrase)
        self.assertEqual(client.get(BASE, headers=AUTH).status_code, 429)

    def test_write_or_excess_permission_rejected_before_position_query(self):
        for info in (
            {"permType": "read-and-write", "permissions": ["uta_trade"]},
            {"permType": "read-only", "permissions": ["uta_trade", "withdraw"]},
            {"permType": "read-only", "permissions": []},
            {"permissions": ["uta_trade"]},
        ):
            client = self.make_client({ACCOUNT_PATH: response(info)})
            r = client.get(BASE, headers=AUTH)
            self.assertEqual(r.status_code, 503)
            self.assertEqual(r.json()["status"], "permission_denied")
            self.assertEqual([x.url.path for x in self.calls], [ACCOUNT_PATH])
            self.assertEqual(r.json()["positions"], [])

    def test_readonly_documented_enum_variants(self):
        for kind in ("readonly", "read_only"):
            client = self.make_client(
                {
                    ACCOUNT_PATH: response(
                        {"permType": kind, "permissions": ["uta_trade"]}
                    )
                }
            )
            self.assertEqual(client.get(BASE, headers=AUTH).json()["status"], "ready")

    def test_failure_does_not_report_zero_positions_as_success(self):
        for upstream in (
            response({"list": []}, stamp=STAMP - 100_000),
            response({"list": [position(total="NaN")]}),
            response({"list": [position(), position()]}),
            httpx.Response(403, text="PRIVATE-RAW-ERROR"),
            response({"invalid": []}),
        ):
            client = self.make_client({POSITIONS_PATH: upstream})
            r = client.get(BASE, headers=AUTH)
            self.assertEqual(r.status_code, 503)
            self.assertEqual(r.json()["status"], "unavailable")
            self.assertEqual(r.json()["positions"], [])
            self.assertNotIn("PRIVATE", r.text)

    def test_genuine_empty_positions_allowed(self):
        client = self.make_client({POSITIONS_PATH: response({"list": []})})
        r = client.get(BASE, headers=AUTH)
        self.assertEqual(r.json()["status"], "ready")
        self.assertEqual(r.json()["positions"], [])
        self.assertIsNotNone(r.json()["positions_as_of"])
        self.assertEqual(len(self.calls), 2)

    def test_explicit_partial_protection_and_market_price(self):
        client = self.make_client(
            {
                PROTECTION_PATH: httpx.Response(503, text="PRIVATE-RAW-ERROR"),
                TICKERS_PATH: response([]),
            }
        )
        r = client.get(BASE, headers=AUTH)
        self.assertEqual(r.json()["status"], "partial")
        p = r.json()["positions"][0]
        self.assertEqual(p["mark_price"], "8")
        self.assertIsNone(p["last_price"])
        self.assertEqual(p["protection_status"], "unavailable")
        self.assertEqual(p["protective_orders"], [])
        self.assertNotIn("PRIVATE", r.text)

    def test_no_protection_or_no_liquidation_price_do_not_imply_safety(self):
        client = self.make_client(
            {
                PROTECTION_PATH: response([]),
                POSITIONS_PATH: response({"list": [position(liquidationPrice="0")]}),
            }
        )
        p = client.get(BASE, headers=AUTH).json()["positions"][0]
        self.assertEqual(p["protection_status"], "reported")
        self.assertEqual(p["protective_orders"], [])
        self.assertIsNone(p["liquidation_price"])

    def test_protection_side_and_margin_mode_never_mixed(self):
        client = self.make_client(
            {
                PROTECTION_PATH: response(
                    [order(posSide="long"), order(marginMode="crossed")]
                )
            }
        )
        p = client.get(BASE, headers=AUTH).json()["positions"][0]
        self.assertEqual(p["protection_status"], "reported")
        self.assertEqual(p["protective_orders"], [])


if __name__ == "__main__":
    unittest.main()
