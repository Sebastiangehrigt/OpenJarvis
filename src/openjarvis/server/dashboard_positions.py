"""Opt-in private Bitget UTA position view. GET-only, no execution hooks."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

PREFIX = "/dashboard-positions/v1"
CATEGORY = "USDT-FUTURES"
HOST = "https://api.bitget.com"
ACCOUNT_PATH = "/api/v3/account/info"
POSITIONS_PATH = "/api/v3/position/current-position"
PROTECTION_PATH = "/api/v3/trade/unfilled-strategy-orders"
TICKERS_PATH = "/api/v3/market/tickers"
PRIVATE_PATHS = frozenset({ACCOUNT_PATH, POSITIONS_PATH, PROTECTION_PATH})
TOKEN_FORMAT = re.compile(r"oj_positions_[A-Za-z0-9_-]{32,128}\Z")
SYMBOL_FORMAT = re.compile(r"[A-Z0-9._-]{1,48}\Z")
MAX_AGE_MS = 60_000
MAX_ROWS = 2_000
MAX_RESPONSE_BYTES = 4_000_000
MIN_REFRESH_SECONDS = 5
KEY_VARS = (
    "BITGET_READONLY_API_KEY",
    "BITGET_READONLY_API_SECRET",
    "BITGET_READONLY_API_PASSPHRASE",
)
READONLY_TYPES = frozenset({"read-only", "readonly", "read_only"})


class Unavailable(Exception):
    """The exchange response could not be verified."""


class PermissionDenied(Exception):
    """The supplied key is not explicitly minimal read-only."""


@dataclass(frozen=True, repr=False)
class Credentials:
    key: str
    secret: str
    passphrase: str


def settings_from_env(admin_key: str, environ=None):
    """Require a new scoped credential; never expose positions in keyless mode."""
    env = os.environ if environ is None else environ
    if env.get("OPENJARVIS_BITGET_POSITIONS_ENABLED") != "1" or not admin_key:
        return None
    scoped_key = env.get("OPENJARVIS_BITGET_POSITIONS_TOKEN", "")
    origin = env.get("OPENJARVIS_BITGET_POSITIONS_ORIGIN", "")
    try:
        parsed = urlsplit(origin)
        valid_origin = (
            parsed.scheme == "https"
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
            and parsed.port in (None, 443)
            and origin == f"https://{parsed.netloc}"
            and parsed.netloc == parsed.hostname
            and not any(ch.isspace() for ch in origin)
            and "*" not in origin
        )
    except ValueError:
        valid_origin = False
    excluded = (
        admin_key,
        env.get("OPENJARVIS_DASHBOARD_INBOX_TOKEN", ""),
        *(env.get(name, "") for name in KEY_VARS),
    )
    if (
        not valid_origin
        or not TOKEN_FORMAT.fullmatch(scoped_key)
        or any(
            hmac.compare_digest(scoped_key.encode(), item.encode())
            for item in excluded
        )
    ):
        return None
    return origin, scoped_key


def credentials_from_env(environ=None):
    env = os.environ if environ is None else environ
    values = tuple(env.get(name, "") for name in KEY_VARS)
    if not all(
        value
        and value == value.strip()
        and len(value) <= 512
        and all(32 <= ord(ch) < 127 for ch in value)
        for value in values
    ):
        return None
    return Credentials(*values)


def _iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()


def _now_ms():
    return time.time_ns() // 1_000_000


def _timestamp(value, now):
    if (
        not isinstance(value, (str, int))
        or isinstance(value, bool)
        or not str(value).isdigit()
        or len(str(value)) > 13
    ):
        raise Unavailable()
    stamp = int(value)
    if abs(now - stamp) > MAX_AGE_MS:
        raise Unavailable()
    return stamp


def _number(value, *, optional=False, positive=False, nonnegative=False):
    """Return bounded precision decimal strings, never float, never raw text."""
    if value in ("", None) and optional:
        return None
    if not isinstance(value, str) or not 1 <= len(value) <= 96:
        raise Unavailable()
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise Unavailable() from exc
    if (
        not number.is_finite()
        or not -32 <= number.adjusted() <= 32
        or (positive and number <= 0)
        or (nonnegative and number < 0)
    ):
        raise Unavailable()
    return format(number, "f")


def _symbol(value):
    if not isinstance(value, str) or not SYMBOL_FORMAT.fullmatch(value):
        raise Unavailable()
    return value


def _category(row):
    category = row.get("category")
    if not isinstance(category, str) or category.upper() != CATEGORY:
        raise Unavailable()


def _rows(value):
    if (
        not isinstance(value, list)
        or len(value) > MAX_ROWS
        or any(not isinstance(item, dict) for item in value)
    ):
        raise Unavailable()
    return value


def _position(row):
    _category(row)
    size = _number(row.get("total"), nonnegative=True)
    if Decimal(size) == 0:
        return None
    symbol = _symbol(row.get("symbol"))
    side = row.get("posSide")
    mode = row.get("marginMode")
    if side not in ("long", "short") or mode not in ("isolated", "crossed"):
        raise Unavailable()
    margin_coin = _symbol(row.get("marginCoin"))
    liquidation = _number(row.get("liquidationPrice"), optional=True)
    if liquidation is not None and Decimal(liquidation) <= 0:
        liquidation = None
    return {
        "symbol": symbol,
        "side": side,
        "size": size,
        "margin_coin": margin_coin,
        "leverage": _number(row.get("leverage"), positive=True),
        "margin_mode": mode,
        "entry_price": _number(row.get("avgPrice"), optional=True, positive=True),
        "mark_price": _number(row.get("markPrice"), optional=True, positive=True),
        "last_price": None,
        "last_price_as_of": None,
        "unrealized_pnl": _number(row.get("unrealisedPnl"), optional=True),
        "profit_rate": _number(row.get("profitRate"), optional=True),
        "liquidation_price": liquidation,
        "protective_orders": [],
        "protection_status": "unavailable",
    }


def _attach_orders(positions, data):
    """Only matching reported pending TP/SL orders; never assert coverage."""
    groups = {(p["symbol"], p["side"], p["margin_mode"]): [] for p in positions}
    for row in _rows(data):
        _category(row)
        symbol = _symbol(row.get("symbol"))
        if not any(key[0] == symbol for key in groups):
            continue
        side, mode = row.get("posSide"), row.get("marginMode")
        if side not in ("long", "short") or mode not in ("crossed", "isolated"):
            raise Unavailable()
        key = symbol, side, mode
        if key not in groups:
            continue
        status = row.get("status")
        if status != "pending":
            # A strategy being submitted is not confirmed exchange-side protection.
            raise Unavailable()
        tp = _number(row.get("takeProfit"), optional=True)
        sl = _number(row.get("stopLoss"), optional=True)
        tp = tp if tp is not None and Decimal(tp) > 0 else None
        sl = sl if sl is not None and Decimal(sl) > 0 else None
        if tp is None and sl is None:
            raise Unavailable()
        triggers = []
        for field, price in (("tpTriggerBy", tp), ("slTriggerBy", sl)):
            trigger = row.get(field) if price is not None else None
            if trigger not in ("mark", "market", None, ""):
                raise Unavailable()
            triggers.append(trigger or None)
        groups[key].append(
            {
                "qty": _number(row.get("qty"), optional=True, nonnegative=True),
                "take_profit": tp,
                "stop_loss": sl,
                "tp_trigger_by": triggers[0],
                "sl_trigger_by": triggers[1],
            }
        )
    for pos in positions:
        pos["protective_orders"] = groups[
            (pos["symbol"], pos["side"], pos["margin_mode"])
        ]
        pos["protection_status"] = "reported"


def _attach_tickers(positions, data, now):
    """Public quotes are separate from position mark prices."""
    needed = {p["symbol"] for p in positions}
    tickers = {}
    for row in _rows(data):
        symbol = _symbol(row.get("symbol"))
        if symbol not in needed:
            continue
        _category(row)
        if symbol in tickers:
            raise Unavailable()
        stamp = _timestamp(row.get("ts"), now)
        tickers[symbol] = (
            _number(row.get("lastPrice"), positive=True),
            _iso(stamp),
        )
    for pos in positions:
        if pos["symbol"] in tickers:
            pos["last_price"], pos["last_price_as_of"] = tickers[pos["symbol"]]
    return set(tickers) == needed


class Reader:
    """Fixed HTTPS endpoints and GET method. No user-controlled outbound URL."""

    def __init__(self, credentials, *, transport=None, clock=_now_ms):
        self.creds = credentials
        self.transport = transport
        self.clock = clock

    def _get(self, client, path, pairs=()):
        private = path in PRIVATE_PATHS
        if not private and path != TICKERS_PATH:
            raise Unavailable()
        query = urlencode(pairs)
        suffix = path + ("?" + query if query else "")
        stamp = str(self.clock())
        headers = {"Accept": "application/json", "locale": "en-US"}
        if private:
            payload = (stamp + "GET" + suffix).encode()
            signature = base64.b64encode(
                hmac.digest(self.creds.secret.encode(), payload, hashlib.sha256)
            ).decode("ascii")
            headers.update(
                {
                    "ACCESS-KEY": self.creds.key,
                    "ACCESS-PASSPHRASE": self.creds.passphrase,
                    "ACCESS-TIMESTAMP": stamp,
                    "ACCESS-SIGN": signature,
                }
            )
        try:
            response = client.get(HOST + suffix, headers=headers)
            response.raise_for_status()
            if len(response.content) > MAX_RESPONSE_BYTES:
                raise Unavailable()
            body = response.json()
            if not isinstance(body, dict) or body.get("code") != "00000":
                raise Unavailable()
            return body["data"], _timestamp(body["requestTime"], self.clock())
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            # Raw upstream responses and errors can contain private values.
            raise Unavailable() from exc

    def snapshot(self):
        with httpx.Client(
            timeout=8.0,
            follow_redirects=False,
            trust_env=False,
            transport=self.transport,
        ) as client:
            info, _ = self._get(client, ACCOUNT_PATH)
            if (
                not isinstance(info, dict)
                or info.get("permType") not in READONLY_TYPES
                or info.get("permissions") != ["uta_trade"]
            ):
                # Require the key's actual metadata before any position read.
                # Do not expose identifiers, IPs, or permission response.
                raise PermissionDenied()
            data, stamp = self._get(
                client, POSITIONS_PATH, (("category", CATEGORY),)
            )
            if not isinstance(data, dict):
                raise Unavailable()
            positions = [
                p
                for row in _rows(data.get("list"))
                if (p := _position(row)) is not None
            ]
            if len({(p["symbol"], p["side"]) for p in positions}) != len(positions):
                raise Unavailable()

            orders_as_of = None
            partial = any(
                p[k] is None
                for p in positions
                for k in ("entry_price", "mark_price", "unrealized_pnl", "profit_rate")
            )
            if positions:
                try:
                    orders, order_stamp = self._get(
                        client,
                        PROTECTION_PATH,
                        (("category", CATEGORY), ("type", "tpsl")),
                    )
                    _attach_orders(positions, orders)
                    orders_as_of = _iso(order_stamp)
                except Unavailable:
                    partial = True
                try:
                    ticks, _ = self._get(
                        client, TICKERS_PATH, (("category", CATEGORY),)
                    )
                    if not _attach_tickers(positions, ticks, self.clock()):
                        partial = True
                except Unavailable:
                    partial = True

            return {
                "status": "partial" if partial else "ready",
                "source": "bitget_uta",
                "category": CATEGORY,
                "checked_at": _iso(self.clock()),
                "positions_as_of": _iso(stamp),
                "orders_as_of": orders_as_of,
                "positions": positions,
            }


def _empty(status):
    return {
        "status": status,
        "source": "bitget_uta",
        "category": CATEGORY,
        "checked_at": _iso(_now_ms()),
        "positions_as_of": None,
        "orders_as_of": None,
        "positions": [],
    }


def _response(value, status=200):
    return JSONResponse(
        value,
        status_code=status,
        headers={
            "Cache-Control": "private, no-store, max-age=0",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
            "Vary": "Origin, Authorization",
        },
    )


def create_router(origin, scoped_key, *, credentials=None, reader_factory=Reader):
    """Exact Origin plus independent bearer token, outside broad API-key auth."""
    router = APIRouter(prefix=PREFIX, include_in_schema=False)
    busy = threading.Lock()
    next_allowed = 0.0

    @router.get("/positions")
    def positions(req: Request):
        nonlocal next_allowed
        scheme, _, token = req.headers.get("authorization", "").partition(" ")
        if (
            req.headers.get("origin") != origin
            or scheme.lower() != "bearer"
            or not scoped_key
            or not hmac.compare_digest(token.encode(), scoped_key.encode())
        ):
            return _response({"error": "unauthorized"}, 401)
        if req.url.query:
            return _response({"error": "invalid_request"}, 400)
        if credentials is None:
            return _response(_empty("unconfigured"))
        if not busy.acquire(blocking=False):
            return _response(_empty("retry_later"), 429)
        try:
            if time.monotonic() < next_allowed:
                return _response(_empty("retry_later"), 429)
            next_allowed = time.monotonic() + MIN_REFRESH_SECONDS
            try:
                return _response(reader_factory(credentials).snapshot())
            except PermissionDenied:
                return _response(_empty("permission_denied"), 503)
            except Exception:  # noqa: BLE001 - response must not leak private errors
                # Fail closed for malformed/unavailable exchange data; no
                # exception body, stack trace, permission response or key.
                return _response(_empty("unavailable"), 503)
        finally:
            busy.release()

    return router
