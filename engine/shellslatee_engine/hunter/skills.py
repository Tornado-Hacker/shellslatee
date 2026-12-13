"""Dynamic skill loader.

Skills are plain Markdown files with YAML frontmatter, scanned live on every
call so dropping a file into the folder takes effect without a restart::

    <vault>/skills/<name>.md
    <global-arsenal>/skills/<name>.md

Only ``name``, ``trigger`` and ``asset_types`` are returned by :func:`list_skills`.
The body is what :func:`load_skill` returns, on demand, so a hunt with two hundred
skills does not pay to read two hundred bodies.

Path handling is the security-relevant part. A skill name arrives from an LLM
tool call, which means it is hostile input: ``../../etc/passwd``, an absolute
path, or a symlink pointing out of the skills folder all have to fail.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import workspace as workspace_mod
from . import frontmatter

SKILLS_DIR = "skills"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,127}$")


class SkillError(RuntimeError):
    pass


def skills_dir(root: Path) -> Path:
    return Path(root) / SKILLS_DIR


def arsenal_path(vault: Path) -> Path | None:
    """The configured global arsenal, if any and if it exists."""
    config = workspace_mod.load_workspace(vault)
    raw = config.get("global_arsenal")
    if not isinstance(raw, str) or not raw.strip():
        return None
    path = Path(raw).expanduser()
    try:
        resolved = path.resolve()
    except OSError:
        return None
    if not resolved.is_dir():
        return None
    return resolved


def roots(vault: Path) -> list[tuple[str, Path]]:
    """``(source, directory)`` pairs, vault first so it shadows the arsenal."""
    found: list[tuple[str, Path]] = []
    vault_skills = skills_dir(vault)
    if vault_skills.is_dir():
        found.append(("vault", vault_skills.resolve()))
    arsenal = arsenal_path(vault)
    if arsenal is not None:
        arsenal_skills = skills_dir(arsenal)
        if arsenal_skills.is_dir():
            found.append(("arsenal", arsenal_skills.resolve()))
    return found


def _parse_file(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    fields, body = frontmatter.parse(text)
    name = frontmatter.as_text(fields.get("name")) or path.stem
    return {
        "name": name,
        "trigger": frontmatter.as_text(fields.get("trigger")),
        "asset_types": frontmatter.as_list(fields.get("asset_types")),
        "recommended_mcp": frontmatter.as_list(fields.get("recommended_mcp")),
        "path": str(path),
        "body": body,
    }


def list_skills(vault: Path) -> list[dict]:
    """Everything the caller may load: metadata only, never bodies."""
    rows: dict[str, dict] = {}
    for source, directory in roots(vault):
        try:
            entries = sorted(directory.glob("*.md"))
        except OSError:
            continue
        for path in entries:
            if not path.is_file():
                continue
            try:
                parsed = _parse_file(path)
            except (OSError, frontmatter.FrontmatterError):
                continue
            key = parsed["name"]
            # Vault skills shadow arsenal skills of the same name; the arsenal is
            # the shared library, the vault is the engagement's own additions.
            if key in rows:
                continue
            rows[key] = {
                "name": key,
                "trigger": parsed["trigger"],
                "asset_types": parsed["asset_types"],
                "recommended_mcp": parsed["recommended_mcp"],
                "source": source,
                "path": parsed["path"],
            }
    return sorted(rows.values(), key=lambda item: item["name"].lower())


def _safe_target(directory: Path, name: str) -> Path:
    if not NAME_RE.match(name or ""):
        raise SkillError(f"invalid skill name: {name!r}")
    candidate = (directory / f"{name}.md").resolve()
    try:
        candidate.relative_to(directory)
    except ValueError as exc:
        raise SkillError("skill path escapes its directory") from exc
    if candidate.suffix != ".md" or not candidate.is_file():
        raise SkillError(f"skill not found: {name}")
    return candidate


def load_skill(vault: Path, name: str) -> dict:
    """Full content for one skill, resolved strictly inside the skill roots."""
    cleaned = str(name or "").strip()
    if ".." in cleaned or "/" in cleaned or "\\" in cleaned:
        raise SkillError(f"invalid skill name: {name!r}")
    if Path(cleaned).is_absolute():
        raise SkillError("skill name must not be an absolute path")

    searched: list[str] = []
    for source, directory in roots(vault):
        searched.append(source)
        try:
            path = _safe_target(directory, cleaned)
        except SkillError:
            continue
        parsed = _parse_file(path)
        return {
            "name": parsed["name"],
            "trigger": parsed["trigger"],
            "asset_types": parsed["asset_types"],
            "recommended_mcp": parsed["recommended_mcp"],
            "source": source,
            "path": str(path),
            "content": parsed["body"].strip(),
        }
    raise SkillError(f"skill not found: {name} (searched: {', '.join(searched) or 'nothing'})")


def write_example_skill(vault: Path) -> Path:
    """Drop one worked example so the folder is not a mystery."""
    directory = skills_dir(vault)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "example-scope-check.md"
    if path.exists():
        return path
    path.write_text(
        "---\n"
        "name: example-scope-check\n"
        "trigger: before any first request to a new host\n"
        "asset_types: [web]\n"
        "recommended_mcp: [http_probe, resume_hunt]\n"
        "---\n"
        "\n"
        "# Example skill\n"
        "\n"
        "A skill is a Markdown file with frontmatter. `list_skills` returns the\n"
        "name, trigger and asset types; `load_skill` returns this body on demand.\n"
        "\n"
        "Write the steps you want the agent to follow for this asset type, in the\n"
        "order you want them followed. Keep the body short enough to read in one\n"
        "screen — the agent pays for every word of it.\n"
        "\n"
        "Placeholders are real: `{vault}` and `{target}` are substituted by the\n"
        "hunter while loading, if they appear in a binding skill file.\n",
        encoding="utf-8",
    )
    return path
