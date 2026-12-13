"""The gate every hunter tool call passes through.

One function, :func:`execute`, is the single choke point. A tool does not open a
socket directly; it hands the gate a callable and the gate decides:

1. **Study mode** — the callable runs unwrapped. This is what keeps Study Mode
   untouched: the gate is a no-op, the ledger stays empty, the limiter is null.
2. **Hunter mode** — scope is checked, the rate limiter is acquired, the action
   is appended to the ledger with its outcome, and the result comes back.

Approval gating exists for the actions that change state on a target. Per the
hunter contract this project never automates active exploitation, so the gate
ships the *hook*: an action listed in ``APPROVAL_REQUIRED`` will not run until a
human appends an approval entry naming it. Passive recon, scanning and reporting
never need approval.
"""

from __future__ import annotations

import time
import traceback
from pathlib import Path
from typing import Any, Callable

from . import credentials, ledger, ratelimit, scope as scope_mod, workspace as workspace_mod


class GateError(RuntimeError):
    """A call was refused before it ran. ``reason`` is ledger vocabulary."""

    def __init__(self, message: str, reason: str = "scope", detail: dict | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.detail = detail or {}


# Actions that change state on a target. The project does not implement any of
# them; the list exists so a plugin cannot quietly slip one past the gate.
APPROVAL_REQUIRED = frozenset(
    {
        "exploit",
        "sqlmap_run",
        "brute_force",
        "password_spray",
        "upload_shell",
        "modify_target",
        "create_account",
        "send_email",
        "delete_resource",
    }
)

PASSIVE_PHASES = frozenset({"recon", "mapping", "scanning", "targeted", "triage"})


def requires_approval(action: str) -> bool:
    return str(action or "").strip().lower() in APPROVAL_REQUIRED


def has_approval(vault: Path, action: str) -> bool:
    """An approval is a ledger entry, so it is durable and auditable."""
    for row in ledger.effective(ledger.read_entries(vault)):
        if row.get("action") != "note":
            continue
        extra = row.get("extra") or {}
        if str(extra.get("intent", "")).lower() != "approve":
            continue
        if str(extra.get("approve_action", "")).lower() == str(action).lower():
            return True
    return False


def preflight(vault: Path, target: str | None = None) -> None:
    """Scope only. Raises :class:`GateError` when the target is refused."""
    if not target:
        return
    if not workspace_mod.is_hunter(vault):
        return
    if not scope_mod.validate_scope(target, vault):
        detail = scope_mod.explain(target, vault)
        raise GateError(
            f"out of scope: {target} ({detail['reason']})",
            reason="scope",
            detail=detail,
        )


def execute(
    vault: Path,
    *,
    action: str,
    phase: str = "recon",
    function: Callable[[], Any],
    target: str | None = None,
    inputs: dict[str, Any] | None = None,
    credential: str | None = None,
    approval_required: bool | None = None,
    resume_hint: str | None = None,
    raw_output: bool = True,
) -> dict[str, Any]:
    """Run ``function`` under scope + rate limit + ledger.

    Returns ``{"result": ..., "entry": {...}, "elapsed_ms": int}``. On a gate
    refusal nothing runs and an ``skipped`` entry is written. On an exception
    inside ``function`` a ``failed`` entry is written and the exception re-raises,
    because swallowing a tool failure is how a hunt silently loses a step.
    """
    merged_inputs: dict[str, Any] = dict(inputs or {})
    if target:
        merged_inputs.setdefault("target", target)

    hunter = workspace_mod.is_hunter(vault)
    started = time.monotonic()

    if not hunter:
        result = function()
        return {"result": result, "entry": None, "elapsed_ms": _ms(started)}

    # 1. approval hook
    needs_approval = requires_approval(action) if approval_required is None else approval_required
    if needs_approval and not has_approval(vault, action):
        entry = ledger.append_entry(
            vault,
            phase=phase,
            action=action,
            inputs=merged_inputs,
            result_summary=f"{action} requires explicit human approval before it may run",
            status="awaiting_approval",
            reason="manual_consent",
            human_action_needed=(
                f'Append a note with extra {{"intent":"approve","approve_action":"{action}"}} '
                "to allow it, then retry."
            ),
            resume_hint=resume_hint,
        )
        raise GateError(
            f"{action} is a state-changing action and needs human approval", "manual_consent"
        )

    # 2. scope
    if target and not scope_mod.validate_scope(target, vault):
        detail = scope_mod.explain(target, vault)
        ledger.append_entry(
            vault,
            phase=phase,
            action=action,
            inputs=merged_inputs,
            result_summary=f"refused: {detail['reason']}",
            status="skipped",
            reason="scope",
            resume_hint="Widen allowed_domains in .shellslatee/workspace.json if this is a mistake.",
            extra=detail,
        )
        raise GateError(
            f"out of scope: {target} ({detail['reason']})", reason="scope", detail=detail
        )

    # 3. credential resolution happens before the request so a missing secret is a
    #    clean refusal rather than a request that goes out unauthenticated.
    if credential:
        try:
            credentials.get(vault, credential)
        except credentials.CredentialError as exc:
            ledger.append_entry(
                vault,
                phase=phase,
                action=action,
                inputs=merged_inputs,
                result_summary=str(exc),
                status="blocked",
                reason="credential",
                human_action_needed=str(exc),
                resume_hint=f"Re-register or set the env var for credential {credential!r}.",
            )
            raise GateError(str(exc), "credential") from exc

    # 4. rate limit + run
    limiter = ratelimit.for_vault(vault)
    try:
        with limiter.acquire():
            result = function()
    except GateError:
        raise
    except BaseException as exc:  # noqa: BLE001 - recorded then re-raised
        ledger.append_entry(
            vault,
            phase=phase,
            action=action,
            inputs=merged_inputs,
            result_summary=f"{type(exc).__name__}: {exc}"[:2000],
            status="failed",
            credential_label=credential,
            resume_hint=resume_hint,
            extra={"traceback": traceback.format_exc(limit=6)[-4000:]},
        )
        raise

    elapsed = _ms(started)
    entry = ledger.append_entry(
        vault,
        phase=phase,
        action=action,
        inputs=merged_inputs,
        result_summary=_summarize(result),
        full_output=result if raw_output else None,
        credential_label=credential,
        status="success",
        resume_hint=resume_hint,
        extra={"elapsed_ms": elapsed},
    )
    return {"result": result, "entry": entry, "elapsed_ms": elapsed}


def _ms(started: float) -> int:
    return int(round((time.monotonic() - started) * 1000))


def _summarize(result: Any) -> str:
    """A one-line, bounded description of an arbitrary tool result."""
    if result is None:
        return "ok (no output)"
    if isinstance(result, str):
        text = result.strip().replace("\n", " ")
        return text[:400]
    if isinstance(result, dict):
        keys = ", ".join(sorted(str(key) for key in result)[:12])
        return f"dict keys: {keys}"
    if isinstance(result, (list, tuple)):
        return f"{type(result).__name__} of {len(result)} items"
    return str(result)[:400]


def note(vault: Path, intent: str, message: str, **extra: Any) -> dict[str, Any]:
    """Operator intent on the record: a decision, an approval, or a hand-off."""
    payload = {"intent": str(intent or "note")}
    payload.update(extra)
    return ledger.append_entry(
        vault,
        phase="triage",
        action="note",
        inputs=payload,
        result_summary=str(message or "")[:2000],
        status="success",
        extra=payload,
    )
