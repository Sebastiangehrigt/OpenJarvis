"""Cross-instance coordination: leases and delivery records.

Two primitives protect scheduled work from running in parallel or twice:

* **Lease**: a named, time-limited lock (``acquire_lease``). Only the holder
  runs a scheduler loop. The lease carries a fencing token that increases
  whenever it changes hands. Expiry uses the *database* clock, so clock skew
  between servers does not matter.
* **Delivery record**: ``claim_delivery(key)`` inserts a unique key (e.g.
  ``telegram:<task id>:<due time>``) and returns ``True`` only for the first
  caller anywhere. Work is done only after a successful claim, so every
  occurrence runs at most once even if two instances both think they hold
  the lease (e.g. after a network partition).

Backends:

* ``OPENJARVIS_COORDINATION_URL=postgresql://...``: a shared Postgres
  (any free tier or a self-hosted one). Needs the ``coordination`` extra
  (``psycopg``). Works across several server instances.
* otherwise a local SQLite file (``<config dir>/coordination.db``). Correct
  for one host only; instances with separate disks do not see each other.

Failure policy: if the store is unreachable, ``acquire_lease`` returns
``None`` and ``claim_delivery`` returns ``None`` (fail closed): work is
skipped and retried on the next poll instead of risking a duplicate.
"""

from __future__ import annotations

import logging
import os
import socket
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Optional, Protocol

logger = logging.getLogger(__name__)

DEFAULT_LEASE_SECONDS = 90.0


def new_holder_id() -> str:
    """Identifier for this process (host, pid, random suffix)."""
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


class CoordinationStore(Protocol):
    def acquire_lease(self, name: str, holder: str, ttl: float) -> Optional[int]:
        """Acquire or renew *name*; return the fencing token or ``None``."""

    def release_lease(self, name: str, holder: str) -> None: ...

    def claim_delivery(self, key: str, holder: str) -> Optional[bool]:
        """Record *key* once.

        ``True`` for the first claimant, ``False`` if already claimed,
        ``None`` if the store is unreachable (caller retries later).
        """

    def close(self) -> None: ...


# -- SQLite (single host) ---------------------------------------------------

_SQLITE_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS coordination_leases ("
    " name TEXT PRIMARY KEY, holder TEXT NOT NULL,"
    " expires_at REAL NOT NULL, token INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS coordination_deliveries ("
    " key TEXT PRIMARY KEY, holder TEXT NOT NULL, created_at REAL NOT NULL)",
)


class SQLiteCoordinationStore:
    """Coordination in a local SQLite file (one host)."""

    backend = "sqlite"
    shared = False

    def __init__(self, path: str | Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        # Autocommit; BEGIN IMMEDIATE takes the write lock for each operation,
        # so several processes on the same host serialize correctly.
        self._conn = sqlite3.connect(
            str(path), check_same_thread=False, timeout=10, isolation_level=None
        )
        self._lock = threading.Lock()
        for stmt in _SQLITE_SCHEMA:
            self._conn.execute(stmt)

    def acquire_lease(self, name: str, holder: str, ttl: float) -> Optional[int]:
        now = time.time()
        try:
            with self._lock:
                self._conn.execute("BEGIN IMMEDIATE")
                try:
                    row = self._conn.execute(
                        "SELECT holder, expires_at, token FROM coordination_leases "
                        "WHERE name=?",
                        (name,),
                    ).fetchone()
                    if row is None:
                        token = 1
                        self._conn.execute(
                            "INSERT INTO coordination_leases VALUES (?, ?, ?, ?)",
                            (name, holder, now + ttl, token),
                        )
                    elif row[0] == holder or row[1] < now:
                        token = row[2] if row[0] == holder else row[2] + 1
                        self._conn.execute(
                            "UPDATE coordination_leases SET holder=?, expires_at=?, "
                            "token=? WHERE name=?",
                            (holder, now + ttl, token, name),
                        )
                    else:
                        token = None
                    self._conn.execute("COMMIT")
                except Exception:
                    self._conn.execute("ROLLBACK")
                    raise
            return token
        except sqlite3.Error as exc:
            logger.warning("Coordination lease failed: %s", type(exc).__name__)
            return None

    def release_lease(self, name: str, holder: str) -> None:
        try:
            with self._lock:
                self._conn.execute(
                    "UPDATE coordination_leases SET expires_at=0 "
                    "WHERE name=? AND holder=?",
                    (name, holder),
                )
        except sqlite3.Error:
            pass

    def claim_delivery(self, key: str, holder: str) -> Optional[bool]:
        try:
            with self._lock:
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO coordination_deliveries VALUES (?, ?, ?)",
                    (key, holder, time.time()),
                )
            return cur.rowcount == 1
        except sqlite3.Error as exc:
            logger.warning("Coordination claim failed: %s", type(exc).__name__)
            return None

    def close(self) -> None:
        self._conn.close()


# -- Postgres (shared, multi-instance) --------------------------------------

_PG_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS coordination_leases ("
    " name TEXT PRIMARY KEY, holder TEXT NOT NULL,"
    " expires_at TIMESTAMPTZ NOT NULL, token BIGINT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS coordination_deliveries ("
    " key TEXT PRIMARY KEY, holder TEXT NOT NULL,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
)

