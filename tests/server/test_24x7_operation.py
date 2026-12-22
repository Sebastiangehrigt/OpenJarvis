"""24/7 operation: channel watchdog, /health reporting, env channel config."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from openjarvis.channels._stubs import ChannelStatus
from openjarvis.server.channel_watchdog import (
    MAX_BACKOFF_SECONDS,
    ChannelWatchdog,
    start_channel_watchdog,
)


class _FlakyChannel:
    """Channel whose reconnects fail ``fail_reconnects`` times first."""

    channel_id = "telegram"

    def __init__(self, status=ChannelStatus.ERROR, fail_reconnects=0):
        self._status = status
        self.fail_reconnects = fail_reconnects
        self.connects = 0
        self.disconnects = 0

    def status(self):
        return self._status

    def disconnect(self):
        self.disconnects += 1
        self._status = ChannelStatus.DISCONNECTED

    def connect(self):
        self.connects += 1
        if self.fail_reconnects:
            self.fail_reconnects -= 1
            self._status = ChannelStatus.ERROR
        else:
            self._status = ChannelStatus.CONNECTED


# -- watchdog -----------------------------------------------------------------


def test_healthy_channel_is_left_alone():
    ch = _FlakyChannel(status=ChannelStatus.CONNECTED)
    wd = ChannelWatchdog(ch, 60)
    assert wd.check_once() is True
    assert ch.connects == ch.disconnects == 0


def test_stopped_channel_is_reconnected():
    ch = _FlakyChannel()
    wd = ChannelWatchdog(ch, 60)
    assert wd.check_once() is True
    assert ch.disconnects == 1 and ch.connects == 1
    assert ch.status() == ChannelStatus.CONNECTED


def test_backoff_grows_then_resets_after_recovery():
    ch = _FlakyChannel(fail_reconnects=10)
    wd = ChannelWatchdog(ch, 60)
    delays = []
    for _ in range(6):
        wd.check_once()
        delays.append(wd._backoff)
    assert delays[:3] == [120, 240, 480]
    assert max(delays) == MAX_BACKOFF_SECONDS
    ch.fail_reconnects = 0
    wd.check_once()  # reconnect succeeds
    assert ch.status() == ChannelStatus.CONNECTED
    wd.check_once()
    assert wd._backoff == 60 and wd.failures == 0


def test_reconnect_exception_does_not_kill_watchdog(caplog):
    ch = _FlakyChannel()
    ch.connect = MagicMock(
        side_effect=RuntimeError("https://api.telegram.org/botdummy-token/getMe")
    )
    wd = ChannelWatchdog(ch, 60)
    assert wd.check_once() is False
    # Only the exception type is logged by the watchdog itself.
    assert "dummy-token" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_run_loop_uses_injected_sleep():
    ch = _FlakyChannel()
    calls = []

    def _sleep(seconds):
        calls.append(seconds)
        return len(calls) > 2  # stop after two checks

    wd = ChannelWatchdog(ch, 30, sleep=_sleep)
    wd._run()
    assert calls == [30, 30, 30]
    assert ch.connects == 1


def test_start_helper_respects_env(monkeypatch):
    assert start_channel_watchdog(None) is None
    monkeypatch.setenv("OPENJARVIS_CHANNEL_WATCHDOG", "0")
    assert start_channel_watchdog(_FlakyChannel()) is None
    monkeypatch.setenv("OPENJARVIS_CHANNEL_WATCHDOG", "1")
    monkeypatch.setenv("OPENJARVIS_CHANNEL_WATCHDOG_SECONDS", "3600")
    wd = start_channel_watchdog(_FlakyChannel(status=ChannelStatus.CONNECTED))
    try:
        assert wd is not None and wd.interval == 3600
        assert wd._thread.is_alive()
    finally:
        wd.stop()
    assert not wd._thread.is_alive()


# -- /health ------------------------------------------------------------------


def _health_client(*, bridge=None, scheduler=None, engine_ok=True):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from openjarvis.server.routes import router

    app = FastAPI()
    app.include_router(router)
    app.state.engine = MagicMock(health=MagicMock(return_value=engine_ok))
    app.state.agent_scheduler = scheduler
    app.state.channel_bridge = bridge
    return TestClient(app)


def test_health_without_channel_is_unchanged():
    resp = _health_client().get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.mark.parametrize("status", [ChannelStatus.CONNECTED, ChannelStatus.ERROR])
def test_health_reports_channel_without_failing(status):
    bridge = MagicMock(status=MagicMock(return_value=status))
    resp = _health_client(bridge=bridge).get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "channel": status.value}


def test_health_still_fails_for_dead_scheduler():
    resp = _health_client(scheduler=SimpleNamespace(is_running=False)).get("/health")
    assert resp.status_code == 503


# -- env channel overrides -----------------------------------------------------


def test_channel_env_overrides(monkeypatch):
    from openjarvis.core.config import JarvisConfig, _apply_channel_env_overrides

    monkeypatch.delenv("OPENJARVIS_CHANNEL", raising=False)
    monkeypatch.delenv("OPENJARVIS_TELEGRAM_ALLOWED_CHAT_IDS", raising=False)
    base = JarvisConfig()
    _apply_channel_env_overrides(base)
    assert base.channel.enabled is False
    assert base.channel.telegram.allowed_chat_ids == ""

    monkeypatch.setenv("OPENJARVIS_CHANNEL", "telegram")
    monkeypatch.setenv("OPENJARVIS_TELEGRAM_ALLOWED_CHAT_IDS", "<placeholder-id>")
    cfg = JarvisConfig()
    _apply_channel_env_overrides(cfg)
    assert cfg.channel.enabled is True
    assert cfg.channel.default_channel == "telegram"
    assert cfg.channel.telegram.allowed_chat_ids == "<placeholder-id>"


def test_empty_env_keeps_config_toml(monkeypatch):
    from openjarvis.core.config import JarvisConfig, _apply_channel_env_overrides

    cfg = JarvisConfig()
    cfg.channel.enabled = True
    cfg.channel.default_channel = "telegram"
    cfg.channel.telegram.allowed_chat_ids = "from-toml"
    monkeypatch.setenv("OPENJARVIS_CHANNEL", "")
    monkeypatch.setenv("OPENJARVIS_TELEGRAM_ALLOWED_CHAT_IDS", " ")
    _apply_channel_env_overrides(cfg)
    assert cfg.channel.default_channel == "telegram"
    assert cfg.channel.telegram.allowed_chat_ids == "from-toml"


def test_load_config_applies_channel_env(monkeypatch, tmp_path):
    import openjarvis.core.config as config_mod

    monkeypatch.setenv("OPENJARVIS_CHANNEL", "telegram")
    # A path never used before is a cache miss for the lru_cache'd loader.
    cfg = config_mod.load_config(tmp_path / "missing.toml")
    assert cfg.channel.default_channel == "telegram"


# -- serve wiring --------------------------------------------------------------


def test_serve_starts_watchdog_for_channel(tmp_path, monkeypatch):
    pytest.importorskip("uvicorn")
    from tests.cli.test_serve_single_build import _run_serve

    spy = MagicMock()
    monkeypatch.setattr(
        "openjarvis.server.channel_watchdog.start_channel_watchdog", spy
    )
    monkeypatch.setattr("openjarvis.system.JarvisSystem.wire_channel", MagicMock())
    channel = MagicMock(channel_id="test-channel")
    result = _run_serve(
        tmp_path,
        monkeypatch,
        build_spy=MagicMock(),
        set_system_spy=MagicMock(),
        channel_backend=channel,
    )
    assert result.exit_code == 0, result.output
    spy.assert_called_once_with(channel)


def test_failed_reconnect_is_retried_even_if_status_is_disconnected():
    ch = _FlakyChannel()
    ch.connect = MagicMock(side_effect=[RuntimeError("down"), None])
    wd = ChannelWatchdog(ch, 60)
    assert wd.check_once() is False
    assert ch.status() == ChannelStatus.DISCONNECTED  # not ERROR
    wd.check_once()
    assert ch.connect.call_count == 2  # retried anyway
