"""Opt-in, scoped, storage-only dashboard inbox. No inference or scheduler hooks."""

from __future__ import annotations

import hmac
import json
import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from openjarvis.server.dashboard_team import MAX_AGENTS, MAX_JOBS, WORKFLOWS, run_team

PREFIX = "/dashboard-inbox/v1"
MAX_BODY_BYTES = 8192
MAX_TITLE = 120
MAX_DESCRIPTION = 1000
MAX_RECORDS = 100
LOCAL_TEMPLATES = ("checklist", "content_plan", "briefing")
TOKEN_FORMAT = re.compile(r"oj_inbox_[A-Za-z0-9_-]{32,128}\Z")


def settings_from_env(admin_key: str, environ=None):
    """Disabled unless explicitly enabled, HTTPS origin and distinct scoped key."""
    env = os.environ if environ is None else environ
    if env.get("OPENJARVIS_DASHBOARD_INBOX_ENABLED") != "1" or not admin_key:
        return None
    key = env.get("OPENJARVIS_DASHBOARD_INBOX_TOKEN", "")
    origin = env.get("OPENJARVIS_DASHBOARD_INBOX_ORIGIN", "")
    try:
        parsed = urlsplit(origin)
        origin_valid = (
            parsed.scheme == "https"
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
            and parsed.port in (None, 443)
            and origin == f"https://{parsed.netloc}"
            and parsed.netloc == parsed.hostname
            and not any(ch.isspace() for ch in origin)
            and "*" not in origin
        )
    except ValueError:
        origin_valid = False
    if (
        not TOKEN_FORMAT.fullmatch(key)
        or hmac.compare_digest(key.encode(), admin_key.encode())
        or not origin_valid
    ):
        return None
    return origin, key


