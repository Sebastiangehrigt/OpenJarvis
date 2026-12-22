"""Secrets and personal data must not reach any log output.

All values below are placeholders shaped like the real credentials.
"""

from __future__ import annotations

import io
import logging
import sys

import pytest

from openjarvis.cli.log_config import (
    RedactingFilter,
    install_redaction,
    setup_logging,
)
from openjarvis.security.credential_stripper import CredentialStripper

TG_TOKEN = "123456789:AAPlaceholderTokenValue_abcdefghijkl"
GH_PAT = "github_pat_11PLACEHOLDER0000_placeholderplaceholder"
GOOGLE_KEY = "AIza" + "P" * 35
EMAIL = "max.mustermann@example.org"


@pytest.fixture
def stripper():
    return CredentialStripper()


@pytest.mark.parametrize(
    "text, secret",
    [
        (f"POST https://api.telegram.org/bot{TG_TOKEN}/sendMessage", TG_TOKEN),
        ("GET https://api.telegram.org/botdummy-token/getUpdates", "dummy-token"),
        (f"The token `{TG_TOKEN}` was rejected by the server.", TG_TOKEN),
        (f"push failed: {GH_PAT}", GH_PAT),
        (f"gemini key {GOOGLE_KEY} invalid", GOOGLE_KEY),
        ("redis://admin:hunter2pass@localhost:6379/0", "hunter2pass"),
        ("GET /v1/x?api_key=placeholder123&q=1", "placeholder123"),
        ('{"password": "placeholder-pw", "user": "a"}', "placeholder-pw"),
        ("Authorization: Basic dXNlcjpwbGFjZWhvbGRlcg==", "dXNlcjpwbGFjZWhvbGRlcg=="),
    ],
)
def test_secrets_are_redacted(stripper, text, secret):
    out = stripper.strip(text)
    assert secret not in out
    assert "[REDACTED:" in out


def test_diagnostic_context_is_kept(stripper):
    out = stripper.strip("GET /v1/x?api_key=placeholder123&q=1 -> 401")
    assert out == "GET /v1/x?api_key=[REDACTED:secret_param]&q=1 -> 401"
    url = stripper.strip(f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates")
    assert url == "https://api.telegram.org/bot[REDACTED:telegram_token]/getUpdates"


@pytest.mark.parametrize(
    "text",
    [
        "Server started on port 8000",
        "generate max_tokens=1024 tokens=55 total_tokens: 900",
        "scheduler tick 12:30:00 agent=abc status=idle",
        "HTTP status 403",
    ],
)
def test_ordinary_lines_unchanged(stripper, text):
    assert stripper.strip_personal(text) == text


def test_email_is_masked_but_domain_kept(stripper):
    assert stripper.strip_personal(f"mail to {EMAIL} failed") == (
        "mail to m***@example.org failed"
    )


def test_filter_scrubs_args_and_traceback():
    try:
        raise RuntimeError(f"url https://api.telegram.org/bot{TG_TOKEN}/getMe")
    except RuntimeError:
        exc_info = sys.exc_info()
    record = logging.LogRecord(
        "telegram.ext",
        logging.ERROR,
        __file__,
        1,
        "token %s rejected",
        (TG_TOKEN,),
        exc_info,
    )

    assert RedactingFilter().filter(record) is True
    text = logging.Formatter().format(record)
    assert TG_TOKEN not in text
    assert "token [REDACTED:telegram_token] rejected" in text
    assert "RuntimeError" in text  # exception type stays for diagnosis


def test_setup_logging_sanitizes_third_party_and_avoids_duplicates(monkeypatch):
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stream)
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        setup_logging()
        setup_logging()  # idempotent: still a single third-party handler
        logging.getLogger("telegram.ext.Updater").error(
            "The token `%s` was rejected by the server.", TG_TOKEN
        )
        logging.getLogger("openjarvis.test").warning("push failed: %s", GH_PAT)
    finally:
        for h in list(root.handlers):
            if h not in before:
                root.removeHandler(h)
        logging.getLogger("openjarvis").handlers.clear()

    out = stream.getvalue()
    assert TG_TOKEN not in out and GH_PAT not in out
    assert out.count("rejected by the server") == 1
    assert out.count("push failed") == 1  # not repeated by the root handler


def test_install_redaction_covers_foreign_handlers():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    log = logging.getLogger("uvicorn.access.test-redaction")
    log.addHandler(handler)
    log.propagate = False
    try:
        install_redaction("uvicorn.access.test-redaction")
        install_redaction("uvicorn.access.test-redaction")
        log.warning('"GET /hook?token=placeholder-abc HTTP/1.1" 200')
    finally:
        log.removeHandler(handler)
    assert "placeholder-abc" not in stream.getvalue()
    assert len(handler.filters) == 1
