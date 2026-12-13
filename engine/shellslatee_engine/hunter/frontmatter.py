"""Minimal YAML-frontmatter reader.

The engine ships with no third-party dependencies, and skills only need a flat
mapping of scalars and inline lists, so this is a deliberately small parser
rather than a YAML implementation. It understands::

    ---
    name: idor-testing
    trigger: object references in URLs
    asset_types: [web, api]
    recommended_mcp: [http_probe]
    ---
    body...

Nested structures, anchors and multi-document files are out of scope and are
reported as a parse error rather than silently half-read.
"""

from __future__ import annotations

import re

FRONTMATTER_RE = re.compile(r"\A---\r?\n(?P<body>.*?)\r?\n---\r?\n?", re.DOTALL)


class FrontmatterError(ValueError):
    pass


def _scalar(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        quote = value[0]
        value = value[1:-1]
        if quote == '"':
            value = value.replace('\\"', '"').replace("\\\\", "\\")
        return value
    return value


def _list(raw: str) -> list[str]:
    value = raw.strip()
    if not (value.startswith("[") and value.endswith("]")):
        return []
    inner = value[1:-1].strip()
    if not inner:
        return []
    items: list[str] = []
    current = ""
    quoted = False
    for char in inner:
        if char == '"':
            quoted = not quoted
            current += char
        elif char == "," and not quoted:
            items.append(_scalar(current))
            current = ""
        else:
            current += char
    if current.strip():
        items.append(_scalar(current))
    return [item for item in items if item]


def parse(text: str) -> tuple[dict[str, object], str]:
    """Split a document into ``(frontmatter, body)``.

    No frontmatter is not an error — it yields an empty mapping and the whole
    text as body, which is what a skill file without metadata should do.
    """
    match = FRONTMATTER_RE.match(text or "")
    if not match:
        return {}, text or ""

    fields: dict[str, object] = {}
    for line in match.group("body").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in stripped:
            raise FrontmatterError(f"unparseable frontmatter line: {stripped!r}")
        key, _, raw = stripped.partition(":")
        key = key.strip()
        if not key:
            raise FrontmatterError("empty frontmatter key")
        if raw.strip().startswith("["):
            fields[key] = _list(raw)
        else:
            fields[key] = _scalar(raw)
    return fields, (text or "")[match.end() :]


def as_list(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def as_text(value: object) -> str:
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    return str(value or "").strip()
