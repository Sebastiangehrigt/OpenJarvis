"""Private, read-only HYPE watch using the existing Telegram sender.

No model calls, exchange credentials, order APIs, incoming HTTP endpoints,
or dynamic destinations. The fixed public candle endpoint is the only market
network access. Free hosting downtime is deliberately not hidden.
"""

from __future__ import annotations

import logging
import math
import re
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

import httpx

logger = logging.getLogger(__name__)
URL = "https://api.bitget.com/api/v2/mix/market/candles"
ALIAS = "telegram:default"
BERLIN = ZoneInfo("Europe/Berlin")
TEST_MESSAGE = (
    "JARVIS – Testnachricht: Die private HYPE-Kurswache ist "
    "mit deinem bisherigen Telegram-Kanal verbunden. "
    "Keine KI-Anfrage und kein Handel ausgelöst."
)
POLL_SECONDS = 30
MIN_ALERT_GAP = 3600


@dataclass(frozen=True)
class Candle:
    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float


def parse_candles(payload: dict, now: float, interval: int) -> list[Candle]:
    """Fail closed on stale, incomplete, duplicate, or malformed series."""
    now_ms = int(now * 1000)
    if payload.get("code") != "00000":
        raise ValueError("exchange error")
    if abs(int(payload["requestTime"]) - now_ms) > 90_000:
        raise ValueError("stale exchange response")
    boundary = now_ms // interval * interval
    result = []
    for row in payload["data"]:
        ts = int(row[0])
        if ts >= boundary:
            continue
        o, h, low, c, volume = map(float, [*row[1:5], row[6]])
        if not all(math.isfinite(x) for x in (o, h, low, c, volume)):
            raise ValueError("nonfinite data")
        if not 0 < low <= min(o, c) <= max(o, c) <= h or volume < 0:
            raise ValueError("invalid candle")
        result.append(Candle(ts, o, h, low, c, volume))
    result.sort(key=lambda c: c.ts)
    if (
        len(result) < 14
        or result[-1].ts != boundary - interval
        or any(b.ts - a.ts != interval for a, b in pairwise(result))
    ):
        raise ValueError("missing or stale candles")
    return result


def fetch_series(symbol: str, interval: int, now: float) -> list[Candle]:
    if symbol not in {"HYPEUSDT", "BTCUSDT"} or interval not in {300_000, 900_000}:
        raise ValueError("unsupported fixed market")
    with httpx.Client(timeout=8.0, follow_redirects=False, trust_env=False) as client:
        response = client.get(
            URL,
            params={
                "symbol": symbol,
                "productType": "USDT-FUTURES",
                "granularity": "5m" if interval == 300_000 else "15m",
                "limit": 16,
            },
        )
        response.raise_for_status()
        return parse_candles(response.json(), now, interval)


@dataclass(frozen=True)
class Signal:
    candle: int
    direction: str
    level: float
    close: float
    volume_ratio: float
    confirmed_at: int

    def message(self) -> str:
        local = datetime.fromtimestamp(self.confirmed_at / 1000, BERLIN)
        return (
            f"JARVIS – HYPE/USDT | {self.direction}-Beobachtung\n"
            f"Bitget, {local:%d.%m.%Y %H:%M %Z} (abgeschlossene 5-Minuten-Kerze).\n"
            f"Letzter Kerzenschluss: {self.close:.4f} USDT\n"
            f"Ausbruchsniveau: {self.level:.4f} USDT\n"
            f"15-Minuten-Umsatz: {self.volume_ratio:.2f}× Median der 12 Vorkerzen.\n"
            "Rücktest und Bitcoin-Richtung stimmen mit dem Signal überein. "
            "Ein Rückfall auf die andere Seite des Niveaus entkräftet das Setup.\n"
            "Nur technische Beobachtung, kein Echtzeitkurs und keine Kaufanweisung. "
            "Kein Hebel empfohlen; allenfalls Demohandel. "
            "Gebühren, Spread und Funding sind nicht geprüft. Keine Order ausgeführt."
        )


def analyze(
    hype: list[Candle], short: list[Candle], btc: list[Candle]
) -> Signal | None:
    last = hype[-1]
    prior = hype[-13:-1]
    base = median(c.volume for c in prior)
    if base <= 0 or last.volume / base < 2:
        return None
    # Require a later closed 5-minute candle to confirm a genuine retest.
    confirm = short[-1]
    if confirm.ts < last.ts + 900_000:
        return None
    resistance = max(c.high for c in prior)
    support = min(c.low for c in prior)
    if (
        last.close > resistance
        and confirm.close > resistance
        and resistance * 0.996 <= confirm.low <= resistance * 1.004
        and btc[-1].close > btc[-1].open
    ):
        direction, level = "Long", resistance
    elif (
        last.close < support
        and confirm.close < support
        and support * 0.996 <= confirm.high <= support * 1.004
        and btc[-1].close < btc[-1].open
    ):
        direction, level = "Short", support
    else:
        return None
    return Signal(
        last.ts,
        direction,
        level,
        confirm.close,
        last.volume / base,
        confirm.ts + 300_000,
    )


