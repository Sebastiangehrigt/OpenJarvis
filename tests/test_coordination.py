"""Leases and delivery records across several server instances.

Runs against local SQLite always, and against Postgres when
``OPENJARVIS_TEST_POSTGRES_URL`` points to a (local, throwaway) database.
Two "instances" are simulated with separate task databases (as after a
restore on two Render containers) that share one coordination store.
No network services beyond that local database; placeholder IDs only.
"""

from __future__ import annotations

import os
import shutil
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from openjarvis.coordination import (
    LeaseGuard,
    SQLiteCoordinationStore,
    UnavailableCoordinationStore,
    open_store,
)

PG_URL = os.environ.get("OPENJARVIS_TEST_POSTGRES_URL", "")
ALLOWED = "5550001111"
NOW = datetime(2026, 12, 23, 4, 0, tzinfo=timezone.utc)


def _make_store(kind, tmp_path):
    if kind == "sqlite":
        return SQLiteCoordinationStore(tmp_path / "coordination.db")
    from openjarvis.coordination import PostgresCoordinationStore

    return PostgresCoordinationStore(PG_URL)


@pytest.fixture(params=["sqlite", "postgres"])
def kind(request):
    if request.param == "postgres":
        if not PG_URL:
            pytest.skip("OPENJARVIS_TEST_POSTGRES_URL not set")
        pytest.importorskip("psycopg")
    return request.param


@pytest.fixture
def stores(kind, tmp_path):
    """Factory for store handles that share one backend (one per instance)."""
    made = []

    def make():
        store = _make_store(kind, tmp_path)
        made.append(store)
        return store

    yield make
    for s in made:
        s.close()


def _name():
    return f"test-{uuid.uuid4().hex[:8]}"


