"""Regression tests for the Render live test of 2026-12-23.

* uvicorn's access log broke ("Logging error ... Arguments: None") because the
  redacting filter replaced ``record.args`` with ``None``.
* Agents created or edited at runtime were not (re)registered with the
  running scheduler, so a new or changed schedule never fired.
* Scheduler activity was invisible at the default WARNING level.

No network, no real tokens: secrets below are placeholders.
"""

from __future__ import annotations

import io
import logging
import tempfile
from pathlib import Path

import pytest

from openjarvis.agents.manager import AgentManager
from openjarvis.agents.scheduler import AgentScheduler
from openjarvis.cli import log_config
from openjarvis.cli.log_config import RedactingFilter, setup_logging

FAKE_TG_TOKEN = "123456789:" + "A" * 35
FAKE_GH_PAT = "github_pat_" + "B" * 40


def _handler_with(formatter: logging.Formatter) -> tuple[logging.Handler, io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(formatter)
    handler.addFilter(RedactingFilter())

    def _raise(record):  # surface "--- Logging error ---" as a test failure
        raise

    handler.handleError = _raise  # type: ignore[method-assign]
    return handler, stream


def _access_record(path: str) -> logging.LogRecord:
    return logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("203.0.113.7:4711", "GET", path, "1.1", 200),
        None,
    )


class TestUvicornAccessLog:
    def test_health_line_formats_without_logging_error(self):
        from uvicorn.logging import AccessFormatter

        handler, stream = _handler_with(AccessFormatter(use_colors=False))
        handler.handle(_access_record("/health"))
        out = stream.getvalue()
        assert '"GET /health HTTP/1.1" 200' in out

    def test_secret_in_path_is_redacted_and_line_still_formats(self):
        from uvicorn.logging import AccessFormatter

        handler, stream = _handler_with(AccessFormatter(use_colors=False))
        handler.handle(_access_record(f"/bot{FAKE_TG_TOKEN}/getMe"))
        out = stream.getvalue()
        assert FAKE_TG_TOKEN not in out
        assert "GET /bot" in out and " 200" in out

    def test_args_stay_a_tuple_for_uvicorn(self):
        record = _access_record(f"/x?token={FAKE_GH_PAT}")
        RedactingFilter().filter(record)
        assert isinstance(record.args, tuple) and len(record.args) == 5
        assert record.args[4] == 200
        assert FAKE_GH_PAT not in record.getMessage()


class TestRedactionKeepsWorking:
    def test_secret_in_non_string_argument_is_redacted(self):
        record = logging.LogRecord(
            "openjarvis.x",
            logging.WARNING,
            __file__,
            1,
            "send failed: %s",
            (RuntimeError(f"https://api.telegram.org/bot{FAKE_TG_TOKEN}/send"),),
            None,
        )
        RedactingFilter().filter(record)
        assert FAKE_TG_TOKEN not in record.getMessage()
        assert record.getMessage().startswith("send failed: ")

    def test_secret_in_message_without_args(self):
        record = logging.LogRecord(
            "openjarvis.x", logging.WARNING, __file__, 1, f"pat {FAKE_GH_PAT}", (), None
        )
        RedactingFilter().filter(record)
        assert FAKE_GH_PAT not in record.getMessage()

    def test_clean_record_is_untouched(self):
        record = logging.LogRecord(
            "openjarvis.x", logging.INFO, __file__, 1, "tick %s n=%d", ("a1", 3), None
        )
        RedactingFilter().filter(record)
        assert record.msg == "tick %s n=%d" and record.args == ("a1", 3)


