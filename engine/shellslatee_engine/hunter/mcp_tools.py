"""MCP tools for Hunter Mode.

These are only advertised when the MCP server was started against a vault whose
``workspace.json`` says ``{"mode": "hunter"}``. A Study vault sees exactly the
tool list it saw before this feature existed.

Every network-touching tool here goes through :func:`hunter.gate.execute`, so
scope, rate limiting and the ledger apply to an MCP client exactly as they apply
to the desktop app. There is no side door: the probe below calls the gate, and
the gate is the only place a socket is opened.
"""

from __future__ import annotations

import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from . import credentials, gate, hotplug, ledger, ratelimit, resume, skills, workspace
VAULT_PROPERTY = {"type": "string", "description": "Vault (output) folder."}

HUNTER_TOOLS: list[dict[str, Any]] = [
    {
        "name": "hunt_status",
        "description": "Hunter workspace: mode, scope, rate limit, ledger size, blockers.",
        "inputSchema": {"type": "object", "properties": {"out": VAULT_PROPERTY}, "required": ["out"]},
    },
    {
        "name": "hunt_resume",
        "description": "Markdown briefing to resume an interrupted hunt: blockers first, then recent actions.",
        "inputSchema": {"type": "object", "properties": {"out": VAULT_PROPERTY}, "required": ["out"]},
    },
    {
        "name": "hunt_scope_check",
        "description": "Check whether a URL or host is inside the engagement scope, with the reason.",
        "inputSchema": {
            "type": "object",
            "properties": {"out": VAULT_PROPERTY, "target": {"type": "string"}},
            "required": ["out", "target"],
        },
    },
    {
        "name": "hunt_http_probe",
        "description": (
            "Passive HTTP GET against an in-scope target. Scope + rate limit + ledger "
            "enforced. Returns status, headers of interest, body length and a short excerpt."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "out": VAULT_PROPERTY,
                "url": {"type": "string"},
                "method": {"type": "string", "enum": ["GET", "HEAD"], "default": "GET"},
                "include_body": {"type": "boolean", "default": False},
                "timeout": {"type": "number", "default": 15},
                "credential": {"type": "string"},
            },
            "required": ["out", "url"],
        },
    },
    {
        "name": "hunt_ledger",
        "description": "Read the hunt ledger: recent entries, optionally filtered by phase or status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "out": VAULT_PROPERTY,
                "limit": {"type": "integer", "default": 20},
                "phase": {"type": "string"},
                "status": {"type": "string"},
            },
            "required": ["out"],
        },
    },
    {
        "name": "hunt_note",
        "description": (
            "Record operator intent in the ledger. intent='note' annotates; "
            "intent='approve' with approve_action unblocks a state-changing action."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "out": VAULT_PROPERTY,
                "intent": {"type": "string", "default": "note"},
                "message": {"type": "string"},
                "approve_action": {"type": "string"},
            },
            "required": ["out", "message"],
        },
    },
    {
        "name": "hunt_mark_unblocked",
        "description": "Mark a blocked action as resolved after the human completes the manual step.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "out": VAULT_PROPERTY,
                "action_id": {"type": "string"},
                "note": {"type": "string"},
            },
            "required": ["out", "action_id"],
        },
    },
    {
        "name": "hunt_skills",
        "description": "List available hunter skills, or load one by name to get its full Markdown body.",
        "inputSchema": {
            "type": "object",
            "properties": {"out": VAULT_PROPERTY, "name": {"type": "string"}},
            "required": ["out"],
        },
    },
    {
        "name": "hunt_plugins",
        "description": "List hot-reloadable hunter plugins, or call one by tool name.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "out": VAULT_PROPERTY,
                "call": {"type": "string"},
                "target": {"type": "string"},
                "params": {"type": "object"},
            },
            "required": ["out"],
        },
    },
    {
        "name": "hunt_credentials",
        "description": (
            "List credential metadata, register one, or remove one. Secrets go to the OS "
            "keychain; if no keychain exists the credential is marked manual and resolved "
            "from SHELLSLATEE_CRED_<LABEL> at use time. A secret is never written to disk."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "out": VAULT_PROPERTY,
                "op": {"type": "string", "enum": ["list", "register", "remove"], "default": "list"},
                "label": {"type": "string"},
                "kind": {"type": "string"},
                "secret": {"type": "string"},
                "username": {"type": "string"},
                "expires_at": {"type": "string"},
                "note": {"type": "string"},
            },
            "required": ["out"],
        },
    },
    {
        "name": "hunt_captcha",
        "description": (
            "Solve a CAPTCHA image. Pass the image as base64 (data: URI tolerated). The OCR "
            "space toandev/OCR-for-Captcha is tried first, then tesseract locally. The attempt "
            "is ledgered like any other action. This only reads the picture; it never submits "
            "a form."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "out": VAULT_PROPERTY,
                "image": {"type": "string", "description": "base64 of the PNG/JPEG, data: URI tolerated"},
                "provider": {"type": "string", "enum": ["hf:toandev/OCR-for-Captcha", "local"]},
            },
            "required": ["out", "image"],
        },
    },
    {
        "name": "hunt_tempmail",
        "description": (
            "Create or read a throwaway inbox for a verification email, then wait for the "
            "code. op=create makes an address, op=status shows the current inbox, op=wait "
            "polls it for a verification code (subject filter optional). The address survives "
            "a restart. The code is returned to you, never stored."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "out": VAULT_PROPERTY,
                "op": {"type": "string", "enum": ["create", "status", "wait"], "default": "status"},
                "timeout": {"type": "number", "default": 180},
                "subject": {"type": "string"},
            },
            "required": ["out"],
        },
    },
]


