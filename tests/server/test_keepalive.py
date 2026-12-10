"""Tests for the free-tier keep-alive pinger."""

from __future__ import annotations

import httpx

from openjarvis.server.keepalive import KeepAlive


def test_disabled_by_default():
    assert KeepAlive.from_env({"RENDER_EXTERNAL_URL": "https://x.onrender.com"}) is None


def test_uses_render_external_url_and_interval():
    ka = KeepAlive.from_env(
        {
            "OPENJARVIS_KEEPALIVE": "true",
            "RENDER_EXTERNAL_URL": "https://jarvis.onrender.com/",
            "OPENJARVIS_KEEPALIVE_MINUTES": "7",
        }
    )
    assert ka is not None
    assert ka.url == "https://jarvis.onrender.com/health"
    assert ka.interval == 420


def test_explicit_url_wins_and_missing_url_disables():
    ka = KeepAlive.from_env(
        {
            "OPENJARVIS_KEEPALIVE": "1",
            "OPENJARVIS_KEEPALIVE_URL": "https://mine.example.com",
            "RENDER_EXTERNAL_URL": "https://other.onrender.com",
        }
    )
    assert ka is not None and ka.url == "https://mine.example.com/health"
    assert KeepAlive.from_env({"OPENJARVIS_KEEPALIVE": "1"}) is None


def test_ping_records_status_and_errors():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"status": "ok"})

    ka = KeepAlive(
        "https://j.example.com",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert ka.ping() is True
    assert seen == ["https://j.example.com/health"] and ka.last_status == 200

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    ka = KeepAlive(
        "https://j.example.com",
        client=httpx.Client(transport=httpx.MockTransport(boom)),
    )
    assert ka.ping() is False and "down" in ka.last_error