class TestLogLevelFromEnvironment:
    @pytest.fixture(autouse=True)
    def _restore(self):
        logger = logging.getLogger("openjarvis")
        handlers, level = list(logger.handlers), logger.level
        yield
        logger.handlers[:] = handlers
        logger.setLevel(level)

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("INFO", logging.INFO),
            ("debug", logging.DEBUG),
            ("", logging.WARNING),
            ("nonsense", logging.WARNING),
        ],
    )
    def test_env_sets_default_level(self, monkeypatch, value, expected):
        monkeypatch.setenv("OPENJARVIS_LOG_LEVEL", value)
        assert setup_logging().level == expected

    def test_flags_override_env(self, monkeypatch):
        monkeypatch.setenv("OPENJARVIS_LOG_LEVEL", "INFO")
        assert setup_logging(quiet=True).level == logging.ERROR
        assert setup_logging(verbose=True).level == logging.DEBUG

    def test_scheduler_info_lines_reach_the_console_at_info(self, monkeypatch, capsys):
        monkeypatch.setenv("OPENJARVIS_LOG_LEVEL", "INFO")
        setup_logging()
        logging.getLogger("openjarvis.agents.scheduler").info("Agent scheduler started")
        assert "Agent scheduler started" in capsys.readouterr().err

    def test_render_blueprint_enables_info(self):
        import yaml

        blueprint = Path(log_config.__file__).resolve().parents[3] / "render.yaml"
        env = yaml.safe_load(blueprint.read_text())["services"][0]["envVars"]
        assert {"key": "OPENJARVIS_LOG_LEVEL", "value": "INFO"} in env


fastapi = pytest.importorskip("fastapi")


class TestRuntimeScheduleRegistration:
    @pytest.fixture
    def env(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from openjarvis.server.agent_manager_routes import create_agent_manager_router

        with tempfile.TemporaryDirectory() as tmp:
            manager = AgentManager(db_path=str(Path(tmp) / "agents.db"))
            scheduler = AgentScheduler(manager=manager, executor=None)  # not started
            app = FastAPI()
            for router in create_agent_manager_router(manager):
                app.include_router(router)
            app.state.agent_scheduler = scheduler
            yield TestClient(app), scheduler
            manager.close()

    @staticmethod
    def _create(client, config):
        resp = client.post("/v1/managed-agents", json={"name": "t", "config": config})
        assert resp.status_code == 200
        return resp.json()["id"]

    def test_create_cron_registers(self, env):
        client, sched = env
        aid = self._create(
            client, {"schedule_type": "cron", "schedule_value": "16 5 * * *"}
        )
        assert sched._agents[aid]["schedule_value"] == "16 5 * * *"

    def test_patch_manual_to_cron_registers(self, env):
        client, sched = env
        aid = self._create(client, {"schedule_type": "manual"})
        assert aid not in sched._agents
        resp = client.patch(
            f"/v1/managed-agents/{aid}",
            json={
                "config": {
                    "schedule_type": "cron",
                    "schedule_value": "16 5 * * *",
                    "timezone": "Europe/Berlin",
                }
            },
        )
        assert resp.status_code == 200
        assert sched._agents[aid]["schedule_value"] == "16 5 * * *"
        assert sched._agents[aid]["timezone"] == "Europe/Berlin"

    def test_patch_changes_fire_time(self, env):
        client, sched = env
        aid = self._create(
            client, {"schedule_type": "interval", "schedule_value": 86400}
        )
        before = sched._agents[aid]["next_fire"]
        client.patch(
            f"/v1/managed-agents/{aid}",
            json={"config": {"schedule_type": "interval", "schedule_value": 60}},
        )
        assert sched._agents[aid]["next_fire"] < before - 3600

    def test_patch_to_manual_and_delete_deregister(self, env):
        client, sched = env
        aid = self._create(client, {"schedule_type": "interval", "schedule_value": 60})
        client.patch(
            f"/v1/managed-agents/{aid}", json={"config": {"schedule_type": "manual"}}
        )
        assert aid not in sched._agents
        aid2 = self._create(client, {"schedule_type": "interval", "schedule_value": 60})
        client.delete(f"/v1/managed-agents/{aid2}")
        assert aid2 not in sched._agents

    def test_template_schedule_registers(self, env):
        client, sched = env
        resp = client.post(
            "/v1/managed-agents", json={"name": "r", "template_id": "research_monitor"}
        )
        assert resp.status_code == 200
        assert resp.json()["id"] in sched._agents
        resp = client.post(
            "/v1/templates/inbox_triager/instantiate", json={"name": "i"}
        )
        assert resp.status_code == 200
        assert resp.json()["id"] in sched._agents

    def test_invalid_cron_does_not_break_request(self, env, caplog):
        client, sched = env
        caplog.set_level(logging.WARNING, logger="openjarvis.server.agent_manager")
        aid = self._create(
            client, {"schedule_type": "cron", "schedule_value": "not a cron"}
        )
        assert aid not in sched._agents
        assert "Could not schedule agent" in caplog.text
