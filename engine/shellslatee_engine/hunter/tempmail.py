"""Disposable inboxes for verification email.

A scoped engagement reaches a registration or password-reset form, the form
sends "click this link" or "enter this code", and the operator has no mailbox.
That is the whole use case. This module creates a throwaway inbox, polls it, and
hands back the extracted code so the ledger records the step as completed
instead of blocked on a human.

Providers, in order — all free, no key, no account:

1. ``guerrillamail`` — no signup at all, session token auth, answers any UA. The
   live default.
2. ``mail.tm``      — real accounts, token auth. Currently 403s a bare script UA
   on /domains; retried with browser-shaped Origin/Referer headers.
3. ``1secmail``     — kept as a last resort; it has outages.

The handle is persisted in ``<vault>/.shellslatee/tempmail.json`` so a resumed
session can keep reading the same inbox after a restart. It contains an
ephemeral throwaway password, which is why that file is gitignored alongside the
credential metadata.

Deliberately out of scope of this module: using an inbox to take over someone
else's account. It creates addresses; it does not touch an existing mailbox.
"""

from __future__ import annotations

import json
import random
import re
import string
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import gate
from .util import atomic_write, hunter_dir, read_json, utc_now

UA = "shellslatee-hunter/1"
HTTP_TIMEOUT = 25.0

# Verification codes are 4-8 digits far more often than not, but a handful of
# sites send alphanumeric tokens. Order matters: digits first, then mixed.
CODE_PATTERNS = [
    re.compile(r"\b(\d{6})\b"),
    re.compile(r"\b(\d{5})\b"),
    re.compile(r"\b(\d{4})\b"),
    re.compile(r"\b([A-Z0-9]{6,8})\b"),
]

LINK_PATTERN = re.compile(r"https?://[^\s\"'<>]+")

PROVIDERS = ("guerrillamail", "mail.tm", "1secmail")


class MailError(RuntimeError):
    def __init__(self, message: str, detail: dict | None = None) -> None:
        super().__init__(message)
        self.detail = detail or {}


def _http(
    url: str,
    *,
    method: str = "GET",
    payload: Any = None,
    token: str | None = None,
    timeout: float = HTTP_TIMEOUT,
    extra_headers: dict[str, str] | None = None,
) -> Any:
    data = None
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")[:400]
        except Exception:  # noqa: BLE001
            pass
        raise MailError(f"{method} {url} -> {exc.code}", {"body": body}) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise MailError(f"{method} {url} failed: {exc}") from exc
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")


# ---- handles ---------------------------------------------------------------


def state_path(vault: Path) -> Path:
    return hunter_dir(vault) / "tempmail.json"


def _load(vault: Path) -> dict[str, Any]:
    return read_json(state_path(vault), {}) or {}


def _store(vault: Path, handle: dict[str, Any]) -> dict[str, Any]:
    state = _load(vault)
    state[handle["address"]] = handle
    state["_current"] = handle["address"]
    atomic_write(state_path(vault), json.dumps(state, indent=2, sort_keys=True))
    return handle


def _random_local() -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "hunt" + "".join(random.choice(alphabet) for _ in range(10))


def current(vault: Path) -> dict[str, Any] | None:
    state = _load(vault)
    address = state.get("_current")
    return state.get(address) if address else None


# ---- mail.tm ---------------------------------------------------------------

MAILTM = "https://api.mail.tm"


def _mailtm_create() -> dict[str, Any]:
    headers = {"User-Agent": UA, "Accept": "application/json", "Origin": MAILTM, "Referer": "https://mail.tm/en/"}
    domains = _http(f"{MAILTM}/domains", extra_headers=headers)
    members = (domains or {}).get("hydra:member") or []
    if not members:
        raise MailError("mail.tm returned no domains")
    domain = members[0]["domain"]
    address = f"{_random_local()}@{domain}"
    password = "".join(random.choice(string.ascii_letters + string.digits) for _ in range(18))

    account = _http(f"{MAILTM}/accounts", method="POST", payload={"address": address, "password": password}, extra_headers=headers)
    token = _http(f"{MAILTM}/token", method="POST", payload={"address": address, "password": password}, extra_headers=headers)
    return {
        "provider": "mail.tm",
        "address": address,
        "token": (token or {}).get("token"),
        "account_id": (account or {}).get("id"),
        "created": utc_now(),
    }


def _mailtm_list(handle: dict[str, Any]) -> list[dict[str, Any]]:
    headers = {"User-Agent": UA, "Accept": "application/json", "Origin": MAILTM, "Referer": "https://mail.tm/en/"}
    rows = _http(f"{MAILTM}/messages", token=handle.get("token") or "", extra_headers=headers)
    messages = (rows or {}).get("hydra:member") or []
    return [
        {
            "id": row.get("id"),
            "from": ((row.get("from") or {}).get("address")) or "",
            "subject": row.get("subject") or "",
            "intro": row.get("intro") or "",
            "created": row.get("createdAt") or "",
        }
        for row in messages
    ]


