"""Session resilience: what a fresh agent needs to pick a hunt back up.

A crash, a closed laptop, a new context window — the hunt should resume without
the operator re-reading a wall of log. :func:`brief` assembles a compact state
object and :func:`render` turns it into the Markdown the ``resume_hunt`` tool
returns.

The order is deliberate: what is blocked and needs a human comes before what
succeeded, because a resuming agent that reads history first and blockers second
will redo work.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import credentials, hotplug, ledger, ratelimit, skills, workspace as workspace_mod

RECENT_LIMIT = 12


def brief(vault: Path, *, recent: int = RECENT_LIMIT) -> dict[str, Any]:
    config = workspace_mod.load_workspace(vault)
    hunter = config["mode"] == workspace_mod.MODE_HUNTER

    rows = ledger.effective(ledger.read_entries(vault)) if hunter else []
    pending = [row for row in rows if row.get("status") in {"blocked", "awaiting_approval"}]
    failed = [row for row in rows if row.get("status") == "failed"]
    successes = [row for row in rows if row.get("status") == "success"]

    phases: dict[str, int] = {}
    hosts: dict[str, int] = {}
    for row in rows:
        phase = str(row.get("phase") or "recon")
        phases[phase] = phases.get(phase, 0) + 1
        inputs = row.get("input") or {}
        for key in ("target", "host", "url"):
            value = inputs.get(key)
            if isinstance(value, str) and value:
                hosts[value] = hosts.get(value, 0) + 1
                break

    state = {
        "mode": config["mode"],
        "vault": str(Path(vault).expanduser().resolve()),
        "scope": config["scope"],
        "rate_limit": config["rate_limit"],
        "ledger_entries": len(rows),
        "log_bytes": ledger.size_bytes(vault),
        "phases": phases,
        "pending": pending,
        "failed": failed[-5:],
        "recent": rows[-recent:] if recent > 0 else [],
        "targets": sorted(hosts.items(), key=lambda item: (-item[1], item[0]))[:20],
        "summaries": ledger.summaries(vault),
        "credentials": credentials.needs_attention(vault) if hunter else [],
        "credential_status": credentials.status(vault) if hunter else {"mode": "study"},
        "skills": len(skills.list_skills(vault)) if hunter else 0,
        "plugins": hotplug.list_plugins(vault) if hunter else [],
        "limiter": ratelimit.for_vault(vault).snapshot() if hunter else {"mode": "study"},
    }
    state["next_steps"] = _next_steps(state)
    return state


def _next_steps(state: dict[str, Any]) -> list[str]:
    steps: list[str] = []
    if state["mode"] != workspace_mod.MODE_HUNTER:
        return ["Study mode: Hunter tools are inert. Switch the vault to hunter to use them."]
    for row in state["pending"][:5]:
        action = row.get("action", "action")
        reason = row.get("reason") or "manual step"
        hint = row.get("human_action_needed") or "Resolve the blocker, then mark it unblocked."
        steps.append(f"BLOCKED {action} ({reason}): {hint}")
    for row in state["credentials"][:5]:
        if row["expiry_state"] == "expired":
            steps.append(f"Re-register credential {row['label']!r}: expired.")
        elif row["expiry_state"] == "expiring":
            steps.append(f"Credential {row['label']!r} expires soon: refresh it.")
        elif not row["configured"]:
            steps.append(
                f"Credential {row['label']!r} has no secret: set {row.get('env_var', 'the env var')}."
            )
    for row in state["failed"][-3:]:
        steps.append(f"Retry {row.get('action')}: it failed last run.")
    if not state["scope"].get("allowed_domains") and not state["scope"].get("out_of_scope"):
        steps.append(
            "Scope is empty: every host is currently permitted. Write allowed_domains "
            "before the first request so the engagement is bounded."
        )
    if not steps:
        steps.append("Nothing blocked. Continue the current phase from the recent entries.")
    return steps


def render(state: dict[str, Any]) -> str:
    """Markdown briefing for the ``resume_hunt`` tool."""
    lines: list[str] = ["# Hunt resume", ""]
    lines.append(f"- Vault: `{state['vault']}`")
    lines.append(f"- Mode: **{state['mode']}**")
    lines.append(f"- Ledger: {state['ledger_entries']} entries, {state['log_bytes']} bytes")
    if state["mode"] == workspace_mod.MODE_HUNTER:
        rate = state["rate_limit"]
        lines.append(
            f"- Rate limit: {rate['requests_per_minute']}/min, "
            f"{rate['concurrency']} concurrent, {rate['delay_ms']}ms delay"
        )
        scope = state["scope"]
        allowed = scope.get("allowed_domains") or []
        denied = scope.get("out_of_scope") or []
        lines.append(f"- Allowed: {', '.join(allowed) if allowed else '(empty — unrestricted)'}")
        if denied:
            lines.append(f"- Out of scope: {', '.join(denied)}")

    lines += ["", "## Do this next", ""]
    lines.extend(f"{index}. {step}" for index, step in enumerate(state["next_steps"], 1))

    if state["mode"] == workspace_mod.MODE_HUNTER:
        if state["targets"]:
            lines += ["", "## Targets touched", ""]
            lines.extend(f"- {host} × {count}" for host, count in state["targets"])
        if state["pending"]:
            lines += ["", "## Blocked", ""]
            for row in state["pending"]:
                lines.append(
                    f"- `{row.get('action_id')}` **{row.get('action')}** — "
                    f"{row.get('reason', 'manual')}: {row.get('result_summary', '')[:200]}"
                )
        if state["recent"]:
            lines += ["", "## Recent entries (newest last)", ""]
            for row in state["recent"]:
                stamp = str(row.get("timestamp", ""))[5:16].replace("T", " ")
                lines.append(
                    f"- {stamp} [{row.get('phase')}] {row.get('action')} "
                    f"→ {row.get('status')}: {str(row.get('result_summary', ''))[:160]}"
                )
        if state["credentials"]:
            lines += ["", "## Credentials needing attention", ""]
            for row in state["credentials"]:
                lines.append(
                    f"- {row['label']} ({row.get('kind', 'other')}): "
                    f"{row['expiry_state']}, configured={row['configured']}"
                )
        if state["plugins"]:
            broken = [item for item in state["plugins"] if item["error"]]
            if broken:
                lines += ["", "## Broken plugins", ""]
                lines.extend(f"- {item['name']}: {item['error']}" for item in broken)
        lines.append(f"- Skills available: {state['skills']}")

    lines.append("")
    return "\n".join(lines)


def text(vault: Path) -> str:
    return render(brief(vault))
