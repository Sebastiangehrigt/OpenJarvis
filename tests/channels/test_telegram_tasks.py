"""One-off Telegram tasks: /aufgabe, /aufgaben, /abbrechen.

Simulated channel and clock; no network, no model, placeholder IDs only.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from openjarvis.channels.telegram_tasks import (
    ScheduleError,
    TelegramTaskService,
    parse_when,
)

ALLOWED = "5550001111"
OTHER = "5550002222"
# 2026-12-23 05:00 in Berlin (UTC+1)
NOW = datetime(2026, 12, 23, 4, 0, tzinfo=timezone.utc)


class FakeChannel:
    def __init__(self, allowed=(ALLOWED,)):
        self.allowed = frozenset(allowed)
        self.sent: list[tuple[str, str]] = []
        self.lock = threading.Lock()

    def outbound_allowlist(self):
        return self.allowed

    def send(self, chat_id, text, **_):
        with self.lock:
            self.sent.append((chat_id, text))
        return True


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


def _msg(text, chat=ALLOWED):
    return SimpleNamespace(content=text, conversation_id=chat, channel="telegram")


@pytest.fixture
def setup(tmp_path):
    channel, clock = FakeChannel(), Clock()
    calls: list[str] = []

    def run_prompt(text):
        calls.append(text)
        return f"Antwort auf: {text}"

    svc = TelegramTaskService(
        channel, tmp_path / "t.db", run_prompt=run_prompt, clock=clock
    )
    return svc, channel, clock, calls, tmp_path


def _task_id(reply: str) -> str:
    assert reply.startswith("✅ Aufgabe "), reply
    return reply.split()[2]


class TestParseWhen:
    @pytest.mark.parametrize(
        ("spec", "due_utc", "text"),
        [
            ("05:16 Wetter", "2026-12-23T04:16:00+00:00", "Wetter"),
            ("um 5.16 Uhr Wetter", "2026-12-23T04:16:00+00:00", "Wetter"),
            ("04:30 früh", "2026-12-24T03:30:00+00:00", "früh"),  # passed → tomorrow
            ("morgen 7:30 Joggen", "2026-12-24T06:30:00+00:00", "Joggen"),
            ("übermorgen 08:00 X", "2026-12-25T07:00:00+00:00", "X"),
            ("24.12. 18:00 Bescherung", "2026-12-24T17:00:00+00:00", "Bescherung"),
            ("01.07.2027 12:00 Sommer", "2027-07-01T10:00:00+00:00", "Sommer"),
            ("in 20 min Tee", "2026-12-23T04:20:00+00:00", "Tee"),
            ("in 2 std Pause", "2026-12-23T06:00:00+00:00", "Pause"),
        ],
    )
    def test_berlin_times(self, spec, due_utc, text):
        due, got = parse_when(spec, NOW)
        assert due.isoformat() == due_utc and got == text

    @pytest.mark.parametrize(
        "spec",
        [
            "05:16",  # no text
            "25:00 X",
            "31.02. 10:00 X",
            "22.12.2026 10:00 X",  # past
            "01.01.2030 10:00 X",  # > 1 year
            "irgendwann X",
            "in 0 min X",
            "05:16 " + "x" * 1001,
        ],
    )
    def test_rejected(self, spec):
        with pytest.raises(ScheduleError):
            parse_when(spec, NOW)


class TestCommands:
    def test_create_confirms_with_stored_id(self, setup):
        svc, *_ = setup
        reply = svc.handle(_msg("/aufgabe 05:16 Wetterbericht"))
        task_id = _task_id(reply)
        assert "Mi 23.12.2026 05:16 (Europe/Berlin)" in reply
        listing = svc.handle(_msg("/aufgaben"))
        assert task_id in listing and "Wetterbericht" in listing

    def test_unlisted_chat_is_refused_and_nothing_stored(self, setup):
        svc, *_ = setup
        reply = svc.handle(_msg("/aufgabe 05:16 X", chat=OTHER))
        assert "freigegebenen" in reply
        assert svc.handle(_msg("/aufgaben")) == "Keine offenen Aufgaben."

    def test_empty_allowlist_refuses(self, tmp_path):
        svc = TelegramTaskService(FakeChannel(allowed=()), tmp_path / "t.db")
        assert "freigegebenen" in svc.handle(_msg("/aufgabe 05:16 X"))

    def test_invalid_input_gets_no_id(self, setup):
        svc, *_ = setup
        reply = svc.handle(_msg("/aufgabe gestern X"))
        assert reply.startswith("❌") and "gespeichert" not in reply

    def test_save_failure_gets_no_id(self, setup):
        svc, *_ = setup
        svc._conn.close()
        assert svc.handle(_msg("/aufgabe 05:16 X")) == (
            "❌ Die Aufgabe konnte nicht gespeichert werden."
        )

    def test_cancel_only_own_open_task(self, setup):
        svc, channel, *_ = setup
        task_id = _task_id(svc.handle(_msg("/aufgabe 05:16 X")))
        channel.allowed = frozenset({ALLOWED, OTHER})
        assert svc.handle(_msg(f"/abbrechen {task_id}", chat=OTHER)).startswith("❌")
        assert svc.handle(_msg(f"/abbrechen {task_id}")) == (
            f"🗑️ Aufgabe {task_id} abgebrochen."
        )
        assert svc.handle(_msg(f"/abbrechen {task_id}")).startswith("❌")
        assert svc.handle(_msg("/aufgaben")) == "Keine offenen Aufgaben."

    def test_other_messages_go_to_the_agent(self, setup):
        svc, *_ = setup
        assert svc.handle(_msg("Wie wird das Wetter um 05:16?")) is None
        assert svc.handle(_msg("/start")) is None

    def test_bot_suffix_and_english_alias(self, setup):
        svc, *_ = setup
        _task_id(svc.handle(_msg("/task@JarvisBot in 5 min X")))
        assert "Offene Aufgaben" in svc.handle(_msg("/tasks"))


class TestExecution:
    def test_fires_once_with_agent_answer(self, setup):
        svc, channel, clock, calls, _ = setup
        task_id = _task_id(svc.handle(_msg("/aufgabe 05:16 Wetter")))
        clock.now = NOW + timedelta(minutes=15)
        assert svc.run_due() == 0 and channel.sent == []
        clock.now = NOW + timedelta(minutes=16)
        assert svc.run_due() == 1
        assert svc.run_due() == 0
        assert channel.sent == [
            (ALLOWED, f"⏰ Aufgabe {task_id}:\nAntwort auf: Wetter")
        ]
        assert calls == ["Wetter"]

    def test_concurrent_pollers_do_not_duplicate(self, setup):
        svc, channel, clock, _, tmp_path = setup
        for i in range(5):
            _task_id(svc.handle(_msg(f"/aufgabe 05:16 T{i}")))
        other = TelegramTaskService(channel, tmp_path / "t.db", clock=clock)
        clock.now = NOW + timedelta(minutes=20)
        threads = [threading.Thread(target=s.run_due) for s in (svc, other, svc)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(channel.sent) == 5

    def test_agent_failure_falls_back_to_reminder(self, tmp_path):
        channel, clock = FakeChannel(), Clock()

        def boom(_):
            raise RuntimeError("model down")

        svc = TelegramTaskService(
            channel, tmp_path / "t.db", run_prompt=boom, clock=clock
        )
        task_id = _task_id(svc.handle(_msg("/aufgabe in 1 min Tabletten")))
        clock.now = NOW + timedelta(minutes=2)
        svc.run_due()
        assert channel.sent == [(ALLOWED, f"⏰ Erinnerung {task_id}:\nTabletten")]

    def test_overdue_after_downtime_is_reported_not_run(self, setup):
        svc, channel, clock, calls, _ = setup
        task_id = _task_id(svc.handle(_msg("/aufgabe 05:16 Wetter")))
        clock.now = NOW + timedelta(hours=3)
        svc.run_due()
        assert calls == []
        assert "verpasst" in channel.sent[0][1] and task_id in channel.sent[0][1]

    def test_interrupted_task_is_not_rerun_after_restart(self, setup):
        svc, channel, clock, calls, tmp_path = setup
        task_id = _task_id(svc.handle(_msg("/aufgabe 05:16 Wetter")))
        assert svc._claim(task_id)  # crash while running
        restarted = TelegramTaskService(channel, tmp_path / "t.db", clock=clock)
        clock.now = NOW + timedelta(minutes=20)
        assert restarted.run_due() == 0 and channel.sent == []

    def test_delivery_rechecks_allowlist(self, setup):
        svc, channel, clock, *_ = setup
        _task_id(svc.handle(_msg("/aufgabe 05:16 Wetter")))
        channel.allowed = frozenset()
        clock.now = NOW + timedelta(minutes=20)
        svc.run_due()
        assert channel.sent == []
        row = svc._conn.execute("SELECT status FROM telegram_tasks").fetchone()
        assert row["status"] == "failed"

    def test_logs_contain_no_chat_id_or_text(self, setup, caplog):
        svc, _, clock, *_ = setup
        caplog.set_level(logging.DEBUG, logger="openjarvis.channels.telegram_tasks")
        task_id = _task_id(svc.handle(_msg("/aufgabe 05:16 GeheimerText")))
        clock.now = NOW + timedelta(minutes=20)
        svc.run_due()
        assert task_id in caplog.text
        assert ALLOWED not in caplog.text and "GeheimerText" not in caplog.text


class TestWiring:
    def test_command_handler_skips_agent(self, setup, monkeypatch):
        from openjarvis.system import JarvisSystem

        svc, *_ = setup
        sent, handlers, asked = [], [], []
        bridge = SimpleNamespace(
            on_message=handlers.append,
            send=lambda dest, text, **kw: sent.append((dest, text)),
        )
        system = JarvisSystem.__new__(JarvisSystem)
        system.session_store = SimpleNamespace(
            get_or_create=lambda *a, **k: SimpleNamespace(messages=[], session_id="s"),
            save_message=lambda *a, **k: None,
        )
        system.agent_name = "simple"
        monkeypatch.setattr(
            system,
            "ask",
            lambda *a, **k: asked.append(a) or {"content": "hi"},
            raising=False,
        )
        system.wire_channel(bridge, command_handler=svc.handle)
        msg = _msg("/aufgabe 05:16 X")
        msg.message_id = "1"
        handlers[0](msg)
        assert asked == [] and sent[0][1].startswith("✅ Aufgabe ")
        plain = _msg("Hallo")
        plain.message_id = "2"
        plain.sender = "u"
        handlers[0](plain)
        assert len(asked) == 1 and sent[-1] == (ALLOWED, "hi")

    def test_serve_starts_service_only_for_telegram(self, tmp_path, monkeypatch):
        from openjarvis.channels.telegram import TelegramChannel
        from openjarvis.cli.serve import _start_telegram_tasks

        monkeypatch.setattr("openjarvis.core.config.get_config_dir", lambda: tmp_path)
        assert _start_telegram_tasks(None, FakeChannel(), None, "simple") is None
        channel = TelegramChannel(bot_token="0:placeholder", allowed_chat_ids=ALLOWED)
        svc = _start_telegram_tasks(None, channel, None, "simple")
        try:
            assert isinstance(svc, TelegramTaskService)
            assert (tmp_path / "telegram_tasks.db").exists()
        finally:
            svc.stop()
