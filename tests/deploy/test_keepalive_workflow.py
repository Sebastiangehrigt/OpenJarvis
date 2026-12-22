"""The keepalive workflow must stay manual-only.

Its former 10-minute schedule (~4,300 runs/month) led GitHub to restrict
Actions for the repository; the server keeps itself awake instead.
"""

from __future__ import annotations

from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/keepalive.yml"


def _triggers() -> dict:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    # PyYAML parses the bare key ``on`` as boolean True.
    return data.get("on", data.get(True))


def test_keepalive_workflow_has_no_schedule():
    triggers = _triggers()
    assert "schedule" not in triggers
    assert set(triggers) == {"workflow_dispatch"}


def test_keepalive_workflow_still_requires_the_url_variable():
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert data["jobs"]["ping"]["if"] == "${{ vars.OPENJARVIS_URL != '' }}"
