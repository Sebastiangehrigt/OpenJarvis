"""Proactive deadline reminders: priorities, quiet hours, done, at most once.

Simulated channel and clock; placeholder chat IDs; no model, no network.
"""

from __future__ import annotations

import re
import threading
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace

import pytest

from openjarvis.channels.telegram_deadlines import shift_for_quiet
from openjarvis.channels.telegram_tasks import TelegramTaskService
from openjarvis.coordination import SQLiteCoordinationStore

ALLOWED, OTHER = "5550001111", "5559998888"
# 2026-12-23 10:00 Europe/Berlin (winter time, UTC+1)
NOW = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)


class Channel:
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


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENJARVIS_USER_NAME", raising=False)
    channel, clock = Channel(), Clock()
    svc = TelegramTaskService(channel, tmp_path / "t.db", clock=clock)

    def say(text, chat=ALLOWED):
        return svc.handle(SimpleNamespace(conversation_id=chat, content=text))

    return SimpleNamespace(svc=svc, channel=channel, clock=clock, say=say, tmp=tmp_path)


def _id(reply):
    return re.search(r"Frist ([0-9a-f]{8})", reply)[1]


def _advance_to(env, when_utc):
    env.clock.now = when_utc
    return env.svc.run_due()


def test_early_and_second_reminder_with_name(env):
    assert env.say("/name Sebastian") == "Alles klar, Sebastian!"
    reply = env.say("/frist 26.12. 18:00 Steuer abgeben")  # Sa 18:00 local = 17:00Z
    assert (
        reply.startswith("✅ Frist")
        and "Vorab-Erinnerung: Fr 25.12.2026 18:00" in reply
    )
    deadline = datetime(2026, 12, 26, 17, 0, tzinfo=timezone.utc)
    assert _advance_to(env, deadline - timedelta(days=1, minutes=1)) == 0
    assert _advance_to(env, deadline - timedelta(days=1)) == 1
    assert env.channel.sent[-1].startswith(
        "🔔 Sebastian, Vorab-Erinnerung: „Steuer abgeben“"
    )
    assert "in 24 Stunden" in env.channel.sent[-1]
    assert _advance_to(env, deadline - timedelta(hours=1)) == 1
    assert "Sebastian, Erinnerung" in env.channel.sent[-1]
    assert "in 60 Minuten" in env.channel.sent[-1]
    assert _advance_to(env, deadline + timedelta(hours=3)) == 0  # nothing more
    assert len(env.channel.sent) == 2


def test_done_stops_further_reminders(env):
    fid = _id(env.say("/frist 26.12. 18:00 !hoch Geschenke abholen"))
    deadline = datetime(2026, 12, 26, 17, 0, tzinfo=timezone.utc)
    assert _advance_to(env, deadline - timedelta(days=2)) == 1  # hoch: 2 days ahead
    assert "❗" in env.channel.sent[-1] and "Priorität hoch" in env.channel.sent[-1]
    assert "ist erledigt" in env.say(f"/erledigt {fid}")
    assert _advance_to(env, deadline - timedelta(hours=2)) == 0
    assert _advance_to(env, deadline) == 0
    assert len(env.channel.sent) == 1
    assert "Keine offene Frist" in env.say(f"/erledigt {fid}")


def test_short_deadline_skips_early_reminder(env):
    reply = env.say("/frist in 90 min Anruf")
    assert "Erinnerung: Mi 23.12.2026 10:30" in reply  # 1 h before, no early one
    assert _advance_to(env, NOW + timedelta(minutes=30)) == 1
    assert "Vorab" not in env.channel.sent[-1]
    reply = env.say("/frist in 20 min Tee")  # inside the lead: remind at deadline
    assert "Erinnerung: Mi 23.12.2026 10:50" in reply


def test_quiet_hours_move_reminder_and_urgent_ignores_them(env):
    assert "gespeichert" in env.say("/ruhezeit 22:00-07:00")
    # Deadline 29.12. 06:30 local: early reminder 28.12. 06:30 is quiet -> 07:00.
    assert "Vorab-Erinnerung: Mo 28.12.2026 07:00" in env.say(
        "/frist 29.12.2026 06:30 Zug nehmen"
    )
    # Second reminder 05:30 is quiet and 07:00 is after the deadline -> 21:59.
    env.clock.now = datetime(2026, 12, 28, 6, 0, tzinfo=timezone.utc)  # 07:00 local
    env.svc.run_due()
    reply = env.say("/fristen")
    assert "Zug nehmen" in reply
    row = env.svc._conn.execute("SELECT next_utc FROM telegram_deadlines").fetchone()
    assert row[0] == "2026-12-28T20:59:00+00:00"  # 21:59 local


