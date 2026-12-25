"""Opt-in mailbox review: bounded IMAP headers, separate scope, no mail writes.

No model calls, SMTP, attachment downloads, external HTML, logging of mail
content, or background polling. Optional manual Telegram delivery is limited
to aggregate counts and a fixed dashboard URL. Credentials are only supplied
as server env secrets. This is a first-stage, subject-level classifier.
"""

from __future__ import annotations

import hashlib
import hmac
import imaplib
import json
import os
import re
import ssl
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    build_opener,
)
from urllib.request import (
    Request as APIRequest,
)

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

PREFIX = "/dashboard-mail/v1"
KEY_RE = re.compile(r"oj_mail_[A-Za-z0-9_-]{43,128}\Z")
HOSTS = {"iCloud": "imap.mail.me.com", "GMX": "imap.gmx.net"}
MAX_MESSAGES = 20
MAX_HEADER = 16000
TELEGRAM_TOKEN_RE = re.compile(r"[1-9][0-9]{0,19}:[A-Za-z0-9_-]{20,100}\Z")
TELEGRAM_CHAT_RE = re.compile(r"[1-9][0-9]{0,15}\Z")
TELEGRAM_ATTEMPT_INTERVAL = 24 * 60 * 60
MAX_TELEGRAM_RESPONSE = 16000
HEADERS_QUERY = (
    "(UID BODY.PEEK[HEADER.FIELDS "
    "(FROM SUBJECT DATE MESSAGE-ID LIST-ID LIST-UNSUBSCRIBE)]<0.16000>)"
)


PRIVATE_SITE_ORIGIN = "https://jarvis-pocket-command.coatedcrayon9.chatgpt.site"

# This process must not be supplied with credentials for the general server,
# an AI service, a source-control account or a hosting-management account.
# Infrastructure isolation is the primary boundary; this guard catches common
# accidental cross-service configuration. It is not a complete secret scanner.
FORBIDDEN_ENV = frozenset(
    {
        "OPENJARVIS_API_KEY",
        "OPENJARVIS_BACKUP_KEY",
        "OPENJARVIS_BACKUP_GITHUB_TOKEN",
        "OPENJARVIS_DASHBOARD_INBOX_TOKEN",
        "RENDER_API_KEY",
        "GITHUB_TOKEN",
        "OPENAI_API_KEY",
        "OPENROUTER_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "DEEPSEEK_API_KEY",
        "BITGET_API_KEY",
    }
)


def settings_from_env(environ=None):
    e = os.environ if environ is None else environ
    if e.get("OPENJARVIS_DASHBOARD_MAIL_ENABLED") != "1" or any(
        e.get(name) for name in FORBIDDEN_ENV
    ):
        return None
    key = e.get("OPENJARVIS_DASHBOARD_MAIL_TOKEN", "")
    origin = e.get("OPENJARVIS_DASHBOARD_MAIL_ORIGIN", "")
    if origin != PRIVATE_SITE_ORIGIN or not KEY_RE.fullmatch(key):
        return None
    accounts = {}
    for provider, prefix in (("iCloud", "ICLOUD"), ("GMX", "GMX")):
        user = e.get(f"OPENJARVIS_MAIL_{prefix}_USER", "")
        password = e.get(f"OPENJARVIS_MAIL_{prefix}_APP_PASSWORD", "")
        if bool(user) != bool(password):
            return None
        if user and password:
            accounts[provider] = (user, password)
    return origin, key, accounts


@dataclass(frozen=True, repr=False)
class TelegramSettings:
    token: str
    chat_id: int


def telegram_settings_from_env(environ=None):
    """Use only the single positive ID already allowlisted for this bot."""
    e = os.environ if environ is None else environ
    if e.get("OPENJARVIS_MAIL_TELEGRAM_ENABLED") != "1":
        return None
    token = e.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = e.get("OPENJARVIS_TELEGRAM_ALLOWED_CHAT_IDS", "").strip()
    if not TELEGRAM_TOKEN_RE.fullmatch(token) or not TELEGRAM_CHAT_RE.fullmatch(
        chat_id
    ):
        return None
    # Telegram documents up to 52 significant bits for user/chat identifiers.
    if int(chat_id) >= 2**52:
        return None
    return TelegramSettings(token, int(chat_id))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        # Never forward a token-bearing URL or payload to another destination.
        return None


