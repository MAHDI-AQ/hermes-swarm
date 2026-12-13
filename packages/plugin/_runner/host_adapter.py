"""One seam over the hermes-agent host surface the swarm runner reaches for (TOOL-10).

The runner grew up importing host internals from wherever it needed them: ``agent.subagents.*``
at module load, ``importlib`` lookups of ``_active_subagents`` in cancellation, ``tools.registry``
inside a pre-tool hot path, ``agent.daemon_pool`` in the executor. Two consequences, both real:

* **14 static + 16 dynamic host paths** meant a host rename could surface as an ``ImportError``
  at plugin load (no hooks at all) or as a silent ``None`` deep inside a cancel path.
* Every consumer re-implemented the fail-safe: ``try: import … except: pass`` in one place,
  ``getattr(…, None)`` in another, and a third that assumed the symbol existed.

``host_adapter`` is the seam. Each host symbol is declared once, with the *interface* that owns
it and a **signature guard** (the callable is only handed out when it can accept the keyword
arguments we actually pass). Consumers ask an interface, never a module:

    from . import host_adapter as _host
    names = _host.host_adapter().tool_registry.advertised_tool_names()
    pool_cls = _host.host_adapter().daemon_executor.pool_class(fallback=_get_pool_cls)

A missing or drifted host symbol resolves to ``None``/an empty result, never an exception, so a
host release degrades one capability instead of breaking the plugin.
"""
from __future__ import annotations

import contextlib
import importlib
import inspect
import sys
import threading
import time
from collections.abc import Mapping
from typing import Any

__all__ = [
    "ChildRunner",
    "DaemonExecutor",
    "DYNAMIC_HOST_PATHS",
    "EventSink",
    "HostAdapter",
    "HostSeam",
    "SessionPersistence",
    "STATIC_HOST_IMPORTS",
    "ToolRegistry",
    "guard_callable",
    "host_adapter",
    "host_lazy_attr",
    "reset_for_tests",
]

_LOGGER_NAME = "hermes_swarm.host_adapter"


def _log_debug(msg: str, *args: Any) -> None:
    import logging

    with contextlib.suppress(Exception):
        logging.getLogger(_LOGGER_NAME).debug(msg, *args)


def _import_host_module(module_path: str) -> Any:
    """Import a host module once (``sys.modules`` first), never raising."""
    raw = str(module_path or "").strip()
    if not raw:
        return None
    mod = sys.modules.get(raw)
    if mod is not None:
        return mod
    try:
        return importlib.import_module(raw)
    except Exception as exc:  # pragma: no cover - host-specific
        _log_debug("host module %s unavailable: %s", raw, exc)
        return None


def _resolve_attr(module_path: str, attr: str) -> Any:
    mod = _import_host_module(module_path)
    if mod is None:
        return None
    with contextlib.suppress(Exception):
        return getattr(mod, attr, None)
    return None


def host_lazy_attr(module_path: str, attr: str) -> Any:
    """``getattr(import(module_path), attr, None)`` with every failure swallowed."""
    return _resolve_attr(module_path, attr)


def guard_callable(fn: Any, *, accepts: tuple[str, ...] = (), why: str = "") -> Any:
    """Return *fn* only when it can accept our keyword arguments, else ``None``.

    A host release that renames or re-shapes a keyword (``tool_reason=`` → ``reason=``) turns
    into a clean "capability unavailable" instead of a ``TypeError`` inside a cancel path.
    Callables we cannot introspect (C functions, partials of builtins) pass through: refusing
    them would break working hosts to guard against a hypothetical one.
    """
    if not callable(fn):
        return None
    if not accepts:
        return fn
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):  # builtins/C callables: nothing to verify
        return fn
    params = sig.parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn
    names = set(params)
    missing = [k for k in accepts if k not in names]
    if missing:
        _log_debug("%s: signature drift, cannot pass %s", why or getattr(fn, "__name__", "?"), missing)
        return None
    return fn


