"""Minimal isolated HTTP service. Never import or start the general agent app."""

from __future__ import annotations

import os

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from .dashboard_mail import (
    create_router,
    scan,
    send_telegram_digest,
    settings_from_env,
    telegram_settings_from_env,
)


def create_app(environ=None, *, scanner=scan, telegram_sender=send_telegram_digest):
    """Expose only scoped mailbox review and optional manual digest, or health only."""
    app = FastAPI(
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
        debug=False,
    )

    @app.get("/health", include_in_schema=False)
    async def health():
        # Liveness only. No configuration, account or credential information.
        return Response(status_code=204)

    @app.middleware("http")
    async def privacy_headers(req: Request, call_next):
        response = await call_next(req)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    settings = settings_from_env(environ)
    if settings is not None:
        origin, key, accounts = settings
        app.include_router(
            create_router(
                origin,
                key,
                accounts,
                scanner=scanner,
                telegram=telegram_settings_from_env(environ),
                telegram_sender=telegram_sender,
            )
        )
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[origin],
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type"],
            allow_credentials=False,
        )
    return app


def main():
    import uvicorn

    uvicorn.run(
        create_app(),
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "8000")),
        workers=1,
        access_log=False,
        server_header=False,
        proxy_headers=False,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