# One atomic statement: take a free/expired lease or renew our own. The token
# grows only when the holder changes. Uses the database clock.
_PG_ACQUIRE = """
INSERT INTO coordination_leases AS l (name, holder, expires_at, token)
VALUES (%(name)s, %(holder)s, now() + make_interval(secs => %(ttl)s), 1)
ON CONFLICT (name) DO UPDATE
SET holder = EXCLUDED.holder,
    expires_at = EXCLUDED.expires_at,
    token = CASE WHEN l.holder = EXCLUDED.holder THEN l.token ELSE l.token + 1 END
WHERE l.holder = EXCLUDED.holder OR l.expires_at < now()
RETURNING token
"""


class PostgresCoordinationStore:
    """Coordination in a shared Postgres database (several instances)."""

    backend = "postgres"
    shared = True

    def __init__(self, url: str, *, connect_timeout: int = 5) -> None:
        import psycopg  # optional extra "coordination"

        self._psycopg = psycopg
        self._url = url
        self._timeout = connect_timeout
        self._lock = threading.Lock()
        self._conn = None
        # Connect lazily: an unreachable database at start-up must not stop
        # the server; operations return None (fail closed) until it is back.

    def _connection(self):
        if self._conn is None or self._conn.closed:
            conn = self._psycopg.connect(
                self._url, autocommit=True, connect_timeout=self._timeout
            )
            with conn.cursor() as cur:
                for stmt in _PG_SCHEMA:
                    cur.execute(stmt)
            self._conn = conn
        return self._conn

    def _run(self, sql: str, params: dict) -> Optional[tuple]:
        """Execute with one reconnect attempt; return the first row."""
        for attempt in (1, 2):
            try:
                with self._lock:
                    with self._connection().cursor() as cur:
                        cur.execute(sql, params)
                        return cur.fetchone() if cur.description else None
            except self._psycopg.OperationalError:
                self._conn = None
                if attempt == 2:
                    raise
        return None

    def acquire_lease(self, name: str, holder: str, ttl: float) -> Optional[int]:
        try:
            row = self._run(_PG_ACQUIRE, {"name": name, "holder": holder, "ttl": ttl})
            return int(row[0]) if row else None
        except Exception as exc:
            logger.warning("Coordination lease failed: %s", type(exc).__name__)
            return None

    def release_lease(self, name: str, holder: str) -> None:
        try:
            self._run(
                "UPDATE coordination_leases SET expires_at = now() "
                "WHERE name = %(name)s AND holder = %(holder)s",
                {"name": name, "holder": holder},
            )
        except Exception:
            pass

    def claim_delivery(self, key: str, holder: str) -> Optional[bool]:
        try:
            row = self._run(
                "INSERT INTO coordination_deliveries (key, holder) "
                "VALUES (%(key)s, %(holder)s) ON CONFLICT (key) DO NOTHING "
                "RETURNING key",
                {"key": key, "holder": holder},
            )
            return row is not None
        except Exception as exc:
            logger.warning("Coordination claim failed: %s", type(exc).__name__)
            return None

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()


class UnavailableCoordinationStore:
    """Stand-in when a shared store is configured but cannot be used.

    Never falls back to local storage: every call reports "unknown", so
    scheduled work waits instead of possibly running twice.
    """

    backend = "unavailable"
    shared = True

    def acquire_lease(self, name: str, holder: str, ttl: float) -> Optional[int]:
        return None

    def release_lease(self, name: str, holder: str) -> None:
        return None

    def claim_delivery(self, key: str, holder: str) -> Optional[bool]:
        return None

    def close(self) -> None:
        return None


def open_store(config_dir: Path) -> CoordinationStore:
    """Open the configured store; Postgres if a URL is set, else SQLite.

    A configured URL never silently falls back to a local file that other
    instances do not share: if the driver is missing, scheduled work is held
    back (fail closed) and a warning names the missing extra.
    """
    url = os.environ.get("OPENJARVIS_COORDINATION_URL", "").strip()
    if url:
        try:
            store = PostgresCoordinationStore(url)
        except ImportError:
            logger.error(
                "OPENJARVIS_COORDINATION_URL is set but psycopg is missing "
                "(install the 'coordination' extra); scheduled work is paused"
            )
            return UnavailableCoordinationStore()
        logger.info("Coordination store: postgres (shared)")
        return store
    logger.info("Coordination store: local SQLite (single host)")
    return SQLiteCoordinationStore(Path(config_dir) / "coordination.db")


class LeaseGuard:
    """Hold one named lease for a polling loop.

    Call :meth:`held` at the start of every poll: it acquires or renews the
    lease and returns whether this process may do the work now.
    """

    def __init__(
        self,
        store: CoordinationStore,
        name: str,
        *,
        holder: Optional[str] = None,
        ttl: float = DEFAULT_LEASE_SECONDS,
        clock=time.monotonic,
    ) -> None:
        self.store, self.name, self.ttl = store, name, ttl
        self.holder = holder or new_holder_id()
        self.token: Optional[int] = None
        self._clock = clock
        self._checked_at = float("-inf")

    def held(self) -> bool:
        # Renew at most every ttl/3 seconds: keeps a shared database (and its
        # free-tier compute budget) quiet while the lease stays valid.
        now = self._clock()
        if now - self._checked_at < self.ttl / 3:
            return self.token is not None
        self._checked_at = now
        token = self.store.acquire_lease(self.name, self.holder, self.ttl)
        if token != self.token:
            logger.info(
                "Lease %s %s", self.name, "acquired" if token is not None else "lost"
            )
        self.token = token
        return token is not None

    def release(self) -> None:
        self.store.release_lease(self.name, self.holder)
        self.token = None
        self._checked_at = float("-inf")
