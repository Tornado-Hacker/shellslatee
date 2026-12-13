"""Hunter Mode: scoped, rate-limited, auditable reconnaissance for authoried
engagements.

Everything in this package is inert unless the active vault's
``.shellslatee/workspace.json`` says ``{"mode": "hunter"}``. A Study vault that
has never seen this feature keeps behaving exactly as it did before: the module
reads the workspace, finds no file, and every gate returns its no-op answer.

The pieces, in the order a tool call meets them:

``workspace``   - reads/validates ``workspace.json``
``scope``       - decides whether a host is in scope (fails closed)
``ratelimit``   - concurrency + requests/minute + inter-request delay
``gate``        - the pipeline that chains scope, rate limit and credentials
``ledger``      - append-only, fsync'd record of every action
``credentials`` - two-tier keyring registry with expiry and manual fallback
``skills``      - dynamic Markdown skills from the vault and a global arsenal
``hotplug``     - Python plugin reload without restarting the server
``resume``      - condensed briefing for a fresh session
"""

from __future__ import annotations

__all__ = [
    "workspace",
    "scope",
    "ratelimit",
    "gate",
    "ledger",
    "credentials",
    "skills",
    "hotplug",
    "resume",
]
