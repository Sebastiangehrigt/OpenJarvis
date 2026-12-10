"""Server-side spending guard for every inference call.

``jarvis serve`` wraps its engine in :class:`BudgetGuardEngine` when any
``OPENJARVIS_BUDGET_*`` limit is configured. Because the chat routes, the
agent executor and the scheduler all share that engine object, every model
call — interactive or background — is counted and, once a limit is reached,
refused before it reaches the provider.

Usage is recorded in ``budget.db`` under the OpenJarvis home directory, so it
survives restarts whenever that directory is persisted (see
:mod:`openjarvis.server.persistence`). Periods are calendar-based in UTC.

Environment variables (empty/unset = no limit):

``OPENJARVIS_BUDGET_MAX_REQUESTS_PER_HOUR``
``OPENJARVIS_BUDGET_MAX_REQUESTS_PER_DAY``
``OPENJARVIS_BUDGET_MAX_TOKENS_PER_DAY``
``OPENJARVIS_BUDGET_MAX_COST_USD_PER_MONTH``
    Estimated at list prices from :data:`openjarvis.engine.cloud.PRICING`.
    Models without a listed price count as ``0`` towards this limit, so the
    request and token limits are the hard caps for them.

Limits changed through ``PUT /v1/budget/limits`` are stored in ``budget.db``
and take precedence over the environment.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from openjarvis.core.types import Message
from openjarvis.engine._stubs import InferenceEngine, StreamChunk

logger = logging.getLogger(__name__)

LIMIT_KEYS = (
    "max_requests_per_hour",
    "max_requests_per_day",
    "max_tokens_per_day",
    "max_cost_usd_per_month",
)

_ENV_PREFIX = "OPENJARVIS_BUDGET_"
_RETENTION_DAYS = 40


class BudgetExceededError(RuntimeError):
    """Raised instead of calling the model once a budget limit is reached."""


def limits_from_env(environ: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Read ``OPENJARVIS_BUDGET_*`` limits; unset or empty values mean no limit."""
    env = os.environ if environ is None else environ
    limits: Dict[str, Any] = {}
    for key in LIMIT_KEYS:
        raw = (env.get(_ENV_PREFIX + key.upper()) or "").strip()
        if not raw:
            limits[key] = None
            continue
        try:
            value = float(raw) if key == "max_cost_usd_per_month" else int(raw)
        except ValueError:
            logger.warning("Ignoring invalid %s%s=%r", _ENV_PREFIX, key.upper(), raw)
            value = None
        limits[key] = value
    return limits


def budget_configured(environ: Optional[Dict[str, str]] = None) -> bool:
    """Return ``True`` when at least one budget limit is set in the environment."""
    return any(v is not None for v in limits_from_env(environ).values())


def _period_starts(now: float) -> Dict[str, float]:
    dt = datetime.fromtimestamp(now, tz=timezone.utc)
    hour = dt.replace(minute=0, second=0, microsecond=0)
    day = hour.replace(hour=0)
    month = day.replace(day=1)
    return {
        "hour": hour.timestamp(),
        "day": day.timestamp(),
        "month": month.timestamp(),
    }


def _estimate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    try:
        from openjarvis.engine.cloud import estimate_cost

        return float(estimate_cost(model, prompt_tokens, completion_tokens))
    except Exception:  # pragma: no cover - pricing table is best-effort
        return 0.0


