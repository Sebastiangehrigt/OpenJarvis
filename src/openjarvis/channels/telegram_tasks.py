"""One-off scheduled tasks controlled from Telegram.

Deterministic chat commands, handled before the agent sees the message, so
they work with any model (including free ones without tool calling):

* ``/aufgabe <wann> <text>``: schedule a one-off task (alias ``/task``)
* ``/aufgaben``: list the open tasks of this chat (alias ``/tasks``)
* ``/abbrechen <id>``: cancel an open task (alias ``/cancel``)

``<wann>`` is read in Europe/Berlin: ``05:16``, ``um 05:16``, ``morgen 7:30``,
``übermorgen 08:00``, ``24.12. 18:00``, ``24.12.2026 18:00``, ``in 20 min``,
``in 2 std``.

Safety:

* Only chats in the channel's existing ``allowed_chat_ids`` may use the
  commands, and delivery re-checks that allowlist at fire time.
* A task is confirmed with its ID only after it was stored and read back.
* Each task runs at most once: it is claimed atomically (``active`` →
  ``running``) before execution; a task interrupted by a crash is not run
  again; tasks overdue by more than an hour after downtime are reported as
  missed instead of running late.
* The task text is handed to the chat agent like a normal chat message; no
  extra tools, shell or system rights are granted.
* Logs carry task IDs and exception types only, never chat IDs or task text.
"""

from __future__ import annotations

import logging
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

TIMEZONE = ZoneInfo("Europe/Berlin")
MAX_TEXT_CHARS = 1000
MAX_OPEN_TASKS_PER_CHAT = 20
MAX_AHEAD = timedelta(days=366)
LATE_GRACE = timedelta(hours=1)
POLL_SECONDS = 20.0

_SCHEMA = """\
CREATE TABLE IF NOT EXISTS telegram_tasks (
    id           TEXT PRIMARY KEY,
    chat_id      TEXT NOT NULL,
    text         TEXT NOT NULL,
    due_utc      TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'active',
    created_utc  TEXT NOT NULL,
    finished_utc TEXT
);
"""

_COMMANDS = {
    "aufgabe": "create",
    "task": "create",
    "aufgaben": "list",
    "tasks": "list",
    "abbrechen": "cancel",
    "cancel": "cancel",
}

USAGE = (
    "So legst du eine einmalige Aufgabe an:\n"
    "/aufgabe 05:16 Text\n"
    "/aufgabe morgen 7:30 Text\n"
    "/aufgabe 24.12. 18:00 Text\n"
    "/aufgabe in 20 min Text\n"
    "Anzeigen: /aufgaben · Abbrechen: /abbrechen <ID>\n"
    "Zeiten gelten für Europe/Berlin."
)

_TIME = r"(?:um\s+)?(?P<h>\d{1,2})[:.](?P<m>\d{2})(?:\s*uhr)?"
_RE_REL = re.compile(
    r"^in\s+(?P<n>\d{1,4})\s*(?P<u>min(?:uten?)?|m|std|stunden?|h)\b\s*(?P<rest>.*)$",
    re.I | re.S,
)
_RE_DAY = re.compile(
    r"^(?P<day>heute|morgen|übermorgen|uebermorgen)\s+" + _TIME + r"\s*(?P<rest>.*)$",
    re.I | re.S,
)
_RE_DATE = re.compile(
    r"^(?:am\s+)?(?P<d>\d{1,2})\.(?P<mo>\d{1,2})\.(?P<y>\d{4})?\s+"
    + _TIME
    + r"\s*(?P<rest>.*)$",
    re.I | re.S,
)
_RE_CLOCK = re.compile(r"^" + _TIME + r"\s*(?P<rest>.*)$", re.I | re.S)


class ScheduleError(ValueError):
    """User-facing parse/validation error (message is German, no secrets)."""


def _utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _local(dt: datetime, h: str, m: str) -> datetime:
    hour, minute = int(h), int(m)
    if hour > 23 or minute > 59:
        raise ScheduleError("Ungültige Uhrzeit.")
    return dt.replace(hour=hour, minute=minute, second=0, microsecond=0)


