"""``telegram:default`` alias for ``channel_send`` in scheduled runs.

With the PII filter (GuardrailsEngine, REDACT mode) active, a numeric
Telegram chat id in a prompt gets replaced by ``[REDACTED:us_phone]``, so a
scheduled agent cannot address the chat by its id.  The prompt therefore only
carries the alias ``telegram:default``; the Telegram adapter resolves it to
the single chat id in ``allowed_chat_ids``.  The resolved id must not appear
in prompts, tool results, events or logs, and the allow-list keeps applying.

The real ``TelegramChannel.send`` runs, but ``httpx.post`` is replaced with an
in-memory recorder: no network, dummy bot token, scripted fake engine.
"""

from __future__ import annotations

import json
import logging
from unittest.mock import MagicMock

import pytest

from openjarvis.channels.telegram import TelegramChannel
from openjarvis.core.events import EventType
from openjarvis.security.guardrails import GuardrailsEngine
from openjarvis.security.types import RedactionMode
from openjarvis.tools.channel_tools import ChannelSendTool
from tests.agents.fake_engine import FakeEngine
from tests.cli.test_serve_scheduled_channel_send import (
    _run_scheduled_tick,
    _serve_and_capture_system,
)
from tests.tools.test_channel_tools import _MockChannel

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")

ALIAS = "telegram:default"
# Ten digits on purpose: the PII filter treats this as a US phone number.
ALLOWED_CHAT = "5551234567"
SECOND_CHAT = "5550001111"
FOREIGN_CHAT = "5559876543"
REDACTED = "[REDACTED:us_phone]"


class _OfflineTelegram(TelegramChannel):
    """Real TelegramChannel (incl. ``send``) without the polling thread."""

    def __init__(self, allowed_chat_ids: str) -> None:
        super().__init__("dummy-token", allowed_chat_ids=allowed_chat_ids)

    def connect(self) -> None:
        pass

    def disconnect(self) -> None:
        pass


class _RecordingEngine(FakeEngine):
    """FakeEngine that keeps every message list it was given."""

    def __init__(self, responses):
        super().__init__(responses)
        self.all_messages: list = []

    def generate(self, messages, *, model, **kw):
        self.all_messages.extend(messages)
        return super().generate(messages, model=model, **kw)


@pytest.fixture
def api_posts(monkeypatch):
    """Replace the Telegram Bot API transport with an in-memory recorder."""
    posts: list[dict] = []

    def _fake_post(url, json=None, timeout=None):  # noqa: A002
        posts.append(json)
        return MagicMock(status_code=200, text="ok")

    monkeypatch.setattr("httpx.post", _fake_post)
    return posts


def _call(target: str, call_id: str) -> dict:
    return {
        "id": call_id,
        "name": "channel_send",
        "arguments": json.dumps({"channel": target, "content": "Testnachricht"}),
    }


def _scheduled_run(tmp_path, monkeypatch, caplog, allowed_chat_ids, tool_calls):
    channel = _OfflineTelegram(allowed_chat_ids)
    monkeypatch.setattr("openjarvis.system.JarvisSystem.wire_channel", MagicMock())
    system, executor = _serve_and_capture_system(tmp_path, monkeypatch, channel)
    # serve's setup_logging() resets the "openjarvis" logger to WARNING;
    # capture everything during the scheduled run itself.
    caplog.set_level(logging.DEBUG, logger="openjarvis")

    events: list = []
    for et in EventType:
        executor._bus.subscribe(et, events.append)

    inner = _RecordingEngine([{"tool_calls": tool_calls}, {"content": "done"}])
    # Datenschutzfilter aktiv: input + output scanning in REDACT mode.
    guarded = GuardrailsEngine(inner, mode=RedactionMode.REDACT)
    agent = _run_scheduled_tick(
        system,
        executor,
        guarded,
        tmp_path,
        instruction=f"Send 'Testnachricht' to {ALIAS} with channel_send.",
    )
    return agent, inner, events


def _tool_results(engine) -> list[str]:
    return [
        str(m.content)
        for m in engine.all_messages
        if getattr(getattr(m, "role", None), "value", m.role) == "tool"
    ]


def _assert_chat_ids_not_exposed(engine, events, caplog):
    assert events, "event bus recorder saw nothing"
    assert caplog.records, "log capture saw nothing"
    for chat_id in (ALLOWED_CHAT, SECOND_CHAT):
        for m in engine.all_messages:
            assert chat_id not in str(m.content)
        for e in events:
            assert chat_id not in repr(getattr(e, "data", e))
        for rec in caplog.records:
            assert chat_id not in rec.getMessage()


