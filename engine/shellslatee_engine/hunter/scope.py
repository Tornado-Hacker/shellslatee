"""Scope enforcement.

Every network-touching hunter tool calls :func:`validate_scope` before it opens
a socket, and fails closed when the answer is ``False``. The function is written
to be boring: no exceptions on bad input, no network, no state.

The rules, in the order they are applied:

1. A Study vault, or a Hunter vault with an empty scope object, is unrestricted.
   The spec is explicit that both must no-op, so a user who switched to Hunter
   but has not written a scope yet is not locked out of their own tool.
2. ``out_of_scope`` always wins over ``allowed_domains``.
3. A non-empty ``allowed_domains`` is an allow-list: anything that does not match
   is denied.
4. IP literals are matched exactly and never by suffix. Loopback, private,
   link-local and unique-local addresses are denied unless the exact address is
   listed, because ``allowed_domains: ["example.com"]`` combined with an SSRF
   elsewhere in a plugin is how a scope check becomes decorative.
5. Only ``http`` and ``https`` are scope-checkable. ``file://``, ``gopher://``,
   ``data:`` and friends are denied outright.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
from urllib.parse import urlsplit

from . import workspace as workspace_mod

ALLOWED_SCHEMES = ("http", "https")


def _strip_domain(entry: str) -> str:
    """Reduce a scope entry to a bare lowercase host or ``*.host`` pattern."""
    text = str(entry or "").strip().lower()
    if not text:
        return ""
    if "://" in text:
        text = urlsplit(text).hostname or ""
    # Tolerate "example.com/path" and "example.com:8443".
    text = text.split("/", 1)[0]
    if text.count(":") == 1:
        host, _, port = text.partition(":")
        if port.isdigit():
            text = host
    return text.strip().strip(".")


def host_of(target: str) -> str | None:
    """Extract the host from a URL or a bare hostname. ``None`` on junk."""
    text = str(target or "").strip()
    if not text:
        return None
    if "://" not in text:
        # Bare host or host:port, which is what people paste most of the time.
        text = "http://" + text
    try:
        parsed = urlsplit(text)
    except ValueError:
        return None
    host = parsed.hostname
    if not host:
        return None
    return host.lower().strip(".")


def scheme_of(target: str) -> str:
    text = str(target or "").strip()
    if "://" not in text:
        return "http"
    try:
        return (urlsplit(text).scheme or "").lower()
    except ValueError:
        return ""


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def _is_internal_ip(host: str) -> bool:
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return bool(
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


def _matches(host: str, pattern: str) -> bool:
    """Host-to-pattern match with an explicit dot boundary.

    ``endswith`` alone is the classic bug: ``evilexample.com`` ends with
    ``example.com``. A leading ``*.`` is the only wildcard and it does not match
    the apex.
    """
    pattern = pattern.lower().strip(".")
    if not pattern:
        return False
    if pattern == host:
        return True
    if pattern.startswith("*."):
        base = pattern[2:]
        if not base:
            return False
        return host.endswith("." + base) and host != base
    # A plain entry also covers its subdomains, which is what people mean when
    # they write "example.com" and then test "api.example.com".
    return host.endswith("." + pattern)


def validate_scope(target: str, vault_path: Path) -> bool:
    """Return True when ``target`` may be contacted. Never raises."""
    try:
        return _validate(target, vault_path)
    except Exception:  # noqa: BLE001 - a scope check that crashes must deny
        return False


def _validate(target: str, vault_path: Path) -> bool:
    config = workspace_mod.load_workspace(vault_path)
    if config["mode"] != workspace_mod.MODE_HUNTER:
        return True

    scope = config["scope"]
    allowed = [_strip_domain(item) for item in scope.get("allowed_domains", [])]
    denied = [_strip_domain(item) for item in scope.get("out_of_scope", [])]
    allowed = [item for item in allowed if item]
    denied = [item for item in denied if item]

    # Nothing configured at all: the spec's no-op case.
    if not allowed and not denied:
        return True

    if scheme_of(target) not in ALLOWED_SCHEMES:
        return False

    host = host_of(target)
    if not host:
        return False

    if any(_matches(host, pattern) for pattern in denied):
        return False

    if not allowed:
        # Deny list only, and we did not match it.
        return True

    if _is_ip(host):
        # Exact match only, and never an internal address by suffix accident.
        if any(pattern == host for pattern in allowed):
            return True
        if _is_internal_ip(host):
            return False
        return False

    return any(_matches(host, pattern) for pattern in allowed)


def explain(target: str, vault_path: Path) -> dict:
    """Why a target was allowed or denied. Used by the ledger, not the gate."""
    config = workspace_mod.load_workspace(vault_path)
    scope = config["scope"]
    host = host_of(target)
    verdict = validate_scope(target, vault_path)
    reason = "study-mode"
    if config["mode"] == workspace_mod.MODE_HUNTER:
        if not scope.get("allowed_domains") and not scope.get("out_of_scope"):
            reason = "no-scope-configured"
        elif not verdict and scheme_of(target) not in ALLOWED_SCHEMES:
            reason = "scheme-not-http"
        elif not verdict and host and any(
            _matches(host, _strip_domain(item)) for item in scope.get("out_of_scope", [])
        ):
            reason = "out-of-scope"
        elif not verdict and host and _is_internal_ip(host):
            reason = "internal-address"
        elif not verdict:
            reason = "not-in-allow-list"
        else:
            reason = "allowed"
    return {
        "target": target,
        "host": host,
        "verdict": verdict,
        "reason": reason,
        "allowed_domains": list(scope.get("allowed_domains", [])),
    }
