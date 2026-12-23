"""Apple Shortcuts voice endpoint: auth, real task storage, duplicates, limits.

Simulated Telegram channel and agent; placeholder token; no network, no model.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from openjarvis.channels.telegram_tasks import TelegramTaskService
from openjarvis.coordination import SQLiteCoordinationStore
from openjarvis.server.shortcut_routes import (
    ShortcutService,
    create_shortcut_router,
    hash_token,
    normalize_spoken,
    to_command,
)

TOKEN = "placeholder-device-token-for-tests-only"
ALLOWED = "5550001111"
NOW = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)  # 10:00 Berlin


class Channel:
    def __init__(self):
        self.sent = []

    def outbound_allowlist(self):
        return frozenset({ALLOWED})

    def resolve_outbound_target(self, target):
        return ALLOWED if target == "telegram:default" else None

    def send(self, chat_id, text, **kw):
        self.sent.append((text, kw.get("metadata")))
        return True


@pytest.fixture
def env(tmp_path):
    channel = Channel()
    tasks = TelegramTaskService(
        channel, tmp_path / "t.db", clock=lambda: NOW, run_prompt=lambda t: "MODEL"
    )
    asked = []

    def ask(text, system_prompt):
        asked.append((text, system_prompt))
        return "**Master**, es ist sonnig."

    t = [1_000_000.0]
    svc = ShortcutService(
        token_hashes=[hash_token(TOKEN)],
        tasks=tasks,
        ask=ask,
        coordination=SQLiteCoordinationStore(tmp_path / "c.db"),
        clock=lambda: t[0],
        agent_per_day=2,
    )
    return SimpleNamespace(svc=svc, tasks=tasks, channel=channel, asked=asked, t=t)


@pytest.fixture
def client(env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(create_shortcut_router(env.svc))
    return TestClient(app)


def _post(client, text, token=TOKEN, **headers):
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return client.post("/shortcut/ask", json={"text": text}, headers=headers)


@pytest.mark.parametrize(
    ("spoken", "expected"),
    [
        (
            "Erinnere mich morgen um 7 Uhr an den Müll.",
            ("remind", "morgen um 07:00 den Müll"),
        ),
        (
            "Jarvis, erinnere mich um 17 Uhr 30 daran, dass ich Mama anrufe",
            ("remind", "um 17:30 ich Mama anrufe"),
        ),
        ("Erinnere mich in 20 Minuten an den Tee", ("remind", "in 20 Minuten den Tee")),
        (
            "Termin am 24. Dezember um 18 Uhr Geschenke abholen, wichtig",
            ("deadline", "am 24.12. um 18:00 !hoch Geschenke abholen, wichtig"),
        ),
        ("Was steht an?", ("list", "")),
        ("Wie wird das Wetter?", None),
    ],
)
def test_spoken_mapping(spoken, expected):
    assert to_command(spoken) == expected


def test_normalize_keeps_existing_clock_times():
    assert normalize_spoken("um 7:05 Uhr") == "um 07:05"


def test_auth_required_and_lockout(client, env, caplog):
    caplog.set_level(logging.DEBUG)
    assert _post(client, "Hallo", token=None).status_code == 401
    assert _post(client, "Hallo", token="wrong").status_code == 401
    for _ in range(8):
        _post(client, "Hallo", token="wrong")
    assert _post(client, "Hallo").status_code == 429  # locked out even with valid token
    assert TOKEN not in caplog.text and "wrong" not in caplog.text
    assert env.asked == []


def test_disabled_without_token_hashes(env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(create_shortcut_router(ShortcutService(token_hashes=[])))
    assert TestClient(app).post("/shortcut/ask", json={"text": "x"}).status_code == 404


def test_reminder_is_really_stored_and_sent_without_model(client, env):
    reply = _post(client, "Erinnere mich in 20 Minuten an den Tee").json()["reply"]
    assert reply.startswith("Erledigt, Master.") and "den Tee" in reply
    row = env.tasks._conn.execute(
        "SELECT text, plain, status FROM telegram_tasks"
    ).fetchone()
    assert tuple(row) == ("den Tee", 1, "active")
    env.tasks._clock = lambda: NOW.replace(minute=21)
    env.tasks.run_due()
    text, meta = env.channel.sent[-1]
    assert "den Tee" in text and "MODEL" not in text  # plain reminder, no model
    assert not (meta or {}).get("silent")  # reminder keeps the notification tone


def test_deadline_and_list(client, env):
    reply = _post(client, "Termin morgen um 14 Uhr Zahnarzt").json()["reply"]
    assert reply.startswith("Erledigt, Master.") and "Zahnarzt" in reply
    assert (
        env.tasks._conn.execute("SELECT COUNT(*) FROM telegram_deadlines").fetchone()[0]
        == 1
    )
    reply = _post(client, "Was steht an?").json()["reply"]
    assert (
        reply
        == "Master, du hast 1 offene Einträge. Die Liste schicke ich dir auf Telegram."
    )
    assert env.channel.sent[-1][1] == {"silent": True}


def test_failure_is_reported_not_confirmed(client, env):
    reply = _post(client, "Erinnere mich gestern an nichts").json()["reply"]
    assert reply.startswith("Das hat leider nicht geklappt, Master.")
    assert (
        env.tasks._conn.execute("SELECT COUNT(*) FROM telegram_tasks").fetchone()[0]
        == 0
    )


def test_free_question_goes_to_agent_with_short_prompt(client, env):
    assert (
        _post(client, "Wie wird das Wetter?").json()["reply"]
        == "Master, es ist sonnig."
    )
    assert "Master" in env.asked[0][1] and "zwei Sätze" in env.asked[0][1]


def test_duplicates_run_once(client, env):
    r1 = _post(
        client, "Erinnere mich in 20 Minuten an den Tee", **{"Idempotency-Key": "abc"}
    )
    env.t[0] += 120  # outside the text window, same request id
    r2 = _post(
        client, "Erinnere mich in 20 Minuten an den Tee", **{"Idempotency-Key": "abc"}
    )
    r3 = _post(client, "Erinnere mich in 20 Minuten an den Tee")
    r4 = _post(client, "erinnere mich in 20 minuten an den tee.")  # Siri double trigger
    assert r1.json() == r2.json() and r3.json() == r4.json()
    assert (
        env.tasks._conn.execute("SELECT COUNT(*) FROM telegram_tasks").fetchone()[0]
        == 2
    )


def test_request_id_claimed_across_instances(env, tmp_path):
    other = ShortcutService(
        token_hashes=[hash_token(TOKEN)],
        tasks=env.tasks,
        coordination=SQLiteCoordinationStore(tmp_path / "c.db"),
    )
    env.svc.process("Erinnere mich in 20 Minuten an den Tee", "req-1")
    assert "bereits ausgeführt" in other.process(
        "Erinnere mich in 20 Minuten an den Tee", "req-1"
    )
    assert (
        env.tasks._conn.execute("SELECT COUNT(*) FROM telegram_tasks").fetchone()[0]
        == 1
    )


def test_concurrent_identical_requests_run_once(env):
    replies = []
    threads = [
        threading.Thread(
            target=lambda: replies.append(
                env.svc.process("Erinnere mich in 20 Minuten an X")
            )
        )
        for _ in range(5)
    ]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert (
        env.tasks._conn.execute("SELECT COUNT(*) FROM telegram_tasks").fetchone()[0]
        == 1
    )


def test_cost_limits(env):
    for i in range(2):
        env.svc.process(f"Frage {i}?")
    assert "Tageslimit" in env.svc.process("Frage 3?")
    assert len(env.asked) == 2
    assert env.svc.process("Erinnere mich in 30 Minuten an Y").startswith("Erledigt")
    for i in range(10):
        env.svc.process(f"Erinnere mich in {40 + i} Minuten an Z{i}")
    assert "Limit" in env.svc.process("Erinnere mich in 59 Minuten an W")
    assert "zu lang" in env.svc.process("x" * 501)


def test_no_chat_configured(env):
    env.channel.resolve_outbound_target = lambda target: None
    assert "genau einer" in env.svc.process("Erinnere mich in 20 Minuten an den Tee")


def test_telegram_replies_silent_reminders_loud(monkeypatch):
    from openjarvis.channels.telegram import TelegramChannel

    posts = []

    class Resp:
        status_code = 200
        text = "{}"

    monkeypatch.setattr("httpx.post", lambda url, **kw: posts.append(kw) or Resp())
    ch = TelegramChannel(bot_token="0:placeholder", allowed_chat_ids=ALLOWED)
    ch.send(ALLOWED, "Antwort", metadata={"silent": True})
    ch.send(ALLOWED, "Erinnerung")
    assert posts[0]["json"]["disable_notification"] is True
    assert "disable_notification" not in posts[1]["json"]


def test_wire_channel_marks_replies_silent(monkeypatch):
    from openjarvis.system import JarvisSystem

    sent, handlers = [], []
    bridge = SimpleNamespace(
        on_message=handlers.append, send=lambda *a, **k: sent.append(k)
    )
    system = JarvisSystem.__new__(JarvisSystem)
    system.session_store = SimpleNamespace(
        get_or_create=lambda *a, **k: SimpleNamespace(messages=[], session_id="s"),
        save_message=lambda *a, **k: None,
    )
    system.agent_name = "simple"
    monkeypatch.setattr(system, "ask", lambda *a, **k: {"content": "ok"}, raising=False)
    system.wire_channel(
        bridge, command_handler=lambda cm: "cmd" if cm.content == "/x" else None
    )
    base = dict(channel="telegram", conversation_id=ALLOWED, sender="u", message_id="1")
    handlers[0](SimpleNamespace(content="/x", metadata={}, **base))
    handlers[0](SimpleNamespace(content="Hallo", metadata={}, **base))
    assert sent[0]["metadata"] == {"silent": True} and sent[1]["metadata"] == {
        "silent": True
    }
    monkeypatch.setenv("OPENJARVIS_TELEGRAM_SILENT_REPLIES", "0")
    handlers[0](SimpleNamespace(content="Hallo", metadata={}, **base))
    assert "metadata" not in sent[2]
