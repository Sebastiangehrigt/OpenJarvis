"""Opt-in, bounded personal agents; no model, tool, network or disk access."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, Final, TypeVar

logger = logging.getLogger(__name__)

_Result = TypeVar("_Result")

MAX_AGENTS: Final = 6
MAX_DEPTH: Final = 2
MAX_INPUT: Final = 1500
MAX_ITEMS: Final = 8
MAX_ITEM: Final = 120

# Only these parent/child combinations are permitted. Roles are executable
# templates in this module, never code or permissions supplied by a chat.
_CHILDREN = {
    "Koordinator": frozenset({"Aufgaben", "Budget", "Content"}),
    "Aufgaben": frozenset({"Sortierung", "Prüfung"}),
    "Budget": frozenset({"Rechner", "Prüfung"}),
    "Content": frozenset({"Redaktion", "Prüfung"}),
}
_HELP = (
    "JARVIS Team — lokal und ohne KI-API\n"
    "/team plan !hoch Rechnung zahlen; Einkauf; !niedrig Ideen sammeln\n"
    "/team budget 2500; 800; 120,50 (Einnahmen; einzelne Ausgaben)\n"
    "/team content Thema des Videos\n"
    "/team status\n"
    "Für zeitgesteuerte Erinnerungen: /aufgabe oder /wiederkehrend.\n"
    "Die Team-Ergebnisse sind Pläne/Entwürfe, keine extern ausgeführten Aktionen."
)
_COMMAND = re.compile(r"^/team(?:@[A-Za-z0-9_]+)?(?=\s|$)", re.IGNORECASE)
_MONEY = re.compile(r"[0-9]{1,9}(?:[.,][0-9]{1,2})?")


class TeamInputError(ValueError):
    """Invalid or unsupported input; the message may be shown in chat."""


@dataclass(frozen=True)
class Worker:
    id: int
    role: str
    parent: int | None
    depth: int


@dataclass
class AgentRun:
    """One bounded run, with actual parent-child instances and a trace."""

    workers: list[Worker] = field(
        default_factory=lambda: [Worker(1, "Koordinator", None, 0)]
    )

    def spawn(self, parent: Worker, role: str) -> Worker:
        if parent not in self.workers or role not in _CHILDREN.get(
            parent.role, frozenset()
        ):
            raise RuntimeError("Delegation not permitted")
        if parent.depth >= MAX_DEPTH or len(self.workers) >= MAX_AGENTS:
            raise RuntimeError("Agent limit reached")
        if any(w.parent == parent.id and w.role == role for w in self.workers):
            raise RuntimeError("Duplicate delegation")
        worker = Worker(len(self.workers) + 1, role, parent.id, parent.depth + 1)
        self.workers.append(worker)
        return worker

    def delegate(
        self,
        parent: Worker,
        role: str,
        execute: Callable[..., _Result],
        *args: Any,
    ) -> _Result:
        """Create a worker and dispatch a trusted implementation in its context."""
        child = self.spawn(parent, role)
        return execute(self, child, *args)

    def trace(self) -> str:
        names = {w.id: w.role for w in self.workers}
        edges = [
            f"{names[w.parent]} → {w.role}"
            for w in self.workers
            if w.parent is not None
        ]
        return f"Agenten ({len(self.workers)}): " + "; ".join(edges)


def is_team_command(text: str) -> bool:
    return bool(_COMMAND.match(text.lstrip()))


def spoken_team_command(text: str) -> str | None:
    """Recognize explicitly addressed team requests without a model.

    Deliberately narrow grammar: unknown team subcommands are consumed and
    answered locally, not interpreted as general assistant requests.
    """
    t = text.strip()
    if is_team_command(t):
        return t
    t = re.sub(r"^(?:(?:hey|hallo)\s+)?jarvis\b[,:]?\s*", "", t, flags=re.I)
    match = re.match(r"^team\b[,:]?\s*(.*)$", t, flags=re.I | re.S)
    if not match:
        return None
    parts = match[1].strip().rstrip(".!?").split(maxsplit=1)
    if not parts:
        return "/team"
    command = {
        "aufgaben": "plan",
        "planung": "plan",
        "video": "content",
        "finanzen": "budget",
    }.get(parts[0].lower(), parts[0].lower())
    payload = parts[1] if len(parts) == 2 else ""
    if command == "plan":
        payload = re.sub(
            r"\s*[,;]?\s*\b(?:dann|semikolon)\b\s*",
            ";",
            payload,
            flags=re.I,
        )
        payload = ";".join(
            re.sub(r"^wichtig\s+", "!hoch ", item.strip(), flags=re.I)
            for item in payload.split(";")
        )
    elif command == "budget":
        payload = re.sub(r"\s+euro\b", "", payload, flags=re.I)
        payload = re.sub(
            r"\s+(?:ausgaben|und|semikolon)\s+", ";", payload, flags=re.I
        )
    return f"/team {command} {payload}".rstrip()


def _items(payload: str) -> list[str]:
    parts = [part.strip() for part in payload.split(";")]
    if not 1 <= len(parts) <= MAX_ITEMS or any(
        not part or len(part) > MAX_ITEM or "\n" in part for part in parts
    ):
        raise TeamInputError(
            f"Bitte 1–{MAX_ITEMS} kurze Einträge, getrennt durch Semikolon, angeben."
        )
    return parts


def _sort_tasks(
    run: AgentRun, worker: Worker, ranked: list[tuple[int, str]]
) -> list[tuple[int, str]]:
    return sorted(ranked, key=lambda pair: pair[0])


def _review_plan(
    run: AgentRun,
    worker: Worker,
    ranked: list[tuple[int, str]],
    ordered: list[tuple[int, str]],
) -> None:
    if sorted(ordered) != sorted(ranked) or any(
        a[0] > b[0] for a, b in zip(ordered, ordered[1:])
    ):
        raise RuntimeError("Plan verification failed")


def _plan(run: AgentRun, worker: Worker, payload: str) -> str:
    items = _items(payload)
    ranked = []
    for item in items:
        priority = 1
        for tag, rank in (("!hoch ", 0), ("!niedrig ", 2)):
            if item.lower().startswith(tag):
                priority = rank
                item = item[len(tag):].strip()
                break
        if not item or item.lower() in {"!hoch", "!niedrig"}:
            raise TeamInputError("Nach der Priorität muss eine Aufgabe stehen.")
        ranked.append((priority, item))

    ordered = run.delegate(worker, "Sortierung", _sort_tasks, ranked)
    run.delegate(worker, "Prüfung", _review_plan, ranked, ordered)
    labels = ("Hoch", "Normal", "Niedrig")
    lines = [
        f"{i}. [{labels[priority]}] {title}"
        for i, (priority, title) in enumerate(ordered, 1)
    ]
    return "Deine Aufgaben in Reihenfolge:\n" + "\n".join(lines)


def _amount(value: str) -> int:
    if not _MONEY.fullmatch(value):
        raise TeamInputError(
            "Nur positive Eurobeträge oder 0, ohne Tausendertrennzeichen "
            "oder Währungssymbol, z. B. 120,50."
        )
    return int(Decimal(value.replace(",", ".")) * 100)


def _euro(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    whole, rest = divmod(abs(cents), 100)
    return f"{sign}{whole},{rest:02d} €"


def _calculate(
    run: AgentRun, worker: Worker, income: int, expenses: list[int]
) -> tuple[int, int]:
    total = sum(expenses)
    return total, income - total


def _review_budget(
    run: AgentRun,
    worker: Worker,
    income: int,
    expenses: list[int],
    total: int,
    balance: int,
) -> None:
    # Independent sequential subtraction with integer cents.
    remaining = income
    for expense in expenses:
        remaining -= expense
    if remaining != balance or income != total + balance:
        raise RuntimeError("Budget verification failed")


def _budget(run: AgentRun, worker: Worker, payload: str) -> str:
    amounts = [_amount(item) for item in _items(payload)]
    if len(amounts) < 2:
        raise TeamInputError(
            "Bitte Einnahmen und mindestens einen Ausgabenbetrag angeben."
        )
    income, expenses = amounts[0], amounts[1:]
    total, balance = run.delegate(worker, "Rechner", _calculate, income, expenses)
    run.delegate(worker, "Prüfung", _review_budget, income, expenses, total, balance)
    return (
        f"Deine eingegebenen Beträge:\nEinnahmen: {_euro(income)}\n"
        f"Ausgaben ({len(expenses)}): {_euro(total)}\n"
        f"Verbleibend: {_euro(balance)}\n"
        "Nur die angegebenen Beträge sind berücksichtigt."
    )


def _draft_content(
    run: AgentRun, worker: Worker, topic: str
) -> list[tuple[str, str]]:
    return [
        ("Tag 1 – Idee", f"Hook: Was du über {topic} wissen solltest."),
        ("Tag 2 – Aufnahme", "Zeige einen konkreten Tipp und ein eigenes Beispiel."),
        (
            "Tag 3 – Veröffentlichung",
            "Schneide kurze Szenen; Abschluss mit einer Frage.",
        ),
    ]


def _review_content(
    run: AgentRun, worker: Worker, topic: str, sections: list[tuple[str, str]]
) -> None:
    if len(sections) != 3 or topic not in sections[0][1] or not all(
        name and body for name, body in sections
    ):
        raise RuntimeError("Content verification failed")


def _content(run: AgentRun, worker: Worker, payload: str) -> str:
    topic = payload.strip()
    if not topic or len(topic) > MAX_ITEM or "\n" in topic:
        raise TeamInputError(f"Bitte ein Thema mit maximal {MAX_ITEM} Zeichen angeben.")
    sections = run.delegate(worker, "Redaktion", _draft_content, topic)
    run.delegate(worker, "Prüfung", _review_content, topic, sections)
    return "Content-Entwurf (Vorlage):\n" + "\n".join(
        f"{name}: {body}" for name, body in sections
    )


def handle_team_command(
    text: str, *, allowed: bool, enabled: bool
) -> str | None:
    """Return None for unrelated messages, empty for denied, or plain reply.

    A recognized command never falls through to a model, including failures.
    No chat data is persisted, used as code or shared with other chats.
    """
    match = _COMMAND.match(text.lstrip())
    if not match:
        return None
    if not allowed:
        return ""
    if not enabled:
        return "Das JARVIS-Team ist noch nicht freigegeben."
    if len(text) > MAX_INPUT:
        return f"Bitte maximal {MAX_INPUT} Zeichen pro Team-Auftrag verwenden."
    parts = text.lstrip()[match.end():].split(maxsplit=1)
    command = parts[0].lower() if parts else ""
    payload = parts[1] if len(parts) == 2 else ""
    if not command or command in {"help", "hilfe"}:
        return _HELP
    if command == "status":
        return (
            "JARVIS-Team bereit. Koordinator, Aufgaben-, Budget- und Content-Agent "
            "als Vorlagen verfügbar. Hilfsagenten entstehen nur während eines "
            f"Auftrags (max. {MAX_AGENTS}, Tiefe {MAX_DEPTH}). "
            "Keine Hintergrundläufe, Modell-API oder externen Aktionen."
        )
    dispatch = {
        "plan": ("Aufgaben", _plan),
        "budget": ("Budget", _budget),
        "content": ("Content", _content),
    }
    if command not in dispatch:
        return "Unbekannter Team-Auftrag. Bitte /team für die verfügbaren Befehle."
    role, execute = dispatch[command]
    run = AgentRun()
    try:
        result = run.delegate(run.workers[0], role, execute, payload.strip())
    except TeamInputError as exc:
        return str(exc)
    except Exception:
        # Never pass an unexpected failure to the general (potentially paid)
        # agent, and never leak input/secrets through a traceback or response.
        return "Team-Auftrag abgebrochen. Es wurde keine externe Aktion ausgeführt."
    return result + "\n\n" + run.trace()


async def intercept_telegram_team(
    message: Any,
    text: str,
    *,
    allowed_chat_ids: frozenset[str],
    enabled: bool,
) -> bool:
    """Consume team messages before the existing Telegram agent and event bus."""
    if not is_team_command(text):
        return False
    chat = message.chat
    reply = handle_team_command(
        text,
        allowed=(
            str(chat.id) in allowed_chat_ids
            and getattr(chat, "type", None) == "private"
        ),
        enabled=enabled,
    )
    if reply:
        try:
            await message.reply_text(
                reply, parse_mode=None, disable_notification=True
            )
        except Exception as exc:
            logger.warning("Personal team reply failed: %s", type(exc).__name__)
    # Unauthorized, disabled and failed sends are also consumed.
    return True
