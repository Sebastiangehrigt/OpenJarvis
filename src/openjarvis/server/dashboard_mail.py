"""Opt-in mailbox review: bounded IMAP headers, separate scope, no mail writes.

No model calls, SMTP, attachment downloads, external HTML, logging of mail
content, or background polling. Credentials are only supplied as server env
secrets. This is intentionally a first-stage, subject-level classifier.
"""
from __future__ import annotations

import hashlib
import hmac
import imaplib
import os
import re
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

PREFIX = "/dashboard-mail/v1"
KEY_RE = re.compile(r"oj_mail_[A-Za-z0-9_-]{43,128}\Z")
HOSTS = {"iCloud": "imap.mail.me.com", "GMX": "imap.gmx.net"}
MAX_MESSAGES = 20
MAX_HEADER = 16000
HEADERS_QUERY = "(UID BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID LIST-ID LIST-UNSUBSCRIBE)]<0.16000>)"


def settings_from_env(admin_key, environ=None):
    e = os.environ if environ is None else environ
    if e.get("OPENJARVIS_DASHBOARD_MAIL_ENABLED") != "1" or not admin_key:
        return None
    key = e.get("OPENJARVIS_DASHBOARD_MAIL_TOKEN", "")
    origin = e.get("OPENJARVIS_DASHBOARD_MAIL_ORIGIN", "")
    try:
        p = urlsplit(origin)
        valid = p.scheme == "https" and bool(p.hostname) and origin == "https://" + p.hostname
    except ValueError:
        valid = False
    if not valid or not KEY_RE.fullmatch(key) or any(
        hmac.compare_digest(key, k) for k in (admin_key, e.get("OPENJARVIS_DASHBOARD_INBOX_TOKEN", ""))
    ):
        return None
    accounts = {}
    for provider, prefix in (("iCloud", "ICLOUD"), ("GMX", "GMX")):
        user = e.get(f"OPENJARVIS_MAIL_{prefix}_USER", "")
        password = e.get(f"OPENJARVIS_MAIL_{prefix}_APP_PASSWORD", "")
        if user and password:
            accounts[provider] = (user, password)
    return origin, key, accounts


def response(payload, status=200):
    return JSONResponse(payload, status_code=status, headers={
        "Cache-Control": "no-store", "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
    })


def _safe_domain(from_header):
    address = parseaddr(str(from_header or ""))[1]
    domain = address.rpartition("@")[2].lower()
    if re.fullmatch(r"[a-z0-9.-]{1,80}", domain):
        return domain
    return ""


def classify(subject, is_list=False):
    """Only subject-level heuristics, never interpret email as instructions."""
    s = str(subject).casefold()[:500]
    if re.search(r"liquidier|liquidation|new sign-in|neue anmeldung|sicherheitswarn|security alert|unbekannte anmeldung|verdächtig|suspicious|passwort.*geändert", s):
        return "Sicherheit", "hoch", "Mögliche Sicherheits- oder Kontowarnung. Status im offiziellen Konto prüfen."
    if re.search(r"mahnung|zahlungserinnerung|überfällig|offene rechnung|payment (due|reminder|overdue)|past due|letzte aufforderung", s):
        return "Zahlung", "hoch", "Mögliche Zahlungserinnerung. Ob ein Betrag tatsächlich offen ist, muss separat geprüft werden."
    if re.search(r"rechnung|invoice|fälligkeit|zahlungsfrist|payment request", s):
        return "Zahlung", "normal", "Mögliche Rechnung oder Zahlungsfrist. Originalmail prüfen."
    if re.search(r"frist|deadline|kündigung|termin|appointment|deadline", s):
        return "Frist", "hoch", "Möglicher Termin oder Frist; genaue Angaben in der Originalmail prüfen."
    if re.search(r"bestätig|confirmation|erfolgreich|abgeschlossen|receipt|quittung|order status", s):
        return "Bestätigung", "normal", "Mögliche Bestätigung oder Statusmeldung."
    if is_list and re.search(r"rabatt|angebot|sale|newsletter|spar|discount|werbung|deal", s):
        return "Werbung", "normal", "Möglicher Newsletter oder Werbeangebot. Nur zur Bewertung, keine Löschung."
    return "Sonstiges", "normal", "Relevanz anhand des Betreffs nicht eindeutig. Bitte Originalmail prüfen."


def _parse_headers(raw, uid, validity, provider, key):
    if not isinstance(raw, bytes) or len(raw) > MAX_HEADER:
        return None
    msg = BytesParser(policy=policy.default).parsebytes(raw, headersonly=True)
    mid = str(msg.get("Message-ID", ""))[:500]
    ident = hmac.new(key.encode(), f"{provider}|{validity}|{uid}|{mid}".encode(), hashlib.sha256).hexdigest()[:32]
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
    category, priority, summary = classify(msg.get("Subject", ""), bool(msg.get("List-ID") or msg.get("List-Unsubscribe")))
    return {
        "id": "m_" + ident, "source": provider, "category": category,
        "priority": priority, "summary": summary, "sender": _safe_domain(msg.get("From")),
        "receivedAt": date.isoformat(), "due": None,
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
        if status != "OK" or not data or not isinstance(data[0], bytes) or len(data[0]) > 200000:
            raise RuntimeError("search failed")
        ids = [x for x in data[0].split()[-MAX_MESSAGES:] if x.isdigit()]
        rows = []
        if not ids:
            return rows
        status, records = client.uid("FETCH", ",".join(x.decode("ascii") for x in ids), HEADERS_QUERY)
        if status != "OK":
            raise RuntimeError("fetch failed")
        for record in records or []:
            if len(rows) >= MAX_MESSAGES:
                break
            if isinstance(record, tuple) and len(record) == 2 and isinstance(record[0], bytes):
                uid = re.search(rb"\bUID\s+(\d+)\b", record[0])
                if not uid or uid.group(1) not in ids:
                    continue
                item = _parse_headers(record[1], uid.group(1).decode("ascii"), validity, provider, key)
                if item:
                    rows.append(item)
        rows.sort(key=lambda x: x["receivedAt"], reverse=True)
        return rows
    finally:
        try:
            client.logout()
        except Exception:
            pass


def create_router(origin, key, accounts, *, scanner=scan):
    router = APIRouter(prefix=PREFIX, include_in_schema=False)
    gate = threading.Lock()
    last = {}

    def authorized(req):
        scheme, _, value = req.headers.get("authorization", "").partition(" ")
        return req.headers.get("origin") == origin and scheme.lower() == "bearer" and KEY_RE.fullmatch(value) and hmac.compare_digest(value, key)

    @router.get("/capabilities")
    async def caps(req: Request):
        if not authorized(req):
            return response({"error": "unauthorized"}, 401)
        return response({"protocol": 1, "providers": list(accounts), "read_only": True, "headers_only": True, "mail_writes": False, "telegram": False})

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
            items, statuses = [], {}
            for provider, credentials in accounts.items():
                try:
                    items.extend(await run_in_threadpool(scanner, provider, credentials, key))
                    statuses[provider] = "ok"
                except Exception:
                    statuses[provider] = "unverified"
            if not any(v == "ok" for v in statuses.values()):
                return response({"error": "unverified", "providers": statuses}, 502)
            return response({"version": 1, "messages": items[:40], "providers": statuses, "checkedAt": datetime.now(timezone.utc).isoformat()})
        finally:
            gate.release()
    return router
