"""Tests for encrypted GitHub-release backups (``openjarvis.server.persistence``)."""

from __future__ import annotations

import io
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest

from openjarvis.server.persistence import (
    ASSET_PREFIX,
    BackupError,
    BackupManager,
    GitHubReleaseStore,
    create_archive,
    decrypt_stream,
    encrypt_stream,
    extract_archive,
)

TOKEN = "ghp_test_token"
REPO = "me/openjarvis-data"


class FakeGitHub:
    """In-memory stand-in for the parts of the GitHub Releases API we use."""

    def __init__(self) -> None:
        self.release: Dict[str, Any] | None = None
        self.assets: Dict[int, Dict[str, Any]] = {}
        self.blobs: Dict[int, bytes] = {}
        self.next_id = 100
        self.storage_auth_headers: List[str | None] = []
        self.lock = threading.Lock()

    def handler(self, request: httpx.Request) -> httpx.Response:
        host, path, method = request.url.host, request.url.path, request.method
        if host == "objects.example-storage.com":
            # Signed storage URL: must never receive the GitHub token.
            self.storage_auth_headers.append(request.headers.get("authorization"))
            asset_id = int(path.rsplit("/", 1)[-1])
            return httpx.Response(200, content=self.blobs[asset_id])
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        base = f"/repos/{REPO}/releases"
        if method == "GET" and path == f"{base}/tags/openjarvis-backup":
            if self.release is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json=self.release)
        if method == "POST" and path == base and host == "api.github.com":
            body = json.loads(request.content)
            assert body["tag_name"] == "openjarvis-backup"
            self.release = {"id": 7, "tag_name": body["tag_name"]}
            return httpx.Response(201, json=self.release)
        if method == "GET" and path == f"{base}/7/assets":
            return httpx.Response(200, json=list(self.assets.values()))
        if method == "POST" and host == "uploads.github.com":
            assert path == f"{base}/7/assets"
            assert request.headers["content-type"] == "application/octet-stream"
            data = request.read()
            assert int(request.headers["content-length"]) == len(data)
            with self.lock:
                self.next_id += 1
                asset_id = self.next_id
            asset = {
                "id": asset_id,
                "name": request.url.params["name"],
                "size": len(data),
            }
            self.assets[asset_id] = asset
            self.blobs[asset_id] = data
            return httpx.Response(201, json=asset)
        if path.startswith(f"{base}/assets/"):
            asset_id = int(path.rsplit("/", 1)[-1])
            if method == "GET":
                assert request.headers["accept"] == "application/octet-stream"
                return httpx.Response(
                    302,
                    headers={
                        "location": f"https://objects.example-storage.com/blob/{asset_id}"
                    },
                )
            if method == "DELETE":
                self.assets.pop(asset_id, None)
                self.blobs.pop(asset_id, None)
                return httpx.Response(204)
        return httpx.Response(500, json={"unexpected": f"{method} {host}{path}"})


def _manager(home: Path, gh: FakeGitHub, key: str = "s3cret", **kw) -> BackupManager:
    store = GitHubReleaseStore(REPO, TOKEN, transport=httpx.MockTransport(gh.handler))
    return BackupManager(home, store, key, repo=REPO, **kw)


def _make_home(home: Path) -> None:
    home.mkdir(parents=True)
    (home / "config.toml").write_text('[engine]\ndefault = "cloud"\n')
    conn = sqlite3.connect(home / "agents.db")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE agents (id TEXT, schedule TEXT)")
    conn.execute("INSERT INTO agents VALUES ('digest', '0 7 * * *')")
    conn.commit()  # stays in the WAL file while the connection is open
    (home / "logs").mkdir()
    (home / "logs" / "server.log").write_text("noise")
    return conn


def test_encryption_roundtrip_and_wrong_key():
    payload = (b"x" * (1024 * 1024 + 123)) + b"tail"
    enc = io.BytesIO()
    encrypt_stream(io.BytesIO(payload), enc, "pass")
    assert payload[:64] not in enc.getvalue()

    out = io.BytesIO()
    decrypt_stream(io.BytesIO(enc.getvalue()), out, "pass")
    assert out.getvalue() == payload

    with pytest.raises(BackupError, match="cannot decrypt"):
        decrypt_stream(io.BytesIO(enc.getvalue()), io.BytesIO(), "wrong")


def test_truncated_archive_is_rejected():
    enc = io.BytesIO()
    encrypt_stream(io.BytesIO(b"a" * (3 * 1024 * 1024)), enc, "pass")
    data = enc.getvalue()
    # Drop the last chunk entirely: the previous chunk is not marked final.
    first_chunk_end = 4 + 16 + 4 + 12 + 1024 * 1024 + 16
    with pytest.raises(BackupError):
        decrypt_stream(
            io.BytesIO(data[: first_chunk_end * 2 - 20]), io.BytesIO(), "pass"
        )


