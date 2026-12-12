"""Scheduled agent runs under ``jarvis serve`` can deliver via Telegram.

The scheduler's JarvisSystem must carry the already-connected channel backend
so that ``channel_send`` resolved for a scheduled tick has somewhere to send.
``channel_send`` must only reach chat ids in ``allowed_chat_ids`` and send
nothing when no allow-list is configured.

The Telegram backend is simulated: ``send``/``connect`` are overridden so no
network request is ever made, and the bot token is a dummy value.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from openjarvis.channels.telegram import TelegramChannel
from openjarvis.tools.channel_tools import ChannelSendTool
from tests.agents.fake_engine import FakeEngine
from tests.cli.test_serve_single_build import _run_serve

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")

ALLOWED_CHAT = "111111"
FOREIGN_CHAT = "999999"


class _SimulatedTelegram(TelegramChannel):
    """TelegramChannel with transport replaced by an in-memory outbox."""

    def __init__(self, allowed_chat_ids: str = "") -> None:
        super().__init__("dummy-token", allowed_chat_ids=allowed_chat_ids)
        self.outbox: list[dict] = []

    def connect(self) -> None:  # no polling thread, no network
        pass

    def disconnect(self) -> None:
        pass

    def send(self, channel, content, *, conversation_id="", metadata=None):
        self.outbox.append({"chat_id": channel, "content": content})
        return True


def _send_call(chat_id: str, call_id: str) -> dict:
    return {
        "id": call_id,
        "name": "channel_send",
        "arguments": json.dumps({"channel": chat_id, "content": "Testnachricht"}),
    }


def _serve_and_capture_system(tmp_path, monkeypatch, channel):
    captured: dict = {}

    def _capture(self, system):  # noqa: ANN001
        captured["system"] = system
        captured["executor"] = self
        self._system = system

    result = _run_serve(
        tmp_path,
        monkeypatch,
        build_spy=MagicMock(),
        set_system_spy=_capture,
        channel_backend=channel,
    )
    assert result.exit_code == 0, result.output
    assert "system" in captured, "scheduler executor never received a system"
    return captured["system"], captured["executor"]


def _run_scheduled_tick(
    system, executor, engine, tmp_path, instruction="Send the test message."
):
    """Create an interval agent and fire it through the real AgentScheduler."""
    from openjarvis.agents.scheduler import AgentScheduler
    from openjarvis.agents.simple import SimpleAgent
    from openjarvis.core.registry import AgentRegistry

    if not AgentRegistry.contains("simple"):
        AgentRegistry.register_value("simple", SimpleAgent)
    system.engine = engine
    manager = executor._manager
    agent = manager.create_agent(
        "telegram notifier",
        agent_type="simple",
        config={
            "model": "test-model",
            "instruction": instruction,
            "tools": ["channel_send"],
            "schedule_type": "interval",
            "schedule_value": 3600,
        },
    )
    scheduler = AgentScheduler(manager=manager, executor=executor)
    scheduler.register_agent(agent["id"])
    scheduler._agents[agent["id"]]["next_fire"] = 0  # due now
    scheduler._check_due_agents()
    return manager.get_agent(agent["id"])


def test_scheduler_system_receives_telegram_backend(tmp_path, monkeypatch):
    channel = _SimulatedTelegram(allowed_chat_ids=ALLOWED_CHAT)
    monkeypatch.setattr("openjarvis.system.JarvisSystem.wire_channel", MagicMock())

    system, _ = _serve_and_capture_system(tmp_path, monkeypatch, channel)

    assert system.channel_backend is channel


def test_scheduled_run_sends_once_to_allowed_and_rejects_foreign(tmp_path, monkeypatch):
    channel = _SimulatedTelegram(allowed_chat_ids=ALLOWED_CHAT)
    monkeypatch.setattr("openjarvis.system.JarvisSystem.wire_channel", MagicMock())
    system, executor = _serve_and_capture_system(tmp_path, monkeypatch, channel)

    engine = FakeEngine(
        [
            {
                "tool_calls": [
                    _send_call(ALLOWED_CHAT, "call-allowed"),
                    _send_call(FOREIGN_CHAT, "call-foreign"),
                ]
            },
            {"content": "done"},
        ]
    )
    result_agent = _run_scheduled_tick(system, executor, engine, tmp_path)

    assert result_agent["total_runs"] == 1
    assert channel.outbox == [{"chat_id": ALLOWED_CHAT, "content": "Testnachricht"}]
    tool_msgs = [
        m for m in (engine.last_messages or []) if getattr(m, "role", None) is not None
    ]
    tool_texts = " ".join(str(getattr(m, "content", "")) for m in tool_msgs)
    assert f"Message sent to {ALLOWED_CHAT}" in tool_texts
    assert "not in the channel's allowed recipients" in tool_texts


def test_channel_send_refuses_everything_without_allowlist():
    channel = _SimulatedTelegram(allowed_chat_ids="")
    tool = ChannelSendTool(channel=channel)

    result = tool.execute(channel=ALLOWED_CHAT, content="Testnachricht")

    assert result.success is False
    assert "no allowed recipients" in result.content
    assert channel.outbox == []


def test_channel_send_rejects_unlisted_and_accepts_listed_chat():
    channel = _SimulatedTelegram(allowed_chat_ids=f" {ALLOWED_CHAT} , 222 ")
    tool = ChannelSendTool(channel=channel)

    denied = tool.execute(channel=FOREIGN_CHAT, content="x")
    allowed = tool.execute(channel=ALLOWED_CHAT, content="Testnachricht")

    assert denied.success is False
    assert allowed.success is True
    assert channel.outbox == [{"chat_id": ALLOWED_CHAT, "content": "Testnachricht"}]
