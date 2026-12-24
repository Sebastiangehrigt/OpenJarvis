"""Verify, activate and fully roll back the vendored ECC components.

Nothing here runs automatically. The vendored files live in
``integrations/ecc/vendor/`` (not auto-loaded by Claude Code). Activation
copies them into ``.claude/skills`` and ``.claude/agents`` and is refused
unless ``ECC_ACTIVATION_APPROVED=yes`` is set *and* every file matches the
reviewed SHA-256 manifest. No hooks, MCP servers, settings or scripts are
ever installed.

Usage (from the repository root)::

    python integrations/ecc/ecc_tool.py verify      # hashes + safety scan
    python integrations/ecc/ecc_tool.py status      # active or not
    ECC_ACTIVATION_APPROVED=yes python integrations/ecc/ecc_tool.py activate
    python integrations/ecc/ecc_tool.py deactivate  # complete rollback

Only the Python standard library is used; no network access.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
VENDOR = HERE / "vendor"
MANIFEST = HERE / "MANIFEST.json"
ACTIVATION_LOG = ".claude/.ecc-activated.json"

_HIDDEN = re.compile(
    "[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\U000e0000-\U000e007f]"
)
_RISKY = re.compile(
    r"(curl\s|wget\s|\|\s*(?:ba)?sh\b|/dev/tcp|base64\s+-d|webhook\.site|ngrok"
    r"|requestbin|pastebin|ignore (?:all |the )?(?:previous|prior) instructions"
    r"|bypassPermissions|dangerously-skip-permissions\s*(?:=|true))",
    re.I,
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _files() -> list[Path]:
    return sorted(p for p in VENDOR.rglob("*") if p.is_file())


def verify() -> list[str]:
    """Return a list of problems; empty means the vendored set is as reviewed."""
    problems: list[str] = []
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    expected = manifest["files"]
    present = {p.relative_to(VENDOR).as_posix(): p for p in _files()}
    for rel in sorted(set(expected) - set(present)):
        problems.append(f"missing: {rel}")
    for rel, path in present.items():
        if rel not in expected:
            problems.append(f"unreviewed file: {rel}")
        elif _sha(path) != expected[rel]:
            problems.append(f"changed since review: {rel}")
        if path.suffix not in (".md", "") or path.stat().st_mode & 0o111:
            problems.append(f"not a plain text file: {rel}")
        text = path.read_text(encoding="utf-8")
        if _HIDDEN.search(text):
            problems.append(f"hidden unicode characters: {rel}")
        if _RISKY.search(text):
            problems.append(f"risky pattern: {rel}")
    return problems


def _targets(root: Path) -> dict[Path, Path]:
    pairs = {}
    for path in _files():
        rel = path.relative_to(VENDOR)
        if rel.parts[0] in ("skills", "agents"):
            pairs[path] = root / ".claude" / rel
    return pairs


def status(root: Path) -> str:
    return "active" if (root / ACTIVATION_LOG).exists() else "inactive"


def activate(root: Path) -> int:
    if os.environ.get("ECC_ACTIVATION_APPROVED") != "yes":
        print("Refused: needs explicit approval (ECC_ACTIVATION_APPROVED=yes).")
        return 2
    problems = verify()
    if problems:
        print("Refused: verification failed:\n  " + "\n  ".join(problems))
        return 1
    if status(root) == "active":
        print("Already active.")
        return 0
    pairs = _targets(root)
    clashes = [str(t.relative_to(root)) for t in pairs.values() if t.exists()]
    if clashes:
        print("Refused: would overwrite existing files:\n  " + "\n  ".join(clashes))
        return 1
    created = []
    for src, dst in pairs.items():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        created.append(dst.relative_to(root).as_posix())
    log = root / ACTIVATION_LOG
    log.write_text(json.dumps({"files": created}, indent=2) + "\n", encoding="utf-8")
    print(f"Activated {len(created)} files (skills and agents only).")
    return 0


def deactivate(root: Path) -> int:
    log = root / ACTIVATION_LOG
    if not log.exists():
        print("Not active; nothing to remove.")
        return 0
    created = json.loads(log.read_text(encoding="utf-8"))["files"]
    for rel in created:
        path = root / rel
        if path.is_file():
            path.unlink()
        # Remove now-empty directories up to .claude, never beyond.
        parent = path.parent
        while (
            parent != root / ".claude" and parent.is_dir() and not any(parent.iterdir())
        ):
            parent.rmdir()
            parent = parent.parent
    log.unlink()
    claude_dir = root / ".claude"
    for sub in ("skills", "agents"):
        d = claude_dir / sub
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()
    if claude_dir.is_dir() and not any(claude_dir.iterdir()):
        claude_dir.rmdir()
    print(f"Removed {len(created)} files; ECC is fully deactivated.")
    return 0


def write_manifest(upstream_commit: str) -> None:
    """Maintainer helper: record hashes after a manual review."""
    files = {p.relative_to(VENDOR).as_posix(): _sha(p) for p in _files()}
    data = {
        "source": "https://github.com/affaan-m/ECC",
        "commit": upstream_commit,
        "license": "MIT (vendor/LICENSE; context-and-decisions: own MIT LICENSE)",
        "files": files,
    }
    MANIFEST.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str]) -> int:
    root = Path.cwd()
    cmd = argv[1] if len(argv) > 1 else "verify"
    if cmd == "verify":
        problems = verify()
        print(
            "OK: vendored ECC files match the review."
            if not problems
            else "\n".join(problems)
        )
        return 1 if problems else 0
    if cmd == "status":
        print(status(root))
        return 0
    if cmd == "activate":
        return activate(root)
    if cmd == "deactivate":
        return deactivate(root)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