class HunterToolError(RuntimeError):
    pass


def _vault(args: dict) -> Path:
    raw = args.get("out")
    if not isinstance(raw, str) or not raw.strip():
        raise HunterToolError("'out' (vault folder) is required")
    path = Path(raw).expanduser().resolve()
    if not path.is_dir():
        raise HunterToolError(f"vault folder not found: {raw}")
    return path


def _hunter(args: dict) -> Path:
    vault = _vault(args)
    if not workspace.is_hunter(vault):
        raise HunterToolError(
            "hunter mode is not enabled for this vault "
            "(set .shellslatee/workspace.json to {\"mode\": \"hunter\"})"
        )
    return vault


# ---- handlers --------------------------------------------------------------

def tool_status(args: dict) -> Any:
    vault = _vault(args)
    config = workspace.load_workspace(vault)
    rows = ledger.effective(ledger.read_entries(vault))
    return {
        "vault": str(vault),
        "mode": config["mode"],
        "hunter": config["mode"] == workspace.MODE_HUNTER,
        "scope": config["scope"],
        "rate_limit": config["rate_limit"],
        "ledger_entries": len(rows),
        "log_bytes": ledger.size_bytes(vault),
        "pending": len(ledger.pending(vault)),
        "skills": len(skills.list_skills(vault)),
        "plugins": len(hotplug.list_plugins(vault)),
        "credentials": credentials.status(vault),
        "limiter": ratelimit.for_vault(vault).snapshot(),
    }


def tool_resume(args: dict) -> Any:
    vault = _vault(args)
    return {"markdown": resume.text(vault), "brief": resume.brief(vault)}


def tool_scope_check(args: dict) -> Any:
    from . import scope as scope_mod

    vault = _vault(args)
    target = str(args.get("target") or "")
    if not target:
        raise HunterToolError("'target' is required")
    return scope_mod.explain(target, vault)


def _probe(
    url: str, method: str, timeout: float, include_body: bool, headers: dict[str, str] | None = None
) -> dict:
    merged = {"User-Agent": "shellslatee-hunter/1"}
    merged.update(headers or {})
    request = urllib.request.Request(url, method=method, headers=merged)
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = b"" if method == "HEAD" else response.read(65_536)
            headers = {key.lower(): value for key, value in response.headers.items()}
            wanted = {
                key: headers[key]
                for key in (
                    "server",
                    "content-type",
                    "content-length",
                    "location",
                    "x-powered-by",
                    "strict-transport-security",
                    "content-security-policy",
                    "x-frame-options",
                )
                if key in headers
            }
            return {
                "url": url,
                "status": response.status,
                "reason": response.reason,
                "headers": wanted,
                "bytes": len(body),
                "elapsed_ms": int((time.monotonic() - started) * 1000),
                "body": body[:2048].decode("utf-8", "replace") if include_body else None,
                "truncated": len(body) >= 65_536,
            }
    except urllib.error.HTTPError as exc:
        return {
            "url": url,
            "status": exc.code,
            "reason": str(exc.reason),
            "headers": {},
            "bytes": 0,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "body": None,
            "error": "http_error",
        }
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {
            "url": url,
            "status": None,
            "reason": type(exc).__name__,
            "headers": {},
            "bytes": 0,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "body": None,
            "error": str(exc)[:300],
        }


def tool_http_probe(args: dict) -> Any:
    vault = _hunter(args)
    url = str(args.get("url") or "")
    if not url:
        raise HunterToolError("'url' is required")
    method = str(args.get("method") or "GET").upper()
    if method not in {"GET", "HEAD"}:
        raise HunterToolError("only GET and HEAD are passive and permitted")
    timeout = float(args.get("timeout") or 15)
    include_body = bool(args.get("include_body"))
    credential = args.get("credential") if isinstance(args.get("credential"), str) else None

    headers: dict[str, str] = {}
    if credential:
        resolved = credentials.get(vault, credential)
        if resolved["kind"] == "bearer":
            headers["Authorization"] = f"Bearer {resolved['secret']}"
        elif resolved["kind"] == "basic":
            import base64

            pair = f"{resolved.get('username') or ''}:{resolved['secret']}".encode()
            headers["Authorization"] = "Basic " + base64.b64encode(pair).decode()
        elif resolved["kind"] == "cookie":
            headers["Cookie"] = resolved["secret"]
        elif resolved["kind"] == "api_key":
            headers["X-API-Key"] = resolved["secret"]

    def run() -> dict:
        return _probe(url, method, timeout, include_body, headers)

    result = gate.execute(
        vault,
        action="http_probe",
        phase="recon",
        function=run,
        target=url,
        inputs={"url": url, "method": method, "credential": credential},
        credential=credential,
        resume_hint=f"Re-probe {url} once the blocker is cleared.",
    )
    return result["result"]


