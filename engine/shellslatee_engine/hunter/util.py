"""Small shared helpers for the hunter layer.

Deliberately dependency-free: the engine ships with ``dependencies = []`` and
the hunter layer keeps that promise. Nothing here talks to the network.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HUNTER_DIR_NAME = ".shellslatee"
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def utc_now() -> str:
    """RFC 3339 UTC timestamp with a ``Z`` suffix, second precision."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_utc(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def vault_id(vault: Path) -> str:
    """Stable, non-reversible id used as a keyring namespace.

    Derived from the absolute vault path so the same vault keeps the same
    namespace across restarts, without putting the path itself into a keyring
    key where it would be readable by any local process.
    """
    absolute = str(Path(vault).expanduser().resolve())
    return hashlib.sha256(absolute.encode("utf-8")).hexdigest()[:12]


def hunter_dir(vault: Path) -> Path:
    return Path(vault) / HUNTER_DIR_NAME


def safe_name(text: str, fallback: str = "action", limit: int = 64) -> str:
    """Collapse arbitrary text into something safe for a filename or key."""
    cleaned = SAFE_NAME_RE.sub("_", str(text or "")).strip("._-")
    return (cleaned or fallback)[:limit]


def atomic_write(path: Path, text: str) -> None:
    """Write-then-rename so a crash never leaves a half-written file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def ensure_private_dir(path: Path) -> Path:
    """Create a directory only the owner can list.

    Credential and ledger material lives here. On Windows the mode bits are
    ignored, which is fine: the app's key material is sealed by the OS store or
    by the encrypted file fallback, never chmod.
    """
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except (OSError, NotImplementedError):
        pass
    return path