class HostSeam:
    """Base class for one host interface: a named set of guarded symbol lookups."""

    name = "seam"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._probe: dict[str, Any] = {}

    # -- symbol access -----------------------------------------------------
    def symbol(self, module_path: str, attr: str, *, accepts: tuple[str, ...] = ()) -> Any:
        """Resolve ``module.attr`` with the signature guard applied."""
        value = _resolve_attr(module_path, attr)
        if accepts:
            return guard_callable(value, accepts=accepts, why=f"{module_path}.{attr}")
        return value

    def available(self) -> bool:
        """True when every *required* symbol of this interface resolves."""
        return bool(self.probe().get("ok"))

    def probe(self, *, force: bool = False) -> dict[str, Any]:
        """Per-interface availability, with the reason a symbol could not be used."""
        with self._lock:
            if self._probe and not force:
                return dict(self._probe)
        paths = [p for p in DYNAMIC_HOST_PATHS if p[0] == self.name]
        missing: list[str] = []
        optional_missing: list[str] = []
        resolved: list[str] = []
        for _iface, module_path, attr, required, why in paths:
            value = _resolve_attr(module_path, attr)
            label = f"{module_path}.{attr}"
            if value is None:
                (missing if required else optional_missing).append(f"{label} ({why})")
            else:
                resolved.append(label)
        out = {
            "interface": self.name,
            "ok": not missing,
            "resolved": resolved,
            "missing": missing,
            "optional_missing": optional_missing,
            "ts": time.time(),
        }
        with self._lock:
            self._probe = dict(out)
        return out


class ChildRunner(HostSeam):
    """Build/run/steer a persistent child agent (the private subagent runner)."""

    name = "child_runner"

    def build_child(self) -> Any:
        """``_build_child_preserving_parent_tools`` — the kwargs-driven persistent builder."""
        return self.symbol("agent.subagents.results", "_build_child_preserving_parent_tools")

    def run_lifecycle(self) -> Any:
        """``_run_child_lifecycle`` — runs one child turn."""
        return self.symbol("agent.subagents.results", "_run_child_lifecycle")

    def build_child_agent(self) -> Any:
        """``_build_child_agent`` — the plain spawn path (kwargs filtered by the bridge)."""
        return self.symbol("agent.subagents.spawn", "_build_child_agent")

    def active_subagents(self) -> Mapping[str, Any]:
        """The host's live subagent registry map (``{}`` when unavailable)."""
        value = self.symbol("agent.subagents.registry", "_active_subagents")
        return value if isinstance(value, Mapping) else {}

    def active_subagents_lock(self) -> Any:
        """The lock the host uses around ``_active_subagents`` (may be ``None``)."""
        return self.symbol("agent.subagents.registry", "_active_subagents_lock")

    def steer_subagent(self) -> Any:
        """``steer_subagent(subagent_id, text, owner_session_id=None)``."""
        return self.symbol(
            "agent.subagents.registry", "steer_subagent", accepts=("subagent_id", "text")
        )

    def interrupt_subagent(self) -> Any:
        """``interrupt_subagent(subagent_id)``."""
        return self.symbol("agent.subagents.registry", "interrupt_subagent", accepts=("subagent_id",))

    def request_hard_interrupt(self) -> Any:
        """``request_hard_interrupt(agent, reason, tool_reason=...)``."""
        return self.symbol(
            "agent.interrupt_control", "request_hard_interrupt", accepts=("agent", "reason")
        )


class SessionPersistence(HostSeam):
    """Open a host persistence handle and resume a stored child session."""

    name = "session_persistence"

    def open_persistence(self) -> Any:
        return self.symbol("persistence_assembly", "open_persistence")

    def profile_scope(self) -> Any:
        return self.symbol("persistence_assembly", "profile_scope")

    def stored_child_session(self) -> Any:
        return self.symbol("agent.subagents.sessions", "stored_child_session", accepts=("session_id",))

    def conversation_request(self) -> Any:
        return self.symbol("persistence.conversation.messages", "ConversationRequest")