def tool_ledger(args: dict) -> Any:
    vault = _vault(args)
    limit = int(args.get("limit") or 20)
    phase = args.get("phase")
    status = args.get("status")
    rows = ledger.effective(ledger.read_entries(vault))
    if isinstance(phase, str) and phase:
        rows = [row for row in rows if row.get("phase") == phase]
    if isinstance(status, str) and status:
        rows = [row for row in rows if row.get("status") == status]
    return {"count": len(rows), "entries": rows[-max(1, limit):]}


def tool_note(args: dict) -> Any:
    vault = _hunter(args)
    message = str(args.get("message") or "")
    if not message:
        raise HunterToolError("'message' is required")
    intent = str(args.get("intent") or "note")
    extra = {}
    approve_target = args.get("approve_action")
    if isinstance(approve_target, str) and approve_target:
        extra["approve_action"] = approve_target
    return gate.note(vault, intent, message, **extra)


def tool_mark_unblocked(args: dict) -> Any:
    vault = _hunter(args)
    action_id = str(args.get("action_id") or "")
    if not action_id:
        raise HunterToolError("'action_id' is required")
    return ledger.mark_unblocked(vault, action_id, str(args.get("note") or ""))


def tool_skills(args: dict) -> Any:
    vault = _vault(args)
    name = args.get("name")
    if isinstance(name, str) and name.strip():
        return skills.load_skill(vault, name.strip())
    return {"skills": skills.list_skills(vault)}


def tool_plugins(args: dict) -> Any:
    vault = _vault(args)
    tool = args.get("call")
    if isinstance(tool, str) and tool.strip():
        return hotplug.call(
            vault,
            tool.strip(),
            target=args.get("target") if isinstance(args.get("target"), str) else None,
            params=args.get("params") if isinstance(args.get("params"), dict) else {},
        )
    return {"plugins": hotplug.list_plugins(vault)}


def tool_credentials(args: dict) -> Any:
    vault = _vault(args)
    op = str(args.get("op") or "list")
    if op == "list":
        return {"status": credentials.status(vault), "credentials": credentials.list_credentials(vault)}
    if op == "remove":
        label = str(args.get("label") or "")
        if not label:
            raise HunterToolError("'label' is required")
        return {"removed": credentials.remove(vault, label)}
    if op == "register":
        label = str(args.get("label") or "")
        if not label:
            raise HunterToolError("'label' is required")
        return credentials.register(
            vault,
            label,
            kind=str(args.get("kind") or "bearer"),
            secret=args.get("secret") if isinstance(args.get("secret"), str) else None,
            username=args.get("username") if isinstance(args.get("username"), str) else None,
            expires_at=args.get("expires_at") if isinstance(args.get("expires_at"), str) else None,
            note=args.get("note") if isinstance(args.get("note"), str) else None,
        )
    raise HunterToolError(f"unknown op: {op}")


def tool_captcha(args: dict) -> Any:
    vault = _hunter(args)
    image = args.get("image")
    if not isinstance(image, str) or not image.strip():
        raise HunterToolError("'image' (base64) is required")
    from . import captcha

    provider = args.get("provider")
    return captcha.solve_vault(
        vault,
        captcha.from_b64(image),
        provider=provider if isinstance(provider, str) and provider.strip() else None,
    )


def tool_tempmail(args: dict) -> Any:
    vault = _hunter(args)
    op = str(args.get("op") or "status")
    from . import tempmail

    if op == "create":
        return tempmail.open_inbox(vault)
    if op == "wait":
        return tempmail.await_code(
            vault,
            timeout=float(args.get("timeout") or 180),
            subject_contains=str(args.get("subject") or "") or None,
        )
    return tempmail.status(vault)


HUNTER_HANDLERS: dict[str, Callable[[dict], Any]] = {
    "hunt_status": tool_status,
    "hunt_resume": tool_resume,
    "hunt_scope_check": tool_scope_check,
    "hunt_http_probe": tool_http_probe,
    "hunt_ledger": tool_ledger,
    "hunt_note": tool_note,
    "hunt_mark_unblocked": tool_mark_unblocked,
    "hunt_skills": tool_skills,
    "hunt_plugins": tool_plugins,
    "hunt_credentials": tool_credentials,
    "hunt_captcha": tool_captcha,
    "hunt_tempmail": tool_tempmail,
}


def tools_for(vault: Path | None) -> list[dict[str, Any]]:
    """The hunter tool list, or nothing when the vault is not in hunter mode."""
    if vault is None:
        return []
    try:
        if not workspace.is_hunter(vault):
            return []
    except OSError:
        return []
    return HUNTER_TOOLS