class HypeWatch:
    """Single fixed-recipient worker with bounded state and explicit opt-in."""

    def __init__(
        self,
        channel: Any,
        state_path: Path,
        *,
        test_deadline: float = 0,
        clock: Callable[[], float] = time.time,
        fetch: Callable = fetch_series,
    ) -> None:
        self.channel = channel
        self.clock = clock
        self.fetch = fetch
        self.test_deadline = test_deadline
        self.test_due = 0
        self.test_is_auto = False
        self.state_path = state_path
        state_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread = None
        self.last_bucket = -1
        self.health = "noch keine Marktprüfung"
        with sqlite3.connect(state_path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            db.execute("INSERT OR IGNORE INTO state VALUES ('enabled', '1')")
        if (
            test_deadline > clock() + 60
            and self.get("enabled") == "1"
            and self.get("auto_test_marker") != str(test_deadline)
        ):
            self.test_due = clock() + 60
            self.test_is_auto = True

    def get(self, key: str, default: str = "") -> str:
        with sqlite3.connect(self.state_path) as db:
            row = db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
            return row[0] if row else default

    def put(self, key: str, value: str) -> None:
        with sqlite3.connect(self.state_path) as db:
            db.execute("INSERT OR REPLACE INTO state VALUES (?,?)", (key, value))

    def owner(self) -> str | None:
        try:
            allowed = self.channel.outbound_allowlist()
            if len(allowed) != 1:
                return None
            owner = next(iter(allowed))
            # Telegram private user chats have positive numeric IDs.
            return owner if re.fullmatch(r"[1-9][0-9]{0,19}", owner) else None
        except Exception:  # noqa: BLE001 - fail closed; never log sensitive exceptions
            return None

    def send(self, message: str) -> bool:
        if not self.owner():
            return False
        try:
            return self.channel.send(ALIAS, message) is True
        except Exception:  # noqa: BLE001 - fail closed; never log sensitive exceptions
            return False

    def handle(self, cm: Any) -> str | None:
        content = (getattr(cm, "content", "") or "").strip()
        if not re.match(r"^/hype(?:@\w+)?(?=\s|$)", content, re.IGNORECASE):
            return None
        owner = self.owner()
        if (
            not owner
            or getattr(cm, "channel", "") != "telegram"
            or str(getattr(cm, "conversation_id", "")) != owner
            or str(getattr(cm, "sender", "")) != owner
        ):
            return "Kurswache nur im freigegebenen privaten Chat verfügbar."
        command = re.fullmatch(r"/hype(?:@\w+)?(?:\s+(\w+))?", content, re.IGNORECASE)
        if not command:
            return "/hype status · /hype test · /hype start · /hype stop"
        action = (command[1] or "status").lower()
        with self.lock:
            if action == "stop":
                self.put("enabled", "0")
                self.test_due = 0
                if self.test_is_auto:
                    self.put("auto_test_marker", str(self.test_deadline))
                self.test_is_auto = False
                return "HYPE-Kurswache gestoppt."
            if action == "start":
                self.put("enabled", "1")
                return "HYPE-Kurswache aktiv, solange der Server läuft."
            if action == "test":
                if self.test_due:
                    return "Testnachricht bereits eingeplant."
                if self.clock() - float(self.get("last_test", "0")) < 300:
                    return "Bitte mindestens fünf Minuten zwischen Tests warten."
                self.test_due = self.clock() + 60
                self.test_is_auto = False
                self.test_deadline = self.clock() + 180
                return "Private Testnachricht in ungefähr einer Minute eingeplant."
            if action == "status":
                active = self.get("enabled") == "1"
                return f"HYPE-Kurswache: {'aktiv' if active else 'gestoppt'}; {self.health}. Keine Orders."
        return "/hype status · /hype test · /hype start · /hype stop"

    def tick(self) -> None:
        now = self.clock()
        with self.lock:
            if not self.owner():
                self.health = "kein eindeutig freigegebener privater Chat"
                return
            if self.test_due and now >= self.test_due:
                self.test_due = 0
                if self.test_is_auto:
                    self.put("auto_test_marker", str(self.test_deadline))
                    self.test_is_auto = False
                if (
                    now <= self.test_deadline
                    and now - float(self.get("last_test", "0")) >= 300
                ):
                    # Claim before network send. An uncertain delivery is not retried.
                    self.put("last_test", str(now))
                    ok = self.send(TEST_MESSAGE)
                    logger.warning(
                        "HYPE private Telegram test %s", "delivered" if ok else "failed"
                    )
            if self.get("enabled") != "1":
                return
            bucket = int(now // 300)
            if bucket == self.last_bucket:
                return
            self.last_bucket = bucket
        try:
            market = self.fetch("HYPEUSDT", 900_000, now)
            confirm = self.fetch("HYPEUSDT", 300_000, now)
            btc = self.fetch("BTCUSDT", 900_000, now)
            sig = analyze(market, confirm, btc)
        except Exception:  # noqa: BLE001 - fail closed; never log sensitive exceptions
            with self.lock:
                self.health = "Marktdaten nicht verifiziert"
            return
        with self.lock:
            self.health = (
                f"Marktdaten geprüft {datetime.fromtimestamp(now, BERLIN):%H:%M %Z}"
            )
            if (
                self.stop_event.is_set()
                or self.get("enabled") != "1"
                or not self.owner()
                or not sig
                or self.clock() * 1000 - sig.confirmed_at > 300_000
                or str(sig.candle) == self.get("last_candle")
                or now - float(self.get("last_alert", "0")) < MIN_ALERT_GAP
            ):
                return
            self.put("last_candle", str(sig.candle))
            self.put("last_alert", str(now))
            logger.info(
                "HYPE market watch signal %s",
                "delivered" if self.send(sig.message()) else "failed",
            )

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - fail closed; never log sensitive exceptions
                logger.warning("HYPE watch iteration failed")
            self.stop_event.wait(POLL_SECONDS)

    def start(self) -> None:
        if self.thread is None:
            self.thread = threading.Thread(
                target=self._loop, name="hype-watch", daemon=True
            )
            self.thread.start()
            logger.warning("HYPE private watch started")

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)