class ToolRegistry(HostSeam):
    """The live host tool registry (what this process actually advertises right now)."""

    name = "tool_registry"

    def registry(self) -> Any:
        return self.symbol("tools.registry", "registry")

    def entries(self) -> list[Any]:
        """Every registered tool entry, or ``[]`` when the registry cannot be read."""
        reg = self.registry()
        getter = getattr(reg, "get_all_entries", None) if reg is not None else None
        if not callable(getter):
            getter = self.symbol("tools.registry", "get_all_entries")
        if not callable(getter):
            return []
        with contextlib.suppress(Exception):
            raw = getter()
            if isinstance(raw, (list, tuple)):
                return list(raw)
            if isinstance(raw, Mapping):
                return list(raw.values())
        return []

    def advertised_tool_names(self) -> set[str]:
        """Names the host advertises — a newer host tool must never fail closed by name."""
        names: set[str] = set()
        for entry in self.entries():
            name = str(getattr(entry, "name", "") or "").strip()
            if not name and isinstance(entry, Mapping):
                name = str(entry.get("name") or "").strip()
            if name:
                names.add(name)
        return names

    def tool_metadata(self, tool_name: str) -> Any:
        """One tool's declared metadata/annotations (``None`` when unknown)."""
        want = str(tool_name or "").strip()
        if not want:
            return None
        for entry in self.entries():
            name = str(getattr(entry, "name", "") or "").strip()
            if name != want:
                continue
            for attr in ("annotations", "metadata", "meta"):
                value = getattr(entry, attr, None)
                if value is not None:
                    return value
            return entry
        return None

    def toolset_expander(self) -> Any:
        """``agent.subagents.toolsets._expand_parent_toolsets`` — composite toolset expansion.

        Declared here so the host surface has one owner; ``_policies.capability`` keeps its own
        tolerant probe because policies must load *before* the runner does (import-order)."""
        return self.symbol("agent.subagents.toolsets", "_expand_parent_toolsets")


class DaemonExecutor(HostSeam):
    """The host's thread-pool class (a daemon pool keeps the gateway non-blocking on exit)."""

    name = "daemon_executor"

    def pool_class(self, fallback: Any = None) -> Any:
        """``DaemonThreadPoolExecutor`` when available, else *fallback*, else stdlib."""
        resolved = self.symbol("agent.daemon_pool", "DaemonThreadPoolExecutor")
        if callable(resolved):
            return resolved
        if callable(fallback):
            with contextlib.suppress(Exception):
                return fallback()
        from concurrent.futures import ThreadPoolExecutor

        return ThreadPoolExecutor

    def prefers_daemon_pool(self) -> bool:
        return callable(self.symbol("agent.daemon_pool", "DaemonThreadPoolExecutor"))


class EventSink(HostSeam):
    """Emit plugin events to the host (TUI / gateway / desktop bridges)."""

    name = "event_sink"

    def plugin_events(self) -> Any:
        return self.symbol("hermes_cli.plugin_events", "emit") or self.symbol(
            "hermes_cli.plugin_events", "broadcast"
        )

    def emit(self, event: str, payload: Any = None) -> bool:
        """Best-effort emit: tries ``(event, payload)``, ``(payload,)`` then ``(event,)``."""
        fn = self.symbol("hermes_cli.plugin_events", "emit") or self.symbol(
            "hermes_cli.plugin_events", "broadcast"
        )
        if not callable(fn):
            return False
        for call in ((event, payload), (payload,), (event,)):
            with contextlib.suppress(Exception):
                fn(*call)
                return True
        return False

    def session_context(self) -> Any:
        """``gateway.session_context`` (session-env reader), when importable."""
        return _import_host_module("gateway.session_context")


