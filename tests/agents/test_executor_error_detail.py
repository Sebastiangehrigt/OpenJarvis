"""Tests for structured error_detail in executor traces."""

from openjarvis.agents.executor import AgentExecutor
from openjarvis.core.events import EventBus


def _errors():
    """Error classes as the executor sees them at call time.

    Other tests reload ``openjarvis.agents.*`` modules to repopulate the
    registries; classes imported at collection time would then no longer be
    the ones ``_build_error_detail`` checks with ``isinstance``.
    """
    from openjarvis.agents import errors

    return errors


def test_build_error_detail_fatal(tmp_path):
    from openjarvis.agents.manager import AgentManager

    mgr = AgentManager(db_path=str(tmp_path / "agents.db"))
    exe = AgentExecutor(manager=mgr, event_bus=EventBus())
    error = _errors().FatalError("401 unauthorized")
    detail = exe._build_error_detail(error)
    assert detail["error_type"] == "fatal"
    assert "401 unauthorized" in detail["error_message"]
    assert "API key" in detail["suggested_action"]


def test_build_error_detail_retryable(tmp_path):
    from openjarvis.agents.manager import AgentManager

    mgr = AgentManager(db_path=str(tmp_path / "agents.db"))
    exe = AgentExecutor(manager=mgr, event_bus=EventBus())
    error = _errors().RetryableError("connection timed out")
    detail = exe._build_error_detail(error)
    assert detail["error_type"] == "retryable"
    assert "engine" in detail["suggested_action"].lower()


def test_build_error_detail_escalate(tmp_path):
    from openjarvis.agents.manager import AgentManager

    mgr = AgentManager(db_path=str(tmp_path / "agents.db"))
    exe = AgentExecutor(manager=mgr, event_bus=EventBus())
    error = _errors().EscalateError("agent needs help")
    detail = exe._build_error_detail(error)
    assert detail["error_type"] == "escalate"