def test_urgent_ignores_quiet_hours(env):
    env.say("/ruhezeit 22:00-07:00")
    # Deadline 25.12. 01:00 local; second reminder 2 h before = 23:00 (quiet).
    assert "Erinnerung: Do 24.12.2026 23:00" in env.say(
        "/frist 25.12.2026 01:00 !dringend Server prüfen"
    )
    assert "Erinnerung: Do 24.12.2026 21:59" in env.say(
        "/frist 25.12.2026 01:00 !hoch Server prüfen"
    )


def test_shift_for_quiet_across_dst_and_midnight():
    quiet = (time(22, 0), time(7, 0))
    berlin_summer = datetime(2026, 3, 29, 1, 0, tzinfo=timezone.utc)  # 03:00 CEST
    deadline = datetime(2026, 3, 30, 12, 0, tzinfo=timezone.utc)
    shifted = shift_for_quiet(berlin_summer, deadline, berlin_summer, quiet)
    assert shifted == datetime(2026, 3, 29, 5, 0, tzinfo=timezone.utc)  # 07:00 CEST
    daytime = datetime(2026, 3, 29, 10, 0, tzinfo=timezone.utc)
    assert shift_for_quiet(daytime, deadline, daytime, quiet) == daytime
    assert (
        shift_for_quiet(berlin_summer, deadline, berlin_summer, None) == berlin_summer
    )


def test_quiet_and_name_settings(env):
    assert "Keine Ruhezeit" in env.say("/ruhezeit")
    assert env.say("/ruhezeit 25:00-07:00").startswith("❌")
    assert env.say("/ruhezeit 07:00-07:00").startswith("❌")
    env.say("/ruhezeit 22:30-06:45")
    assert "22:30–06:45" in env.say("/ruhezeit")
    assert "ausgeschaltet" in env.say("/ruhezeit aus")
    assert env.say("/name") == "Beispiel: /name Sebastian"
    assert env.say("/name Sebastian<script>") == "Alles klar, Sebastianscript!"


def test_name_from_environment(env, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_USER_NAME", "Sebastian")
    assert env.say("/name") == "Ich nenne dich Sebastian."


def test_unlisted_chat_is_refused(env):
    assert "nur in freigegebenen Chats" in env.say("/frist morgen 10:00 X", chat=OTHER)
    assert (
        env.svc._conn.execute("SELECT COUNT(*) FROM telegram_deadlines").fetchone()[0]
        == 0
    )


def test_list_cancel_and_aufgaben_overview(env):
    fid = _id(env.say("/frist morgen 10:00 Zahnarzt"))
    assert "Zahnarzt" in env.say("/aufgaben") and "normal" in env.say("/fristen")
    assert env.say(f"/löschen {fid}") == f"🗑️ Frist {fid} gelöscht."
    assert env.say("/fristen") == "Keine offenen Fristen."
    assert _advance_to(env, NOW + timedelta(days=2)) == 0


def test_invalid_input(env):
    assert env.say("/frist").startswith("So legst du")
    assert env.say("/frist gestern Quatsch").startswith("❌")
    assert env.say("/erledigt xyz").startswith("❌")


def test_reminder_sent_once_with_concurrent_pollers(env):
    env.say("/frist in 90 min Anruf")
    env.clock.now = NOW + timedelta(minutes=31)
    threads = [threading.Thread(target=env.svc.run_due) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(env.channel.sent) == 1


def test_two_instances_share_delivery_records(env):
    import shutil

    env.say("/frist in 90 min Anruf")
    shutil.copy(env.tmp / "t.db", env.tmp / "b.db")
    store = SQLiteCoordinationStore(env.tmp / "coord.db")
    a = TelegramTaskService(
        env.channel, env.tmp / "t.db", clock=env.clock, coordination=store
    )
    b = TelegramTaskService(
        env.channel, env.tmp / "b.db", clock=env.clock, coordination=store
    )
    env.clock.now = NOW + timedelta(minutes=31)
    a.run_due()
    b.run_due()
    assert len(env.channel.sent) == 1


def test_unreachable_store_retries_later(env):
    class Down:
        ok = False

        def claim_delivery(self, key, holder):
            return True if self.ok else None

    store = Down()
    svc = TelegramTaskService(
        env.channel, env.tmp / "c.db", clock=env.clock, coordination=store
    )
    svc.handle(
        SimpleNamespace(conversation_id=ALLOWED, content="/frist in 90 min Anruf")
    )
    env.clock.now = NOW + timedelta(minutes=31)
    assert svc.run_due() == 0 and env.channel.sent == []
    store.ok = True
    assert svc.run_due() == 1


def test_overdue_deadlines_expire(env):
    env.say("/frist in 90 min Anruf")
    env.clock.now = NOW + timedelta(hours=5)
    env.svc.run_due()  # late final reminder says it is overdue
    assert "überfällig" in env.channel.sent[-1]
    env.clock.now = NOW + timedelta(days=2)
    env.svc.run_due()
    assert env.say("/fristen") == "Keine offenen Fristen."
