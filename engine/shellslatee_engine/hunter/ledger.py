"""The hunt ledger: append-only JSONL plus one raw file per large result.

Durability is the whole point. A hunt that survives a crashed session is only
survivable if what happened before the crash is already on disk, so every write
here is ``write -> flush -> fsync`` before the tool returns. A crash can lose the
action that was in flight; it cannot lose the actions that already reported
success.

Layout::

    <vault>/ledger/hunt_log.jsonl        one JSON object per line
    <vault>/ledger/raw/<ts>_<action>.json full tool output for big results
    <vault>/ledger/summary_<date>.md      rolled-up prose for old entries
    <vault>/ledger/summary_state.json     how many lines a summary consumed

Status is not mutated in place: ``mark_unblocked`` appends a ``status_update``
line that points at an ``action_id``. The log stays immutable and the effective
status is resolved on read.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any, Iterable

from .util import ensure_private_dir, hunter_dir, read_json, safe_name, utc_now, atomic_write

PHASES = ("recon", "mapping", "scanning", "targeted", "exploitation", "triage")
STATUSES = ("success", "failed", "skipped", "blocked", "awaiting_approval")
BLOCK_REASONS = (
    "captcha",
    "2fa",
    "email_verification",
    "manual_consent",
    "lockout",
    "unknown_challenge",
    "scope",
    "rate_limit",
    "credential",
)

DEFAULT_ROLLUP_BYTES = 512 * 1024
KEEP_TAIL = 20


def ledger_dir(vault: Path) -> Path:
    return hunter_dir(vault) / "ledger"


def log_path(vault: Path) -> Path:
    return ledger_dir(vault) / "hunt_log.jsonl"


def raw_dir(vault: Path) -> Path:
    return ledger_dir(vault) / "raw"


def summary_state_path(vault: Path) -> Path:
    return ledger_dir(vault) / "summary_state.json"


def _ensure(vault: Path) -> None:
    ensure_private_dir(ledger_dir(vault))
    ensure_private_dir(raw_dir(vault))


def _write_raw(vault: Path, action: str, payload: Any) -> str | None:
    if payload is None:
        return None
    _ensure(vault)
    stamp = utc_now().replace(":", "").replace("-", "")
    name = f"{stamp}_{safe_name(action)}.json"
    path = raw_dir(vault) / name
    try:
        if isinstance(payload, (bytes, bytearray)):
            text = json.dumps({"encoding": "base64", "body": "<binary omitted>"}) + "\n"
            atomic_write(path, text)
        else:
            atomic_write(path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    except (OSError, TypeError, ValueError):
        return None
    return str(path)


def append_entry(
    vault: Path,
    *,
    phase: str = "recon",
    action: str,
    inputs: dict | None = None,
    result_summary: str = "",
    full_output: Any = None,
    credential_label: str | None = None,
    status: str = "success",
    reason: str | None = None,
    human_action_needed: str | None = None,
    resume_hint: str | None = None,
    extra: dict | None = None,
) -> dict:
    """Append one immutable line and fsync it. Returns the stored entry."""
    _ensure(vault)
    entry: dict[str, Any] = {
        "timestamp": utc_now(),
        "action_id": uuid.uuid4().hex[:12],
        "phase": phase if phase in PHASES else "recon",
        "action": safe_name(action, "action", limit=96),
        "input": inputs or {},
        "result_summary": str(result_summary or "")[:2000],
        "result_ref": None,
        "credential_used": credential_label,
        "status": status if status in STATUSES else "failed",
    }
    reference = _write_raw(vault, action, full_output)
    if reference:
        entry["result_ref"] = reference
    if reason:
        entry["reason"] = reason if reason in BLOCK_REASONS else "unknown_challenge"
    if human_action_needed:
        entry["human_action_needed"] = human_action_needed
    if resume_hint:
        entry["resume_hint"] = resume_hint
    if extra:
        entry["extra"] = extra

    line = json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
    path = log_path(vault)
    # One open/write/fsync per entry: the file is the system of record, so the
    # cost is worth it. Buffering here would be exactly the thing that loses
    # history when the process dies mid-hunt.
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(line)
        stream.flush()
        os.fsync(stream.fileno())
    return entry


def update_status(
    vault: Path,
    action_id: str,
    status: str,
    note: str = "",
    *,
    phase: str | None = None,
) -> dict:
    """Append a status correction. The original line is never rewritten."""
    return append_entry(
        vault,
        phase=phase or "triage",
        action="status_update",
        inputs={"target_action_id": action_id, "new_status": status},
        result_summary=note or f"{action_id} -> {status}",
        status=status if status in STATUSES else "failed",
        extra={"target_action_id": action_id, "note": note},
    )


def mark_unblocked(vault: Path, action_id: str, note: str = "") -> dict:
    """Human finished the manual step. The pipeline may resume from here."""
    return update_status(vault, action_id, "success", note or "unblocked by human")


# ---- reading ---------------------------------------------------------------


def _iter_lines(vault: Path) -> Iterable[dict]:
    path = log_path(vault)
    if not path.is_file():
        return []
    rows: list[dict] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                line = line.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except ValueError:
                    continue
                if isinstance(payload, dict):
                    rows.append(payload)
    except OSError:
        return []
    return rows


def read_entries(vault: Path, limit: int | None = None) -> list[dict]:
    rows = _iter_lines(vault)
    if limit is not None and limit > 0:
        return rows[-limit:]
    return rows


def effective(rows: list[dict]) -> list[dict]:
    """Fold ``status_update`` rows into the entries they point at."""
    latest: dict[str, tuple[str, str]] = {}
    for row in rows:
        if row.get("action") != "status_update":
            continue
        extra = row.get("extra") or {}
        target = extra.get("target_action_id")
        if isinstance(target, str) and target:
            latest[target] = (row.get("status", "failed"), row.get("result_summary", ""))
    folded: list[dict] = []
    for row in rows:
        if row.get("action") == "status_update":
            continue
        copy = dict(row)
        target = copy.get("action_id")
        if isinstance(target, str) and target in latest:
            copy["status"], note = latest[target]
            if note:
                copy["status_note"] = note
        folded.append(copy)
    return folded


def pending(vault: Path) -> list[dict]:
    """Entries still waiting on a human."""
    return [
        row
        for row in effective(read_entries(vault))
        if row.get("status") in {"blocked", "awaiting_approval"}
    ]


def find(vault: Path, action_id: str) -> dict | None:
    for row in effective(read_entries(vault)):
        if row.get("action_id") == action_id:
            return row
    return None


def size_bytes(vault: Path) -> int:
    try:
        return log_path(vault).stat().st_size
    except OSError:
        return 0


# ---- summarization ---------------------------------------------------------


def _summary_state(vault: Path) -> dict:
    payload = read_json(summary_state_path(vault), {})
    if not isinstance(payload, dict):
        return {"consumed": 0, "summaries": []}
    payload.setdefault("consumed", 0)
    payload.setdefault("summaries", [])
    return payload


def _summary_markdown(rows: list[dict], start: int, end: int) -> str:
    by_phase: dict[str, int] = {}
    by_status: dict[str, int] = {}
    actions: dict[str, int] = {}
    hosts: list[str] = []
    blocked: list[str] = []

    for row in rows:
        phase = str(row.get("phase") or "recon")
        by_phase[phase] = by_phase.get(phase, 0) + 1
        status = str(row.get("status") or "success")
        by_status[status] = by_status.get(status, 0) + 1
        action = str(row.get("action") or "action")
        actions[action] = actions.get(action, 0) + 1
        inputs = row.get("input") or {}
        for key in ("url", "target", "host"):
            value = inputs.get(key)
            if isinstance(value, str) and value and value not in hosts:
                hosts.append(value)
        if status in {"blocked", "awaiting_approval"}:
            summary = row.get("result_summary") or ""
            blocked.append(f"{action}: {summary}")

    lines = [
        f"# Hunt summary — {utc_now()[:10]}",
        "",
        f"Entries {start + 1}–{end} of the ledger, rolled up.",
        "",
        "## Phases",
        "",
    ]
    for phase in PHASES:
        if phase in by_phase:
            lines.append(f"- {phase}: {by_phase[phase]}")
    lines += ["", "## Outcomes", ""]
    for status in STATUSES:
        if status in by_status:
            lines.append(f"- {status}: {by_status[status]}")
    lines += ["", "## Actions", ""]
    for action, count in sorted(actions.items(), key=lambda item: (-item[1], item[0])):
        lines.append(f"- {action} × {count}")
    if hosts:
        lines += ["", "## Targets touched", ""]
        lines.extend(f"- {host}" for host in hosts[:200])
    if blocked:
        lines += ["", "## Blocked at rollup time", ""]
        lines.extend(f"- {item}" for item in blocked[:50])
    lines.append("")
    return "\n".join(lines)


def maybe_rollup(vault: Path, max_bytes: int = DEFAULT_ROLLUP_BYTES, keep_tail: int = KEEP_TAIL) -> dict | None:
    """Roll old entries into ``summary_<date>.md`` once the log grows past a cap.

    Returns the summary record, or ``None`` when there was nothing to do. The
    JSONL itself is never truncated — append-only is a promise — so the offset
    lives in ``summary_state.json`` and the reader starts from there.
    """
    if size_bytes(vault) < max_bytes:
        return None
    rows = _iter_lines(vault)
    state = _summary_state(vault)
    consumed = int(state.get("consumed", 0) or 0)
    tail_start = max(consumed, len(rows) - max(0, keep_tail))
    if tail_start <= consumed:
        return None
    chunk = rows[consumed:tail_start]
    if not chunk:
        return None

    date = utc_now()[:10]
    path = ledger_dir(vault) / f"summary_{date}.md"
    body = _summary_markdown(chunk, consumed, tail_start)
    if path.is_file():
        existing = path.read_text(encoding="utf-8", errors="replace")
        body = existing.rstrip() + "\n\n---\n\n" + body
    atomic_write(path, body)

    state["consumed"] = tail_start
    summaries = state.get("summaries") or []
    record = {"path": str(path), "entries": len(chunk), "until": tail_start, "written": utc_now()}
    summaries.append(record)
    state["summaries"] = summaries[-50:]
    atomic_write(summary_state_path(vault), json.dumps(state, indent=2, sort_keys=True) + "\n")
    return record


def unsummarized(vault: Path) -> list[dict]:
    """Entries the resume path still has to read."""
    state = _summary_state(vault)
    consumed = int(state.get("consumed", 0) or 0)
    rows = _iter_lines(vault)
    return rows[consumed:]


def summaries(vault: Path) -> list[dict]:
    state = _summary_state(vault)
    return [item for item in state.get("summaries", []) if isinstance(item, dict)]
