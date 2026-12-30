from __future__ import annotations

import json

from click.testing import CliRunner

from openjarvis.cli import cli
from openjarvis.trading import bitget


def invoke(*args):
    return CliRunner().invoke(cli, ["--quiet", "trading", *args])


def test_status_kill_unlock():
    assert "RUNNING" in invoke("status").output
    assert invoke("kill", "probe").exit_code == 0
    assert "KILLED" in invoke("status").output
    assert invoke("health").exit_code == 1
    assert invoke("unlock", "--reason", "ok").exit_code == 0
    assert "RUNNING" in invoke("status").output


def test_live_mode_is_not_offered(monkeypatch):
    assert invoke("run", "--mode", "live").exit_code == 2
    for name in bitget.KEY_VARS:
        monkeypatch.delenv(name, raising=False)
    result = invoke("run", "--mode", "demo")
    assert result.exit_code == 1 and "BITGET_DEMO_API_KEY" in result.output


def test_synthetic_backtest():
    result = invoke("backtest", "--synthetic", "--days", "40")
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert {"original/pruefung", "mit_agenten/pruefung", "zeitraum"} <= set(data)
