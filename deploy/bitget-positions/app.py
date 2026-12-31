"""Standalone read-only Bitget positions API. No OpenJarvis runtime imports."""

from __future__ import annotations

import base64
import binascii
import hmac
import logging
import os
import re
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from reader import KEY_VARS, Reader, create_router, credentials_from_env

TOKEN_PREFIX = "oj_positions_"
TOKEN_FORMAT = re.compile(r"oj_positions_[A-Za-z0-9_-]{43}\Z")
# Refuse accidentally shared JARVIS credentials or inbox configuration.
FORBIDDEN_ENV = (
    "OPENJARVIS_API_KEY",
    "OPENJARVIS_DASHBOARD_INBOX_TOKEN",
    "OPENJARVIS_DASHBOARD_INBOX_ENABLED",
)


def _valid_token(token):
    """Require the canonical unpadded encoding of 32 bytes (generate randomly)."""
    if not TOKEN_FORMAT.fullmatch(token):
        return False
    suffix = token[len(TOKEN_PREFIX) :]
    try:
        raw = base64.b64decode(suffix + "=", altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        return False
    return (
        len(raw) == 32
        and base64.urlsafe_b64encode(raw).decode().rstrip("=") == suffix
    )


def _valid_origin(origin):
    try:
        parsed = urlsplit(origin)
        return (
            parsed.scheme == "https"
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
            and parsed.port in (None, 443)
            and origin == f"https://{parsed.netloc}"
            and parsed.netloc == parsed.hostname
            and not any(ch.isspace() for ch in origin)
            and "*" not in origin
        )
    except ValueError:
        return False


def scope_from_env(environ=None):
    """Distinct private read-only scope; no JARVIS admin key is needed."""
    env = os.environ if environ is None else environ
    if env.get("OPENJARVIS_BITGET_POSITIONS_ENABLED") != "1":
        return None
    if any(env.get(name) for name in FORBIDDEN_ENV):
        return None
    token = env.get("OPENJARVIS_BITGET_POSITIONS_TOKEN", "")
    origin = env.get("OPENJARVIS_BITGET_POSITIONS_ORIGIN", "")
    if (
        not _valid_token(token)
        or not _valid_origin(origin)
        or any(
            hmac.compare_digest(token.encode(), env.get(name, "").encode())
            for name in KEY_VARS
        )
    ):
        return None
    return origin, token


def create_app(environ=None, *, reader_factory=Reader):
    # No OpenAPI UI, model routes, scheduling, tools, or broad dashboard inbox.
    api = FastAPI(
        title="Private positions",
        debug=False,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @api.middleware("http")
    async def private_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "private, no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @api.get("/health", include_in_schema=False)
    def health():
        # Liveness is not a credential/configuration/Bitget health assertion.
        return JSONResponse({"status": "ok"})

    scope = scope_from_env(environ)
    if scope is not None:
        origin, token = scope
        api.include_router(
            create_router(
                origin,
                token,
                credentials=credentials_from_env(environ),
                reader_factory=reader_factory,
            )
        )
        api.add_middleware(
            CORSMiddleware,
            allow_origins=[origin],
            allow_credentials=False,
            allow_methods=["GET"],
            allow_headers=["Authorization"],
            max_age=300,
        )
    return api


# Silence request-level HTTP client logs. Runtime access logging is disabled in
# the Docker entrypoint; no secret values are printed at startup or on failure.
for name in ("httpx", "httpcore"):
    logging.getLogger(name).setLevel(logging.WARNING)

app = create_app()
