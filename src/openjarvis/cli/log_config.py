"""Global logging configuration for the OpenJarvis CLI."""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional, Union

from openjarvis.core.paths import get_config_dir
from openjarvis.security.credential_stripper import CredentialStripper

_stripper = CredentialStripper()


class SanitizingFormatter(logging.Formatter):
    """Formatter that redacts credentials from log messages."""

    def format(self, record: logging.LogRecord) -> str:
        msg = super().format(record)
        return _stripper.strip_personal(msg)


class RedactingFilter(logging.Filter):
    """Handler filter that scrubs secrets and personal data from a record.

    Runs before any formatter, so it also protects handlers whose formatter is
    not a :class:`SanitizingFormatter` (uvicorn, third-party handlers).  The
    message, its arguments and the formatted traceback are rewritten in place;
    the log line, logger name, level and exception type stay intact so the
    record remains useful for diagnosis.  Never drops a record.
    """

    _formatter = logging.Formatter()

    @staticmethod
    def _clean_arg(value: object) -> object:
        """Scrub one %-argument while keeping its type where possible.

        Strings are scrubbed in place. Other objects keep their type unless
        their string form carries something to redact; then the scrubbed
        string replaces them (only affects numeric format codes on objects).
        """
        if isinstance(value, str):
            return _stripper.strip_personal(value)
        if value is None or isinstance(value, (bool, int, float)):
            return value
        text = str(value)
        cleaned = _stripper.strip_personal(text)
        return value if cleaned == text else cleaned

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # malformed %-args: leave the record to logging
            return True
        cleaned = _stripper.strip_personal(message)
        if cleaned != message:
            # Keep msg/args separate: formatters such as uvicorn's
            # AccessFormatter unpack ``record.args`` and fail on ``None``.
            if isinstance(record.msg, str):
                record.msg = _stripper.strip_personal(record.msg)
            if isinstance(record.args, tuple):
                record.args = tuple(self._clean_arg(a) for a in record.args)
            elif isinstance(record.args, dict):
                record.args = {k: self._clean_arg(v) for k, v in record.args.items()}
            try:
                still_leaks = record.getMessage() != cleaned
            except Exception:
                still_leaks = True
            if still_leaks:
                # Last resort: a secret that only appears after formatting.
                record.msg = cleaned
                record.args = ()
        if record.exc_info and not record.exc_text:
            record.exc_text = self._formatter.formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = _stripper.strip_personal(record.exc_text)
        if record.stack_info:
            record.stack_info = _stripper.strip_personal(record.stack_info)
        return True


_REDACTING_FILTER = RedactingFilter()


def install_redaction(*logger_names: str) -> None:
    """Attach the redacting filter to every handler of the given loggers.

    Use it for loggers that bring their own handlers (e.g. uvicorn, which
    configures ``uvicorn``, ``uvicorn.error`` and ``uvicorn.access``).
    Idempotent.
    """
    for name in logger_names:
        for handler in logging.getLogger(name).handlers:
            if _REDACTING_FILTER not in handler.filters:
                handler.addFilter(_REDACTING_FILTER)


class _NotOpenJarvis(logging.Filter):
    """Root handler only covers third-party loggers (no duplicate lines)."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not (
            record.name == "openjarvis" or record.name.startswith("openjarvis.")
        )


_ROOT_HANDLER_NAME = "openjarvis-third-party"


_ENV_LOG_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
}


def _env_log_level() -> int:
    """Default level, overridable with ``OPENJARVIS_LOG_LEVEL`` (servers)."""
    raw = os.environ.get("OPENJARVIS_LOG_LEVEL", "").strip().upper()
    return _ENV_LOG_LEVELS.get(raw, logging.WARNING)


def setup_logging(
    verbose: bool = False,
    quiet: bool = False,
    log_file: Optional[Union[str, Path]] = None,
) -> logging.Logger:
    """Configure the ``openjarvis`` logger.

    Parameters
    ----------
    verbose:
        Set log level to DEBUG.
    quiet:
        Set log level to ERROR (overrides verbose if both set).
    log_file:
        Path for a rotating file handler.  When *verbose* is ``True``
        and no *log_file* is given, defaults to
        ``~/.openjarvis/cli.log``.

    Returns
    -------
    The configured ``openjarvis`` logger.
    """
    logger = logging.getLogger("openjarvis")

    # Clear existing handlers to avoid duplication across calls
    logger.handlers.clear()

    if quiet:
        level = logging.ERROR
    elif verbose:
        level = logging.DEBUG
    else:
        level = _env_log_level()

    logger.setLevel(level)

    # Console handler
    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    fmt = SanitizingFormatter("%(levelname)s %(name)s: %(message)s")
    console_handler.setFormatter(fmt)
    console_handler.addFilter(_REDACTING_FILTER)
    logger.addHandler(console_handler)

    # Third-party libraries (python-telegram-bot, httpx, ...) log through the
    # root logger. Without a handler, Python's last-resort handler prints
    # their warnings unsanitized -- e.g. a rejected Telegram token or a
    # request URL with the bot token inside.  Give them a redacting handler.
    # Replaced on every call (like the console handler above) so it never
    # keeps writing to a stale stream.
    root = logging.getLogger()
    for handler in list(root.handlers):
        if handler.get_name() == _ROOT_HANDLER_NAME:
            root.removeHandler(handler)
    root_handler = logging.StreamHandler()
    root_handler.set_name(_ROOT_HANDLER_NAME)
    root_handler.setLevel(logging.WARNING)
    root_handler.setFormatter(fmt)
    root_handler.addFilter(_NotOpenJarvis())
    root_handler.addFilter(_REDACTING_FILTER)
    root.addHandler(root_handler)

    # File handler (verbose or explicit path)
    if verbose or log_file is not None:
        if log_file is None:
            from openjarvis.security.file_utils import secure_mkdir

            log_dir = get_config_dir()
            secure_mkdir(log_dir)
            log_file = log_dir / "cli.log"
        file_handler = RotatingFileHandler(
            str(log_file),
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
        )
        file_handler.setLevel(logging.DEBUG)
        file_fmt = SanitizingFormatter(
            "%(asctime)s %(levelname)s %(name)s: %(message)s"
        )
        file_handler.setFormatter(file_fmt)
        file_handler.addFilter(_REDACTING_FILTER)
        logger.addHandler(file_handler)

    return logger