def _mailtm_read(handle: dict[str, Any], message_id: str) -> dict[str, Any]:
    headers = {"User-Agent": UA, "Accept": "application/json", "Origin": MAILTM, "Referer": "https://mail.tm/en/"}
    row = _http(f"{MAILTM}/messages/{message_id}", token=handle.get("token") or "", extra_headers=headers)
    body = row.get("text") or ""
    if not body:
        html = row.get("html") or []
        body = "\n".join(html) if isinstance(html, list) else str(html)
    return {
        "id": message_id,
        "from": ((row.get("from") or {}).get("address")) or "",
        "subject": row.get("subject") or "",
        "body": body,
        "created": row.get("createdAt") or "",
    }


# ---- guerrillamail ---------------------------------------------------------

GUERRILLA = "https://api.guerrillamail.com/ajax.php"


def _guerrilla_create() -> dict[str, Any]:
    data = _http(f"{GUERRILLA}?f=get_email_address&lang=en&agent=shellslatee")
    if not isinstance(data, dict) or not data.get("email_addr"):
        raise MailError("guerrillamail did not return an address")
    return {
        "provider": "guerrillamail",
        "address": data["email_addr"],
        "token": data.get("sid_token"),
        "created": utc_now(),
    }


def _guerrilla_list(handle: dict[str, Any]) -> list[dict[str, Any]]:
    token = urllib.parse.quote(handle.get("token") or "")
    data = _http(f"{GUERRILLA}?f=check_email&seq=0&sid_token={token}")
    rows = (data or {}).get("list") or [] if isinstance(data, dict) else []
    return [
        {
            "id": str(row.get("mail_id")),
            "from": row.get("mail_from") or "",
            "subject": row.get("mail_subject") or "",
            "intro": row.get("mail_excerpt") or "",
            "created": row.get("mail_timestamp") or "",
        }
        for row in rows
    ]


def _guerrilla_read(handle: dict[str, Any], message_id: str) -> dict[str, Any]:
    token = urllib.parse.quote(handle.get("token") or "")
    mid = urllib.parse.quote(str(message_id))
    data = _http(f"{GUERRILLA}?f=fetch_email&email_id={mid}&sid_token={token}")
    if not isinstance(data, dict):
        raise MailError("guerrillamail returned an unexpected payload")
    return {
        "id": str(message_id),
        "from": data.get("mail_from") or "",
        "subject": data.get("mail_subject") or "",
        "body": data.get("mail_body") or "",
        "created": data.get("mail_timestamp") or "",
    }


# ---- 1secmail --------------------------------------------------------------

ONESEC = "https://www.1secmail.com/api/v1/"


def _onesec_create() -> dict[str, Any]:
    domains = _http(f"{ONESEC}?action=getDomainList")
    if not isinstance(domains, list) or not domains:
        raise MailError("1secmail returned no domains")
    address = f"{_random_local()}@{domains[0]}"
    return {"provider": "1secmail", "address": address, "token": None, "created": utc_now()}


def _onesec_split(address: str) -> tuple[str, str]:
    login, _, domain = address.partition("@")
    return login, domain


def _onesec_list(handle: dict[str, Any]) -> list[dict[str, Any]]:
    login, domain = _onesec_split(handle["address"])
    rows = _http(f"{ONESEC}?action=getMessages&login={login}&domain={domain}")
    return [
        {
            "id": str(row.get("id")),
            "from": row.get("from") or "",
            "subject": row.get("subject") or "",
            "intro": "",
            "created": row.get("date") or "",
        }
        for row in (rows or [])
    ]


def _onesec_read(handle: dict[str, Any], message_id: str) -> dict[str, Any]:
    login, domain = _onesec_split(handle["address"])
    row = _http(f"{ONESEC}?action=readMessage&login={login}&domain={domain}&id={message_id}")
    body = (row or {}).get("textBody") or (row or {}).get("body") or ""
    return {
        "id": str(message_id),
        "from": (row or {}).get("from") or "",
        "subject": (row or {}).get("subject") or "",
        "body": body,
        "created": (row or {}).get("date") or "",
    }


# ---- provider dispatch -----------------------------------------------------

_CREATE = {"mail.tm": _mailtm_create, "guerrillamail": _guerrilla_create, "1secmail": _onesec_create}
_LIST = {"mail.tm": _mailtm_list, "guerrillamail": _guerrilla_list, "1secmail": _onesec_list}
_READ = {"mail.tm": _mailtm_read, "guerrillamail": _guerrilla_read, "1secmail": _onesec_read}


