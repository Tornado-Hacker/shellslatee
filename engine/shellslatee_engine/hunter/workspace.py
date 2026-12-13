"""``<vault>/.shellslatee/workspace.json`` — the switch between Study and Hunter.

A read never writes. That matters: opening a Study vault must not leave a new
file behind, and a user who has never touched Hunter Mode should be able to diff
their vault before and after a read and see nothing changed.

The file is optional. Absence means ``{"mode": "study"}`` in memory only.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .util import atomic_write, hunter_dir

MODE_STUDY = "study"
MODE_HUNTER = "hunter"
MODES = (MODE_STUDY, MODE_HUNTER)

DEFAULT_SCOPE: dict[str, list[str]] = {
    "allowed_domains": [],
    "out_of_scope": [],
    "asset_types": [],
    "banned_tests": [],
}

DEFAULT_RATE_LIMIT: dict[str, int] = {
    "requests_per_minute": 30,
    "concurrency": 2,
    "delay_ms": 500,
}

# Upper bounds are a safety rail, not a preference: a rate limit of a million
# requests a minute is indistinguishable from having none, and the point of the
# object is that the tool cannot be talked into flooding a target.
RATE_LIMIT_BOUNDS = {
    "requests_per_minute": (1, 600),
    "concurrency": (1, 16),
    "delay_ms": (0, 60_000),
}


def workspace_path(vault: Path) -> Path:
    return hunter_dir(vault) / "workspace.json"


def workspace_exists(vault: Path) -> bool:
    return workspace_path(vault).is_file()


def default_workspace() -> dict[str, Any]:
    return {
        "mode": MODE_STUDY,
        "scope": {key: list(value) for key, value in DEFAULT_SCOPE.items()},
        "rate_limit": dict(DEFAULT_RATE_LIMIT),
        # Optional second vault whose skills/ folder is merged into every
        # list_skills() call. Kept here rather than in the desktop config so the
        # MCP server can resolve it without Tauri running.
        "global_arsenal": "",
    }


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    seen: list[str] = []
    for item in value:
        if isinstance(item, str):
            text = item.strip()
            if text and text not in seen:
                seen.append(text)
    return seen


def _int_in(value: Any, key: str) -> int:
    low, high = RATE_LIMIT_BOUNDS[key]
    default = DEFAULT_RATE_LIMIT[key]
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def normalize(payload: Any) -> dict[str, Any]:
    """Coerce anything into a valid workspace object.

    A malformed or partial file degrades to defaults instead of raising: a typo
    in one field must not make the whole vault unopenable.
    """
    result = default_workspace()
    if not isinstance(payload, dict):
        return result

    mode = payload.get("mode")
    if isinstance(mode, str) and mode.strip().lower() in MODES:
        result["mode"] = mode.strip().lower()

    scope = payload.get("scope")
    if isinstance(scope, dict):
        for key in DEFAULT_SCOPE:
            result["scope"][key] = _string_list(scope.get(key))

    rate = payload.get("rate_limit")
    if isinstance(rate, dict):
        for key in DEFAULT_RATE_LIMIT:
            if key in rate:
                result["rate_limit"][key] = _int_in(rate.get(key), key)
    return result


def load_workspace(vault: Path) -> dict[str, Any]:
    """Read the workspace config. Never writes, never raises."""
    path = workspace_path(vault)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default_workspace()
    return normalize(payload)


def save_workspace(vault: Path, payload: Any) -> dict[str, Any]:
    """Validate, persist, and return the normalized object."""
    normalized = normalize(payload)
    text = json.dumps(normalized, indent=2, sort_keys=True) + "\n"
    atomic_write(workspace_path(vault), text)
    return normalized


def ensure_workspace(vault: Path, mode: str = MODE_STUDY) -> dict[str, Any]:
    """Create the file if it is missing; leave an existing one alone."""
    if workspace_exists(vault):
        return load_workspace(vault)
    payload = default_workspace()
    if mode in MODES:
        payload["mode"] = mode
    return save_workspace(vault, payload)


def mode(vault: Path) -> str:
    return load_workspace(vault)["mode"]


def is_hunter(vault: Path) -> bool:
    return load_workspace(vault)["mode"] == MODE_HUNTER


def scope(vault: Path) -> dict[str, list[str]]:
    return load_workspace(vault)["scope"]


def rate_limit(vault: Path) -> dict[str, int]:
    return load_workspace(vault)["rate_limit"]
