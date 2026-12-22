"""Keep a free-tier web service awake so agents and schedules keep running.

Render's free web services spin down after 15 minutes without inbound HTTP
traffic, which would also stop the agent scheduler and background tasks.
When enabled, a daemon thread requests the service's own public ``/health``
URL every few minutes; that request arrives through the platform's load
balancer and counts as inbound traffic.

Environment variables:

``OPENJARVIS_KEEPALIVE``          ``1``/``true`` to enable (off by default)
``OPENJARVIS_KEEPALIVE_URL``      base URL to ping; defaults to Render's
                                  ``RENDER_EXTERNAL_URL``
``OPENJARVIS_KEEPALIVE_MINUTES``  interval, default 10 (must stay below 15)

The thread cannot wake a service that is already asleep; opening the app or
running the manual GitHub Actions workflow ``.github/workflows/keepalive.yml``
does (it no longer runs on a schedule).
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_TRUE = {"1", "true", "yes", "on"}


class KeepAlive:
    def __init__(self, url: str, interval_minutes: float = 10.0, client: Any = None):
        self.url = url.rstrip("/") + "/health"
        self.interval = max(1.0, float(interval_minutes)) * 60.0
        self._client = client
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.last_status: Optional[int] = None
        self.last_error: Optional[str] = None

    @classmethod
    def from_env(
        cls, environ: Optional[Dict[str, str]] = None
    ) -> Optional["KeepAlive"]:
        env = os.environ if environ is None else environ
        if (env.get("OPENJARVIS_KEEPALIVE") or "").strip().lower() not in _TRUE:
            return None
        url = (
            env.get("OPENJARVIS_KEEPALIVE_URL") or env.get("RENDER_EXTERNAL_URL") or ""
        ).strip()
        if not url.startswith(("http://", "https://")):
            logger.warning(
                "Keep-alive enabled but no URL (set OPENJARVIS_KEEPALIVE_URL)"
            )
            return None
        try:
            minutes = float(env.get("OPENJARVIS_KEEPALIVE_MINUTES") or 10)
        except ValueError:
            minutes = 10.0
        return cls(url, minutes)

    def ping(self) -> bool:
        import httpx

        try:
            if self._client is not None:
                resp = self._client.get(self.url, timeout=30.0)
            else:
                resp = httpx.get(self.url, timeout=30.0, follow_redirects=True)
            self.last_status = resp.status_code
            self.last_error = None
            return resp.status_code < 500
        except Exception as exc:
            self.last_status = None
            self.last_error = str(exc)
            logger.warning("Keep-alive ping to %s failed: %s", self.url, exc)
            return False

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._loop, name="openjarvis-keepalive", daemon=True
        )
        self._thread.start()
        logger.info("Keep-alive: pinging %s every %.0fs", self.url, self.interval)

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self.ping()

    def stop(self) -> None:
        self._stop.set()


__all__ = ["KeepAlive"]
