"""Hot-reloadable Python plugins.

Drop a ``.py`` file into ``<vault>/.shellslatee/hunter_plugins/`` and its tools
are available on the next call. Edit it and the change is live. Delete it and
the tools disappear. No restart, no manifest, no build step.

A plugin file defines either::

    TOOLS = {"my_tool": my_tool_function}

or::

    def register(registry):        # registry: dict[str, Callable]
        registry["my_tool"] = my_tool_function

Tool signatures::

    def my_tool(**params) -> Any:                  # params come from the caller
    def my_tool(target: str, **params) -> Any:      # gate passes target too

Every plugin tool runs through :mod:`gate`, which means scope, rate limit and the
ledger apply to plugin code exactly as they apply to built-in code.

Security note, stated plainly: a plugin is Python executing in the server
process. It is not sandboxed and cannot be. The protection is provenance — the
folder is inside the operator's own vault, created by the operator — plus the
gate on every call. Do not point a vault at a plugins folder you did not write.
"""

from __future__ import annotations

import importlib.util
import inspect
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import gate
from .util import ensure_private_dir, hunter_dir

PLUGINS_DIR = "hunter_plugins"
MAX_PLUGIN_BYTES = 512 * 1024


@dataclass
class PluginTool:
    name: str
    plugin: str
    path: str
    function: Callable[..., Any]
    accepts_target: bool = False


@dataclass
class PluginState:
    name: str
    path: str
    mtime: float
    tools: list[str] = field(default_factory=list)
    error: str | None = None


def plugins_dir(vault: Path) -> Path:
    return hunter_dir(vault) / PLUGINS_DIR


def ensure_plugins_dir(vault: Path) -> Path:
    return ensure_private_dir(plugins_dir(vault))


# ---- loader ----------------------------------------------------------------

_LOADED: dict[str, Any] = {}  # "<vault>::<plugin>" -> module object
_STATES: dict[str, PluginState] = {}


def _key(vault: Path, plugin: str) -> str:
    return f"{Path(vault).expanduser().resolve()}::{plugin}"


def _module_name(vault: Path, plugin: str, mtime: float) -> str:
    """Unique per load so a reload genuinely replaces the old module object."""
    import hashlib

    digest = hashlib.sha1(f"{vault}:{plugin}:{mtime}".encode()).hexdigest()[:10]
    return f"_shellslatee_hotplug_{plugin.replace('-', '_')}_{digest}"


def _accepts_target(function: Callable[..., Any]) -> bool:
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):
        return False
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values()):
        # **params swallows target harmlessly only if we pass it explicitly as a
        # keyword, which we do. Treat that as accepting.
        return True
    return "target" in signature.parameters