def create(provider: str | None = None) -> dict[str, Any]:
    errors: list[dict[str, str]] = []
    for name in ([provider] if provider else PROVIDERS):
        try:
            return _CREATE[name]()
        except KeyError:
            errors.append({"provider": str(name), "error": "unknown provider"})
        except MailError as exc:
            errors.append({"provider": name, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - one provider must not end the chain
            errors.append({"provider": name, "error": f"{type(exc).__name__}: {exc}"})
    raise MailError("no temp-mail provider would issue an address", {"attempts": errors})


def list_messages(handle: dict[str, Any]) -> list[dict[str, Any]]:
    provider = handle.get("provider")
    if provider not in _LIST:
        raise MailError(f"unknown provider in handle: {provider}")
    return _LIST[provider](handle)


def read_message(handle: dict[str, Any], message_id: str) -> dict[str, Any]:
    provider = handle.get("provider")
    if provider not in _READ:
        raise MailError(f"unknown provider in handle: {provider}")
    return _READ[provider](handle, message_id)


# ---- extraction ------------------------------------------------------------


def extract_code(text: str) -> str | None:
    """Pull the most likely verification code out of a message body."""
    if not text:
        return None
    for pattern in CODE_PATTERNS:
        match = pattern.search(text)
        if match:
            candidate = match.group(1)
            # A bare year or a price is noise; require at least one digit and no
            # obvious non-code shape.
            if candidate.isdigit() and len(candidate) == 4 and candidate.startswith("20"):
                continue
            return candidate
    return None


def extract_link(text: str) -> str | None:
    if not text:
        return None
    match = LINK_PATTERN.search(text)
    return match.group(0).rstrip(".,;)") if match else None


def wait_for_code(
    handle: dict[str, Any],
    *,
    timeout: float = 180.0,
    interval: float = 6.0,
    subject_contains: str | None = None,
) -> dict[str, Any]:
    """Poll until a message with a code lands, or the timeout ends the wait."""
    started = time.monotonic()
    seen: set[str] = set()
    polls = 0
    while time.monotonic() - started < timeout:
        polls += 1
        try:
            rows = list_messages(handle)
        except MailError:
            rows = []
        for row in rows:
            message_id = str(row.get("id"))
            if not message_id or message_id in seen:
                continue
            seen.add(message_id)
            if subject_contains and subject_contains.lower() not in (row.get("subject") or "").lower():
                continue
            try:
                full = read_message(handle, message_id)
            except MailError:
                continue
            body = f"{full.get('subject', '')}\n{full.get('body', '')}"
            code = extract_code(body)
            if code:
                return {
                    "found": True,
                    "code": code,
                    "link": extract_link(body),
                    "from": full.get("from"),
                    "subject": full.get("subject"),
                    "message_id": message_id,
                    "elapsed_s": round(time.monotonic() - started, 1),
                    "polls": polls,
                }
        time.sleep(interval)
    return {
        "found": False,
        "code": None,
        "elapsed_s": round(time.monotonic() - started, 1),
        "polls": polls,
        "address": handle.get("address"),
        "provider": handle.get("provider"),
    }


# ---- vault-aware wrappers --------------------------------------------------


def status(vault: Path) -> dict[str, Any]:
    handle = current(vault)
    return {
        "providers": list(PROVIDERS),
        "current": (handle or {}).get("address"),
        "provider": (handle or {}).get("provider"),
        "state_file": str(state_path(vault)),
    }


def open_inbox(vault: Path, provider: str | None = None) -> dict[str, Any]:
    """Create an address under the gate and remember it for a resumed session."""

    def run() -> dict[str, Any]:
        return create(provider)

    result = gate.execute(
        vault,
        action="tempmail.create",
        phase="recon",
        function=run,
        target=None,  # the mail provider is not the target
        inputs={"provider": provider or "chain"},
        approval_required=False,
        resume_hint="An inbox may already exist; read it before making another address.",
    )
    handle = _store(vault, result["result"])
    handle["action_id"] = (result.get("entry") or {}).get("action_id")
    return handle


def inbox(vault: Path, limit: int = 20) -> dict[str, Any]:
    handle = current(vault)
    if not handle:
        raise MailError("no inbox has been created for this vault yet")
    rows = list_messages(handle)
    return {
        "address": handle["address"],
        "provider": handle["provider"],
        "count": len(rows),
        "messages": rows[: max(1, limit)],
    }


def await_code(
    vault: Path,
    *,
    timeout: float = 180.0,
    interval: float = 6.0,
    subject_contains: str | None = None,
) -> dict[str, Any]:
    handle = current(vault)
    if not handle:
        raise MailError("no inbox has been created for this vault yet")

    def run() -> dict[str, Any]:
        return wait_for_code(handle, timeout=timeout, interval=interval, subject_contains=subject_contains)

    result = gate.execute(
        vault,
        action="tempmail.wait",
        phase="recon",
        function=run,
        target=None,
        inputs={"address": handle["address"], "timeout": timeout},
        approval_required=False,
        resume_hint=f"Poll the inbox at {handle['address']} again; the mail may have arrived late.",
    )
    out = dict(result["result"])
    out["address"] = handle["address"]
    out["provider"] = handle["provider"]
    out["action_id"] = (result.get("entry") or {}).get("action_id")
    return out
