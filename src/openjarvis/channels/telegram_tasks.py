"""One-off scheduled tasks controlled from Telegram.

Deterministic chat commands, handled before the agent sees the message, so
they work with any model (including free ones without tool calling):

* ``/aufgabe <wann> <text>``: schedule a one-off task (alias ``/task``)
* ``/aufgaben``: list the open tasks of this chat (alias ``/tasks``)
* ``/abbrechen <id>``: cancel an open task (aliases ``/cancel``, ``/löschen``)
* ``/wiederkehrend <regel> <text>``: recurring reminder, see
  :mod:`openjarvis.channels.telegram_recurrence` (aliases ``/serie``,
  ``/repeat``); sent as plain text, never through a model
* ``/bearbeiten <id> <zeit/regel> <text>``, ``/pausieren <id>``,
  ``/fortsetzen <id>``
* Deadlines with proactive reminders, quiet hours and priorities
  (``/frist``, ``/erledigt``, ``/fristen``, ``/ruhezeit``, ``/name``), see
  :mod:`openjarvis.channels.telegram_deadlines`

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
* Recurring reminders store their next occurrence before sending, with a
  conditional update, so each occurrence is claimed once. Limits on a crash:
  an occurrence claimed but not yet delivered is lost (never resent), and
  with Render backups a restore can roll the store back by up to one backup
  interval, so an occurrence in that window may be sent again.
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

from openjarvis.channels.telegram_deadlines import COMMANDS as _DEADLINE_COMMANDS
from openjarvis.channels.telegram_deadlines import DeadlineReminders
from openjarvis.channels.telegram_recurrence import (
    MAX_TEXT_CHARS,
    TIMEZONE,
    ScheduleError,
    describe_rule,
    next_occurrence,
    parse_rule,
)

logger = logging.getLogger(__name__)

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
    "löschen": "cancel",
    "loeschen": "cancel",
    "delete": "cancel",
    "wiederkehrend": "recurring",
    "serie": "recurring",
    "repeat": "recurring",
    "bearbeiten": "edit",
    "edit": "edit",
    "pausieren": "pause",
    "pause": "pause",
    "fortsetzen": "resume",
    "resume": "resume",
}

USAGE = (
    "So legst du eine einmalige Aufgabe an:\n"
    "/aufgabe 05:16 Text\n"
    "/aufgabe morgen 7:30 Text\n"
    "/aufgabe 24.12. 18:00 Text\n"
    "/aufgabe in 20 min Text\n"
    "Anzeigen: /aufgaben · Abbrechen: /abbrechen <ID>\n"
    "Wiederkehrend: /wiederkehrend täglich 07:30 Text\n"
    "Frist mit Erinnerungen: /frist morgen 14:00 !hoch Text\n"
    "Zeiten gelten für Europe/Berlin."
)

RECURRING_USAGE = (
    "So legst du eine wiederkehrende Erinnerung an:\n"
    "/wiederkehrend täglich 07:30 Text\n"
    "/wiederkehrend werktags 07:00 Text\n"
    "/wiederkehrend wöchentlich mo,mi,fr 18:00 Text\n"
    "/wiederkehrend monatlich 1 09:00 Text\n"
    "Verwalten: /aufgaben · /bearbeiten <ID> <Regel> · /pausieren <ID> · "
    "/fortsetzen <ID> · /löschen <ID>\n"
    "Zeiten gelten für Europe/Berlin (inkl. Sommerzeit). Wiederkehrende "
    "Erinnerungen werden ohne KI-Modell verschickt."
)

_OPEN = "status IN ('active','paused')"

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
    """Store, list, edit, pause and fire tasks for allowlisted chats."""

    def __init__(
        self,
        channel: Any,
        db_path: str | Path,
        *,
        run_prompt: Optional[Callable[[str], str]] = None,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        poll_seconds: float = POLL_SECONDS,
        coordination: Any = None,
        lease: Any = None,
    ) -> None:
        # coordination: openjarvis.coordination store for delivery records;
        # lease: LeaseGuard so only one instance polls. Both optional.
        self._coordination = coordination
        self._lease = lease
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
            columns = {
                r[1] for r in self._conn.execute("PRAGMA table_info(telegram_tasks)")
            }
            if "rule" not in columns:  # databases from before recurring tasks
                self._conn.execute("ALTER TABLE telegram_tasks ADD COLUMN rule TEXT")
            if "plain" not in columns:  # 1 = send text only, never run a model
                self._conn.execute(
                    "ALTER TABLE telegram_tasks ADD COLUMN plain INTEGER DEFAULT 0"
                )
            # At most once: a task that was running when the process died is
            # not executed again.
            self._conn.execute(
                "UPDATE telegram_tasks SET status='interrupted', finished_utc=? "
                "WHERE status='running'",
                (_utc(self._clock()),),
            )
            self._conn.commit()
        self.deadlines = DeadlineReminders(
            self._conn,
            self._lock,
            clock=self._clock,
            send=self._send,
            claim_global=self._claim_global,
            parse_when=parse_when,
            format_local=format_local,
        )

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
        command = m[1].lower() if m else ""
        if command not in _COMMANDS and command not in _DEADLINE_COMMANDS:
            return None
        chat_id = str(getattr(cm, "conversation_id", "") or "")
        if not self._allowed(chat_id):
            return "Aufgaben sind nur in freigegebenen Chats verfügbar."
        if command in _DEADLINE_COMMANDS:
            arg = (m[2] or "").strip()
            return self.deadlines.handle(chat_id, _DEADLINE_COMMANDS[command], arg)
        action, arg = _COMMANDS[m[1].lower()], (m[2] or "").strip()
        if action == "create":
            return self._create(chat_id, arg)
        if action == "recurring":
            return self._create_recurring(chat_id, arg)
        if action == "list":
            return self._list(chat_id)
        if action == "edit":
            return self._edit(chat_id, arg)
        if action in ("pause", "resume"):
            return self._set_paused(chat_id, arg, action == "pause")
        return self._cancel(chat_id, arg)

    @staticmethod
    def _valid_id(task_id: str) -> bool:
        return bool(re.fullmatch(r"[0-9a-f]{8}", task_id.lower()))

    def _get_open(self, chat_id: str, task_id: str) -> Optional[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(
                "SELECT id, text, due_utc, status, rule FROM telegram_tasks "
                f"WHERE id=? AND chat_id=? AND {_OPEN}",
                (task_id.lower(), chat_id),
            ).fetchone()

    def default_chat(self) -> Optional[str]:
        """The single allowlisted chat (``telegram:default``), else ``None``."""
        try:
            return self._channel.resolve_outbound_target("telegram:default")
        except Exception:
            return None

    def create_reminder(self, chat_id: str, arg: str) -> str:
        """Like ``/aufgabe`` but delivered as plain text, without a model."""
        return self._create(chat_id, arg, plain=True)

    def _create(self, chat_id: str, arg: str, plain: bool = False) -> str:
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
                    f"SELECT COUNT(*) FROM telegram_tasks WHERE chat_id=? AND {_OPEN}",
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
                    "(id, chat_id, text, due_utc, status, created_utc, plain) "
                    "VALUES (?, ?, ?, ?, 'active', ?, ?)",
                    (task_id, chat_id, text, _utc(due), _utc(now), int(plain)),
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
                "SELECT id, text, due_utc, status, rule FROM telegram_tasks "
                f"WHERE chat_id=? AND {_OPEN} ORDER BY due_utc",
                (chat_id,),
            ).fetchall()
        deadlines = self.deadlines.list_text(chat_id)
        if not rows:
            return deadlines or "Keine offenen Aufgaben."
        lines = []
        for r in rows:
            when = format_local(r["due_utc"])
            if r["rule"]:
                when = f"{describe_rule(r['rule'])}, nächste {when}"
            paused = " · ⏸ pausiert" if r["status"] == "paused" else ""
            lines.append(f"{r['id']} · {when}{paused} · {r['text'][:80]}")
        text = "Offene Aufgaben (Europe/Berlin):\n" + "\n".join(lines)
        return f"{text}\n\n{deadlines}" if deadlines else text

    def _create_recurring(self, chat_id: str, arg: str) -> str:
        if not arg:
            return RECURRING_USAGE
        now = self._clock()
        try:
            rule, text = parse_rule(arg)
            due = next_occurrence(rule, now)
        except ScheduleError as exc:
            return f"❌ {exc}\n\n{RECURRING_USAGE}"
        try:
            with self._lock:
                (open_count,) = self._conn.execute(
                    f"SELECT COUNT(*) FROM telegram_tasks WHERE chat_id=? AND {_OPEN}",
                    (chat_id,),
                ).fetchone()
                if open_count >= MAX_OPEN_TASKS_PER_CHAT:
                    return (
                        f"❌ Es sind bereits {MAX_OPEN_TASKS_PER_CHAT} Aufgaben "
                        "offen. Lösche zuerst eine."
                    )
                task_id = secrets.token_hex(4)
                self._conn.execute(
                    "INSERT INTO telegram_tasks "
                    "(id, chat_id, text, due_utc, status, created_utc, rule) "
                    "VALUES (?, ?, ?, ?, 'active', ?, ?)",
                    (task_id, chat_id, text, _utc(due), _utc(now), rule),
                )
                self._conn.commit()
                row = self._conn.execute(
                    "SELECT due_utc, rule FROM telegram_tasks "
                    "WHERE id=? AND chat_id=? AND status='active'",
                    (task_id, chat_id),
                ).fetchone()
        except Exception as exc:
            logger.warning("Telegram task could not be saved: %s", type(exc).__name__)
            return "❌ Die Erinnerung konnte nicht gespeichert werden."
        if row is None:
            return "❌ Die Erinnerung konnte nicht gespeichert werden."
        logger.info("Telegram recurring task %s scheduled", task_id)
        return (
            f"✅ Erinnerung {task_id} gespeichert: {describe_rule(row['rule'])} "
            f"(Europe/Berlin), nächste {format_local(row['due_utc'])}:\n{text}"
        )

    def _edit(self, chat_id: str, arg: str) -> str:
        task_id, _, spec = arg.partition(" ")
        if not self._valid_id(task_id) or not spec.strip():
            return "❌ Bitte so ändern: /bearbeiten <ID> <neue Zeit/Regel> <Text>"
        row = self._get_open(chat_id, task_id)
        if row is None:
            return f"❌ Keine offene Aufgabe {task_id} gefunden."
        now = self._clock()
        try:
            if row["rule"]:
                rule, text = parse_rule(spec)
                due = next_occurrence(rule, now)
            else:
                rule = None
                due, text = parse_when(spec, now)
        except ScheduleError as exc:
            usage = RECURRING_USAGE if row["rule"] else USAGE
            return f"❌ {exc}\n\n{usage}"
        with self._lock:
            cur = self._conn.execute(
                "UPDATE telegram_tasks SET text=?, due_utc=?, rule=? "
                f"WHERE id=? AND chat_id=? AND {_OPEN}",
                (text, _utc(due), rule, row["id"], chat_id),
            )
            self._conn.commit()
        if cur.rowcount != 1:
            return f"❌ Keine offene Aufgabe {task_id} gefunden."
        logger.info("Telegram task %s edited", row["id"])
        when = format_local(_utc(due))
        if rule:
            when = f"{describe_rule(rule)}, nächste {when}"
        paused = " (pausiert)" if row["status"] == "paused" else ""
        return f"✏️ Aufgabe {row['id']} geändert{paused}: {when}\n{text}"

    def _set_paused(self, chat_id: str, task_id: str, pause: bool) -> str:
        if not self._valid_id(task_id):
            verb = "pausieren" if pause else "fortsetzen"
            return f"❌ Bitte die 8-stellige Aufgaben-ID angeben: /{verb} <ID>"
        row = self._get_open(chat_id, task_id)
        if row is None:
            return f"❌ Keine offene Aufgabe {task_id} gefunden."
        now = self._clock()
        if pause:
            sql, params = (
                "UPDATE telegram_tasks SET status='paused' "
                "WHERE id=? AND chat_id=? AND status='active'",
                (row["id"], chat_id),
            )
        else:
            if row["rule"]:
                due = next_occurrence(row["rule"], now)
            else:
                due = datetime.fromisoformat(row["due_utc"])
                if due <= now:
                    return (
                        f"❌ Der Zeitpunkt von {row['id']} ist vorbei. "
                        "Ändere ihn mit /bearbeiten."
                    )
            sql, params = (
                "UPDATE telegram_tasks SET status='active', due_utc=? "
                "WHERE id=? AND chat_id=? AND status='paused'",
                (_utc(due), row["id"], chat_id),
            )
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
        if cur.rowcount != 1:
            state = "aktiv" if pause else "nicht pausiert"
            return f"ℹ️ Aufgabe {row['id']} ist bereits {state}."
        logger.info("Telegram task %s %s", row["id"], "paused" if pause else "resumed")
        if pause:
            return f"⏸ Aufgabe {row['id']} pausiert."
        return f"▶️ Aufgabe {row['id']} fortgesetzt, nächste {format_local(_utc(due))}."

    def _cancel(self, chat_id: str, task_id: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{8}", task_id.lower()):
            return "❌ Bitte die 8-stellige Aufgaben-ID angeben: /abbrechen <ID>"
        with self._lock:
            cur = self._conn.execute(
                "UPDATE telegram_tasks SET status='cancelled', finished_utc=? "
                f"WHERE id=? AND chat_id=? AND {_OPEN}",
                (_utc(self._clock()), task_id.lower(), chat_id),
            )
            self._conn.commit()
        if cur.rowcount != 1:
            if self.deadlines.cancel(chat_id, task_id):
                logger.info("Telegram deadline %s cancelled", task_id.lower())
                return f"🗑️ Frist {task_id.lower()} gelöscht."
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

    def _claim_global(self, task_id: str, due_utc: str) -> Optional[bool]:
        """Cross-instance claim of one occurrence (True/False/None=unknown)."""
        if self._coordination is None:
            return True
        holder = getattr(self._lease, "holder", "telegram-tasks")
        return self._coordination.claim_delivery(
            f"telegram:{task_id}:{due_utc}", holder
        )

    def run_due(self) -> int:
        """Execute every due task once; return how many were claimed."""
        if self._lease is not None and not self._lease.held():
            return 0  # another instance runs the tasks
        now = self._clock()
        with self._lock:
            due = self._conn.execute(
                "SELECT id, chat_id, text, due_utc, rule, plain FROM telegram_tasks "
                "WHERE status='active' AND due_utc <= ? ORDER BY due_utc",
                (_utc(now),),
            ).fetchall()
        claimed = 0
        for row in due:
            if row["rule"]:
                claimed += self._fire_recurring(row, now)
                continue
            if not self._claim(row["id"]):
                continue  # already taken: never run twice
            task_id, chat_id = row["id"], row["chat_id"]
            global_claim = self._claim_global(task_id, row["due_utc"])
            if global_claim is None:  # store unreachable: retry next poll
                with self._lock:
                    self._conn.execute(
                        "UPDATE telegram_tasks SET status='active' "
                        "WHERE id=? AND status='running'",
                        (task_id,),
                    )
                    self._conn.commit()
                continue
            if global_claim is False:  # delivered by another instance
                self._finish(task_id, "done_elsewhere")
                logger.info("Telegram task %s already handled elsewhere", task_id)
                continue
            claimed += 1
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
            if self._run_prompt is not None and not row["plain"]:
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
        claimed += self.deadlines.run_due(now)
        return claimed

    def _fire_recurring(self, row: sqlite3.Row, now: datetime) -> int:
        """Send one occurrence of a recurring reminder (no model call).

        The next occurrence is stored *before* sending, with a conditional
        update on the old due time, so each occurrence is claimed by exactly
        one poller. If delivery then fails, that occurrence is lost rather
        than sent twice.
        """
        task_id, chat_id = row["id"], row["chat_id"]
        try:
            nxt = next_occurrence(row["rule"], now)
        except ScheduleError:
            logger.warning("Telegram task %s has an invalid rule", task_id)
            return 0
        with self._lock:
            cur = self._conn.execute(
                "UPDATE telegram_tasks SET due_utc=? "
                "WHERE id=? AND status='active' AND due_utc=?",
                (_utc(nxt), task_id, row["due_utc"]),
            )
            self._conn.commit()
        if cur.rowcount != 1:
            return 0  # another poller took this occurrence
        global_claim = self._claim_global(task_id, row["due_utc"])
        if global_claim is None:  # store unreachable: put the occurrence back
            with self._lock:
                self._conn.execute(
                    "UPDATE telegram_tasks SET due_utc=? WHERE id=? AND due_utc=?",
                    (row["due_utc"], task_id, _utc(nxt)),
                )
                self._conn.commit()
            return 0
        if global_claim is False:
            logger.info("Telegram recurring task %s already handled elsewhere", task_id)
            return 0
        if now - datetime.fromisoformat(row["due_utc"]) > LATE_GRACE:
            self._send(
                chat_id,
                f"⚠️ Erinnerung {task_id} für {format_local(row['due_utc'])} wurde "
                "verpasst (Server war nicht erreichbar):\n"
                f"{row['text']}\nNächste: {format_local(_utc(nxt))}",
            )
            logger.warning("Telegram recurring task %s missed", task_id)
            return 1
        ok = self._send(chat_id, f"🔔 Erinnerung {task_id}:\n{row['text']}")
        logger.info(
            "Telegram recurring task %s %s", task_id, "sent" if ok else "failed"
        )
        return 1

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
        if self._lease is not None:
            self._lease.release()