def _load_module(vault: Path, path: Path) -> Any:
    mtime = path.stat().st_mtime
    key = _key(vault, path.stem)
    module_name = _module_name(vault, path.stem, mtime)
    spec = importlib.util.spec_from_file_location(module_name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot build import spec for {path.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(module_name, None)
        raise
    previous = _LOADED.get(key)
    _LOADED[key] = module
    if previous is not None:
        sys.modules.pop(getattr(previous, "__name__", ""), None)
    return module


def _collect(module: Any) -> dict[str, Callable[..., Any]]:
    found: dict[str, Callable[..., Any]] = {}
    declared = getattr(module, "TOOLS", None)
    if isinstance(declared, dict):
        for name, function in declared.items():
            if callable(function):
                found[str(name)] = function
    register = getattr(module, "register", None)
    if callable(register):
        registry: dict[str, Callable[..., Any]] = {}
        register(registry)
        for name, function in registry.items():
            if callable(function):
                found.setdefault(str(name), function)
    return found


def reload_plugins(vault: Path) -> list[PluginState]:
    """Sync the loaded set with disk. Cheap: one stat per plugin per call."""
    directory = plugins_dir(vault)
    states: list[PluginState] = []
    if not directory.is_dir():
        _prune_missing(vault, set())
        return states

    present: set[str] = set()
    for path in sorted(directory.glob("*.py")):
        if path.name.startswith("_"):
            continue
        present.add(path.stem)
        try:
            if path.stat().st_size > MAX_PLUGIN_BYTES:
                states.append(
                    PluginState(path.stem, str(path), 0.0, error="plugin larger than 512 KiB")
                )
                continue
            mtime = path.stat().st_mtime
        except OSError as exc:
            states.append(PluginState(path.stem, str(path), 0.0, error=str(exc)))
            continue

        key = _key(vault, path.stem)
        cached = _STATES.get(key)
        loaded = _LOADED.get(key)
        if cached and loaded and cached.mtime == mtime and not cached.error:
            states.append(cached)
            continue

        try:
            module = _load_module(vault, path)
            tools = _collect(module)
            state = PluginState(path.stem, str(path), mtime, tools=sorted(tools))
        except BaseException as exc:  # noqa: BLE001 - a bad plugin is not fatal
            state = PluginState(
                path.stem,
                str(path),
                mtime,
                error=f"{type(exc).__name__}: {exc}",
            )
            _LOADED.pop(key, None)
            import os

            if os.environ.get("SHELLSLATEE_PLUGIN_DEBUG"):
                traceback.print_exc()
        _STATES[key] = state
        states.append(state)

    _prune_missing(vault, present)
    return states


def _prune_missing(vault: Path, present: set[str]) -> None:
    prefix = f"{Path(vault).expanduser().resolve()}::"
    for key in [k for k in _STATES if k.startswith(prefix)]:
        plugin = key.split("::", 1)[1]
        if plugin not in present:
            module = _LOADED.pop(key, None)
            if module is not None:
                sys.modules.pop(getattr(module, "__name__", ""), None)
            _STATES.pop(key, None)


# ---- public surface --------------------------------------------------------

def list_plugins(vault: Path) -> list[dict[str, Any]]:
    return [
        {
            "name": state.name,
            "path": state.path,
            "tools": state.tools,
            "error": state.error,
            "loaded": not state.error,
        }
        for state in reload_plugins(vault)
    ]


def _registry(vault: Path) -> dict[str, PluginTool]:
    registry: dict[str, PluginTool] = {}
    for state in reload_plugins(vault):
        if state.error:
            continue
        module = _LOADED.get(_key(vault, state.name))
        if module is None:
            continue
        for name, function in _collect(module).items():
            if name in registry:
                # First plugin alphabetically wins; collisions are reported by
                # list_plugins() and visible in the tool name clash itself.
                continue
            registry[name] = PluginTool(
                name=name,
                plugin=state.name,
                path=state.path,
                function=function,
                accepts_target=_accepts_target(function),
            )
    return registry


def tool_names(vault: Path) -> list[str]:
    return sorted(_registry(vault))


def call(
    vault: Path,
    tool: str,
    *,
    target: str | None = None,
    params: dict[str, Any] | None = None,
    phase: str = "targeted",
) -> dict[str, Any]:
    """Invoke a plugin tool through the gate."""
    registry = _registry(vault)
    entry = registry.get(str(tool))
    if entry is None:
        raise KeyError(f"unknown plugin tool: {tool} (loaded: {', '.join(sorted(registry)) or 'none'})")

    payload = dict(params or {})

    def run() -> Any:
        if entry.accepts_target and target is not None:
            return entry.function(target=target, **payload)
        return entry.function(**payload)

    result = gate.execute(
        vault,
        action=f"plugin.{entry.plugin}.{entry.name}",
        phase=phase,
        function=run,
        target=target,
        inputs={"plugin": entry.plugin, "tool": entry.name, **payload},
        resume_hint=f"Re-run plugin tool {entry.name} from {entry.plugin}.py",
    )
    return result


def scaffold(vault: Path, name: str = "example") -> Path:
    """Write a commented example plugin so the folder explains itself."""
    directory = ensure_plugins_dir(vault)
    path = directory / f"{name}.py"
    if path.exists():
        return path
    path.write_text(
        '"""Example hunter plugin. Edit or delete freely."""\n'
        "\n"
        "\n"
        "def hello(target: str | None = None, **params):\n"
        '    """Return a dict. The gate records it in the ledger."""\n'
        '    return {"target": target, "params": params}\n'
        "\n"
        "\n"
        "TOOLS = {\n"
        '    "hello": hello,\n'
        "}\n",
        encoding="utf-8",
    )
    return path