def parse_when(spec: str, now: datetime) -> tuple[datetime, str]:
    """Parse ``<wann> <text>`` relative to *now*; return (due UTC, text)."""
    now_local = now.astimezone(TIMEZONE)
    spec = spec.strip()
    if m := _RE_REL.match(spec):
        n = int(m["n"])
        unit = m["u"].lower()
        delta = timedelta(hours=n) if unit[0] in "sh" else timedelta(minutes=n)
        if delta <= timedelta(0):
            raise ScheduleError("Die Zeitspanne muss größer als null sein.")
        due, rest = now_local + delta, m["rest"]
    elif m := _RE_DAY.match(spec):
        offset = {"heute": 0, "morgen": 1}.get(m["day"].lower(), 2)
        due = _local(now_local + timedelta(days=offset), m["h"], m["m"])
        rest = m["rest"]
    elif m := _RE_DATE.match(spec):
        year = int(m["y"]) if m["y"] else now_local.year
        try:
            day = now_local.replace(year=year, month=int(m["mo"]), day=int(m["d"]))
        except ValueError as exc:
            raise ScheduleError("Ungültiges Datum.") from exc
        due = _local(day, m["h"], m["m"])
        rest = m["rest"]
    elif m := _RE_CLOCK.match(spec):
        due = _local(now_local, m["h"], m["m"])
        if due <= now_local:
            due += timedelta(days=1)
        rest = m["rest"]
    else:
        raise ScheduleError("Zeitangabe nicht erkannt.")

    # Normalise through UTC so DST gaps/overlaps resolve consistently.
    due = due.astimezone(timezone.utc)
    text = rest.strip()
    if not text:
        raise ScheduleError("Es fehlt der Aufgabentext.")
    if len(text) > MAX_TEXT_CHARS:
        raise ScheduleError(f"Der Text ist länger als {MAX_TEXT_CHARS} Zeichen.")
    if due <= now:
        raise ScheduleError("Der Zeitpunkt liegt in der Vergangenheit.")
    if due - now > MAX_AHEAD:
        raise ScheduleError("Der Zeitpunkt liegt mehr als ein Jahr in der Zukunft.")
    return due, text


def format_local(due_utc: str) -> str:
    dt = datetime.fromisoformat(due_utc).astimezone(TIMEZONE)
    days = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
    return f"{days[dt.weekday()]} {dt:%d.%m.%Y %H:%M}"


