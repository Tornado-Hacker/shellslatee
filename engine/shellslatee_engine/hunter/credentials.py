"""Credential registry: metadata on disk, secrets in the OS keychain.

The split is deliberate. What lives in ``<vault>/.shellslatee/credentials.json``
is *only* metadata — a label, a kind, an optional username, an expiry, a note.
The secret itself is handed to the platform store through :mod:`keychain`, or,
when no store exists, resolved from an environment variable at use time.

Why it is built this way:

* ``credentials.json`` is metadata, but it is still engagement material. It is
  listed in ``.gitignore`` and in the exporter's deny-list, so a vault that is
  zipped, published or shared never carries it. Every export path calls
  :func:`assert_not_exportable` before it walks the tree.
* A secret is never written to the ledger. The ledger records
  ``credential_used: "<label>"`` and nothing else.
* Windows has no non-interactive command-line credential store, so on Windows
  the registry marks the credential ``manual`` and the operator supplies it via
  ``SHELLSLATEE_CRED_<LABEL>`` or by re-registering it inside the app. There is
  no plaintext-secret file anywhere, on any platform, ever.

Expiry is tracked because a stale bearer token in the middle of a hunt is worse
than no token: it produces 401s that look like scope failures.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .. import keychain
from .util import atomic_write, hunter_dir, parse_utc, read_json, safe_name, utc_now, vault_id

KINDS = ("bearer", "basic", "api_key", "cookie", "jwt", "session", "ssh_key", "other")
EXPIRY_SOON = timedelta(hours=24)
ENV_PREFIX = "SHELLSLATEE_CRED_"
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")


class CredentialError(RuntimeError):
    pass


def registry_path(vault: Path) -> Path:
    return hunter_dir(vault) / "credentials.json"


def _empty() -> dict[str, Any]:
    return {"version": 1, "credentials": {}}


def load_registry(vault: Path) -> dict[str, Any]:
    payload = read_json(registry_path(vault), None)
    if not isinstance(payload, dict):
        return _empty()
    credentials = payload.get("credentials")
    if not isinstance(credentials, dict):
        payload["credentials"] = {}
    payload.setdefault("version", 1)
    return payload


def save_registry(vault: Path, payload: dict[str, Any]) -> None:
    text = _dump(payload)
    atomic_write(registry_path(vault), text)


def _dump(payload: dict[str, Any]) -> str:
    import json

    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def _check_label(label: str) -> str:
    cleaned = str(label or "").strip()
    if not LABEL_RE.match(cleaned):
        raise CredentialError(
            "label must be 1-64 characters: letters, digits, space, dot, dash, underscore"
        )
    return cleaned


def _keychain_account(vault: Path, label: str) -> str:
    return f"cred:{vault_id(vault)}:{safe_name(label, 'cred')}"


def _env_name(label: str) -> str:
    return ENV_PREFIX + re.sub(r"[^A-Za-z0-9]+", "_", label).upper()


def _expiry_state(expires_at: str | None) -> str:
    stamp = parse_utc(expires_at)
    if stamp is None:
        return "unknown"
    now = datetime.now(timezone.utc)
    if stamp <= now:
        return "expired"
    if stamp - now <= EXPIRY_SOON:
        return "expiring"
    return "valid"


def register(
    vault: Path,
    label: str,
    *,
    kind: str = "bearer",
    secret: str | None = None,
    username: str | None = None,
    expires_at: str | None = None,
    note: str | None = None,
    manual: bool | None = None,
) -> dict[str, Any]:
    """Add or update a credential. Returns the stored metadata (no secret)."""
    label = _check_label(label)
    kind = kind if kind in KINDS else "other"
    payload = load_registry(vault)
    entry = dict(payload["credentials"].get(label) or {})

    stored = False
    if secret:
        stored = keychain.set(_keychain_account(vault, label), secret)
    if manual is None:
        # No keychain write happened and no explicit instruction: the operator
        # will supply the secret. That is the only honest default when the
        # platform store refused the write.
        manual = not stored and not entry.get("manual")

    entry.update(
        {
            "label": label,
            "kind": kind,
            "username": (username or "").strip(),
            "expires_at": parse_utc(expires_at).isoformat().replace("+00:00", "Z")
            if parse_utc(expires_at)
            else (expires_at or ""),
            "note": (note or "").strip()[:500],
            "manual": bool(manual),
            "env_var": _env_name(label),
            "updated": utc_now(),
        }
    )
    entry.setdefault("created", entry["updated"])
    payload["credentials"][label] = entry
    save_registry(vault, payload)
    return _public(entry)


def _public(entry: dict[str, Any]) -> dict[str, Any]:
    row = dict(entry)
    row["expiry_state"] = _expiry_state(row.get("expires_at"))
    return row


def resolve_secret(vault: Path, label: str) -> tuple[str | None, str]:
    """Return ``(secret, source)``. Source is ``keychain``, ``env`` or ``none``."""
    cleaned = _check_label(label)
    secret = keychain.get(_keychain_account(vault, cleaned))
    if secret:
        return secret, "keychain"
    env = os.environ.get(_env_name(cleaned))
    if env:
        return env, "env"
    return None, "none"


def get(vault: Path, label: str, *, mark: bool = True) -> dict[str, Any]:
    """Resolve one credential for use. Raises when it cannot be resolved."""
    payload = load_registry(vault)
    entry = payload["credentials"].get(_check_label(label))
    if not isinstance(entry, dict):
        raise CredentialError(f"unknown credential: {label}")
    state = _expiry_state(entry.get("expires_at"))
    if state == "expired":
        raise CredentialError(
            f"credential {label!r} expired at {entry.get('expires_at')}; "
            "re-register it before use"
        )
    secret, source = resolve_secret(vault, label)
    if not secret:
        raise CredentialError(
            f"credential {label!r} has no stored secret. Set {_env_name(label)} "
            "or re-register it with a secret."
        )
    if mark:
        entry["last_used"] = utc_now()
        payload["credentials"][label] = entry
        save_registry(vault, payload)
    return {
        "label": entry.get("label", label),
        "kind": entry.get("kind", "other"),
        "username": entry.get("username", ""),
        "secret": secret,
        "source": source,
        "expiry_state": state,
    }


def list_credentials(vault: Path) -> list[dict[str, Any]]:
    """Metadata only. Never resolves or returns a secret."""
    payload = load_registry(vault)
    rows: list[dict[str, Any]] = []
    for label, entry in sorted(payload["credentials"].items()):
        if not isinstance(entry, dict):
            continue
        row = _public(entry)
        secret, source = resolve_secret(vault, label)
        row["configured"] = bool(secret)
        row["source"] = source
        rows.append(row)
    return rows


def needs_attention(vault: Path) -> list[dict[str, Any]]:
    """Expired, expiring, or unconfigured credentials — the resume checklist."""
    return [
        row
        for row in list_credentials(vault)
        if row["expiry_state"] in {"expired", "expiring"} or not row["configured"]
    ]


def remove(vault: Path, label: str) -> bool:
    cleaned = _check_label(label)
    payload = load_registry(vault)
    existed = cleaned in payload["credentials"]
    payload["credentials"].pop(cleaned, None)
    keychain.delete(_keychain_account(vault, cleaned))
    if existed:
        save_registry(vault, payload)
    return existed


def clear(vault: Path) -> int:
    payload = load_registry(vault)
    labels = list(payload["credentials"])
    for label in labels:
        keychain.delete(_keychain_account(vault, label))
    save_registry(vault, _empty())
    return len(labels)


def status(vault: Path) -> dict[str, Any]:
    rows = list_credentials(vault)
    return {
        "backend": keychain.backend_label(),
        "available": keychain.available(),
        "total": len(rows),
        "configured": sum(1 for row in rows if row["configured"]),
        "manual": sum(1 for row in rows if row.get("manual")),
        "expired": sum(1 for row in rows if row["expiry_state"] == "expired"),
        "expiring": sum(1 for row in rows if row["expiry_state"] == "expiring"),
    }


# ---- export guard ----------------------------------------------------------

FORBIDDEN_EXPORT_NAMES = ("credentials.json", "hunt_log.jsonl", "summary_state.json")


def assert_not_exportable(relative_path: str | Path) -> None:
    """Freeze the vault-sharing boundary.

    Called by every export/publish path before a file is copied out. A vault is
    engagement output that gets handed to a client or pushed to a repo; the
    credential registry and the raw hunt log are neither. Raising here is the
    whole mechanism — there is no flag that turns it off.
    """
    parts = Path(relative_path).parts
    lowered = [part.lower() for part in parts]
    if any(name in lowered for name in FORBIDDEN_EXPORT_NAMES):
        raise CredentialError(
            "refusing to export credential/ledger material "
            f"({Path(relative_path).as_posix()}); it never leaves the machine"
        )
    if lowered and lowered[0] == ".shellslatee":
        raise CredentialError(
            "refusing to export the .shellslatee/ working directory "
            "(workspace config, credentials, ledger)"
        )
