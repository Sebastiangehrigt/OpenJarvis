"""Recurrence rules for Telegram reminders (Europe/Berlin, DST-aware).

Rule syntax (German, case-insensitive), followed by the reminder text:

* ``täglich 07:30``
* ``werktags 07:30`` / ``wochenende 09:00``
* ``wöchentlich mo,mi,fr 18:00`` (also ``montags 18:00``, ``mo-fr 18:00``)
* ``monatlich 1 09:00`` / ``monatlich 31 09:00`` (short months: last day)

Rules are stored as compact strings: ``daily|07:30``,
``weekly|0,2,4|18:00``, ``monthly|31|09:00``. Times are wall-clock times in
Europe/Berlin; occurrences are converted to UTC one at a time, so summer and
winter time are both honoured. A wall-clock time that does not exist on the
spring-forward day (02:00-02:59) fires one hour later; on the fall-back day
an ambiguous time fires once (first occurrence).
"""

from __future__ import annotations

import calendar
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TIMEZONE = ZoneInfo("Europe/Berlin")
MAX_TEXT_CHARS = 1000


class ScheduleError(ValueError):
    """User-facing parse/validation error (message is German, no secrets)."""


_DAYS = ["mo", "di", "mi", "do", "fr", "sa", "so"]
_DAY_ALIASES = {
    "montag": 0, "montags": 0, "dienstag": 1, "dienstags": 1,
    "mittwoch": 2, "mittwochs": 2, "donnerstag": 3, "donnerstags": 3,
    "freitag": 4, "freitags": 4, "samstag": 5, "samstags": 5,
    "sonntag": 6, "sonntags": 6,
}  # fmt: skip
_DAY_NAMES = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]

_TIME = r"(?:um\s+)?(?P<h>\d{1,2})[:.](?P<m>\d{2})(?:\s*uhr)?"
_RE_DAILY = re.compile(
    r"^(?:täglich|taeglich)\s+" + _TIME + r"\s*(?P<rest>.*)$", re.I | re.S
)
_RE_PRESET = re.compile(
    r"^(?P<preset>werktags|wochenende|am\s+wochenende)\s+"
    + _TIME
    + r"\s*(?P<rest>.*)$",
    re.I | re.S,
)
_RE_WEEKLY = re.compile(
    r"^(?:(?:wöchentlich|woechentlich)\s+)?(?P<days>[a-zäöü,\-\s]+?)\s+"
    + _TIME
    + r"\s*(?P<rest>.*)$",
    re.I | re.S,
)
_RE_MONTHLY = re.compile(
    r"^monatlich\s+(?:am\s+)?(?P<d>\d{1,2})\.?\s+" + _TIME + r"\s*(?P<rest>.*)$",
    re.I | re.S,
)


def _hhmm(h: str, m: str) -> str:
    hour, minute = int(h), int(m)
    if hour > 23 or minute > 59:
        raise ScheduleError("Ungültige Uhrzeit.")
    return f"{hour:02d}:{minute:02d}"


def _day_index(token: str) -> int:
    token = token.strip().lower().rstrip(".")
    if token in _DAY_ALIASES:
        return _DAY_ALIASES[token]
    if token in _DAYS:
        return _DAYS.index(token)
    raise ScheduleError(f"Unbekannter Wochentag: {token}")


def _parse_days(spec: str) -> list[int]:
    days: set[int] = set()
    for part in re.split(r"[,\s]+", spec.strip()):
        if not part:
            continue
        if "-" in part:
            start, _, end = part.partition("-")
            a, b = _day_index(start), _day_index(end)
            days.update(range(a, b + 1) if a <= b else [*range(a, 7), *range(0, b + 1)])
        else:
            days.add(_day_index(part))
    if not days:
        raise ScheduleError("Es fehlen die Wochentage.")
    return sorted(days)


def _text(rest: str) -> str:
    text = rest.strip()
    if not text:
        raise ScheduleError("Es fehlt der Erinnerungstext.")
    if len(text) > MAX_TEXT_CHARS:
        raise ScheduleError(f"Der Text ist länger als {MAX_TEXT_CHARS} Zeichen.")
    return text


def parse_rule(spec: str) -> tuple[str, str]:
    """Parse ``<regel> <uhrzeit> <text>``; return (stored rule, text)."""
    spec = spec.strip()
    if m := _RE_DAILY.match(spec):
        return f"daily|{_hhmm(m['h'], m['m'])}", _text(m["rest"])
    if m := _RE_MONTHLY.match(spec):
        day = int(m["d"])
        if not 1 <= day <= 31:
            raise ScheduleError("Der Monatstag muss zwischen 1 und 31 liegen.")
        return f"monthly|{day}|{_hhmm(m['h'], m['m'])}", _text(m["rest"])
    if m := _RE_PRESET.match(spec):
        days = "0,1,2,3,4" if m["preset"].lower() == "werktags" else "5,6"
        return f"weekly|{days}|{_hhmm(m['h'], m['m'])}", _text(m["rest"])
    if m := _RE_WEEKLY.match(spec):
        days = ",".join(str(d) for d in _parse_days(m["days"]))
        return f"weekly|{days}|{_hhmm(m['h'], m['m'])}", _text(m["rest"])
    raise ScheduleError("Regel nicht erkannt.")


def describe_rule(rule: str) -> str:
    parts = rule.split("|")
    if parts[0] == "daily":
        return f"täglich {parts[1]}"
    if parts[0] == "weekly":
        days = [int(d) for d in parts[1].split(",")]
        if days == [0, 1, 2, 3, 4]:
            label = "werktags"
        elif days == [5, 6]:
            label = "am Wochenende"
        elif len(days) == 7:
            label = "täglich"
        else:
            label = ",".join(_DAY_NAMES[d] for d in days)
        return f"{label} {parts[2]}"
    return f"monatlich am {parts[1]}. {parts[2]}"


def _at(day: datetime, hhmm: str) -> datetime:
    """Wall-clock ``hhmm`` on *day* (Berlin) as an aware datetime in UTC."""
    hour, minute = (int(x) for x in hhmm.split(":"))
    naive = datetime(day.year, day.month, day.day, hour, minute)
    return naive.replace(tzinfo=TIMEZONE).astimezone(timezone.utc)


def next_occurrence(rule: str, after: datetime) -> datetime:
    """First occurrence strictly after *after* (aware), returned in UTC."""
    parts = rule.split("|")
    kind = parts[0]
    start = after.astimezone(TIMEZONE)
    if kind in ("daily", "weekly"):
        hhmm = parts[-1]
        days = {int(d) for d in parts[1].split(",")} if kind == "weekly" else None
        for offset in range(0, 15):
            day = start + timedelta(days=offset)
            if days is not None and day.weekday() not in days:
                continue
            candidate = _at(day, hhmm)
            if candidate > after:
                return candidate
    elif kind == "monthly":
        want, hhmm = int(parts[1]), parts[2]
        year, month = start.year, start.month
        for _ in range(0, 14):
            last = calendar.monthrange(year, month)[1]
            candidate = _at(datetime(year, month, min(want, last)), hhmm)
            if candidate > after:
                return candidate
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    raise ScheduleError("Ungültige Regel.")