class TelegramTaskService:
    """Store, list, cancel and fire one-off tasks for allowlisted chats."""

    def __init__(
        self,
        channel: Any,
        db_path: str | Path,
        *,
        run_prompt: Optional[Callable[[str], str]] = None,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        poll_seconds: float = POLL_SECONDS,
    ) -> None:
        self._channel = channel
        self._run_prompt = run_prompt
        self._clock = clock
        self._poll_seconds = poll_seconds
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute(_SCHEMA)
            # At most once: a task that was running when the process died is
            # not executed again.
            self._conn.execute(
                "UPDATE telegram_tasks SET status='interrupted', finished_utc=? "
                "WHERE status='running'",
                (_utc(self._clock()),),
            )
            self._conn.commit()

    # -- chat commands -----------------------------------------------------

    def _allowed(self, chat_id: str) -> bool:
        try:
            return chat_id in self._channel.outbound_allowlist()
        except Exception:
            return False

    def handle(self, cm: Any) -> Optional[str]:
        """Return a reply for a task command, or ``None`` for other messages."""
        content = (getattr(cm, "content", "") or "").strip()
        m = re.match(r"^/(\w+)(?:@\w+)?(?:\s+(.*))?$", content, re.S)
        if not m or m[1].lower() not in _COMMANDS:
            return None
        chat_id = str(getattr(cm, "conversation_id", "") or "")
        if not self._allowed(chat_id):
            return "Aufgaben sind nur in freigegebenen Chats verfügbar."
        action, arg = _COMMANDS[m[1].lower()], (m[2] or "").strip()
        if action == "create":
            return self._create(chat_id, arg)
        if action == "list":
            return self._list(chat_id)
        return self._cancel(chat_id, arg)

    def _create(self, chat_id: str, arg: str) -> str:
        if not arg:
            return USAGE
        now = self._clock()
        try:
            due, text = parse_when(arg, now)
        except ScheduleError as exc:
            return f"❌ {exc}\n\n{USAGE}"
        try:
            with self._lock:
                (open_count,) = self._conn.execute(
                    "SELECT COUNT(*) FROM telegram_tasks "
                    "WHERE chat_id=? AND status='active'",
                    (chat_id,),
                ).fetchone()
                if open_count >= MAX_OPEN_TASKS_PER_CHAT:
                    return (
                        f"❌ Es sind bereits {MAX_OPEN_TASKS_PER_CHAT} Aufgaben "
                        "offen. Brich zuerst eine ab."
                    )
                task_id = secrets.token_hex(4)
                self._conn.execute(
                    "INSERT INTO telegram_tasks "
                    "(id, chat_id, text, due_utc, status, created_utc) "
                    "VALUES (?, ?, ?, ?, 'active', ?)",
                    (task_id, chat_id, text, _utc(due), _utc(now)),
                )
                self._conn.commit()
                row = self._conn.execute(
                    "SELECT due_utc FROM telegram_tasks "
                    "WHERE id=? AND chat_id=? AND status='active'",
                    (task_id, chat_id),
                ).fetchone()
        except Exception as exc:
            logger.warning("Telegram task could not be saved: %s", type(exc).__name__)
            return "❌ Die Aufgabe konnte nicht gespeichert werden."
        if row is None:
            return "❌ Die Aufgabe konnte nicht gespeichert werden."
        logger.info("Telegram task %s scheduled", task_id)
        return (
            f"✅ Aufgabe {task_id} gespeichert für "
            f"{format_local(row['due_utc'])} (Europe/Berlin):\n{text}"
        )

    def _list(self, chat_id: str) -> str:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, text, due_utc FROM telegram_tasks "
                "WHERE chat_id=? AND status='active' ORDER BY due_utc",
                (chat_id,),
            ).fetchall()
        if not rows:
            return "Keine offenen Aufgaben."
        lines = [
            f"{r['id']} · {format_local(r['due_utc'])} · {r['text'][:80]}" for r in rows
        ]
        return "Offene Aufgaben (Europe/Berlin):\n" + "\n".join(lines)

    def _cancel(self, chat_id: str, task_id: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{8}", task_id.lower()):
            return "❌ Bitte die 8-stellige Aufgaben-ID angeben: /abbrechen <ID>"
        with self._lock:
            cur = self._conn.execute(
                "UPDATE telegram_tasks SET status='cancelled', finished_utc=? "
                "WHERE id=? AND chat_id=? AND status='active'",
                (_utc(self._clock()), task_id.lower(), chat_id),
            )
            self._conn.commit()
        if cur.rowcount != 1:
            return f"❌ Keine offene Aufgabe {task_id} gefunden."
        logger.info("Telegram task %s cancelled", task_id.lower())
        return f"🗑️ Aufgabe {task_id.lower()} abgebrochen."

    # -- execution ---------------------------------------------------------

    def _claim(self, task_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE telegram_tasks SET status='running' "
                "WHERE id=? AND status='active'",
                (task_id,),
            )
            self._conn.commit()
        return cur.rowcount == 1

    def _finish(self, task_id: str, status: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE telegram_tasks SET status=?, finished_utc=? "
                "WHERE id=? AND status='running'",
                (status, _utc(self._clock()), task_id),
            )
            self._conn.commit()

    def _send(self, chat_id: str, text: str) -> bool:
        if not self._allowed(chat_id):
            return False
        try:
            return self._channel.send(chat_id, text) is not False
        except Exception as exc:
            logger.warning("Telegram task delivery failed: %s", type(exc).__name__)
            return False

    def run_due(self) -> int:
        """Execute every due task once; return how many were claimed."""
        now = self._clock()
        with self._lock:
            due = self._conn.execute(
                "SELECT id, chat_id, text, due_utc FROM telegram_tasks "
                "WHERE status='active' AND due_utc <= ? ORDER BY due_utc",
                (_utc(now),),
            ).fetchall()
        claimed = 0
        for row in due:
            if not self._claim(row["id"]):
                continue  # already taken: never run twice
            claimed += 1
            task_id, chat_id = row["id"], row["chat_id"]
            if now - datetime.fromisoformat(row["due_utc"]) > LATE_GRACE:
                self._send(
                    chat_id,
                    f"⚠️ Aufgabe {task_id} für {format_local(row['due_utc'])} "
                    "wurde verpasst (Server war nicht erreichbar) und nicht "
                    f"nachgeholt:\n{row['text']}",
                )
                self._finish(task_id, "missed")
                logger.warning("Telegram task %s missed", task_id)
                continue
            result = ""
            if self._run_prompt is not None:
                try:
                    result = (self._run_prompt(row["text"]) or "").strip()
                except Exception as exc:
                    logger.warning(
                        "Telegram task %s agent run failed: %s",
                        task_id,
                        type(exc).__name__,
                    )
            message = (
                f"⏰ Aufgabe {task_id}:\n{result}"
                if result
                else f"⏰ Erinnerung {task_id}:\n{row['text']}"
            )
            ok = self._send(chat_id, message)
            self._finish(task_id, "done" if ok else "failed")
            logger.info("Telegram task %s %s", task_id, "done" if ok else "failed")
        return claimed

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_due()
            except Exception as exc:
                logger.warning("Telegram task poll failed: %s", type(exc).__name__)
            self._stop.wait(self._poll_seconds)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="telegram-tasks", daemon=True
        )
        self._thread.start()
        logger.info("Telegram task scheduler started")

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self._poll_seconds + 5)
            self._thread = None
