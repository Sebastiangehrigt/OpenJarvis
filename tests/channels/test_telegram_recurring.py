"""Recurring Telegram reminders: rules, DST, management commands, firing.

Simulated channel and clock; no network, no model, placeholder IDs only.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from openjarvis.channels.telegram_recurrence import (
    ScheduleError,
    describe_rule,
    next_occurrence,
    parse_rule,
)
from openjarvis.channels.telegram_tasks import TelegramTaskService

ALLOWED = "5550001111"
OTHER = "5550002222"
NOW = datetime(2026, 12, 23, 4, 0, tzinfo=timezone.utc)  # Wed 05:00 Berlin
UTC = timezone.utc


class FakeChannel:
    def __init__(self, allowed=(ALLOWED,), ok=True):
        self.allowed = frozenset(allowed)
        self.ok = ok
        self.sent: list[tuple[str, str]] = []
        self.lock = threading.Lock()

    def outbound_allowlist(self):
        return self.allowed

    def send(self, chat_id, text, **_):
        with self.lock:
            self.sent.append((chat_id, text))
        return self.ok


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


def _msg(text, chat=ALLOWED):
    return SimpleNamespace(content=text, conversation_id=chat)


@pytest.fixture
def env(tmp_path):
    channel, clock, prompts = FakeChannel(), Clock(), []
    svc = TelegramTaskService(
        channel,
        tmp_path / "t.db",
        run_prompt=lambda t: prompts.append(t) or "KI",
        clock=clock,
    )
    return SimpleNamespace(
        svc=svc, channel=channel, clock=clock, prompts=prompts, path=tmp_path / "t.db"
    )


def _rid(reply: str) -> str:
    assert reply.startswith("✅ Erinnerung "), reply
    return reply.split()[2]


class TestRules:
    @pytest.mark.parametrize(
        ("spec", "rule", "label"),
        [
            ("täglich 07:30 Zähne", "daily|07:30", "täglich 07:30"),
            ("taeglich um 7.30 Uhr Zähne", "daily|07:30", "täglich 07:30"),
            ("werktags 07:00 Zähne", "weekly|0,1,2,3,4|07:00", "werktags 07:00"),
            ("wochenende 09:00 Zähne", "weekly|5,6|09:00", "am Wochenende 09:00"),
            (
                "wöchentlich mo,mi,fr 18:00 Zähne",
                "weekly|0,2,4|18:00",
                "Mo,Mi,Fr 18:00",
            ),
            ("montags 18:00 Zähne", "weekly|0|18:00", "Mo 18:00"),
            ("mo-fr 06:45 Zähne", "weekly|0,1,2,3,4|06:45", "werktags 06:45"),
            ("sa-mo 10:00 Zähne", "weekly|0,5,6|10:00", "Mo,Sa,So 10:00"),
            ("monatlich 31 09:00 Zähne", "monthly|31|09:00", "monatlich am 31. 09:00"),
            ("monatlich am 1. 09:00 Zähne", "monthly|1|09:00", "monatlich am 1. 09:00"),
        ],
    )
    def test_parse(self, spec, rule, label):
        got_rule, text = parse_rule(spec)
        assert (got_rule, text) == (rule, "Zähne")
        assert describe_rule(rule) == label

    @pytest.mark.parametrize(
        "spec",
        [
            "täglich 07:30",
            "täglich 25:00 X",
            "monatlich 32 09:00 X",
            "xy 07:00 X",
            "morgen 07:00 X",
            "jährlich 07:00 X",
        ],
    )
    def test_rejected(self, spec):
        with pytest.raises(ScheduleError):
            parse_rule(spec)


class TestNextOccurrence:
    def test_winter_and_summer_offsets(self):
        assert next_occurrence("daily|07:30", NOW) == datetime(
            2026, 12, 23, 6, 30, tzinfo=UTC
        )
        summer = datetime(2027, 7, 1, 0, 0, tzinfo=UTC)
        assert next_occurrence("daily|07:30", summer) == datetime(
            2027, 7, 1, 5, 30, tzinfo=UTC
        )

    def test_spring_forward_gap_fires_once_an_hour_later(self):
        after = datetime(2027, 3, 27, 23, 0, tzinfo=UTC)  # Sun 28.03. 00:00 CET
        assert next_occurrence("daily|02:30", after) == datetime(
            2027, 3, 28, 1, 30, tzinfo=UTC
        )

    def test_fall_back_ambiguous_time_fires_once(self):
        after = datetime(2026, 10, 24, 23, 0, tzinfo=UTC)  # Sun 25.10. 01:00 CEST
        first = next_occurrence("daily|02:30", after)
        assert first == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)
        assert next_occurrence("daily|02:30", first) == datetime(
            2026, 10, 26, 1, 30, tzinfo=UTC
        )

    def test_weekly_and_monthly(self):
        # Wed 23.12. 05:00 → next Fri 25.12. 18:00 CET
        assert next_occurrence("weekly|4|18:00", NOW) == datetime(
            2026, 12, 25, 17, 0, tzinfo=UTC
        )
        feb = datetime(2027, 2, 1, 0, 0, tzinfo=UTC)
        assert next_occurrence("monthly|31|09:00", feb) == datetime(
            2027, 2, 28, 8, 0, tzinfo=UTC
        )
        assert next_occurrence("monthly|1|09:00", NOW) == datetime(
            2027, 1, 1, 8, 0, tzinfo=UTC
        )


class TestCommands:
    def test_create_list_pause_resume_edit_delete(self, env):
        svc, clock = env.svc, env.clock
        reply = svc.handle(_msg("/wiederkehrend täglich 07:30 Tabletten"))
        rid = _rid(reply)
        assert "täglich 07:30 (Europe/Berlin), nächste Mi 23.12.2026 07:30" in reply
        assert "täglich 07:30" in svc.handle(_msg("/aufgaben"))

        assert svc.handle(_msg(f"/pausieren {rid}")) == f"⏸ Aufgabe {rid} pausiert."
        assert "⏸ pausiert" in svc.handle(_msg("/aufgaben"))
        clock.now = NOW + timedelta(days=2)
        assert svc.run_due() == 0 and env.channel.sent == []
        reply = svc.handle(_msg(f"/fortsetzen {rid}"))
        assert reply == f"▶️ Aufgabe {rid} fortgesetzt, nächste Fr 25.12.2026 07:30."

        reply = svc.handle(_msg(f"/bearbeiten {rid} werktags 06:45 Tabletten!"))
        assert reply.startswith(
            f"✏️ Aufgabe {rid} geändert: werktags 06:45, nächste Fr 25.12.2026 06:45"
        )
        assert svc.handle(_msg(f"/löschen {rid}")) == f"🗑️ Aufgabe {rid} abgebrochen."
        assert svc.handle(_msg("/aufgaben")) == "Keine offenen Aufgaben."

    def test_edit_one_off_and_resume_past_one_off(self, env):
        svc, clock = env.svc, env.clock
        tid = svc.handle(_msg("/aufgabe 05:16 X")).split()[2]
        assert "Do 24.12.2026 08:00" in svc.handle(
            _msg(f"/bearbeiten {tid} morgen 08:00 Y")
        )
        svc.handle(_msg(f"/pausieren {tid}"))
        clock.now = NOW + timedelta(days=3)
        assert "vorbei" in svc.handle(_msg(f"/fortsetzen {tid}"))

    def test_other_chat_cannot_touch_tasks(self, env):
        svc, channel = env.svc, env.channel
        rid = _rid(svc.handle(_msg("/wiederkehrend täglich 07:30 X")))
        assert "freigegebenen" in svc.handle(
            _msg("/wiederkehrend täglich 07:30 X", OTHER)
        )
        channel.allowed = frozenset({ALLOWED, OTHER})
        for cmd in ("pausieren", "fortsetzen", "löschen"):
            assert svc.handle(_msg(f"/{cmd} {rid}", OTHER)).startswith("❌")
        assert svc.handle(_msg(f"/bearbeiten {rid} täglich 08:00 Y", OTHER)).startswith(
            "❌"
        )

    def test_invalid_rule_gets_no_id(self, env):
        reply = env.svc.handle(_msg("/wiederkehrend jährlich 07:30 X"))
        assert reply.startswith("❌") and "gespeichert" not in reply


class TestFiring:
    def test_reminder_without_model_once_per_occurrence(self, env):
        svc, clock, channel = env.svc, env.clock, env.channel
        rid = _rid(svc.handle(_msg("/wiederkehrend täglich 07:30 Tabletten")))
        clock.now = datetime(2026, 12, 23, 6, 30, 5, tzinfo=UTC)
        assert svc.run_due() == 1
        assert svc.run_due() == 0
        clock.now += timedelta(days=1)
        assert svc.run_due() == 1
        assert channel.sent == [(ALLOWED, f"🔔 Erinnerung {rid}:\nTabletten")] * 2
        assert env.prompts == []

    def test_concurrent_pollers_send_once(self, env):
        svc, clock, channel = env.svc, env.clock, env.channel
        for i in range(5):
            _rid(svc.handle(_msg(f"/wiederkehrend täglich 07:30 T{i}")))
        other = TelegramTaskService(channel, env.path, clock=clock)
        clock.now = datetime(2026, 12, 23, 6, 31, tzinfo=UTC)
        threads = [threading.Thread(target=s.run_due) for s in (svc, other, svc, other)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(channel.sent) == 5

    def test_failed_delivery_is_not_resent(self, tmp_path):
        channel, clock = FakeChannel(ok=False), Clock()
        svc = TelegramTaskService(channel, tmp_path / "t.db", clock=clock)
        _rid(svc.handle(_msg("/wiederkehrend täglich 07:30 X")))
        clock.now = datetime(2026, 12, 23, 6, 31, tzinfo=UTC)
        svc.run_due()
        svc.run_due()
        assert len(channel.sent) == 1
        assert "nächste Do 24.12.2026 07:30" in svc.handle(_msg("/aufgaben"))

    def test_downtime_sends_one_notice_and_skips_to_future(self, env):
        svc, clock, channel = env.svc, env.clock, env.channel
        _rid(svc.handle(_msg("/wiederkehrend täglich 07:30 X")))
        clock.now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)  # 4 days later
        assert svc.run_due() == 1 and svc.run_due() == 0
        assert len(channel.sent) == 1 and "verpasst" in channel.sent[0][1]
        assert "nächste Mo 28.12.2026 07:30" in svc.handle(_msg("/aufgaben"))

    def test_allowlist_rechecked_at_delivery(self, env):
        svc, clock, channel = env.svc, env.clock, env.channel
        _rid(svc.handle(_msg("/wiederkehrend täglich 07:30 X")))
        channel.allowed = frozenset()
        clock.now = datetime(2026, 12, 23, 6, 31, tzinfo=UTC)
        svc.run_due()
        assert channel.sent == []

    def test_logs_contain_no_chat_id_or_text(self, env, caplog):
        caplog.set_level(logging.DEBUG, logger="openjarvis.channels.telegram_tasks")
        rid = _rid(env.svc.handle(_msg("/wiederkehrend täglich 07:30 GeheimerText")))
        env.clock.now = datetime(2026, 12, 23, 6, 31, tzinfo=UTC)
        env.svc.run_due()
        assert rid in caplog.text
        assert ALLOWED not in caplog.text and "GeheimerText" not in caplog.text


def test_database_from_before_recurring_is_migrated(tmp_path):
    db = tmp_path / "t.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE telegram_tasks (id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, "
        "text TEXT NOT NULL, due_utc TEXT NOT NULL, status TEXT NOT NULL DEFAULT "
        "'active', created_utc TEXT NOT NULL, finished_utc TEXT)"
    )
    conn.execute(
        "INSERT INTO telegram_tasks VALUES ('a1b2c3d4', ?, 'alt', "
        "'2026-12-23T04:16:00+00:00', 'active', '2026-12-22T00:00:00+00:00', NULL)",
        (ALLOWED,),
    )
    conn.commit()
    conn.close()
    channel, clock = FakeChannel(), Clock()
    svc = TelegramTaskService(channel, db, clock=clock)
    assert "a1b2c3d4" in svc.handle(_msg("/aufgaben"))
    _rid(svc.handle(_msg("/wiederkehrend täglich 07:30 neu")))
    clock.now = NOW + timedelta(minutes=20)
    svc.run_due()
    assert channel.sent == [(ALLOWED, "⏰ Erinnerung a1b2c3d4:\nalt")]
