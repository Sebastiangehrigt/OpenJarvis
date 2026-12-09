"""Tests for the server-side budget guard (``openjarvis.server.budget``)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from openjarvis.core.types import Message, Role  # noqa: E402
from openjarvis.engine._stubs import InferenceEngine, StreamChunk  # noqa: E402
from openjarvis.server.budget import (  # noqa: E402
    BudgetExceededError,
    BudgetGuardEngine,
    BudgetLedger,
    budget_configured,
    find_ledger,
    limits_from_env,
    wrap_engine_if_configured,
)

NO_LIMITS = {
    "max_requests_per_hour": None,
    "max_requests_per_day": None,
    "max_tokens_per_day": None,
    "max_cost_usd_per_month": None,
}


class _Engine(InferenceEngine):
    engine_id = "fake"

    def __init__(self) -> None:
        self.calls = 0
        self.extra_attribute = "delegated"

    def generate(self, messages, *, model, temperature=0.7, max_tokens=1024, **kw):
        self.calls += 1
        return {
            "content": "hi",
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }

    async def stream(self, messages, *, model, temperature=0.7, max_tokens=1024, **kw):
        self.calls += 1
        for token in ["abcd", "efgh"]:
            yield token

    async def stream_full(
        self, messages, *, model, temperature=0.7, max_tokens=1024, **kw
    ):
        self.calls += 1
        yield StreamChunk(content="hello")
        yield StreamChunk(
            finish_reason="stop",
            usage={"prompt_tokens": 7, "completion_tokens": 3},
        )

    def list_models(self):
        return ["m"]

    def health(self):
        return True


def _msgs():
    return [Message(role=Role.USER, content="hello there")]


def _ledger(tmp_path, **limits):
    return BudgetLedger(tmp_path / "budget.db", {**NO_LIMITS, **limits})


def test_limits_from_env_parses_and_ignores_invalid():
    env = {
        "OPENJARVIS_BUDGET_MAX_REQUESTS_PER_DAY": "300",
        "OPENJARVIS_BUDGET_MAX_COST_USD_PER_MONTH": "2.5",
        "OPENJARVIS_BUDGET_MAX_TOKENS_PER_DAY": "lots",
        "OPENJARVIS_BUDGET_MAX_REQUESTS_PER_HOUR": "",
    }
    assert limits_from_env(env) == {
        "max_requests_per_hour": None,
        "max_requests_per_day": 300,
        "max_tokens_per_day": None,
        "max_cost_usd_per_month": 2.5,
    }
    assert budget_configured(env)
    assert not budget_configured({})


def test_generate_records_usage_and_blocks_at_limit(tmp_path):
    inner = _Engine()
    guard = BudgetGuardEngine(inner, _ledger(tmp_path, max_requests_per_day=2))

    guard.generate(_msgs(), model="m")
    guard.generate(_msgs(), model="m")
    with pytest.raises(BudgetExceededError, match="2 of 2 requests today"):
        guard.generate(_msgs(), model="m")

    assert inner.calls == 2  # the blocked call never reached the provider
    usage = guard.ledger.usage()
    assert usage["requests_today"] == 2
    assert usage["tokens_today"] == 30


def test_token_limit(tmp_path):
    guard = BudgetGuardEngine(_Engine(), _ledger(tmp_path, max_tokens_per_day=15))
    guard.generate(_msgs(), model="m")  # 15 tokens
    with pytest.raises(BudgetExceededError, match="tokens today"):
        guard.generate(_msgs(), model="m")


def test_cost_limit_uses_list_prices(tmp_path):
    ledger = _ledger(tmp_path, max_cost_usd_per_month=0.01)
    ledger.record("gpt-4o", 1_000_000, 0)  # far above one cent at list price
    with pytest.raises(BudgetExceededError, match="USD this month"):
        ledger.check()


def test_periods_reset(tmp_path):
    ledger = _ledger(tmp_path, max_requests_per_hour=1)
    t0 = datetime(2026, 12, 1, 10, 30, tzinfo=timezone.utc).timestamp()
    ledger.record("m", 1, 1, now=t0)
    with pytest.raises(BudgetExceededError):
        ledger.check(now=t0 + 60)
    ledger.check(now=t0 + 3600)  # next hour: allowed again


def test_stream_and_stream_full_are_counted(tmp_path):
    guard = BudgetGuardEngine(_Engine(), _ledger(tmp_path))

    async def consume():
        async for _ in guard.stream(_msgs(), model="m"):
            pass
        async for _ in guard.stream_full(_msgs(), model="m"):
            pass

    asyncio.run(consume())
    usage = guard.ledger.usage()
    assert usage["requests_today"] == 2
    # stream: ~len/4 estimates (2 + 2); stream_full: provider usage (7 + 3)
    assert usage["tokens_today"] == 14


def test_stream_blocked_before_provider(tmp_path):
    inner = _Engine()
    guard = BudgetGuardEngine(inner, _ledger(tmp_path, max_requests_per_day=0))

    async def consume():
        async for _ in guard.stream_full(_msgs(), model="m"):
            pass

    with pytest.raises(BudgetExceededError):
        asyncio.run(consume())
    assert inner.calls == 0


def test_limits_persist_and_override_env(tmp_path):
    ledger = _ledger(tmp_path, max_requests_per_day=100)
    ledger.set_limits({"max_requests_per_day": 5, "max_tokens_per_day": None})
    ledger.close()

    reopened = _ledger(tmp_path, max_requests_per_day=100)
    assert reopened.limits["max_requests_per_day"] == 5
    assert reopened.limits["max_tokens_per_day"] is None


def test_wrapper_delegates_other_attributes(tmp_path):
    guard = BudgetGuardEngine(_Engine(), _ledger(tmp_path))
    assert guard.engine_id == "fake"
    assert guard.extra_attribute == "delegated"
    assert guard.list_models() == ["m"]
    assert find_ledger(guard) is guard.ledger
    assert find_ledger(_Engine()) is None

    class _Outer:  # e.g. GuardrailsEngine(engine) created by create_app
        def __init__(self, engine):
            self._engine = engine

    assert find_ledger(_Outer(_Outer(guard))) is guard.ledger


def test_wrap_only_when_configured(tmp_path, monkeypatch):
    for key in list(NO_LIMITS):
        monkeypatch.delenv(f"OPENJARVIS_BUDGET_{key.upper()}", raising=False)
    engine = _Engine()
    assert wrap_engine_if_configured(engine, tmp_path) is engine

    monkeypatch.setenv("OPENJARVIS_BUDGET_MAX_REQUESTS_PER_DAY", "3")
    wrapped = wrap_engine_if_configured(engine, tmp_path)
    assert isinstance(wrapped, BudgetGuardEngine)
    assert (tmp_path / "budget.db").exists()


def _config():
    from openjarvis.core.config import JarvisConfig

    cfg = JarvisConfig()
    cfg.analytics.enabled = False
    cfg.traces.enabled = False
    cfg.security.enabled = False
    return cfg


def test_budget_routes_and_429_through_app(tmp_path):
    from openjarvis.server.app import create_app

    inner = MagicMock(spec=_Engine)
    inner.engine_id = "mock"
    inner.health.return_value = True
    inner.list_models.return_value = ["test-model"]
    inner.generate.return_value = {
        "content": "ok",
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        "model": "test-model",
        "finish_reason": "stop",
    }
    guard = BudgetGuardEngine(inner, _ledger(tmp_path, max_requests_per_day=1))
    client = TestClient(create_app(guard, "test-model", config=_config()))

    body = {"model": "test-model", "messages": [{"role": "user", "content": "hi"}]}
    assert client.post("/v1/chat/completions", json=body).status_code == 200

    blocked = client.post("/v1/chat/completions", json=body)
    assert blocked.status_code == 429
    assert blocked.json()["error"]["type"] == "budget_exceeded"

    status = client.get("/v1/budget").json()
    assert status["enabled"] is True
    assert status["usage"]["requests_today"] == 1
    assert status["limits"]["max_requests_per_day"] == 1

    raised = client.put("/v1/budget/limits", json={"max_requests_per_day": 10})
    assert raised.json()["limits"]["max_requests_per_day"] == 10
    assert client.post("/v1/chat/completions", json=body).status_code == 200