class TestLease:
    def test_exclusive_renewable_and_fenced(self, stores):
        a, b, name = stores(), stores(), _name()
        assert a.acquire_lease(name, "A", 0.6) == 1
        assert b.acquire_lease(name, "B", 0.6) is None
        assert a.acquire_lease(name, "A", 0.6) == 1  # renewal keeps the token
        time.sleep(0.8)
        assert b.acquire_lease(name, "B", 0.6) == 2  # new holder, new token
        assert a.acquire_lease(name, "A", 0.6) is None

    def test_release_hands_over_immediately(self, stores):
        a, b, name = stores(), stores(), _name()
        assert a.acquire_lease(name, "A", 60) == 1
        a.release_lease(name, "A")
        assert b.acquire_lease(name, "B", 60) == 2

    def test_only_one_of_many_racers_wins(self, stores):
        name, results = _name(), []
        handles = [stores() for _ in range(8)]
        threads = [
            threading.Thread(
                target=lambda s=s, i=i: results.append(
                    s.acquire_lease(name, f"H{i}", 60)
                )
            )
            for i, s in enumerate(handles)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sum(r is not None for r in results) == 1


class TestDeliveries:
    def test_claimed_once_under_concurrency(self, stores):
        key, results = f"telegram:{uuid.uuid4().hex[:8]}:x", []
        handles = [stores() for _ in range(8)]
        threads = [
            threading.Thread(
                target=lambda s=s: results.append(s.claim_delivery(key, "h"))
            )
            for s in handles
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert results.count(True) == 1 and results.count(False) == 7


class FakeChannel:
    def __init__(self):
        self.sent, self.lock = [], threading.Lock()

    def outbound_allowlist(self):
        return frozenset({ALLOWED})

    def send(self, chat_id, text, **_):
        with self.lock:
            self.sent.append(text)
        return True


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def _two_instances(tmp_path, stores, *, with_lease):
    """Instance A creates tasks; B starts from a copy of A's database."""
    from openjarvis.channels.telegram_tasks import TelegramTaskService

    channel, clock = FakeChannel(), Clock()
    store_a, store_b = stores(), stores()
    lease = _name()
    a = TelegramTaskService(
        channel,
        tmp_path / "a.db",
        clock=clock,
        coordination=store_a,
        lease=LeaseGuard(store_a, lease, holder="A") if with_lease else None,
    )
    msg = SimpleNamespace(conversation_id=ALLOWED)
    msg.content = "/aufgabe 05:16 einmalig"
    a.handle(msg)
    msg.content = "/wiederkehrend täglich 05:20 täglich"
    a.handle(msg)
    shutil.copy(tmp_path / "a.db", tmp_path / "b.db")  # restored backup
    b = TelegramTaskService(
        channel,
        tmp_path / "b.db",
        clock=clock,
        coordination=store_b,
        lease=LeaseGuard(store_b, lease, holder="B") if with_lease else None,
    )
    return a, b, channel, clock


class TestTelegramAcrossInstances:
    def test_split_brain_still_sends_once(self, tmp_path, stores):
        # Both instances poll (no lease); delivery records prevent duplicates.
        a, b, channel, clock = _two_instances(tmp_path, stores, with_lease=False)
        clock.now = NOW + timedelta(minutes=21)
        threads = [threading.Thread(target=s.run_due) for s in (a, b, a, b)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(m.split("\n")[1] for m in channel.sent) == ["einmalig", "täglich"]
        clock.now += timedelta(days=1)  # next day: recurring once more, once
        a.run_due()
        b.run_due()
        assert len(channel.sent) == 3

    def test_lease_lets_only_one_instance_poll(self, tmp_path, stores):
        a, b, channel, clock = _two_instances(tmp_path, stores, with_lease=True)
        clock.now = NOW + timedelta(minutes=21)
        assert a.run_due() == 2
        assert b.run_due() == 0  # not the lease holder
        assert len(channel.sent) == 2

    def test_unreachable_store_holds_work_and_retries(self, tmp_path):
        from openjarvis.channels.telegram_tasks import TelegramTaskService

        class Flaky(SQLiteCoordinationStore):
            down = True

            def claim_delivery(self, key, holder):
                return None if self.down else super().claim_delivery(key, holder)

        store, channel, clock = Flaky(tmp_path / "c.db"), FakeChannel(), Clock()
        svc = TelegramTaskService(
            channel, tmp_path / "t.db", clock=clock, coordination=store
        )
        msg = SimpleNamespace(conversation_id=ALLOWED, content="/aufgabe 05:16 X")
        svc.handle(msg)
        msg.content = "/wiederkehrend täglich 05:20 Y"
        svc.handle(msg)
        clock.now = NOW + timedelta(minutes=21)
        assert svc.run_due() == 0 and channel.sent == []
        store.down = False
        clock.now += timedelta(minutes=1)
        svc.run_due()
        svc.run_due()
        assert len(channel.sent) == 2


class TestAgentSchedulerAcrossInstances:
    def test_cron_tick_runs_once_on_two_instances(self, tmp_path, stores):
        from openjarvis.agents.manager import AgentManager
        from openjarvis.agents.scheduler import AgentScheduler

        mgr_a = AgentManager(db_path=str(tmp_path / "a.db"))
        agent = mgr_a.create_agent(
            name="t",
            agent_type="simple",
            config={"schedule_type": "cron", "schedule_value": "16 5 * * *"},
        )
        mgr_a.close()
        shutil.copy(tmp_path / "a.db", tmp_path / "b.db")
        ticks = []
        schedulers = []
        for name in ("a", "b"):
            mgr = AgentManager(db_path=str(tmp_path / f"{name}.db"))
            executor = SimpleNamespace(execute_tick=lambda aid, n=name: ticks.append(n))
            sched = AgentScheduler(mgr, executor, coordination=stores())
            sched.register_agent(agent["id"])
            schedulers.append((sched, mgr))
        fire = schedulers[0][0]._agents[agent["id"]]["next_fire"]
        assert schedulers[1][0]._agents[agent["id"]]["next_fire"] == fire
        for sched, _ in schedulers:
            sched._agents[agent["id"]]["next_fire"] = fire
        import openjarvis.agents.scheduler as mod

        real_time = mod.time.time
        try:
            mod.time.time = lambda: fire + 1
            for sched, _ in schedulers:
                sched._check_due_agents()
        finally:
            mod.time.time = real_time
        assert len(ticks) == 1
        for _, mgr in schedulers:
            mgr.close()


class TestGuardAndConfig:
    def test_lease_guard_renews_at_most_every_third_of_ttl(self, tmp_path):
        calls = []

        class Counting(SQLiteCoordinationStore):
            def acquire_lease(self, *a):
                calls.append(a)
                return super().acquire_lease(*a)

        t = [0.0]
        guard = LeaseGuard(Counting(tmp_path / "c.db"), "x", ttl=90, clock=lambda: t[0])
        for second in range(0, 61):
            t[0] = float(second)
            assert guard.held()
        assert len(calls) == 3  # at 0, 30 and 60 seconds

    def test_open_store_without_url_is_local_sqlite(self, tmp_path, monkeypatch):
        monkeypatch.delenv("OPENJARVIS_COORDINATION_URL", raising=False)
        assert isinstance(open_store(tmp_path), SQLiteCoordinationStore)

    def test_url_without_driver_fails_closed(self, tmp_path, monkeypatch):
        import builtins

        real_import = builtins.__import__

        def no_psycopg(name, *a, **k):
            if name == "psycopg":
                raise ImportError(name)
            return real_import(name, *a, **k)

        monkeypatch.setenv(
            "OPENJARVIS_COORDINATION_URL", "postgresql://u@127.0.0.1:1/x"
        )
        monkeypatch.setattr(builtins, "__import__", no_psycopg)
        store = open_store(tmp_path)
        assert isinstance(store, UnavailableCoordinationStore)
        assert store.claim_delivery("k", "h") is None
        assert not (tmp_path / "coordination.db").exists()

    def test_unreachable_postgres_returns_unknown(self):
        pytest.importorskip("psycopg")
        from openjarvis.coordination import PostgresCoordinationStore

        store = PostgresCoordinationStore(
            "postgresql://u@127.0.0.1:1/x", connect_timeout=1
        )
        assert store.claim_delivery("k", "h") is None
        assert store.acquire_lease("n", "h", 60) is None