def test_archive_is_consistent_and_skips_noise(tmp_path):
    home = tmp_path / "home"
    conn = _make_home(home)
    archive = tmp_path / "a.tar.gz"
    create_archive(home, archive)
    conn.close()

    restored = tmp_path / "restored"
    extract_archive(archive, restored)
    assert not list(restored.glob("*-wal"))
    rows = (
        sqlite3.connect(restored / "agents.db")
        .execute("SELECT * FROM agents")
        .fetchall()
    )
    assert rows == [("digest", "0 7 * * *")]  # WAL content included
    assert (restored / "config.toml").exists()
    assert not (restored / "logs").exists()


def test_backup_then_restore_on_fresh_container(tmp_path):
    gh = FakeGitHub()
    home = tmp_path / "container1" / ".openjarvis"
    conn = _make_home(home)

    first = _manager(home, gh)
    assert first.restore() == "no_backup"
    assert first.backup_now() is True
    assert first.backup_now() is False  # unchanged → no upload
    conn.close()
    assert len(gh.assets) == 1
    assert next(iter(gh.assets.values()))["name"].startswith(ASSET_PREFIX)
    assert b"digest" not in next(iter(gh.blobs.values()))  # encrypted at rest

    fresh_home = tmp_path / "container2" / ".openjarvis"
    second = _manager(fresh_home, gh)
    assert second.restore() == "restored"
    rows = sqlite3.connect(fresh_home / "agents.db").execute("SELECT * FROM agents")
    assert rows.fetchall() == [("digest", "0 7 * * *")]
    assert gh.storage_auth_headers == [None]  # token not leaked to storage host


def test_wrong_key_disables_backups_to_protect_snapshots(tmp_path):
    gh = FakeGitHub()
    home = tmp_path / "h1"
    _make_home(home).close()
    _manager(home, gh, key="right").backup_now(force=True)

    other = _manager(tmp_path / "h2", gh, key="wrong")
    assert other.restore() == "failed"
    assert other.status.enabled is False
    (tmp_path / "h2").mkdir(exist_ok=True)
    (tmp_path / "h2" / "x.txt").write_text("new")
    assert other.backup_now(force=True) is False
    assert len(gh.assets) == 1  # the good snapshot was not replaced


def test_old_snapshots_are_pruned(tmp_path):
    gh = FakeGitHub()
    home = tmp_path / "home"
    _make_home(home).close()
    manager = _manager(home, gh, keep=2)
    for i in range(4):
        (home / "note.txt").write_text(str(i))
        assert manager.backup_now(force=True)
    assert len(gh.assets) == 2
    names = sorted(a["name"] for a in gh.assets.values())
    restored = _manager(tmp_path / "r", gh)
    assert restored.restore() == "restored"
    assert restored.status.restored_snapshot == names[-1]
    assert (tmp_path / "r" / "note.txt").read_text() == "3"


def test_from_env_requires_all_three(tmp_path, caplog):
    assert BackupManager.from_env(tmp_path, {}) is None
    partial = {
        "OPENJARVIS_BACKUP_GITHUB_REPO": REPO,
        "OPENJARVIS_BACKUP_GITHUB_TOKEN": "t",
    }
    assert BackupManager.from_env(tmp_path, partial) is None
    assert "OPENJARVIS_BACKUP_KEY" in caplog.text

    full = {
        **partial,
        "OPENJARVIS_BACKUP_KEY": "k",
        "OPENJARVIS_BACKUP_INTERVAL_MINUTES": "3",
    }
    manager = BackupManager.from_env(tmp_path, full)
    assert manager is not None and manager.status.interval_minutes == 3.0
    manager.stop(final_backup=False)


def test_status_route_is_served_before_spa_fallback(tmp_path):
    from fastapi.testclient import TestClient

    from openjarvis.core.config import JarvisConfig
    from openjarvis.server.app import create_app
    from openjarvis.server.backup_routes import mount

    cfg = JarvisConfig()
    cfg.analytics.enabled = False
    cfg.traces.enabled = False
    cfg.security.enabled = False

    class _E:
        engine_id = "e"

        def health(self):
            return True

        def list_models(self):
            return []

    app = create_app(_E(), "m", config=cfg)
    gh = FakeGitHub()
    home = tmp_path / "home"
    _make_home(home).close()
    mount(app, _manager(home, gh))

    client = TestClient(app)
    status = client.get("/v1/system/backup")
    assert status.json()["configured"] is True, status.text
    ran = client.post("/v1/system/backup").json()
    assert ran["uploaded"] is True and ran["last_backup_name"].startswith(ASSET_PREFIX)


def test_shutdown_hook_takes_final_snapshot(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from openjarvis.server.backup_routes import mount

    gh = FakeGitHub()
    home = tmp_path / "home"
    _make_home(home).close()
    manager = _manager(home, gh)
    manager.backup_now()
    (home / "late-change.txt").write_text("written just before SIGTERM")

    app = FastAPI()
    mount(app, manager)
    with TestClient(app):
        pass  # leaving the context runs the shutdown phase

    assert len(gh.assets) == 2
    manager.stop()  # second call is a no-op
    restored = _manager(tmp_path / "fresh", gh)
    assert restored.restore() == "restored"
    assert (tmp_path / "fresh" / "late-change.txt").exists()