def _response(value, status=200):
    return JSONResponse(
        value,
        status_code=status,
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


def _id(value):
    try:
        if not isinstance(value, str):
            return None
        parsed = uuid.UUID(value)
        return str(parsed) if parsed.version == 4 and str(parsed) == value else None
    except (ValueError, AttributeError):
        return None


class Inbox:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = (
            os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            if not self.path.exists()
            else None
        )
        if fd is not None:
            os.close(fd)
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError("invalid inbox path")
        os.chmod(self.path, 0o600)
        con = self._connect()
        try:
            con.execute(
                "CREATE TABLE IF NOT EXISTS inbox (id TEXT PRIMARY KEY, "
                "title TEXT NOT NULL, description TEXT NOT NULL, "
                "created_at TEXT NOT NULL)"
            )
            con.execute(
                "CREATE TABLE IF NOT EXISTS inbox_results (task_id TEXT PRIMARY KEY, "
                "kind TEXT NOT NULL, result TEXT NOT NULL, prepared_at TEXT NOT NULL)"
            )
            con.execute(
                "CREATE TABLE IF NOT EXISTS inbox_team_runs (task_id TEXT NOT NULL, "
                "workflow TEXT NOT NULL, report TEXT NOT NULL, "
                "PRIMARY KEY (task_id, workflow))"
            )
            con.commit()
        finally:
            con.close()

    def _connect(self):
        con = sqlite3.connect(self.path, timeout=5)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA secure_delete=ON")
        return con

    @staticmethod
    def receipt(row):
        return {
            "id": row["id"],
            "status": "queued_no_execution",
            "created_at": row["created_at"],
        }

    def receipt_with_result(self, con, row):
        receipt = self.receipt(row)
        result = con.execute(
            "SELECT * FROM inbox_results WHERE task_id=?", (row["id"],)
        ).fetchone()
        if result:
            receipt.update(
                status="prepared_local",
                result={
                    "kind": result["kind"],
                    "text": result["result"],
                    "prepared_at": result["prepared_at"],
                },
            )
        return receipt

    def add(self, task_id, title, description):
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT * FROM inbox WHERE id=?", (task_id,)).fetchone()
            if row:
                if (row["title"], row["description"]) != (title, description):
                    return {"error": "id_conflict"}, 409
                return self.receipt_with_result(con, row), 200
            if con.execute("SELECT COUNT(*) FROM inbox").fetchone()[0] >= MAX_RECORDS:
                return {"error": "inbox_full"}, 429
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            con.execute(
                "INSERT INTO inbox VALUES (?, ?, ?, ?)",
                (task_id, title, description, now),
            )
            con.commit()
            return {
                "id": task_id,
                "status": "queued_no_execution",
                "created_at": now,
            }, 201
        finally:
            con.close()

    def get(self, task_id):
        con = self._connect()
        try:
            row = con.execute("SELECT * FROM inbox WHERE id=?", (task_id,)).fetchone()
            return (
                (self.receipt_with_result(con, row), 200)
                if row
                else ({"error": "not_found"}, 404)
            )
        finally:
            con.close()

    def prepare(self, task_id, kind):
        """Explicit, deterministic preparation; no engine or network call."""
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT * FROM inbox WHERE id=?", (task_id,)).fetchone()
            if not row:
                return {"error": "not_found"}, 404
            existing = con.execute(
                "SELECT kind FROM inbox_results WHERE task_id=?", (task_id,)
            ).fetchone()
            if not existing or existing["kind"] != kind:
                result = local_result(row["title"], row["description"], kind)
                now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                con.execute(
                    "INSERT INTO inbox_results VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(task_id) DO UPDATE SET kind=excluded.kind,"
                    "result=excluded.result,prepared_at=excluded.prepared_at",
                    (task_id, kind, result, now),
                )
                con.commit()
            return self.receipt_with_result(con, row), 200
        finally:
            con.close()

    def team(self, task_id, workflow, execute=False):
        """One bounded run per task/workflow; atomic, idempotent and explicit."""
        con = self._connect()
        try:
            if execute:
                con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT * FROM inbox WHERE id=?", (task_id,)).fetchone()
            if not row:
                return {"error": "not_found"}, 404
            saved = con.execute(
                "SELECT report FROM inbox_team_runs WHERE task_id=? AND workflow=?",
                (task_id, workflow),
            ).fetchone()
            if saved:
                return json.loads(saved["report"]), 200
            if not execute:
                return {"error": "not_found"}, 404
            report = run_team(row["title"], row["description"], workflow)
            report["id"] = task_id
            report["finished_at"] = datetime.now(timezone.utc).isoformat(
                timespec="seconds"
            )
            con.execute(
                "INSERT INTO inbox_team_runs VALUES (?, ?, ?)",
                (task_id, workflow, json.dumps(report, ensure_ascii=False)),
            )
            con.commit()
            return report, 201
        finally:
            con.close()

    def delete(self, task_id):
        con = self._connect()
        try:
            con.execute("DELETE FROM inbox_team_runs WHERE task_id=?", (task_id,))
            con.execute("DELETE FROM inbox_results WHERE task_id=?", (task_id,))
            con.execute("DELETE FROM inbox WHERE id=?", (task_id,))
            con.commit()
            return {"id": task_id, "status": "deleted"}, 200
        finally:
            con.close()


def local_result(title: str, description: str, kind: str) -> str:
    """Make a short, clearly labelled rule-based template from supplied text."""
    if kind not in LOCAL_TEMPLATES:
        raise ValueError("invalid template")
    start = "Auftrag: " + title + ("\nAngaben: " + description if description else "")
    if kind == "checklist":
        steps = (
            "\n"
            "\n"
            "Checkliste\n"
            "□ Gewünschtes Ergebnis festlegen.\n"
            "□ Fehlende Informationen prüfen.\n"
            "□ Aufgabe in kleine Schritte aufteilen.\n"
            "□ Frist und Zuständigkeit festlegen.\n"
            "□ Ergebnis kontrollieren und dokumentieren."
        )
    elif kind == "content_plan":
        steps = (
            "\n"
            "\n"
            "Content-Entwurf\n"
            "Hook: Was ist das Wichtigste an diesem Thema?\n"
            "0–3 s: Aufmerksamkeit wecken.\n"
            "3–10 s: Thema kurz erklären.\n"
            "10–22 s: Zwei bis drei konkrete Punkte zeigen.\n"
            "22–30 s: Persönliches Fazit und Frage.\n"
            "Vor Veröffentlichung: Fakten und Datenschutz prüfen."
        )
    else:
        steps = (
            "\n"
            "\n"
            "Kurzbriefing\n"
            "Ziel: gewünschten Zustand beschreiben.\n"
            "Priorität: selbst festlegen.\n"
            "Offene Fragen: fehlende Informationen notieren.\n"
            "Nächster Schritt: eine konkrete Aktion planen.\n"
            "Prüfung: benötigte Freigaben vor Umsetzung einholen."
        )
    return (
        start
        + steps
        + "\n\nRegelbasierte Vorlage, keine KI-Anfrage und keine automatische "
        "Ausführung."
    )


def create_router(origin: str, scoped_key: str, db_path, *, team_enabled=False):
    """Separate prefix outside broad API-key auth; every handler has scoped auth.

    Exact Origin is a defence in depth, not the authentication mechanism.
    No user content is returned by GET or included in errors/log messages.
    """
    router = APIRouter(prefix=PREFIX, include_in_schema=False)
    store = Inbox(db_path)

    def authorized(req):
        if req.headers.get("origin") != origin:
            return False
        scheme, _, token = req.headers.get("authorization", "").partition(" ")
        return scheme.lower() == "bearer" and hmac.compare_digest(
            token.encode(), scoped_key.encode()
        )

    @router.get("/capabilities")
    async def capabilities(req: Request):
        if not authorized(req):
            return _response({"error": "unauthorized"}, 401)
        return _response(
            {
                "protocol": 2,
                "ai_execution": False,
                "automatic_execution": False,
                "local_templates": list(LOCAL_TEMPLATES),
                **(
                    {
                        "team_workflows": list(WORKFLOWS),
                        "team_limits": {"agents": MAX_AGENTS, "jobs": MAX_JOBS},
                        "team_requires_explicit_start": True,
                    }
                    if team_enabled
                    else {}
                ),
            }
        )

    @router.post("/tasks")
    async def submit(req: Request):
        if not authorized(req):
            return _response({"error": "unauthorized"}, 401)
        if (
            req.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            != "application/json"
        ):
            return _response({"error": "json_required"}, 415)
        chunks = bytearray()
        async for chunk in req.stream():
            if len(chunks) + len(chunk) > MAX_BODY_BYTES:
                return _response({"error": "request_too_large"}, 413)
            chunks.extend(chunk)
        try:
            data = json.loads(chunks)
        except (ValueError, UnicodeDecodeError):
            return _response({"error": "invalid_json"}, 400)
        if not isinstance(data, dict) or set(data) != {"id", "title", "description"}:
            return _response({"error": "invalid_input"}, 400)
        task_id, title, desc = _id(data["id"]), data["title"], data["description"]
        if (
            not task_id
            or not isinstance(title, str)
            or not isinstance(desc, str)
            or not title.strip()
            or len(title) > MAX_TITLE
            or len(desc) > MAX_DESCRIPTION
        ):
            return _response({"error": "invalid_input"}, 400)
        try:
            result, status = await run_in_threadpool(store.add, task_id, title, desc)
        except sqlite3.Error:
            return _response({"error": "storage_unavailable"}, 503)
        return _response(result, status)

    @router.get("/tasks/{task_id}")
    async def get(req: Request, task_id: str):
        if not authorized(req):
            return _response({"error": "unauthorized"}, 401)
        if not _id(task_id):
            return _response({"error": "not_found"}, 404)
        try:
            result, status = await run_in_threadpool(store.get, task_id)
        except sqlite3.Error:
            return _response({"error": "storage_unavailable"}, 503)
        return _response(result, status)

    @router.post("/tasks/{task_id}/prepare/{kind}")
    async def prepare(req: Request, task_id: str, kind: str):
        if not authorized(req):
            return _response({"error": "unauthorized"}, 401)
        if not _id(task_id) or kind not in LOCAL_TEMPLATES:
            return _response({"error": "invalid_input"}, 400)
        try:
            result, status = await run_in_threadpool(store.prepare, task_id, kind)
        except sqlite3.Error:
            return _response({"error": "storage_unavailable"}, 503)
        return _response(result, status)

    if team_enabled:

        @router.api_route("/tasks/{task_id}/team/{workflow}", methods=["GET", "POST"])
        async def team(req: Request, task_id: str, workflow: str):
            if not authorized(req):
                return _response({"error": "unauthorized"}, 401)
            if not _id(task_id) or workflow not in WORKFLOWS:
                return _response({"error": "invalid_input"}, 400)
            try:
                result, status = await run_in_threadpool(
                    store.team, task_id, workflow, req.method == "POST"
                )
            except sqlite3.Error:
                return _response({"error": "storage_unavailable"}, 503)
            return _response(result, status)

    @router.delete("/tasks/{task_id}")
    async def delete(req: Request, task_id: str):
        if not authorized(req):
            return _response({"error": "unauthorized"}, 401)
        if not _id(task_id):
            return _response({"error": "not_found"}, 404)
        try:
            result, status = await run_in_threadpool(store.delete, task_id)
        except sqlite3.Error:
            return _response({"error": "storage_unavailable"}, 503)
        return _response(result, status)

    return router
