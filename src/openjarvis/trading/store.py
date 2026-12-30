"""Durable state: order journal, position, locks, audit events.

Every write is committed with ``synchronous=FULL`` before the caller goes on,
so an order ID is on disk before the order leaves the process.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from filelock import FileLock, Timeout

from openjarvis.trading import rules

logger = logging.getLogger("openjarvis.trading")

RUNNING, LOCKED, KILLED = "RUNNING", "LOCKED", "KILLED"
UNRESOLVED = ("PLANNED", "UNKNOWN", "ACK")


class AlreadyRunning(RuntimeError):
    pass


class Store:
    def __init__(self, directory: Path, budget: float = rules.BUDGET_EUR) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.kill_file = self.dir / "KILL"
        self.heartbeat_file = self.dir / "heartbeat.json"
        self._lock = FileLock(str(self.dir / "service.lock"))
        self.db = sqlite3.connect(
            self.dir / "trading.db", isolation_level=None, check_same_thread=False
        )
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS orders(
                client_oid TEXT PRIMARY KEY, purpose TEXT NOT NULL,
                symbol TEXT NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL,
                filled TEXT NOT NULL DEFAULT '0', created INTEGER NOT NULL,
                updated INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS events(
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL,
                level TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS trades(
                entry_oid TEXT PRIMARY KEY, closed INTEGER NOT NULL,
                net_eur REAL NOT NULL, data TEXT NOT NULL);
            """
        )
        self.db.execute(
            "INSERT OR IGNORE INTO state VALUES('wallet_eur', ?)",
            (json.dumps(budget),),
        )

    # -- process lock ---------------------------------------------------
    def acquire(self) -> None:
        try:
            self._lock.acquire(timeout=0)
        except Timeout as exc:
            raise AlreadyRunning("Ein Handelsprozess läuft bereits.") from exc

    def release(self) -> None:
        self._lock.release()

    def close(self) -> None:
        self.db.close()
        self._lock.release()

    # -- key/value state --------------------------------------------------
    def get(self, key: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key: str, value: Any) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO state VALUES(?,?)",
            (key, json.dumps(value, allow_nan=False)),
        )

    # -- status -----------------------------------------------------------
    @property
    def status(self) -> str:
        """The kill file wins, so it also works with a damaged database."""
        if self.kill_file.exists():
            return KILLED
        return LOCKED if self.get("lock_reason") else RUNNING

    def lock(self, reason: str, now: int) -> None:
        if not self.get("lock_reason"):
            self.put("lock_reason", reason)
            self.event(now, "ALARM", "locked", {"reason": reason})

    def kill(self, reason: str) -> None:
        fd = os.open(self.kill_file, os.O_CREAT | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(reason)
            f.flush()
            os.fsync(f.fileno())
        self.lock(f"Notabschaltung: {reason}", int(time.time() * 1000))

    def unlock(self, now: int, reason: str) -> None:
        """Manual only. Refused while an order or a position is open."""
        if self.unresolved():
            raise RuntimeError("Ungeklärte Orders vorhanden – Freigabe verweigert.")
        if self.get("position"):
            raise RuntimeError("Position noch offen – Freigabe verweigert.")
        if self.get("wallet_eur") <= rules.HALT_EUR:
            raise RuntimeError("Verlustgrenze erreicht – Freigabe verweigert.")
        self.kill_file.unlink(missing_ok=True)
        self.put("lock_reason", None)
        self.event(now, "WARN", "unlocked", {"reason": reason})

    # -- order journal ----------------------------------------------------
    def journal(
        self, oid: str, purpose: str, symbol: str, payload: dict, now: int
    ) -> bool:
        """Record the intent. False when this ID was ever used before."""
        cur = self.db.execute(
            "INSERT OR IGNORE INTO orders VALUES(?,?,?,'PLANNED',?,'0',?,?)",
            (oid, purpose, symbol, json.dumps(payload), now, now),
        )
        return cur.rowcount == 1

    def set_order(self, oid: str, status: str, now: int, filled: str = "0") -> None:
        self.db.execute(
            "UPDATE orders SET status=?, filled=?, updated=? WHERE client_oid=?",
            (status, filled, now, oid),
        )

    def known(self, oid: str) -> bool:
        return bool(
            self.db.execute(
                "SELECT 1 FROM orders WHERE client_oid=?", (oid,)
            ).fetchone()
        )

    def count_orders(self, like: str) -> int:
        return self.db.execute(
            "SELECT count(*) FROM orders WHERE client_oid LIKE ?", (like,)
        ).fetchone()[0]

    def unresolved(self) -> list[dict]:
        marks = ",".join("?" * len(UNRESOLVED))
        rows = self.db.execute(
            "SELECT client_oid,purpose,symbol,status,payload,created FROM orders"
            f" WHERE status IN ({marks}) ORDER BY created",
            UNRESOLVED,
        ).fetchall()
        keys = ("client_oid", "purpose", "symbol", "status", "payload", "created")
        return [{**dict(zip(keys, r)), "payload": json.loads(r[4])} for r in rows]

    # -- trades and audit ---------------------------------------------------
    def book_trade(self, entry_oid: str, net_eur: float, data: dict, now: int) -> float:
        """Book a result exactly once and clear the position atomically."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO trades VALUES(?,?,?,?)",
                (entry_oid, now, net_eur, json.dumps(data)),
            )
            wallet = self.get("wallet_eur")
            if cur.rowcount:
                wallet += net_eur
                self.put("wallet_eur", wallet)
            self.put("position", None)
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return wallet

    def trades(self) -> list[dict]:
        return [
            {"entry_oid": r[0], "closed": r[1], "net_eur": r[2], **json.loads(r[3])}
            for r in self.db.execute("SELECT * FROM trades ORDER BY closed")
        ]

    def event(self, ts: int, level: str, kind: str, data: dict | None = None) -> None:
        self.db.execute(
            "INSERT INTO events(ts,level,kind,data) VALUES(?,?,?,?)",
            (ts, level, kind, json.dumps(data or {}, default=str)),
        )
        severity = {"ALARM": logging.CRITICAL, "WARN": logging.WARNING}
        logger.log(severity.get(level, logging.INFO), "%s %s", kind, data or "")

    def events(self, limit: int = 20, level: str | None = None) -> list[dict]:
        where, args = ("WHERE level=?", [level]) if level else ("", [])
        rows = self.db.execute(
            f"SELECT ts,level,kind,data FROM events {where} ORDER BY id DESC LIMIT ?",
            (*args, limit),
        ).fetchall()
        return [
            dict(ts=r[0], level=r[1], kind=r[2], data=json.loads(r[3])) for r in rows
        ]

    # -- heartbeat ----------------------------------------------------------
    def heartbeat(self, now: int, **info: Any) -> None:
        tmp = self.heartbeat_file.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"ts": now, "pid": os.getpid(), "status": self.status, **info})
        )
        tmp.replace(self.heartbeat_file)

    def read_heartbeat(self) -> dict | None:
        try:
            return json.loads(self.heartbeat_file.read_text())
        except (OSError, ValueError):
            return None