def _approx_tokens(text: str) -> int:
    """Rough token count (~4 characters per token) for streams without usage."""
    return max(1, len(text) // 4) if text else 0


def _message_text(messages: Sequence[Message]) -> str:
    parts: List[str] = []
    for m in messages:
        content = getattr(m, "content", None)
        if content is None and isinstance(m, dict):
            content = m.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and isinstance(block.get("text"), str):
                    parts.append(block["text"])
    return "\n".join(parts)


class BudgetLedger:
    """Thread-safe SQLite ledger of model usage plus the active limits."""

    def __init__(self, db_path: str | Path, limits: Dict[str, Any]) -> None:
        self._path = str(db_path)
        Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS usage (
                ts REAL NOT NULL,
                model TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL,
                completion_tokens INTEGER NOT NULL,
                cost_usd REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS usage_ts ON usage(ts);
            CREATE TABLE IF NOT EXISTS limits (
                key TEXT PRIMARY KEY,
                value REAL
            );
            """
        )
        self._conn.commit()
        self._env_limits = {k: limits.get(k) for k in LIMIT_KEYS}
        self._prune(time.time())

    # -- limits ---------------------------------------------------------

    @property
    def limits(self) -> Dict[str, Any]:
        merged = dict(self._env_limits)
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM limits").fetchall()
        for key, value in rows:
            if key not in LIMIT_KEYS:
                continue
            if value is None:
                merged[key] = None
            elif key == "max_cost_usd_per_month":
                merged[key] = float(value)
            else:
                merged[key] = int(value)
        return merged

    def set_limits(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        """Persist limit overrides. ``None`` removes a limit; ``0`` blocks all."""
        with self._lock:
            for key, value in updates.items():
                if key not in LIMIT_KEYS:
                    continue
                self._conn.execute(
                    "INSERT INTO limits(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, value),
                )
            self._conn.commit()
        return self.limits

    # -- usage ----------------------------------------------------------

    def usage(self, now: Optional[float] = None) -> Dict[str, Any]:
        now = time.time() if now is None else now
        starts = _period_starts(now)
        with self._lock:
            q = self._conn.execute
            req_hour = q(
                "SELECT COUNT(*) FROM usage WHERE ts >= ?", (starts["hour"],)
            ).fetchone()[0]
            req_day, tok_day = q(
                "SELECT COUNT(*), COALESCE(SUM(prompt_tokens + completion_tokens), 0) "
                "FROM usage WHERE ts >= ?",
                (starts["day"],),
            ).fetchone()
            cost_month = q(
                "SELECT COALESCE(SUM(cost_usd), 0) FROM usage WHERE ts >= ?",
                (starts["month"],),
            ).fetchone()[0]
        return {
            "requests_this_hour": int(req_hour),
            "requests_today": int(req_day),
            "tokens_today": int(tok_day),
            "cost_usd_this_month": round(float(cost_month), 6),
        }

    def check(self, now: Optional[float] = None) -> None:
        """Raise :class:`BudgetExceededError` if any limit is already used up."""
        limits = self.limits
        if all(v is None for v in limits.values()):
            return
        used = self.usage(now)
        checks = (
            ("max_requests_per_hour", "requests_this_hour", "requests this hour"),
            ("max_requests_per_day", "requests_today", "requests today"),
            ("max_tokens_per_day", "tokens_today", "tokens today"),
            ("max_cost_usd_per_month", "cost_usd_this_month", "USD this month"),
        )
        for limit_key, usage_key, label in checks:
            limit = limits.get(limit_key)
            if limit is not None and used[usage_key] >= limit:
                raise BudgetExceededError(
                    f"OpenJarvis budget limit reached: {used[usage_key]:g} of "
                    f"{limit:g} {label}. Requests resume when the period resets "
                    "(UTC) or after raising the limit (OPENJARVIS_BUDGET_"
                    f"{limit_key.upper()} or PUT /v1/budget/limits)."
                )

    def record(
        self,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        now: Optional[float] = None,
    ) -> None:
        now = time.time() if now is None else now
        prompt_tokens = max(0, int(prompt_tokens or 0))
        completion_tokens = max(0, int(completion_tokens or 0))
        cost = _estimate_cost(model, prompt_tokens, completion_tokens)
        with self._lock:
            self._conn.execute(
                "INSERT INTO usage(ts, model, prompt_tokens, completion_tokens, "
                "cost_usd) VALUES(?, ?, ?, ?, ?)",
                (now, model or "", prompt_tokens, completion_tokens, cost),
            )
            self._conn.commit()

    def status(self) -> Dict[str, Any]:
        return {"enabled": True, "limits": self.limits, "usage": self.usage()}

    def _prune(self, now: float) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM usage WHERE ts < ?", (now - _RETENTION_DAYS * 86400,)
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class BudgetGuardEngine(InferenceEngine):
    """Engine wrapper that enforces a :class:`BudgetLedger` on every call.

    Anything other than the generation methods is delegated to the wrapped
    engine, so routing helpers (``engine_key_for``, ``_engines``, …) keep
    working unchanged.
    """

    def __init__(self, engine: InferenceEngine, ledger: BudgetLedger) -> None:
        self._inner = engine
        self._ledger = ledger

    @property
    def ledger(self) -> BudgetLedger:
        return self._ledger

    @property
    def inner(self) -> InferenceEngine:
        return self._inner

    @property  # type: ignore[override]
    def engine_id(self) -> str:
        return getattr(self._inner, "engine_id", "budget")

    @property  # type: ignore[override]
    def is_cloud(self) -> bool:
        return bool(getattr(self._inner, "is_cloud", False))

    def __getattr__(self, name: str) -> Any:
        # Only reached for attributes not found on the wrapper itself.
        if name in ("_inner", "_ledger"):
            raise AttributeError(name)
        return getattr(self._inner, name)

    def generate(
        self,
        messages: Sequence[Message],
        *,
        model: str = "",
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        self._ledger.check()
        result = self._inner.generate(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )
        usage = (result or {}).get("usage") or {}
        prompt = usage.get("prompt_tokens")
        completion = usage.get("completion_tokens")
        if prompt is None and completion is None:
            prompt = _approx_tokens(_message_text(messages))
            completion = _approx_tokens(str((result or {}).get("content") or ""))
        self._ledger.record(model, prompt or 0, completion or 0)
        return result

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str = "",
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        self._ledger.check()
        produced: List[str] = []
        try:
            async for token in self._inner.stream(
                messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            ):
                produced.append(token)
                yield token
        finally:
            self._ledger.record(
                model,
                _approx_tokens(_message_text(messages)),
                _approx_tokens("".join(produced)),
            )

    async def stream_full(
        self,
        messages: Sequence[Message],
        *,
        model: str = "",
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        self._ledger.check()
        produced: List[str] = []
        usage: Dict[str, Any] = {}
        try:
            async for chunk in self._inner.stream_full(
                messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            ):
                if chunk.content:
                    produced.append(chunk.content)
                if chunk.usage:
                    usage = chunk.usage
                yield chunk
        finally:
            prompt = usage.get("prompt_tokens")
            completion = usage.get("completion_tokens")
            if prompt is None and completion is None:
                prompt = _approx_tokens(_message_text(messages))
                completion = _approx_tokens("".join(produced))
            self._ledger.record(model, prompt or 0, completion or 0)

    def list_models(self) -> List[str]:
        return self._inner.list_models()

    def health(self) -> bool:
        return self._inner.health()

    def can_serve(self, model: str) -> bool:
        return self._inner.can_serve(model)

    def prepare(self, model: str) -> None:
        self._inner.prepare(model)

    def close(self) -> None:
        try:
            self._inner.close()
        finally:
            self._ledger.close()


def wrap_engine_if_configured(
    engine: InferenceEngine, home: str | Path
) -> InferenceEngine:
    """Return ``engine`` wrapped in a budget guard when limits are configured."""
    if not budget_configured():
        return engine
    ledger = BudgetLedger(Path(home) / "budget.db", limits_from_env())
    logger.info("Budget guard active: %s", ledger.limits)
    return BudgetGuardEngine(engine, ledger)


def find_ledger(engine: Any) -> Optional[BudgetLedger]:
    """Return the ledger of a budget guard anywhere in a wrapper chain.

    ``create_app`` may wrap the served engine again (e.g. security
    guardrails, telemetry), so walk the usual inner-engine attributes.
    """
    for _ in range(8):
        if isinstance(engine, BudgetGuardEngine):
            return engine.ledger
        nxt = None
        for attr in ("_inner", "_engine", "inner", "engine"):
            nxt = engine.__dict__.get(attr) if hasattr(engine, "__dict__") else None
            if nxt is not None:
                break
        if nxt is None:
            return None
        engine = nxt
    return None


__all__ = [
    "BudgetExceededError",
    "BudgetGuardEngine",
    "BudgetLedger",
    "LIMIT_KEYS",
    "budget_configured",
    "find_ledger",
    "limits_from_env",
    "wrap_engine_if_configured",
]
