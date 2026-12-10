"""Durable OpenJarvis state on hosts with an ephemeral filesystem.

Free container hosts such as Render's free web service wipe the filesystem on
every restart, deploy or spin-down. This module keeps the OpenJarvis home
directory (config, SQLite databases, agent schedules, memory, credentials)
alive across those events by snapshotting it into **encrypted** archives that
are stored as release assets of a private GitHub repository:

* ``restore()`` runs once at ``jarvis serve`` start-up, before anything opens
  the databases, and unpacks the newest snapshot into the home directory.
* A background thread snapshots the directory every few minutes when files
  changed, and ``stop()`` takes a final snapshot on graceful shutdown.
* SQLite files are copied with SQLite's online backup API, so a snapshot is
  consistent even while the server writes.
* Archives are encrypted client-side (AES-256-GCM, key derived from
  ``OPENJARVIS_BACKUP_KEY`` with PBKDF2) before they leave the container.

If a snapshot exists but cannot be restored (wrong key, network error), backups
are disabled for this run so an empty fresh state never overwrites good data.

Environment variables:

``OPENJARVIS_BACKUP_GITHUB_REPO``   ``owner/name`` of a private repository
``OPENJARVIS_BACKUP_GITHUB_TOKEN``  fine-grained token, *Contents: read & write*
``OPENJARVIS_BACKUP_KEY``           encryption passphrase (keep a copy!)
``OPENJARVIS_BACKUP_INTERVAL_MINUTES``  snapshot interval (default 10)
``OPENJARVIS_BACKUP_KEEP``          snapshots to keep (default 5)
``OPENJARVIS_BACKUP_MAX_MB``        refuse snapshots above this size (default 200)
``OPENJARVIS_BACKUP_GITHUB_API_URL`` / ``..._UPLOAD_URL``  GitHub Enterprise
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import sqlite3
import struct
import tarfile
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional

logger = logging.getLogger(__name__)

RELEASE_TAG = "openjarvis-backup"
ASSET_PREFIX = "openjarvis-home-"
ASSET_SUFFIX = ".tar.gz.ojb"

_MAGIC = b"OJB1"
_SALT_LEN = 16
_NONCE_LEN = 12
_CHUNK = 1024 * 1024
_KDF_ITERATIONS = 390_000
_SQLITE_HEADER = b"SQLite format 3\x00"

# Never archived: SQLite side files (the online backup already contains their
# content), logs, caches and transient runtime state.
_EXCLUDED_SUFFIXES = ("-wal", "-shm", "-journal", ".log", ".tmp", ".pid", ".lock")
_EXCLUDED_DIRS = {"logs", "cache", ".cache", "__pycache__", "tmp", ".backup-staging"}


class BackupError(RuntimeError):
    """A snapshot could not be created, uploaded, downloaded or decrypted."""


# ---------------------------------------------------------------------------
# Encryption (streamed, so large archives never sit in memory twice)
# ---------------------------------------------------------------------------


def _derive_key(passphrase: str, salt: bytes) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(), length=32, salt=salt, iterations=_KDF_ITERATIONS
    )
    return kdf.derive(passphrase.encode("utf-8"))


def _aad(index: int, final: bool) -> bytes:
    # Binds every chunk to its position and marks the last one, so chunks
    # cannot be reordered, dropped or truncated without failing decryption.
    return _MAGIC + struct.pack(">Q?", index, final)


def encrypt_stream(src: BinaryIO, dst: BinaryIO, passphrase: str) -> None:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt = os.urandom(_SALT_LEN)
    aes = AESGCM(_derive_key(passphrase, salt))
    dst.write(_MAGIC + salt)
    index = 0
    chunk = src.read(_CHUNK)
    while True:
        nxt = src.read(_CHUNK)
        final = not nxt
        nonce = os.urandom(_NONCE_LEN)
        sealed = aes.encrypt(nonce, chunk, _aad(index, final))
        dst.write(struct.pack(">I", len(sealed)) + nonce + sealed)
        if final:
            return
        chunk, index = nxt, index + 1


def decrypt_stream(src: BinaryIO, dst: BinaryIO, passphrase: str) -> None:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    header = src.read(len(_MAGIC) + _SALT_LEN)
    if len(header) != len(_MAGIC) + _SALT_LEN or not header.startswith(_MAGIC):
        raise BackupError("not an OpenJarvis backup archive")
    aes = AESGCM(_derive_key(passphrase, header[len(_MAGIC) :]))
    index = 0
    while True:
        size_raw = src.read(4)
        if len(size_raw) != 4:
            raise BackupError("backup archive is truncated")
        (size,) = struct.unpack(">I", size_raw)
        nonce = src.read(_NONCE_LEN)
        sealed = src.read(size)
        if len(nonce) != _NONCE_LEN or len(sealed) != size:
            raise BackupError("backup archive is truncated")
        for final in (False, True):
            try:
                dst.write(aes.decrypt(nonce, sealed, _aad(index, final)))
            except InvalidTag:
                continue
            break
        else:
            raise BackupError(
                "cannot decrypt backup (wrong OPENJARVIS_BACKUP_KEY or corrupt file)"
            )
        if final:
            return
        index += 1


# ---------------------------------------------------------------------------
# Snapshot / restore of the home directory
# ---------------------------------------------------------------------------


def _is_excluded(rel: Path) -> bool:
    if any(part in _EXCLUDED_DIRS for part in rel.parts[:-1]):
        return True
    name = rel.name
    return name.endswith(_EXCLUDED_SUFFIXES) or name.startswith(".backup-")


def _iter_files(home: Path):
    for path in sorted(home.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(home)
        if not _is_excluded(rel):
            yield path, rel


def fingerprint(home: Path) -> str:
    """Cheap change detector over names, sizes and mtimes (incl. WAL files)."""
    digest = hashlib.sha256()
    if not home.is_dir():
        return ""
    for path in sorted(home.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(home)
        if any(part in _EXCLUDED_DIRS for part in rel.parts[:-1]):
            continue
        if rel.name.endswith((".log", ".tmp", ".pid", ".lock")):
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        digest.update(f"{rel}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return digest.hexdigest()


def _is_sqlite(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return fh.read(len(_SQLITE_HEADER)) == _SQLITE_HEADER
    except OSError:
        return False


def _copy_sqlite(src: Path, dst: Path) -> None:
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30)
    try:
        target = sqlite3.connect(dst)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()


def create_archive(home: Path, out_path: Path) -> int:
    """Write a consistent ``tar.gz`` of *home* to *out_path*; return file count."""
    count = 0
    with tempfile.TemporaryDirectory(prefix=".backup-staging-") as staging:
        staging_dir = Path(staging)
        for path, rel in _iter_files(home):
            target = staging_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                if _is_sqlite(path):
                    _copy_sqlite(path, target)
                else:
                    shutil.copy2(path, target)
            except (OSError, sqlite3.Error) as exc:
                logger.warning("Backup: skipping %s (%s)", rel, exc)
                continue
            count += 1
        with tarfile.open(out_path, "w:gz") as tar:
            for path in sorted(staging_dir.rglob("*")):
                if path.is_file():
                    tar.add(path, arcname=str(path.relative_to(staging_dir)))
    return count


def extract_archive(archive: Path, home: Path) -> int:
    """Unpack *archive* over *home*; stale SQLite side files are removed."""
    home.mkdir(parents=True, exist_ok=True)
    count = 0
    with tempfile.TemporaryDirectory(dir=home.parent) as tmp:
        tmp_dir = Path(tmp)
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(tmp_dir, filter="data")
        for path in sorted(tmp_dir.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(tmp_dir)
            dest = home / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            for side in ("-wal", "-shm", "-journal"):
                stale = dest.with_name(dest.name + side)
                if stale.exists():
                    stale.unlink()
            os.replace(path, dest)
            count += 1
    return count


# ---------------------------------------------------------------------------
# GitHub release-asset storage
# ---------------------------------------------------------------------------


class GitHubReleaseStore:
    """Stores snapshots as assets of one release in a (private) repository."""

    def __init__(
        self,
        repo: str,
        token: str,
        *,
        api_base: str = "https://api.github.com",
        upload_base: str = "https://uploads.github.com",
        transport: Any = None,
    ) -> None:
        import httpx

        self._repo = repo.strip().strip("/")
        self._api = api_base.rstrip("/")
        self._uploads = upload_base.rstrip("/")
        self._client = httpx.Client(
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "openjarvis-backup",
            },
            timeout=httpx.Timeout(120.0, connect=20.0),
            follow_redirects=True,
            transport=transport,
        )
        self._release_id: Optional[int] = None

    def _check(self, resp: Any, what: str) -> Any:
        if resp.status_code >= 400:
            detail = resp.text[:300]
            raise BackupError(f"GitHub {what} failed: HTTP {resp.status_code} {detail}")
        return resp

    def release_id(self, create: bool) -> Optional[int]:
        if self._release_id is not None:
            return self._release_id
        resp = self._client.get(
            f"{self._api}/repos/{self._repo}/releases/tags/{RELEASE_TAG}"
        )
        if resp.status_code == 404:
            if not create:
                return None
            resp = self._client.post(
                f"{self._api}/repos/{self._repo}/releases",
                json={
                    "tag_name": RELEASE_TAG,
                    "name": "OpenJarvis backups",
                    "body": "Encrypted snapshots of the OpenJarvis home directory. "
                    "Managed automatically; do not edit.",
                    "prerelease": True,
                },
            )
            self._check(resp, "creating the backup release")
        else:
            self._check(resp, "reading the backup release")
        self._release_id = int(resp.json()["id"])
        return self._release_id

    def list_snapshots(self) -> List[Dict[str, Any]]:
        rid = self.release_id(create=False)
        if rid is None:
            return []
        resp = self._check(
            self._client.get(
                f"{self._api}/repos/{self._repo}/releases/{rid}/assets",
                params={"per_page": 100},
            ),
            "listing backups",
        )
        assets = [
            a
            for a in resp.json()
            if a.get("name", "").startswith(ASSET_PREFIX)
            and a.get("name", "").endswith(ASSET_SUFFIX)
        ]
        # Names embed a UTC timestamp, so name order is chronological.
        return sorted(assets, key=lambda a: a["name"], reverse=True)

    def upload(self, path: Path, name: str) -> Dict[str, Any]:
        rid = self.release_id(create=True)
        size = path.stat().st_size
        with path.open("rb") as fh:
            resp = self._client.post(
                f"{self._uploads}/repos/{self._repo}/releases/{rid}/assets",
                params={"name": name},
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(size),
                },
                content=fh,
            )
        return self._check(resp, "uploading the backup").json()

    def download(self, asset: Dict[str, Any], dest: Path) -> None:
        # httpx drops the Authorization header when the API redirects to the
        # signed storage URL on another host.
        with self._client.stream(
            "GET",
            f"{self._api}/repos/{self._repo}/releases/assets/{asset['id']}",
            headers={"Accept": "application/octet-stream"},
        ) as resp:
            if resp.status_code >= 400:
                resp.read()
                self._check(resp, "downloading the backup")
            with dest.open("wb") as fh:
                for block in resp.iter_bytes():
                    fh.write(block)

    def delete(self, asset: Dict[str, Any]) -> None:
        resp = self._client.delete(
            f"{self._api}/repos/{self._repo}/releases/assets/{asset['id']}"
        )
        if resp.status_code not in (204, 404):
            self._check(resp, "deleting an old backup")

    def close(self) -> None:
        self._client.close()


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------


@dataclass
class BackupStatus:
    enabled: bool = True
    repo: str = ""
    restore: str = "not_run"  # restored | no_backup | failed | not_run
    restored_snapshot: Optional[str] = None
    last_backup_at: Optional[float] = None
    last_backup_name: Optional[str] = None
    last_backup_bytes: Optional[int] = None
    last_error: Optional[str] = None
    interval_minutes: float = 10.0
    disabled_reason: Optional[str] = None
    history: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        data = dict(self.__dict__)
        data.pop("history", None)
        for key in ("last_backup_at",):
            if data[key] is not None:
                data[key + "_iso"] = datetime.fromtimestamp(
                    data[key], tz=timezone.utc
                ).isoformat()
        return data


class BackupManager:
    """Restores at start-up and snapshots the OpenJarvis home periodically."""

    def __init__(
        self,
        home: Path,
        store: GitHubReleaseStore,
        passphrase: str,
        *,
        repo: str = "",
        interval_minutes: float = 10.0,
        keep: int = 5,
        max_bytes: int = 200 * 1024 * 1024,
    ) -> None:
        self.home = Path(home)
        self._store = store
        self._passphrase = passphrase
        self._interval = max(1.0, float(interval_minutes)) * 60.0
        self._keep = max(1, int(keep))
        self._max_bytes = max_bytes
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_fingerprint: Optional[str] = None
        self._stopped = False
        self.status = BackupStatus(repo=repo, interval_minutes=interval_minutes)

    # -- construction ------------------------------------------------------

    @classmethod
    def from_env(
        cls, home: Path, environ: Optional[Dict[str, str]] = None, **store_kwargs: Any
    ) -> Optional["BackupManager"]:
        env = os.environ if environ is None else environ
        repo = (env.get("OPENJARVIS_BACKUP_GITHUB_REPO") or "").strip()
        token = (env.get("OPENJARVIS_BACKUP_GITHUB_TOKEN") or "").strip()
        key = env.get("OPENJARVIS_BACKUP_KEY") or ""
        if not repo and not token:
            return None
        if not (repo and token and key):
            missing = [
                name
                for name, value in (
                    ("OPENJARVIS_BACKUP_GITHUB_REPO", repo),
                    ("OPENJARVIS_BACKUP_GITHUB_TOKEN", token),
                    ("OPENJARVIS_BACKUP_KEY", key),
                )
                if not value
            ]
            logger.error(
                "Backups disabled: missing %s. Data will NOT survive restarts.",
                ", ".join(missing),
            )
            return None

        def _num(name: str, default: float) -> float:
            try:
                return float(env.get(name) or default)
            except ValueError:
                return default

        api_url = (env.get("OPENJARVIS_BACKUP_GITHUB_API_URL") or "").strip()
        upload_url = (env.get("OPENJARVIS_BACKUP_GITHUB_UPLOAD_URL") or "").strip()
        if api_url:
            store_kwargs.setdefault("api_base", api_url)
        if upload_url:
            store_kwargs.setdefault("upload_base", upload_url)
        store = GitHubReleaseStore(repo, token, **store_kwargs)
        return cls(
            home,
            store,
            key,
            repo=repo,
            interval_minutes=_num("OPENJARVIS_BACKUP_INTERVAL_MINUTES", 10),
            keep=int(_num("OPENJARVIS_BACKUP_KEEP", 5)),
            max_bytes=int(_num("OPENJARVIS_BACKUP_MAX_MB", 200) * 1024 * 1024),
        )

    # -- restore -------------------------------------------------------------

    def restore(self) -> str:
        """Restore the newest readable snapshot. Returns the outcome."""
        try:
            snapshots = self._store.list_snapshots()
        except Exception as exc:
            return self._restore_failed(f"cannot list backups: {exc}")
        if not snapshots:
            self.status.restore = "no_backup"
            logger.info(
                "Backup: no snapshot in %s yet; starting fresh", self.status.repo
            )
            self._last_fingerprint = None
            return "no_backup"

        errors: List[str] = []
        for asset in snapshots:
            try:
                files = self._restore_asset(asset)
            except Exception as exc:
                errors.append(f"{asset.get('name')}: {exc}")
                logger.warning(
                    "Backup: restoring %s failed: %s", asset.get("name"), exc
                )
                continue
            self.status.restore = "restored"
            self.status.restored_snapshot = asset["name"]
            self._last_fingerprint = fingerprint(self.home)
            logger.info("Backup: restored %d files from %s", files, asset["name"])
            return "restored"
        return self._restore_failed("; ".join(errors))

    def _restore_asset(self, asset: Dict[str, Any]) -> int:
        with tempfile.TemporaryDirectory() as tmp:
            enc = Path(tmp) / "snapshot.ojb"
            plain = Path(tmp) / "snapshot.tar.gz"
            self._store.download(asset, enc)
            with enc.open("rb") as src, plain.open("wb") as dst:
                decrypt_stream(src, dst, self._passphrase)
            return extract_archive(plain, self.home)

    def _restore_failed(self, reason: str) -> str:
        # Never let an empty fresh state replace snapshots we could not read.
        self.status.restore = "failed"
        self.status.enabled = False
        self.status.disabled_reason = f"restore failed: {reason}"
        self.status.last_error = reason
        logger.error(
            "Backup: restore failed (%s). Backups are DISABLED for this run to "
            "protect existing snapshots. Fix the cause and restart.",
            reason,
        )
        return "failed"

    # -- backup --------------------------------------------------------------

    def backup_now(self, force: bool = False) -> bool:
        """Snapshot and upload if files changed (or *force*). Returns ``True``
        when a snapshot was uploaded."""
        if not self.status.enabled:
            return False
        with self._lock:
            current = fingerprint(self.home)
            if not force and current == self._last_fingerprint:
                return False
            if not self.home.is_dir():
                return False
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            name = f"{ASSET_PREFIX}{stamp}{ASSET_SUFFIX}"
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    plain = Path(tmp) / "snapshot.tar.gz"
                    enc = Path(tmp) / name
                    create_archive(self.home, plain)
                    if plain.stat().st_size > self._max_bytes:
                        raise BackupError(
                            f"snapshot is {plain.stat().st_size // 1_048_576} MB, "
                            "above OPENJARVIS_BACKUP_MAX_MB"
                        )
                    with plain.open("rb") as src, enc.open("wb") as dst:
                        encrypt_stream(src, dst, self._passphrase)
                    self._store.upload(enc, name)
                    size = enc.stat().st_size
            except Exception as exc:
                self.status.last_error = str(exc)
                logger.error("Backup: snapshot failed: %s", exc)
                return False
            self._last_fingerprint = current
            self.status.last_backup_at = time.time()
            self.status.last_backup_name = name
            self.status.last_backup_bytes = size
            self.status.last_error = None
            logger.info("Backup: uploaded %s (%d bytes)", name, size)
        self._prune()
        return True

    def _prune(self) -> None:
        try:
            for old in self._store.list_snapshots()[self._keep :]:
                self._store.delete(old)
        except Exception as exc:
            logger.warning("Backup: pruning old snapshots failed: %s", exc)

    # -- lifecycle -------------------------------------------------------------

    def start(self) -> None:
        if not self.status.enabled or self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._loop, name="openjarvis-backup", daemon=True
        )
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self.backup_now()
            except Exception:  # pragma: no cover - defensive
                logger.exception("Backup loop error")

    def stop(self, final_backup: bool = True) -> None:
        """Stop the timer and optionally take a last snapshot (idempotent)."""
        if self._stopped:
            return
        self._stopped = True
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        if final_backup:
            self.backup_now()
        self._store.close()


def init_from_env(home: Path) -> Optional[BackupManager]:
    """Create the manager, restore the newest snapshot and start the timer."""
    manager = BackupManager.from_env(home)
    if manager is None:
        return None
    manager.restore()
    manager.start()
    return manager


__all__ = [
    "BackupError",
    "BackupManager",
    "GitHubReleaseStore",
    "create_archive",
    "decrypt_stream",
    "encrypt_stream",
    "extract_archive",
    "fingerprint",
    "init_from_env",
]
