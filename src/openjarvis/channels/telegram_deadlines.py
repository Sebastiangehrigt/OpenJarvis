"""Proactive deadline reminders for Telegram (no model calls).

Chat commands (allowlisted chats only, handled before the agent):

* ``/frist <wann> [!niedrig|!normal|!hoch|!dringend] <text>``: a deadline or
  appointment (aliases ``/termin``, ``/deadline``). Jarvis announces it on
  its own: an early reminder and a second one shortly before, as long as it
  is still open.
* ``/erledigt <id>``: mark as done; no further reminders (alias ``/done``).
* ``/fristen``: list open deadlines.
* ``/ruhezeit 22:00-07:00`` | ``/ruhezeit aus`` | ``/ruhezeit``: quiet hours.
  Reminders falling into them move to the end of the quiet time, or to just
  before it when the deadline would otherwise pass. ``!dringend`` ignores
  quiet hours.
* ``/name Sebastian``: how Jarvis addresses you (also ``OPENJARVIS_USER_NAME``).

Lead times per priority (early, second): niedrig 1 d / 30 min, normal
1 d / 1 h, hoch 2 d / 2 h, dringend 3 d / 2 h. Times are Europe/Berlin.

Each reminder stage is claimed with a conditional update (and, when
configured, a cross-instance delivery record) *before* it is sent, so it is
sent at most once. Logs carry IDs only.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import sqlite3
import threading
from datetime import datetime, time, timedelta, timezone
from typing import Callable, Optional

from openjarvis.channels.telegram_recurrence import (
    MAX_TEXT_CHARS,
    TIMEZONE,
    ScheduleError,
)

logger = logging.getLogger(__name__)

PRIORITIES = {
    "niedrig": (timedelta(days=1), timedelta(minutes=30)),
    "normal": (timedelta(days=1), timedelta(hours=1)),
    "hoch": (timedelta(days=2), timedelta(hours=2)),
    "dringend": (timedelta(days=3), timedelta(hours=2)),
}
PRIORITY_ICON = {"niedrig": "🔹", "normal": "🔔", "hoch": "❗", "dringend": "🚨"}
MAX_OPEN_DEADLINES = 30
KEEP_AFTER_DEADLINE = timedelta(days=1)

_SCHEMA = """\
CREATE TABLE IF NOT EXISTS telegram_deadlines (
    id           TEXT PRIMARY KEY,
    chat_id      TEXT NOT NULL,
    text         TEXT NOT NULL,
    deadline_utc TEXT NOT NULL,
    priority     TEXT NOT NULL,
    stage        TEXT NOT NULL,
    next_utc     TEXT,
    status       TEXT NOT NULL DEFAULT 'open',
    created_utc  TEXT NOT NULL,
    finished_utc TEXT
);
CREATE TABLE IF NOT EXISTS telegram_settings (
    chat_id TEXT NOT NULL,
    key     TEXT NOT NULL,
    value   TEXT NOT NULL,
    PRIMARY KEY (chat_id, key)
);
"""

COMMANDS = {
    "frist": "create",
    "termin": "create",
    "deadline": "create",
    "erledigt": "done",
    "done": "done",
    "fristen": "list",
    "termine": "list",
    "ruhezeit": "quiet",
    "name": "name",
}

USAGE = (
    "So legst du eine Frist oder einen Termin an:\n"
    "/frist morgen 14:00 Steuererklärung abgeben\n"
    "/frist 24.12. 18:00 !hoch Geschenke abholen\n"
    "Prioritäten: !niedrig, !normal (Standard), !hoch, !dringend\n"
    "Erledigt: /erledigt <ID> · Anzeigen: /fristen · Ruhezeit: /ruhezeit 22:00-07:00"
)

_RE_PRIO = re.compile(r"(?:^|\s)!(niedrig|normal|hoch|dringend)\b", re.I)
_RE_QUIET = re.compile(r"^(\d{1,2})[:.](\d{2})\s*-\s*(\d{1,2})[:.](\d{2})$")


def _utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse_hm(h: str, m: str) -> time:
    if int(h) > 23 or int(m) > 59:
        raise ScheduleError("Ungültige Uhrzeit.")
    return time(int(h), int(m))


def _in_quiet(local: datetime, start: time, end: time) -> bool:
    t = local.time()
    return start <= t < end if start < end else (t >= start or t < end)


def _at(local_day: datetime, t: time) -> datetime:
    return local_day.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)


def shift_for_quiet(
    when: datetime,
    deadline: datetime,
    now: datetime,
    quiet: Optional[tuple[time, time]],
) -> datetime:
    """Move *when* out of the quiet hours (all datetimes timezone-aware)."""
    if quiet is None:
        return when
    start, end = quiet
    local = when.astimezone(TIMEZONE)
    if not _in_quiet(local, start, end):
        return when
    after = _at(local, end)
    if after <= local:
        after = _at(local + timedelta(days=1), end)
    if after <= deadline:
        return after.astimezone(timezone.utc)
    before = _at(local, start)
    if before > local:
        before = _at(local - timedelta(days=1), start)
    before -= timedelta(minutes=1)
    if before > now:
        return before.astimezone(timezone.utc)
    return after.astimezone(timezone.utc)  # no quiet-free slot before the deadline


def _relative(deadline: datetime, now: datetime) -> str:
    delta = deadline - now
    if delta <= timedelta(0):
        return "ist jetzt fällig" if delta > -timedelta(minutes=5) else "ist überfällig"
    minutes = int(delta.total_seconds() // 60)
    if minutes < 90:
        return f"ist in {max(minutes, 1)} Minuten fällig"
    hours = round(minutes / 60)
    if hours < 36:
        return f"ist in {hours} Stunden fällig"
    return f"ist in {round(hours / 24)} Tagen fällig"


class DeadlineReminders:
    """Deadline commands and the reminder loop, sharing the task database."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        lock: threading.Lock,
        *,
        clock: Callable[[], datetime],
        send: Callable[[str, str], bool],
        claim_global: Callable[[str, str], Optional[bool]],
        parse_when: Callable[[str, datetime], tuple[datetime, str]],
        format_local: Callable[[str], str],
    ) -> None:
        self._conn, self._lock = conn, lock
        self._clock, self._send = clock, send
        self._claim_global = claim_global
        self._parse_when, self._format = parse_when, format_local
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    # -- settings ------------------------------------------------------------

    def _setting(self, chat_id: str, key: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM telegram_settings WHERE chat_id=? AND key=?",
                (chat_id, key),
            ).fetchone()
        return row[0] if row else None

    def _set_setting(self, chat_id: str, key: str, value: Optional[str]) -> None:
        with self._lock:
            if value is None:
                self._conn.execute(
                    "DELETE FROM telegram_settings WHERE chat_id=? AND key=?",
                    (chat_id, key),
                )
            else:
                self._conn.execute(
                    "INSERT INTO telegram_settings (chat_id, key, value) "
                    "VALUES (?, ?, ?) ON CONFLICT(chat_id, key) "
                    "DO UPDATE SET value=excluded.value",
                    (chat_id, key, value),
                )
            self._conn.commit()

    def quiet_hours(self, chat_id: str) -> Optional[tuple[time, time]]:
        raw = self._setting(chat_id, "quiet")
        if not raw:
            return None
        a, b = raw.split("-")
        return time.fromisoformat(a), time.fromisoformat(b)

    def name(self, chat_id: str) -> str:
        return (
            self._setting(chat_id, "name")
            or os.environ.get("OPENJARVIS_USER_NAME", "").strip()
        )[:40]

    # -- commands ------------------------------------------------------------

    def handle(self, chat_id: str, action: str, arg: str) -> str:
        if action == "create":
            return self._create(chat_id, arg)
        if action == "done":
            return self._done(chat_id, arg)
        if action == "list":
            return self.list_text(chat_id) or "Keine offenen Fristen."
        if action == "quiet":
            return self._quiet(chat_id, arg)
        return self._name(chat_id, arg)

    def _schedule(
        self, deadline: datetime, priority: str, now: datetime, chat_id: str
    ) -> tuple[str, datetime]:
        early_lead, final_lead = PRIORITIES[priority]
        quiet = None if priority == "dringend" else self.quiet_hours(chat_id)
        early = deadline - early_lead
        final = deadline - final_lead
        if final <= now:
            final = deadline
        if early > now and early < final:
            return "early", shift_for_quiet(early, deadline, now, quiet)
        return "final", shift_for_quiet(final, deadline, now, quiet)

    def _create(self, chat_id: str, arg: str) -> str:
        if not arg:
            return USAGE
        prio_match = _RE_PRIO.search(arg)
        priority = prio_match[1].lower() if prio_match else "normal"
        spec = _RE_PRIO.sub(" ", arg).strip()
        now = self._clock()
        try:
            deadline, text = self._parse_when(spec, now)
        except ScheduleError as exc:
            return f"❌ {exc}\n\n{USAGE}"
        if len(text) > MAX_TEXT_CHARS:
            return f"❌ Der Text ist länger als {MAX_TEXT_CHARS} Zeichen."
        stage, nxt = self._schedule(deadline, priority, now, chat_id)
        try:
            with self._lock:
                (count,) = self._conn.execute(
                    "SELECT COUNT(*) FROM telegram_deadlines "
                    "WHERE chat_id=? AND status='open'",
                    (chat_id,),
                ).fetchone()
                if count >= MAX_OPEN_DEADLINES:
                    return f"❌ Es sind bereits {MAX_OPEN_DEADLINES} Fristen offen."
                deadline_id = secrets.token_hex(4)
                self._conn.execute(
                    "INSERT INTO telegram_deadlines (id, chat_id, text, deadline_utc, "
                    "priority, stage, next_utc, status, created_utc) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?)",
                    (
                        deadline_id,
                        chat_id,
                        text,
                        _utc(deadline),
                        priority,
                        stage,
                        _utc(nxt),
                        _utc(now),
                    ),
                )
                self._conn.commit()
                row = self._conn.execute(
                    "SELECT next_utc FROM telegram_deadlines "
                    "WHERE id=? AND status='open'",
                    (deadline_id,),
                ).fetchone()
        except Exception as exc:
            logger.warning(
                "Telegram deadline could not be saved: %s", type(exc).__name__
            )
            return "❌ Die Frist konnte nicht gespeichert werden."
        if row is None:
            return "❌ Die Frist konnte nicht gespeichert werden."
        logger.info("Telegram deadline %s scheduled", deadline_id)
        first = "Vorab-Erinnerung" if stage == "early" else "Erinnerung"
        return (
            f"✅ Frist {deadline_id} gespeichert ({priority}): "
            f"{self._format(_utc(deadline))} (Europe/Berlin)\n{text}\n"
            f"{first}: {self._format(row['next_utc'])}. "
            f"Erledigt? /erledigt {deadline_id}"
        )

    def _done(self, chat_id: str, deadline_id: str) -> str:
        deadline_id = deadline_id.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{8}", deadline_id):
            return "❌ Bitte die 8-stellige ID angeben: /erledigt <ID>"
        with self._lock:
            cur = self._conn.execute(
                "UPDATE telegram_deadlines SET status='done', next_utc=NULL, "
                "finished_utc=? WHERE id=? AND chat_id=? AND status='open'",
                (_utc(self._clock()), deadline_id, chat_id),
            )
            self._conn.commit()
        if cur.rowcount != 1:
            return f"❌ Keine offene Frist {deadline_id} gefunden."
        logger.info("Telegram deadline %s done", deadline_id)
        name = self.name(chat_id)
        praise = f"Super, {name}! " if name else ""
        return f"👍 {praise}Frist {deadline_id} ist erledigt."

    def cancel(self, chat_id: str, deadline_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE telegram_deadlines SET status='cancelled', next_utc=NULL, "
                "finished_utc=? WHERE id=? AND chat_id=? AND status='open'",
                (_utc(self._clock()), deadline_id.lower(), chat_id),
            )
            self._conn.commit()
        return cur.rowcount == 1

    def list_text(self, chat_id: str) -> str:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, text, deadline_utc, priority FROM telegram_deadlines "
                "WHERE chat_id=? AND status='open' ORDER BY deadline_utc",
                (chat_id,),
            ).fetchall()
        if not rows:
            return ""
        lines = [
            f"{r['id']} · {self._format(r['deadline_utc'])} · {r['priority']} · "
            f"{r['text'][:80]}"
            for r in rows
        ]
        return "Offene Fristen (Europe/Berlin):\n" + "\n".join(lines)

    def _quiet(self, chat_id: str, arg: str) -> str:
        arg = arg.strip().lower()
        if arg in ("aus", "off", "keine"):
            self._set_setting(chat_id, "quiet", None)
            return "🔔 Ruhezeit ausgeschaltet."
        if not arg:
            quiet = self.quiet_hours(chat_id)
            if quiet is None:
                return "Keine Ruhezeit eingestellt. Beispiel: /ruhezeit 22:00-07:00"
            return f"🌙 Ruhezeit: {quiet[0]:%H:%M}–{quiet[1]:%H:%M} (Europe/Berlin)"
        m = _RE_QUIET.match(arg)
        try:
            if not m:
                raise ScheduleError("Format: /ruhezeit 22:00-07:00")
            start, end = _parse_hm(m[1], m[2]), _parse_hm(m[3], m[4])
            if start == end:
                raise ScheduleError("Beginn und Ende dürfen nicht gleich sein.")
        except ScheduleError as exc:
            return f"❌ {exc}"
        self._set_setting(chat_id, "quiet", f"{start:%H:%M}-{end:%H:%M}")
        return (
            f"🌙 Ruhezeit {start:%H:%M}–{end:%H:%M} gespeichert. Gilt für neu "
            "geplante Erinnerungen; !dringend kommt trotzdem."
        )

    def _name(self, chat_id: str, arg: str) -> str:
        name = re.sub(r"[^\w .'-]", "", arg, flags=re.U).strip()[:40]
        if not name:
            current = self.name(chat_id)
            return (
                f"Ich nenne dich {current}." if current else "Beispiel: /name Sebastian"
            )
        self._set_setting(chat_id, "name", name)
        return f"Alles klar, {name}!"

    # -- reminders -----------------------------------------------------------

    def run_due(self, now: datetime) -> int:
        with self._lock:
            self._conn.execute(
                "UPDATE telegram_deadlines SET status='expired', next_utc=NULL "
                "WHERE status='open' AND deadline_utc < ?",
                (_utc(now - KEEP_AFTER_DEADLINE),),
            )
            self._conn.commit()
            due = self._conn.execute(
                "SELECT * FROM telegram_deadlines WHERE status='open' "
                "AND next_utc IS NOT NULL AND next_utc <= ? ORDER BY next_utc",
                (_utc(now),),
            ).fetchall()
        sent = 0
        for row in due:
            sent += self._fire(row, now)
        return sent

    def _fire(self, row: sqlite3.Row, now: datetime) -> int:
        deadline = datetime.fromisoformat(row["deadline_utc"])
        if row["stage"] == "early":
            new_stage, final_lead = "final", PRIORITIES[row["priority"]][1]
            final = max(deadline - final_lead, now + timedelta(minutes=1))
            quiet = (
                None
                if row["priority"] == "dringend"
                else self.quiet_hours(row["chat_id"])
            )
            nxt: Optional[str] = _utc(shift_for_quiet(final, deadline, now, quiet))
        else:
            new_stage, nxt = "sent", None
        # Claim this stage before sending: a concurrent poller (or a second
        # instance on the same database) finds next_utc changed and skips it.
        with self._lock:
            cur = self._conn.execute(
                "UPDATE telegram_deadlines SET stage=?, next_utc=? "
                "WHERE id=? AND status='open' AND stage=? AND next_utc=?",
                (new_stage, nxt, row["id"], row["stage"], row["next_utc"]),
            )
            self._conn.commit()
        if cur.rowcount != 1:
            return 0
        claim = self._claim_global(
            f"deadline:{row['id']}:{row['stage']}", row["next_utc"]
        )
        if claim is None:  # shared store unreachable: undo, retry next poll
            with self._lock:
                self._conn.execute(
                    "UPDATE telegram_deadlines SET stage=?, next_utc=? "
                    "WHERE id=? AND status='open' AND stage=?",
                    (row["stage"], row["next_utc"], row["id"], new_stage),
                )
                self._conn.commit()
            return 0
        if claim is False:
            return 0
        name = self.name(row["chat_id"])
        icon = PRIORITY_ICON.get(row["priority"], "🔔")
        lead = f"{name}, " if name else ""
        kind = "Vorab-Erinnerung" if row["stage"] == "early" else "Erinnerung"
        message = (
            f"{icon} {lead}{kind}: „{row['text']}“ {_relative(deadline, now)} "
            f"({self._format(row['deadline_utc'])}, Priorität {row['priority']}).\n"
            f"Erledigt? /erledigt {row['id']}"
        )
        ok = self._send(row["chat_id"], message)
        logger.info(
            "Telegram deadline %s %s reminder %s",
            row["id"],
            row["stage"],
            "sent" if ok else "failed",
        )
        return 1