class HostAdapter:
    """The five host interfaces, plus one diagnostic that says what this host still provides."""

    def __init__(self) -> None:
        self.child_runner = ChildRunner()
        self.session_persistence = SessionPersistence()
        self.tool_registry = ToolRegistry()
        self.daemon_executor = DaemonExecutor()
        self.event_sink = EventSink()

    def seams(self) -> tuple[HostSeam, ...]:
        return (
            self.child_runner,
            self.session_persistence,
            self.tool_registry,
            self.daemon_executor,
            self.event_sink,
        )

    def probe(self, *, force: bool = False) -> dict[str, Any]:
        """One dict for ``/swarm doctor``: per-interface availability + missing symbols."""
        seams = {seam.name: seam.probe(force=force) for seam in self.seams()}
        return {
            "ok": all(seam.get("ok") for seam in seams.values()),
            "seams": seams,
            "static_imports": len(STATIC_HOST_IMPORTS),
            "dynamic_paths": len(DYNAMIC_HOST_PATHS),
        }


# ── declared host surface ─────────────────────────────────────────────────────
#
# ``STATIC_HOST_IMPORTS``: modules imported at plugin load. Grouped by the interface that owns
# them so a load-time failure can be attributed instead of guessed at.
STATIC_HOST_IMPORTS: tuple[tuple[str, str], ...] = (
    ("agent.subagents.results", "child_runner"),
    ("agent.subagents.spawn", "child_runner"),
    ("agent.subagents.registry", "child_runner"),
    ("agent.subagents.sessions", "session_persistence"),
    ("agent.subagents.config", "session_persistence"),
    ("agent.subagents.toolsets", "tool_registry"),
    ("agent.subagent_lifecycle", "child_runner"),
    ("agent.interrupt_control", "child_runner"),
    ("agent.daemon_pool", "daemon_executor"),
    ("agent.display", "event_sink"),
    ("agent.memory_provider", "session_persistence"),
    ("agent.usage_pricing", "event_sink"),
    ("gateway.session_context", "event_sink"),
    ("tools.registry", "tool_registry"),
)

#: ``(interface, module, attr, required, why)`` — every dynamic host path the runner resolves.
DYNAMIC_HOST_PATHS: tuple[tuple[str, str, str, bool, str], ...] = (
    ("child_runner", "agent.subagents.results", "_build_child_preserving_parent_tools", True, "persistent child build"),
    ("child_runner", "agent.subagents.results", "_run_child_lifecycle", True, "child turn lifecycle"),
    ("child_runner", "agent.subagents.spawn", "_build_child_agent", False, "kwargs signature filter"),
    ("child_runner", "agent.subagents.registry", "_active_subagents", False, "live runner lookup"),
    ("child_runner", "agent.subagents.registry", "_active_subagents_lock", False, "live runner lookup"),
    ("child_runner", "agent.subagents.registry", "steer_subagent", False, "in-turn steer fallback"),
    ("child_runner", "agent.subagents.registry", "interrupt_subagent", False, "cooperative interrupt"),
    ("child_runner", "agent.interrupt_control", "request_hard_interrupt", False, "hard interrupt"),
    ("child_runner", "agent.subagent_lifecycle", "get_active_subagent_parent", False, "root-owner capture"),
    ("session_persistence", "persistence_assembly", "open_persistence", True, "transcript resume"),
    ("session_persistence", "persistence_assembly", "profile_scope", True, "transcript resume"),
    ("session_persistence", "persistence.conversation.messages", "ConversationRequest", True, "transcript resume"),
    ("session_persistence", "agent.subagents.sessions", "stored_child_session", False, "tip session resume"),
    ("session_persistence", "agent.subagents.config", "_load_config", False, "child iteration budget"),
    ("daemon_executor", "agent.daemon_pool", "DaemonThreadPoolExecutor", False, "non-blocking pool"),
    ("tool_registry", "tools.registry", "registry", False, "advertised tool names"),
)


_ADAPTER_LOCK = threading.Lock()
_ADAPTER: HostAdapter | None = None


def host_adapter() -> HostAdapter:
    """The process-wide adapter (cheap: the seams hold no host state of their own)."""
    global _ADAPTER
    with _ADAPTER_LOCK:
        if _ADAPTER is None:
            _ADAPTER = HostAdapter()
        return _ADAPTER


def reset_for_tests() -> None:
    """Drop the cached adapter so a test can install a fake host surface."""
    global _ADAPTER
    with _ADAPTER_LOCK:
        _ADAPTER = None