def _telegram_api(settings, method, payload, *, opener=None):
    if method not in {"getChat", "sendMessage"}:
        raise ValueError("unsupported Telegram method")
    if opener is None:
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        # No debug HTTP client logging, proxies, redirects or retry behavior.
        opener = build_opener(
            ProxyHandler({}), HTTPSHandler(context=ctx), _NoRedirect()
        )
    req = APIRequest(
        f"https://api.telegram.org/bot{settings.token}/{method}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with opener.open(req, timeout=10) as result:
        if result.status != 200:
            return None
        data = result.read(MAX_TELEGRAM_RESPONSE + 1)
    if len(data) > MAX_TELEGRAM_RESPONSE:
        return None
    decoded = json.loads(data)
    if not isinstance(decoded, dict) or decoded.get("ok") is not True:
        return None
    return decoded.get("result")


def _confirmed_private_chat(value, chat_id):
    return (
        isinstance(value, dict)
        and type(value.get("id")) is int
        and value["id"] == chat_id
        and value.get("type") == "private"
    )


def send_telegram_digest(settings, message, *, api=_telegram_api):
    """Verify private recipient before the one send; never log or retry."""
    try:
        if not TELEGRAM_TOKEN_RE.fullmatch(settings.token) or (
            type(settings.chat_id) is not int or not 0 < settings.chat_id < 2**52
        ):
            return False
        chat = api(settings, "getChat", {"chat_id": settings.chat_id})
        if not _confirmed_private_chat(chat, settings.chat_id):
            return False
        result = api(
            settings,
            "sendMessage",
            {
                "chat_id": settings.chat_id,
                "text": message,
                "link_preview_options": {"is_disabled": True},
            },
        )
        return (
            isinstance(result, dict)
            and type(result.get("message_id")) is int
            and _confirmed_private_chat(result.get("chat"), settings.chat_id)
        )
    except Exception:
        # Transport errors can contain the bot token, request URL or service
        # response. Never surface them and never retry an ambiguous send.
        return False


def _digest_text(items, origin, now):
    """Produce fixed text from bounded aggregates; no sender, body, ID or subject."""
    seen = set()
    total = urgent = security = payments_or_deadlines = 0
    for item in items[: MAX_MESSAGES * len(HOSTS)]:
        try:
            date = datetime.fromisoformat(item["receivedAt"])
            ident = item["id"]
            if ident in seen or not now - timedelta(hours=24) <= date <= now:
                continue
            seen.add(ident)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        total += 1
        urgent += item.get("priority") == "hoch"
        security += item.get("category") == "Sicherheit"
        payments_or_deadlines += item.get("category") in {"Zahlung", "Frist"}
    return (
        "Hallo Master. JARVIS Mail-Hinweis (letzte 24 Std.).\n"
        f"Geprüfte Kopfzeilen: {total}\n"
        f"Möglicherweise wichtig: {urgent}\n"
        f"Mögliche Sicherheitshinweise: {security}\n"
        f"Mögliche Zahlungen/Fristen: {payments_or_deadlines}\n"
        "Mail-Datum, max. 20 Kopfzeilen je Postfach. Keine bestätigte Forderung.\n"
        f"Privates Dashboard: {origin}"
    )


def response(payload, status=200):
    return JSONResponse(
        payload,
        status_code=status,
        headers={
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _safe_domain(from_header):
    address = parseaddr(str(from_header or ""))[1]
    domain = address.rpartition("@")[2].lower()
    if re.fullmatch(r"[a-z0-9.-]{1,80}", domain):
        return domain
    return ""


def classify(subject, is_list=False):
    """Only subject-level heuristics, never interpret email as instructions."""
    s = str(subject).casefold()[:500]
    if re.search(
        r"liquidier|liquidation|new sign-in|neue anmeldung|sicherheitswarn|"
        r"security alert|unbekannte anmeldung|verdächtig|suspicious|passwort.*geändert",
        s,
    ):
        return (
            "Sicherheit",
            "hoch",
            "Mögliche Sicherheits- oder Kontowarnung. "
            "Status im offiziellen Konto prüfen.",
        )
    if re.search(
        r"mahnung|zahlungserinnerung|überfällig|offene rechnung|"
        r"payment (due|reminder|overdue)|past due|letzte aufforderung",
        s,
    ):
        return (
            "Zahlung",
            "hoch",
            "Mögliche Zahlungserinnerung. "
            "Ob ein Betrag tatsächlich offen ist, muss separat geprüft werden.",
        )
    if re.search(r"rechnung|invoice|fälligkeit|zahlungsfrist|payment request", s):
        return (
            "Zahlung",
            "normal",
            "Mögliche Rechnung oder Zahlungsfrist. Originalmail prüfen.",
        )
    if re.search(r"frist|deadline|kündigung|termin|appointment|deadline", s):
        return (
            "Frist",
            "hoch",
            "Möglicher Termin oder Frist; genaue Angaben in der Originalmail prüfen.",
        )
    if re.search(
        r"bestätig|confirmation|erfolgreich|abgeschlossen|receipt|"
        r"quittung|order status",
        s,
    ):
        return "Bestätigung", "normal", "Mögliche Bestätigung oder Statusmeldung."
    if is_list and re.search(
        r"rabatt|angebot|sale|newsletter|spar|discount|werbung|deal", s
    ):
        return (
            "Werbung",
            "normal",
            "Möglicher Newsletter oder Werbeangebot. "
            "Nur zur Bewertung, keine Löschung.",
        )
    return (
        "Sonstiges",
        "normal",
        "Relevanz anhand des Betreffs nicht eindeutig. Bitte Originalmail prüfen.",
    )


def _parse_headers(raw, uid, validity, provider, key):
    if not isinstance(raw, bytes) or len(raw) > MAX_HEADER:
        return None
    msg = BytesParser(policy=policy.default).parsebytes(raw, headersonly=True)
    mid = str(msg.get("Message-ID", ""))[:500]
    ident = hmac.new(
        key.encode(), f"{provider}|{validity}|{uid}|{mid}".encode(), hashlib.sha256
    ).hexdigest()[:32]
    try:
        date = parsedate_to_datetime(str(msg.get("Date", "")))
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        date = date.astimezone(timezone.utc)
        now = datetime.now(timezone.utc)
        if date > now + timedelta(hours=2) or date < now - timedelta(days=7):
            return None
    except (ValueError, TypeError, OverflowError):
        return None
    category, priority, summary = classify(
        msg.get("Subject", ""), bool(msg.get("List-ID") or msg.get("List-Unsubscribe"))
    )
    return {
        "id": "m_" + ident,
        "source": provider,
        "category": category,
        "priority": priority,
        "summary": summary,
        "sender": _safe_domain(msg.get("From")),
        "receivedAt": date.isoformat(),
        "due": None,
    }


def scan(provider, credentials, key, factory=imaplib.IMAP4_SSL):
    # Fixed allowlisted hostname and TLS-verified server certificate.
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    client = factory(HOSTS[provider], 993, ssl_context=ctx, timeout=12)
    try:
        client.login(*credentials)
        status, _ = client.select("INBOX", readonly=True)
        if status != "OK":
            raise RuntimeError("select failed")
        _, val = client.response("UIDVALIDITY")
        validity = val[0].decode("ascii") if val and val[0] else "unknown"
        since = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%d-%b-%Y")
        status, data = client.uid("SEARCH", None, "SINCE", since)
        if (
            status != "OK"
            or not data
            or not isinstance(data[0], bytes)
            or len(data[0]) > 200000
        ):
            raise RuntimeError("search failed")
        ids = [x for x in data[0].split()[-MAX_MESSAGES:] if x.isdigit()]
        rows = []
        if not ids:
            return rows
        status, records = client.uid(
            "FETCH", ",".join(x.decode("ascii") for x in ids), HEADERS_QUERY
        )
        if status != "OK":
            raise RuntimeError("fetch failed")
        for record in records or []:
            if len(rows) >= MAX_MESSAGES:
                break
            if (
                isinstance(record, tuple)
                and len(record) == 2
                and isinstance(record[0], bytes)
            ):
                uid = re.search(rb"\bUID\s+(\d+)\b", record[0])
                if not uid or uid.group(1) not in ids:
                    continue
                item = _parse_headers(
                    record[1], uid.group(1).decode("ascii"), validity, provider, key
                )
                if item:
                    rows.append(item)
        rows.sort(key=lambda x: x["receivedAt"], reverse=True)
        return rows
    finally:
        try:
            client.logout()
        except Exception:
            pass


def create_router(
    origin,
    key,
    accounts,
    *,
    scanner=scan,
    telegram=None,
    telegram_sender=send_telegram_digest,
):
    router = APIRouter(prefix=PREFIX, include_in_schema=False)
    gate = threading.Lock()
    last = {}

    def authorized(req):
        scheme, _, value = req.headers.get("authorization", "").partition(" ")
        return (
            req.headers.get("origin") == origin
            and scheme.lower() == "bearer"
            and KEY_RE.fullmatch(value)
            and hmac.compare_digest(value, key)
        )

    async def scan_accounts():
        items, statuses = [], {}
        for provider, credentials in accounts.items():
            try:
                items.extend(
                    await run_in_threadpool(scanner, provider, credentials, key)
                )
                statuses[provider] = "ok"
            except Exception:
                statuses[provider] = "unverified"
        return items[: MAX_MESSAGES * len(HOSTS)], statuses

    @router.get("/capabilities")
    async def caps(req: Request):
        if not authorized(req):
            return response({"error": "unauthorized"}, 401)
        return response(
            {
                "protocol": 1,
                "providers": list(accounts),
                "read_only": True,
                "headers_only": True,
                "mail_writes": False,
                "telegram": bool(telegram and accounts),
            }
        )

    @router.get("/review")
    async def review(req: Request):
        if not authorized(req):
            return response({"error": "unauthorized"}, 401)
        if not accounts:
            return response({"error": "not_configured"}, 503)
        if not gate.acquire(blocking=False):
            return response({"error": "busy"}, 429)
        try:
            now = time.monotonic()
            if now - last.get("request", -1000) < 30:
                return response({"error": "rate_limited"}, 429)
            last["request"] = now
            items, statuses = await scan_accounts()
            if not any(v == "ok" for v in statuses.values()):
                return response({"error": "unverified", "providers": statuses}, 502)
            return response(
                {
                    "version": 1,
                    "messages": items[:40],
                    "providers": statuses,
                    "checkedAt": datetime.now(timezone.utc).isoformat(),
                }
            )
        finally:
            gate.release()

    @router.post("/telegram-digest")
    async def telegram_digest(req: Request):
        if not authorized(req):
            return response({"error": "unauthorized"}, 401)
        if telegram is None or not accounts:
            return response({"error": "not_configured"}, 503)
        # Reject any request-supplied recipient, body or overrides. The only
        # input accepted here is the explicit authenticated POST itself.
        if req.url.query:
            return response({"error": "invalid_request"}, 400)
        async for chunk in req.stream():
            if chunk:
                return response({"error": "invalid_request"}, 400)
        if not gate.acquire(blocking=False):
            return response({"error": "busy"}, 429)
        try:
            now_mono = time.monotonic()
            if (
                now_mono - last.get("digest_request", float("-inf")) < 30
                or now_mono - last.get("telegram_attempt", float("-inf"))
                < TELEGRAM_ATTEMPT_INTERVAL
            ):
                return response({"error": "rate_limited"}, 429)
            last["digest_request"] = now_mono
            items, statuses = await scan_accounts()
            # Never send misleading partial counts if any mailbox failed.
            if not statuses or not all(v == "ok" for v in statuses.values()):
                return response({"error": "unverified"}, 502)
            checked = datetime.now(timezone.utc)
            message = _digest_text(items, origin, checked)
            # Reserve the one daily attempt before Telegram I/O; no retry on
            # error or an unknown outcome. Free-server restarts reset this guard.
            last["telegram_attempt"] = time.monotonic()
            try:
                sent = await run_in_threadpool(telegram_sender, telegram, message)
            except Exception:
                sent = False
            if sent is not True:
                return response({"error": "delivery_unconfirmed"}, 502)
            return response({"status": "sent", "checkedAt": checked.isoformat()})
        finally:
            gate.release()

    return router