def test_pii_filter_would_redact_the_chat_id():
    """Precondition: the filter really hides the numeric chat id."""
    guard = GuardrailsEngine(FakeEngine([{}]), mode=RedactionMode.REDACT)
    assert guard._redact_text(f"send to {ALLOWED_CHAT}") == f"send to {REDACTED}"
    assert guard._redact_text(f"send to {ALIAS}") == f"send to {ALIAS}"


def test_scheduled_run_with_pii_filter_sends_once_via_alias(
    tmp_path, monkeypatch, api_posts, caplog
):
    agent, engine, events = _scheduled_run(
        tmp_path,
        monkeypatch,
        caplog,
        ALLOWED_CHAT,
        [
            _call(ALIAS, "c-alias"),
            _call(FOREIGN_CHAT, "c-foreign"),
            _call(REDACTED, "c-redacted"),
            _call("telegram:other", "c-other-alias"),
        ],
    )

    assert agent["total_runs"] == 1
    # Exactly one Bot API request, to the allowed chat.
    assert len(api_posts) == 1
    assert api_posts[0]["chat_id"] == ALLOWED_CHAT
    assert api_posts[0]["text"] == "Testnachricht"

    # Prompt carries only the alias (the chat id check is below).
    prompt = " ".join(str(m.content) for m in engine.all_messages)
    assert f"Send 'Testnachricht' to {ALIAS} with channel_send." in prompt
    assert REDACTED not in str(engine.all_messages[:2])

    results = _tool_results(engine)
    assert f"Message sent to {ALIAS}" in results
    assert sum("Refused" in r for r in results) == 3
    _assert_chat_ids_not_exposed(engine, events, caplog)


@pytest.mark.parametrize(
    "allowed",
    ["", f"{ALLOWED_CHAT},{SECOND_CHAT}"],
    ids=["no-allowed-id", "two-allowed-ids"],
)
def test_scheduled_run_alias_sends_nothing_when_not_unique(
    tmp_path, monkeypatch, api_posts, caplog, allowed
):
    agent, engine, events = _scheduled_run(
        tmp_path,
        monkeypatch,
        caplog,
        allowed,
        [_call(ALIAS, "c-alias"), _call(FOREIGN_CHAT, "c-foreign")],
    )

    assert agent["total_runs"] == 1
    assert api_posts == []
    results = _tool_results(engine)
    assert any("cannot be resolved" in r for r in results)
    assert not any("Message sent" in r for r in results)
    _assert_chat_ids_not_exposed(engine, events, caplog)


# -- adapter-level -----------------------------------------------------------


@pytest.mark.parametrize(
    "allowed, expected",
    [
        (ALLOWED_CHAT, ALLOWED_CHAT),
        (f" {ALLOWED_CHAT} ", ALLOWED_CHAT),
        ("", None),
        (f"{ALLOWED_CHAT},{SECOND_CHAT}", None),
    ],
)
def test_adapter_resolves_alias_only_for_single_allowed_id(allowed, expected):
    channel = _OfflineTelegram(allowed)
    assert channel.resolve_outbound_target(ALIAS) == expected
    # Non-alias targets pass through untouched.
    assert channel.resolve_outbound_target(FOREIGN_CHAT) == FOREIGN_CHAT


@pytest.mark.parametrize("allowed", ["", f"{ALLOWED_CHAT},{SECOND_CHAT}"])
def test_adapter_send_refuses_unresolvable_alias(api_posts, allowed):
    channel = _OfflineTelegram(allowed)
    assert channel.send(ALIAS, "x") is False
    assert api_posts == []


def test_normal_telegram_reply_is_unchanged(api_posts):
    """Replies go straight through send() and are not allow-list gated."""
    channel = _OfflineTelegram("")
    assert channel.send(FOREIGN_CHAT, "reply", conversation_id="42") is True
    assert api_posts == [
        {
            "chat_id": FOREIGN_CHAT,
            "text": "reply",
            "parse_mode": "Markdown",
            "reply_to_message_id": "42",
        }
    ]


def test_other_channels_do_not_resolve_the_alias():
    channel = _MockChannel()
    result = ChannelSendTool(channel=channel).execute(channel=ALIAS, content="x")
    assert result.success is True
    assert channel._sent[0]["channel"] == ALIAS  # passed through literally


def test_tool_result_never_contains_resolved_id(api_posts):
    channel = _OfflineTelegram(ALLOWED_CHAT)
    tool = ChannelSendTool(channel=channel)
    ok = tool.execute(channel=ALIAS, content="Testnachricht")
    assert ok.success is True
    assert ALLOWED_CHAT not in ok.content
    assert api_posts[0]["chat_id"] == ALLOWED_CHAT
