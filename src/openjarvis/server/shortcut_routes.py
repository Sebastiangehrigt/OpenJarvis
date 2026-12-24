"""Voice control via Apple Shortcuts: ``POST /shortcut/ask``.

The iPhone does speech recognition and speech output; JARVIS receives the
spoken request as text and returns a short German answer to be spoken.

* **Auth:** a separate, revocable bearer token per device, sent in the
  ``Authorization`` header (never in the URL). The server only stores
  SHA-256 hashes in ``OPENJARVIS_SHORTCUT_TOKEN_HASHES`` (comma-separated);
  removing a hash revokes that device. Repeated failures lock the client
  out for a while. Tokens are never logged.
* **Real actions:** reminders, deadlines and the task list go to the
  existing Telegram task service and are stored before the answer says so;
  anything else goes to the chat agent (subject to ``OPENJARVIS_BUDGET_*``).
* **Duplicates:** an optional request ID (header ``Idempotency-Key`` or JSON
  ``id``) is claimed once, across instances when a shared coordination store
  is configured; identical text within a short window returns the earlier
  answer instead of running again (Siri double triggers).
* **Costs:** per-minute and per-day request limits, a separate daily limit
  for agent (model) calls, short input and short answers.

Create a token locally: ``python -m openjarvis.server.shortcut_routes``.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import threading
import time
from collections import deque
from types import SimpleNamespace
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

MAX_CHARS = 500
DEDUPE_SECONDS = 20.0
CACHE_SECONDS = 600.0
LOCKOUT_FAILURES = 10
LOCKOUT_SECONDS = 600.0

_MONTHS = {
    name: i
    for i, name in enumerate(
        "januar februar märz april mai juni juli august september oktober "
        "november dezember".split(),
        start=1,
    )
}
_MONTHS["maerz"] = 3

AGENT_SYSTEM_PROMPT = (
    "Du bist JARVIS, ein persönlicher Assistent. Antworte auf Deutsch, "
    "natürlich und kurz (höchstens zwei Sätze, ohne Aufzählungen oder "
    "Markdown), denn die Antwort wird vorgelesen. Sprich den Nutzer mit "
    "„{address}“ an."
)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def configured_hashes() -> list[str]:
    raw = os.environ.get("OPENJARVIS_SHORTCUT_TOKEN_HASHES", "")
    return [
        h.strip().lower()
        for h in raw.split(",")
        if re.fullmatch(r"\s*[0-9a-fA-F]{64}\s*", h)
    ]


def _int_env(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, default)))
    except ValueError:
        return default


# -- spoken German → task commands -------------------------------------------


def normalize_spoken(text: str) -> str:
    """Make dictated times parseable, e.g. '7 Uhr 30' → 'um 07:30'."""
    t = text.strip().rstrip(".!?").strip()
    t = re.sub(r"^(?:hey\s+|hallo\s+)?jarvis[,:]?\s*", "", t, flags=re.I)
    month_names = "|".join(_MONTHS)
    t = re.sub(
        rf"\b(\d{{1,2}})\.?\s+({month_names})\b",
        lambda m: f"{int(m[1])}.{_MONTHS[m[2].lower()]}.",
        t,
        flags=re.I,
    )

    def clock(m: re.Match) -> str:
        hour, minute = int(m["h"]), int(m["m"] or m["m2"] or 0)
        return f"um {hour:02d}:{minute:02d}"

    t = re.sub(
        r"\b(?:um\s+)?(?P<h>\d{1,2})(?:[:.](?P<m>\d{2}))?\s*uhr(?:\s+(?P<m2>\d{1,2})\b)?",
        clock,
        t,
        flags=re.I,
    )
    t = re.sub(r"\bum\s+(\d{1,2})[.:](\d{2})\b", r"um \1:\2", t, flags=re.I)
    return re.sub(r"\s+", " ", t)


_WHEN_THEN_TEXT = re.compile(
    r"^(?P<when>.*?(?:\d{1,2}:\d{2}|\bin\s+\d+\s*(?:minuten?|min|stunden?|std|h)\b))"
    r"[\s,]+(?:an\s+|daran,?\s+dass\s+|dass\s+|zu\s+)?(?P<text>.+)$",
    re.I | re.S,
)
_RE_REMIND = re.compile(r"^erinner(?:e)?\s+mich\s+(?P<rest>.+)$", re.I | re.S)
_RE_DEADLINE = re.compile(
    r"^(?:(?:neue[rn]?|trage?\s+(?:einen?|eine)?)\s+)?(?:frist|termin|deadline)\s*[:,]?\s+(?P<rest>.+?)(?:\s+ein)?$",
    re.I | re.S,
)
_RE_LIST = re.compile(
    r"\b(was steht an|was liegt an|welche (?:aufgaben|termine|fristen)|"
    r"(?:zeig|nenn|lies)\w*\s+(?:mir\s+)?(?:meine\s+)?(?:offenen\s+)?"
    r"(?:aufgaben|termine|fristen|erinnerungen))\b",
    re.I,
)


def to_command(text: str) -> Optional[tuple[str, str]]:
    """Map a spoken request to (action, argument) for the task service."""
    t = normalize_spoken(text)
    if _RE_LIST.search(t):
        return "list", ""
    if m := _RE_REMIND.match(t):
        rest = m["rest"]
        if w := _WHEN_THEN_TEXT.match(rest):
            return "remind", f"{w['when'].strip()} {w['text'].strip()}"
        return "remind", rest
    if m := _RE_DEADLINE.match(t):
        rest = m["rest"]
        prio = ""
        if re.search(r"\bdringend\b", rest, re.I):
            prio = " !dringend"
        elif re.search(r"\bwichtig\b", rest, re.I):
            prio = " !hoch"
        if w := _WHEN_THEN_TEXT.match(rest):
            rest = f"{w['when'].strip()}{prio} {w['text'].strip()}"
        return "deadline", rest
    return None


def spoken_reply(reply: str, address: str) -> str:
    """Turn a task-service reply into one short spoken sentence or two."""
    ok = reply.lstrip().startswith(("✅", "🗑", "👍", "✏", "⏸", "▶"))
    failed = reply.lstrip().startswith("❌")
    text = reply.split("\n\nSo legst du")[0]
    text = re.sub(r"Erledigt\? /erledigt \w+", "", text)
    text = re.sub(r"\(Europe/Berlin\)", "", text)
    text = re.sub(r"\b[0-9a-f]{8}\b ?", "", text)
    text = re.sub(r"/\w+", "", text)
    text = re.sub(r"[^\w\s.,:;!?„“\"()+\-–/äöüÄÖÜß]", "", text)
    text = re.sub(r"\s*\n\s*", ". ", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    text = re.sub(r"\.\s*\.", ".", text)
    if failed:
        return f"Das hat leider nicht geklappt, {address}. {text}."
    if ok:
        return f"Erledigt, {address}. {text}."
    return f"{address}, {text}." if text else f"Erledigt, {address}."


# -- service -----------------------------------------------------------------


class ShortcutService:
    def __init__(
        self,
        *,
        token_hashes: list[str],
        tasks: Any = None,
        ask: Optional[Callable[[str, str], str]] = None,
        coordination: Any = None,
        address: str = "Master",
        per_minute: int = 6,
        per_day: int = 100,
        agent_per_day: int = 30,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._hashes = [h.lower() for h in token_hashes]
        self._tasks, self._ask = tasks, ask
        self._coordination = coordination
        self.address = address
        self._per_minute, self._per_day = per_minute, per_day
        self._agent_per_day = agent_per_day
        self._clock = clock
        self._lock = threading.Lock()
        self._recent: deque[float] = deque()
        self._day = ("", 0, 0)  # (date, requests, agent calls)
        self._failures: dict[str, deque[float]] = {}
        self._cache: dict[str, tuple[float, str]] = {}
        self._inflight: set[str] = set()

    @classmethod
    def from_env(cls, **kwargs: Any) -> "ShortcutService":
        return cls(
            token_hashes=configured_hashes(),
            address=os.environ.get("OPENJARVIS_SHORTCUT_ADDRESS", "Master").strip()[:30]
            or "Master",
            per_minute=_int_env("OPENJARVIS_SHORTCUT_PER_MINUTE", 6),
            per_day=_int_env("OPENJARVIS_SHORTCUT_PER_DAY", 100),
            agent_per_day=_int_env("OPENJARVIS_SHORTCUT_AGENT_PER_DAY", 30),
            **kwargs,
        )

    @property
    def enabled(self) -> bool:
        return bool(self._hashes)

    # auth ---------------------------------------------------------------

    def locked_out(self, client: str) -> bool:
        now = self._clock()
        with self._lock:
            fails = self._failures.get(client)
            while fails and now - fails[0] > LOCKOUT_SECONDS:
                fails.popleft()
            return bool(fails) and len(fails) >= LOCKOUT_FAILURES

    def authenticate(self, authorization: str, client: str) -> bool:
        token = ""
        if authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
        presented = hash_token(token) if token else ""
        ok = bool(presented) and any(
            hmac.compare_digest(presented, h) for h in self._hashes
        )
        if not ok:
            with self._lock:
                self._failures.setdefault(client, deque()).append(self._clock())
        return ok

    # limits -------------------------------------------------------------

    def _take_quota(self, agent: bool) -> Optional[str]:
        now = self._clock()
        today = time.strftime("%Y-%m-%d", time.gmtime(now))
        with self._lock:
            while self._recent and now - self._recent[0] > 60:
                self._recent.popleft()
            day, requests, agent_calls = self._day
            if day != today:
                requests, agent_calls = 0, 0
            if len(self._recent) >= self._per_minute or requests >= self._per_day:
                return (
                    f"Einen Moment bitte, {self.address}. "
                    "Das Limit für Anfragen ist erreicht."
                )
            if agent and agent_calls >= self._agent_per_day:
                return (
                    f"{self.address}, das Tageslimit für freie Fragen ist erreicht. "
                    "Erinnerungen und Termine gehen weiterhin."
                )
            self._recent.append(now)
            self._day = (today, requests + 1, agent_calls + (1 if agent else 0))
        return None

    # processing ---------------------------------------------------------

    def _dedupe_key(self, text: str, request_id: str) -> str:
        if request_id:
            return "id:" + hashlib.sha256(request_id.encode()).hexdigest()[:32]
        bucket = int(self._clock() // DEDUPE_SECONDS)
        digest = hashlib.sha256(normalize_spoken(text).lower().encode()).hexdigest()[
            :32
        ]
        return f"text:{bucket}:{digest}"

    def process(self, text: str, request_id: str = "") -> str:
        text = (text or "").strip()
        if not text:
            return f"Ich habe nichts verstanden, {self.address}."
        if len(text) > MAX_CHARS:
            return f"Das war zu lang, {self.address}. Bitte fasse dich kürzer."
        key = self._dedupe_key(text, request_id)
        now = self._clock()
        with self._lock:
            for k, (ts, _) in list(self._cache.items()):
                if now - ts > CACHE_SECONDS:
                    del self._cache[k]
            if key in self._cache:
                return self._cache[key][1]
            if key in self._inflight:
                return f"Daran arbeite ich bereits, {self.address}."
            self._inflight.add(key)
        try:
            if request_id and self._coordination is not None:
                claim = self._coordination.claim_delivery(f"shortcut:{key}", "shortcut")
                if claim is None:
                    return (
                        "Ich kann den Auftrag gerade nicht sicher annehmen, "
                        f"{self.address}. Bitte versuche es gleich noch einmal."
                    )
                if claim is False:
                    return (
                        f"Diesen Auftrag habe ich bereits ausgeführt, {self.address}."
                    )
            reply = self._run(text)
            with self._lock:
                self._cache[key] = (self._clock(), reply)
            return reply
        finally:
            with self._lock:
                self._inflight.discard(key)

    def _run(self, text: str) -> str:
        from openjarvis.channels.personal_team import (
            handle_team_command,
            spoken_team_command,
        )

        team_command = spoken_team_command(text)
        if team_command is not None:
            # The router already authenticated the device, and process()
            # supplies deduplication. Use the normal request quota, but never
            # consume model quota or call self._ask for a team request.
            limit = self._take_quota(agent=False)
            if limit:
                return limit
            reply = handle_team_command(
                team_command,
                allowed=True,
                enabled=os.environ.get("OPENJARVIS_PERSONAL_TEAM") == "1",
            )
            # Do not read the technical delegation trace aloud.
            result = (reply or "Team-Auftrag nicht verfügbar.").split(
                "\n\nAgenten (", 1
            )[0]
            return f"{self.address}, " + ". ".join(result.splitlines())
        command = to_command(text)
        limit = self._take_quota(agent=command is None)
        if limit:
            return limit
        if command is not None:
            return self._run_task(*command)
        if self._ask is None:
            return f"{self.address}, freie Fragen sind gerade nicht verfügbar."
        try:
            answer = (
                self._ask(text, AGENT_SYSTEM_PROMPT.format(address=self.address)) or ""
            ).strip()
        except Exception as exc:
            logger.warning("Shortcut agent call failed: %s", type(exc).__name__)
            return f"Entschuldige, {self.address}, das hat gerade nicht funktioniert."
        from openjarvis.channels.telegram_voice import spoken_text

        return spoken_text(answer, limit=400) or f"Erledigt, {self.address}."

    def _run_task(self, action: str, arg: str) -> str:
        tasks = self._tasks
        chat_id = tasks.default_chat() if tasks is not None else None
        if not chat_id:
            return (
                f"{self.address}, Erinnerungen brauchen Telegram mit genau einer "
                "freigegebenen Chat-ID."
            )
        if action == "list":
            reply = tasks.handle(
                SimpleNamespace(conversation_id=chat_id, content="/aufgaben")
            )
            count = sum(1 for line in (reply or "").splitlines() if " · " in line)
            if not count:
                return f"Es steht nichts an, {self.address}."
            summary = f"{self.address}, du hast {count} offene Einträge."
            # The list itself goes to Telegram silently (it is a reply).
            sent = tasks._channel.send(chat_id, reply, metadata={"silent": True})
            if sent is not False:
                summary += " Die Liste schicke ich dir auf Telegram."
            return summary
        if action == "remind":
            reply = tasks.create_reminder(chat_id, arg)
        else:
            reply = tasks.handle(
                SimpleNamespace(conversation_id=chat_id, content=f"/frist {arg}")
            )
        logger.info("Shortcut request handled as %s", action)
        return spoken_reply(reply or "", self.address)


def create_shortcut_router(service: ShortcutService):
    from fastapi import APIRouter, Request
    from fastapi.responses import JSONResponse

    router = APIRouter()

    async def shortcut_ask(request):  # noqa: ANN001
        client = request.client.host if request.client else "unknown"
        if not service.enabled:
            return JSONResponse({"error": "not configured"}, status_code=404)
        if service.locked_out(client):
            return JSONResponse({"error": "too many failures"}, status_code=429)
        if not service.authenticate(request.headers.get("authorization", ""), client):
            logger.warning("Shortcut request rejected: invalid token")
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        text = str(body.get("text", ""))
        request_id = str(
            request.headers.get("idempotency-key") or body.get("id") or ""
        )[:100]
        import asyncio

        reply = await asyncio.to_thread(service.process, text, request_id)
        return {"reply": reply}

    # Explicit annotation: this module uses postponed annotations, and the
    # local ``Request`` import would not resolve from a string.
    shortcut_ask.__annotations__["request"] = Request
    router.add_api_route("/shortcut/ask", shortcut_ask, methods=["POST"])
    return router


def main() -> None:
    """Print a new device token (for the iPhone) and its hash (for the server)."""
    token = secrets.token_urlsafe(32)
    print("Token fürs iPhone (nur in den Kurzbefehl eintragen):")
    print(token)
    print("\nHash für den Server (OPENJARVIS_SHORTCUT_TOKEN_HASHES):")
    print(hash_token(token))


if __name__ == "__main__":
    main()
