"""HTTP adapter: signing, demo lock-in, allow-list, strict parsing."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from decimal import Decimal as D
from pathlib import Path

import httpx
import pytest

import openjarvis.trading as package
from openjarvis.trading import bitget
from openjarvis.trading.bitget import BitgetDemo, BitgetPublic, DemoOnlyError
from openjarvis.trading.models import EntryPlan, ExchangeError, OrderNotFound
from openjarvis.trading.rules import STEP
from openjarvis.trading.service import make_exchange

NOW = 1_800_000_000_000 // STEP * STEP + 10_000


class Server:
    def __init__(self):
        self.requests, self.answers = [], {}

    def __call__(self, request):
        self.requests.append(request)
        path = request.url.path
        if path.endswith("/market/time"):
            # Seen live: this endpoint answers 404 on demo requests.
            if "paptrading" in request.headers:
                return httpx.Response(404, json={"code": "40404"})
            return self.ok({"serverTime": str(NOW)})
        answer = self.answers.get(path.rsplit("/", 1)[1], [])
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, httpx.Response) else self.ok(answer)

    @staticmethod
    def ok(data):
        return httpx.Response(200, json={"code": "00000", "data": data})

    def body(self):
        return json.loads(self.requests[-1].content)


@pytest.fixture
def server():
    return Server()


@pytest.fixture
def demo(server):
    return BitgetDemo(
        "key-abc", "secret-abc", "pass-abc",
        transport=httpx.MockTransport(server), clock=lambda: NOW / 1000,
    )  # fmt: skip


PLAN = EntryPlan(
    "SOLUSDT", 1, D("0.2"), D("100.04"), D("99.000"), D("102"), NOW, D("1.17")
)


def test_entry_request(demo, server):
    demo.place_entry(PLAN)
    body, request = server.body(), server.requests[-1]
    assert body == {
        "category": "USDT-FUTURES", "marginMode": "isolated",
        "requestTime": str(NOW), "receiveWindow": "5000",
        "symbol": "SOLUSDT", "side": "buy", "orderType": "limit",
        "timeInForce": "ioc", "qty": "0.2", "price": "100.04",
        "clientOid": PLAN.client_oid, "stopLoss": "99.000", "takeProfit": "102",
        "slTriggerBy": "market", "tpTriggerBy": "market",
        "slOrderType": "market", "tpOrderType": "market",
    }  # fmt: skip
    message = f"{NOW}POST/api/v3/trade/place-order{request.content.decode()}"
    digest = hmac.new(b"secret-abc", message.encode(), hashlib.sha256).digest()
    assert request.headers["ACCESS-SIGN"] == base64.b64encode(digest).decode()


def test_get_signature_covers_query(demo, server):
    demo.positions()
    request = server.requests[-1]
    query = request.url.raw_path.decode()
    digest = hmac.new(b"secret-abc", f"{NOW}GET{query}".encode(), hashlib.sha256)
    assert request.headers["ACCESS-SIGN"] == base64.b64encode(digest.digest()).decode()


def test_close_is_reduce_only(demo, server):
    demo.place_close("jv-x", "SOLUSDT", 1, D("0.2"))
    body = server.body()
    assert (body["side"], body["reduceOnly"], body["orderType"]) == (
        "sell", "yes", "market",
    )  # fmt: skip


def test_every_private_request_is_demo(demo, server):
    for method, path in bitget.PRIVATE_PATHS:
        demo._private(method, path, {"a": "1"})
    private = [r for r in server.requests if "ACCESS-KEY" in r.headers]
    assert len(private) == len(bitget.PRIVATE_PATHS)
    assert all(r.headers["paptrading"] == "1" for r in private)
    assert all(r.url.host == "api.bitget.com" for r in private)


def test_demo_uses_demo_market_prices(demo, server):
    """Demo prices differ from real ones; only EUR has no demo market."""
    for call in (demo.quote, demo.funding, demo.instrument, demo.taker_fee):
        with pytest.raises(ExchangeError):
            call("SOLUSDT")
        assert server.requests[-1].headers["paptrading"] == "1"
    with pytest.raises(ExchangeError):
        demo.eur_usdt()
    assert "paptrading" not in server.requests[-1].headers
    assert "ACCESS-KEY" not in server.requests[-1].headers


def test_live_trading_does_not_exist(monkeypatch, tmp_path):
    with pytest.raises(DemoOnlyError):
        BitgetDemo("a", "b", "c", demo=False)
    with pytest.raises(DemoOnlyError):
        make_exchange("live", tmp_path)
    for name in bitget.KEY_VARS:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(DemoOnlyError, match="BITGET_DEMO_API_KEY"):
        make_exchange("demo", tmp_path)


def test_dangerous_endpoints_are_unreachable(demo, server):
    for path in ("account/transfer", "account/withdrawal", "account/set-margin"):
        with pytest.raises(DemoOnlyError):
            demo._private("POST", f"/api/v3/{path}")
    assert not server.requests
    words = "transfer|withdraw|borrow|set-margin|sub-"
    assert not [p for _, p in bitget.PRIVATE_PATHS if re.search(words, p)]


def test_source_has_no_side_channels():
    """No keys, no Telegram/LLM use, no other host in the package."""
    text = "\n".join(p.read_text() for p in Path(package.__file__).parent.glob("*.py"))
    assert set(re.findall(r"https?://[\w.]+", text)) == {"https://api.bitget.com"}
    assert not re.search(r"telegram|openjarvis\.(engine|channels|agents)", text, re.I)
    assert not re.search(r"bg_[0-9a-f]{16,}", text)


def test_secrets_never_leak(demo, server):
    server.answers["place-order"] = httpx.ConnectTimeout("secret-abc key-abc")
    with pytest.raises(ExchangeError) as err:
        demo.place_entry(PLAN)
    assert "abc" not in f"{err.value}{err.value.__cause__}{demo!r}"
    assert err.value.__suppress_context__


@pytest.mark.parametrize(
    "answer",
    [
        httpx.ReadTimeout("x"),
        httpx.Response(502, text="<html>"),
        httpx.Response(429, json={"code": "429", "msg": "too many"}),
        httpx.Response(200, json={"code": "40725", "msg": "service error"}),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={}),
    ],
)
def test_unclear_answers_raise_once(demo, server, answer):
    server.answers["place-order"] = answer
    with pytest.raises(ExchangeError):
        demo.place_entry(PLAN)
    sent = [r for r in server.requests if r.url.path.endswith("place-order")]
    assert len(sent) == 1


def test_not_found_is_distinct(demo, server):
    server.answers["order-info"] = httpx.Response(400, json={"code": "25204"})
    with pytest.raises(OrderNotFound):
        demo.order("jv-1")
    server.answers["order-info"] = {"clientOid": "other"}
    with pytest.raises(ExchangeError):
        demo.order("jv-1")


def test_parsing(demo, server):
    server.answers.update(
        {
            "current-position": {"list": [
                {"symbol": "SOLUSDT", "posSide": "short", "total": "0.2",
                 "avgPrice": "100", "marginMode": "isolated", "leverage": "2"},
                {"symbol": "BTCUSDT", "posSide": "long", "total": "0"}]},
            "unfilled-strategy-orders": [
                {"orderId": "7", "symbol": "SOLUSDT", "posSide": None, "side": "buy",
                 "qty": "0.2", "status": "pending", "marginMode": "isolated",
                 "stopLoss": "101", "takeProfit": ""}],
            "info": {"permissions": ["uta_trade"]},
            "settings": {"accountMode": "unified", "holdMode": "one_way_mode",
                         "symbolConfigList": [
                             {"category": "USDT-FUTURES", "symbol": "SOLUSDT",
                              "marginMode": "crossed", "leverage": "20"},
                             {"category": "USDT-FUTURES", "symbol": "SOLUSDT",
                              "marginMode": "isolated", "leverage": "2"}]},
            "assets": {"assets": [{"coin": "USDT", "available": "500"}]},
        }
    )  # fmt: skip
    (position,) = demo.positions()
    assert (position.direction, position.qty, position.isolated) == (-1, D("0.2"), True)
    (prot,) = demo.protections()
    assert (prot.direction, prot.stop, prot.target) == (-1, D(101), None)
    account = demo.account()
    assert account.available_usdt == 500 and account.unified and account.one_way
    assert demo.isolated_leverage("SOLUSDT") == 2


def test_truncated_list_is_refused(demo, server):
    server.answers["unfilled-orders"] = {"list": [{"clientOid": "x"}] * 100}
    with pytest.raises(ExchangeError):
        demo.open_orders()


def candle_rows(n=100, last=None):
    last = last or NOW // STEP * STEP
    return [[str(last - i * STEP), "10", "11", "9", "10", "5", "50"] for i in range(n)]


def test_candles_drop_open_bar(demo, server):
    server.answers["candles"] = candle_rows()
    rows = demo.candles("SOLUSDT", "5m", 100)
    assert len(rows) == 99 and rows[-1][0] + STEP <= NOW


@pytest.mark.parametrize(
    "damage",
    [
        lambda r: r.pop(50),
        lambda r: r.append(list(r[3])),
        lambda r: r[5].__setitem__(4, "NaN"),
        lambda r: r[5].__setitem__(2, "8"),
        lambda r: r[5].__setitem__(3, "0"),
        lambda r: r.__delitem__(slice(0, 5)),
        lambda r: r.__delitem__(slice(20, None)),
        lambda r: r.__setitem__(4, ["x"]),
    ],
)
def test_bad_candles_are_refused(demo, server, damage):
    rows = candle_rows()
    damage(rows)
    server.answers["candles"] = rows
    with pytest.raises(ExchangeError):
        demo.candles("SOLUSDT", "5m", 100)


def test_quote_checks(demo, server):
    def ticker(bid, ask, ts=NOW):
        return [
            {"symbol": "SOLUSDT", "bid1Price": bid, "ask1Price": ask, "ts": str(ts)}
        ]

    server.answers["tickers"] = ticker("99", "100")
    assert demo.quote("SOLUSDT").ask == 100
    for bad in (ticker("101", "100"), ticker("99", "100", NOW - 60_000), []):
        server.answers["tickers"] = bad
        with pytest.raises(ExchangeError):
            demo.quote("SOLUSDT")


def test_eur_rate_is_inverted_on_the_cautious_side(demo, server):
    row = {"symbol": "USDTEUR", "bid1Price": "0.79", "ask1Price": "0.8", "ts": str(NOW)}
    server.answers["tickers"] = [row]
    with pytest.raises(ExchangeError):  # spread too wide
        demo.eur_usdt()
    row["bid1Price"] = "0.7999"
    assert demo.eur_usdt() == D("1.25")


def test_wrong_local_clock_is_refused(server):
    client = BitgetPublic(
        transport=httpx.MockTransport(server), clock=lambda: NOW / 1000 + 60
    )
    with pytest.raises(ExchangeError, match="Uhr"):
        client.now_ms()
