"""Reconnect a messaging channel that stopped, so phone control survives.

When the Telegram long-polling listener dies (network outage, Telegram API
error, revoked token), the server keeps running but can no longer be steered
from the phone.  The watchdog checks the channel periodically and reconnects
it with exponential backoff.  It deliberately does *not* fail ``/health``: a
permanently broken token would otherwise put the whole service (including the
web app, the second control path) into a restart loop.

Environment variables:

``OPENJARVIS_CHANNEL_WATCHDOG``          ``0``/``false`` disables it (on by default)
``OPENJARVIS_CHANNEL_WATCHDOG_SECONDS``  check interval, default 60
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Any, Callable, Optional

from openjarvis.channels._stubs import ChannelStatus

logger = logging.getLogger(__name__)

_FALSE = {"0", "false", "no", "off"}
MAX_BACKOFF_SECONDS = 15 * 60.0


class ChannelWatchdog:
    """Periodically reconnect *channel* while its status is ``ERROR``."""

    def __init__(
        self,
        channel: Any,
        interval_seconds: float = 60.0,
        *,
        sleep: Optional[Callable[[float], bool]] = None,
    ) -> None:
        self.channel = channel
        self.interval = max(1.0, float(interval_seconds))
        self._stop = threading.Event()
        # ``sleep(seconds)`` returns True when the watchdog should stop.
        self._sleep = sleep or self._stop.wait
        self._thread: Optional[threading.Thread] = None
        self.reconnects = 0
        self.failures = 0
        # Set when a reconnect raised: the channel may then report
        # DISCONNECTED rather than ERROR, but it still needs another attempt.
        self._pending = False
        self._backoff = self.interval

    @property
    def channel_name(self) -> str:
        return str(getattr(self.channel, "channel_id", "channel"))

    def check_once(self) -> bool:
        """Reconnect if needed. Returns True when the channel is healthy."""
        try:
            status = self.channel.status()
        except Exception as exc:
            logger.warning(
                "Channel %s status check failed: %s",
                self.channel_name,
                type(exc).__name__,
            )
            return False
        if status != ChannelStatus.ERROR and not self._pending:
            if self.failures:
                logger.warning(
                    "Channel %s recovered after %d reconnect attempt(s)",
                    self.channel_name,
                    self.failures,
                )
            self.failures = 0
            self._backoff = self.interval
            return True

        self.failures += 1
        logger.warning(
            "Channel %s stopped; reconnect attempt %d",
            self.channel_name,
            self.failures,
        )
        try:
            self.channel.disconnect()
        except Exception as exc:
            logger.warning(
                "Channel %s disconnect before reconnect failed: %s",
                self.channel_name,
                type(exc).__name__,
            )
        try:
            self.channel.connect()
            self.reconnects += 1
            self._pending = False
        except Exception as exc:
            self._pending = True
            logger.warning(
                "Channel %s reconnect failed: %s",
                self.channel_name,
                type(exc).__name__,
            )
        healthy = not self._pending and self.channel.status() != ChannelStatus.ERROR
        if not healthy:
            self._backoff = min(self._backoff * 2, MAX_BACKOFF_SECONDS)
        return healthy

    def _run(self) -> None:
        delay = self.interval
        while not self._sleep(delay):
            healthy = self.check_once()
            delay = self.interval if healthy else self._backoff

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="channel-watchdog", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)


def start_channel_watchdog(channel: Any) -> Optional[ChannelWatchdog]:
    """Start a watchdog for *channel* unless disabled via the environment."""
    if channel is None:
        return None
    if os.environ.get("OPENJARVIS_CHANNEL_WATCHDOG", "1").strip().lower() in _FALSE:
        return None
    try:
        interval = float(os.environ.get("OPENJARVIS_CHANNEL_WATCHDOG_SECONDS", "60"))
    except ValueError:
        interval = 60.0
    watchdog = ChannelWatchdog(channel, interval)
    watchdog.start()
    return watchdog
