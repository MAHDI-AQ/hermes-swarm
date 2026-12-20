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
import importlib.util
import inspect
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

__all__ = [
    "AcpClient",
    "ChildRunner",
    "DaemonExecutor",
    "Delegation",
    "DYNAMIC_HOST_PATHS",
    "EventSink",
    "HostAdapter",
    "HostSdk",
    "HostSeam",
    "PluginLlm",
    "SDK_MODULE_KEY",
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


#: One stable ``sys.modules`` key for the SDK glue, shared by every consumer that loads it by path.
SDK_MODULE_KEY = "hermes_swarm_sdk_compat"
_SDK_TARGET = Path(__file__).resolve().parent.parent / "_host" / "sdk_compat.py"


def _sdk_module() -> Any:
    """``_host/sdk_compat.py`` for this process (package import first, then one path load).

    The plugin is loaded under several package names (installed package, test kit, plain path),
    so the glue is registered under :data:`SDK_MODULE_KEY` and every later caller — including
    ``_board.telemetry_shared`` and ``dashboard.routes_read`` — shares that one instance and its
    module cache instead of re-importing it.
    """
    cached = sys.modules.get(SDK_MODULE_KEY)
    if cached is not None:
        return cached
    pkg = str(__package__ or "")
    if pkg.endswith("._runner"):
        pkg = pkg[: -len("._runner")]
    if pkg:
        with contextlib.suppress(Exception):
            mod = importlib.import_module(f"{pkg}._host.sdk_compat")
            sys.modules[SDK_MODULE_KEY] = mod
            return mod
    for name in ("_host.sdk_compat", "packages.plugin._host.sdk_compat"):
        mod = sys.modules.get(name)
        if mod is not None:
            sys.modules[SDK_MODULE_KEY] = mod
            return mod
    if not _SDK_TARGET.is_file():
        return None
    with contextlib.suppress(Exception):
        spec = importlib.util.spec_from_file_location(SDK_MODULE_KEY, _SDK_TARGET)
        if spec is not None and spec.loader is not None:
            mod = importlib.util.module_from_spec(spec)
            sys.modules[SDK_MODULE_KEY] = mod
            try:
                spec.loader.exec_module(mod)
            except Exception:
                sys.modules.pop(SDK_MODULE_KEY, None)
                return None
            return mod
    return None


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


class HostSdk:
    """The plugin-SDK seam: YAML, storage, SQLite, clocks, file safety, redaction, sessions.

    ``_host/sdk_compat.py`` owns the *resolution* (one ``importlib`` per module, cached, never
    raising) because the same symbols are needed before the runner loads. This class is the named
    surface the rest of the plugin asks, so no consumer carries a private-host import, a
    hand-built ``state.db`` URI or its own idea of the plugin data directory:

        sdk = _host.host_adapter().sdk
        conn = sdk.open_readonly_connection(sdk.state_db_path())
        rows = sdk.reader_for(conn).session_rows((session_id,))

    Unlike the five interfaces above, a missing SDK symbol is *not* an error: each one has the
    pre-28 fallback documented in ``sdk_compat``, so :meth:`probe` reports ``ok`` for "the glue
    loaded" and lists the capabilities this host does not ship as ``degraded``.
    """

    name = "sdk"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._probe: dict[str, Any] = {}

    # -- resolution --------------------------------------------------------
    def module(self) -> Any:
        """``_host/sdk_compat`` for this process, or ``None`` when it cannot be loaded."""
        return _sdk_module()

    def available(self) -> bool:
        return self.module() is not None

    def capabilities(self) -> dict[str, bool]:
        """Which documented SDK modules this host ships (empty when the glue is absent)."""
        fn = getattr(self.module(), "capabilities", None)
        if not callable(fn):
            return {}
        with contextlib.suppress(Exception):
            raw = fn()
            if isinstance(raw, Mapping):
                return {str(k): bool(v) for k, v in raw.items()}
        return {}

    def probe(self, *, force: bool = False) -> dict[str, Any]:
        """``{ok, module, capabilities, degraded}`` for ``/swarm doctor``."""
        with self._lock:
            if self._probe and not force:
                return dict(self._probe)
        caps = self.capabilities()
        mod = self.module()
        out = {
            "interface": self.name,
            "ok": mod is not None,
            "module": str(getattr(mod, "__name__", "") or ""),
            "capabilities": caps,
            "degraded": sorted(name for name, ok in caps.items() if not ok),
            "ts": time.time(),
        }
        with self._lock:
            self._probe = dict(out)
        return out

    # -- YAML --------------------------------------------------------------
    def yaml_available(self) -> bool:
        fn = getattr(self.module(), "yaml_available", None)
        return bool(fn()) if callable(fn) else False

    def yaml_safe_load(self, stream: Any) -> Any:
        """``hermes_yaml.safe_load`` (PyYAML fallback); raises when no reader exists."""
        fn = getattr(self.module(), "yaml_safe_load", None)
        if not callable(fn):
            raise ImportError("hermes_yaml is unavailable and sdk_compat did not load")
        return fn(stream)

    def yaml_safe_dump(self, data: Any, *, default_flow_style: bool = False) -> str:
        """``hermes_yaml.safe_dump`` as text; raises when no writer exists."""
        fn = getattr(self.module(), "yaml_safe_dump", None)
        if not callable(fn):
            raise ImportError("hermes_yaml is unavailable and sdk_compat did not load")
        return str(fn(data, default_flow_style=default_flow_style))

    # -- plugin storage ----------------------------------------------------
    def plugin_data_dir(self, plugin_id: str | None = None, *, create: bool = True) -> Path | None:
        """``<hermes home>/plugin-data/<plugin id>/`` through ``plugins.plugin_storage``."""
        fn = getattr(self.module(), "plugin_data_dir", None)
        if not callable(fn):
            return None
        with contextlib.suppress(Exception):
            return fn(*((plugin_id,) if plugin_id else ()), create=create)
        return None

    def plugin_db_path(self, name: str = "swarm_bus.db", plugin_id: str | None = None) -> Path | None:
        """A plugin-owned SQLite path (``plugin_data_dir`` fallback included)."""
        fn = getattr(self.module(), "plugin_db_path", None)
        if not callable(fn):
            return None
        with contextlib.suppress(Exception):
            return fn(*((name, plugin_id) if plugin_id else (name,)))
        return None

    def state_db_path(self) -> Path | None:
        """``<hermes home>/state.db`` — read-only, never created by the plugin."""
        fn = getattr(self.module(), "state_db_path", None)
        if not callable(fn):
            return None
        with contextlib.suppress(Exception):
            return fn()
        return None

    # -- SQLite ------------------------------------------------------------
    def read_only_db_uri(self, path: str | Path) -> str:
        """``sqlite_support.read_only_db_uri`` (the seam's own ``mode=ro`` shape otherwise)."""
        fn = getattr(self.module(), "read_only_db_uri", None)
        if not callable(fn):
            return f"file:{Path(path).as_posix()}?mode=ro"
        with contextlib.suppress(Exception):
            return str(fn(path))
        return f"file:{Path(path).as_posix()}?mode=ro"

    def open_readonly_connection(
        self, path: str | Path | None, *, timeout: float = 2.0, busy_timeout_ms: int = 5000
    ) -> Any:
        """One read-only handle, or ``None`` — the seam never raises into a request path."""
        if path is None:
            return None
        fn = getattr(self.module(), "open_readonly_connection", None)
        if not callable(fn):
            return None
        with contextlib.suppress(Exception):
            return fn(path, timeout=timeout, busy_timeout_ms=busy_timeout_ms)
        return None

    def apply_wal(self, conn: Any, *, db_label: str = "swarm_bus.db", require_wal: bool = False) -> str:
        """``sqlite_support.apply_wal_with_fallback`` for the plugin's own store."""
        fn = getattr(self.module(), "apply_wal_with_fallback", None)
        if not callable(fn) or conn is None:
            return ""
        with contextlib.suppress(Exception):
            return str(fn(conn, db_label=db_label, require_wal=require_wal) or "")
        return ""

    # -- clock -------------------------------------------------------------
    def deadline_clock(self) -> float:
        """``hermes_time.deadline_clock``: a suspend-aware, process-local expiry clock."""
        fn = getattr(self.module(), "deadline_clock", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                return float(fn())
        return time.monotonic()

    # -- file safety -------------------------------------------------------
    def read_block_error(self, path: str | Path) -> str | None:
        """Host reason a read of *path* is refused, or ``None``."""
        fn = getattr(self.module(), "get_read_block_error", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                return fn(path)
        return None

    def write_denied_error(self, path: str | Path, *, verb: str = "Write", entry: bool = False) -> str | None:
        """Host reason a write of *path* is refused, or ``None``."""
        fn = getattr(self.module(), "get_write_denied_error", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                return fn(path, verb=verb, entry=entry)
        return None

    def write_denied(self, path: str | Path) -> bool:
        fn = getattr(self.module(), "is_write_denied", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                return bool(fn(path))
        return False

    # -- redaction ---------------------------------------------------------
    def redact(self, text: Any, *, ctx: Any = None, force: bool = True) -> str:
        """``ctx.redact_text`` when granted; the caller's text unchanged otherwise."""
        fn = getattr(self.module(), "redact_text", None)
        if not callable(fn):
            return "" if text is None else str(text)
        with contextlib.suppress(Exception):
            return str(fn(text, ctx=ctx, force=force))
        return "" if text is None else str(text)

    # -- sessions ----------------------------------------------------------
    def persistence_reader(self, path: str | Path | None) -> Any:
        """``open_persistence_reader(path)`` — the context manager, or ``None``.

        Guarded twice: the host must ship the opener (``sdk_compat.persistence_available``) and
        the call itself must not raise (a store this host cannot assemble answers ``None``, so the
        caller falls back to the legacy read-only handle).
        """
        if path is None:
            return None
        mod = self.module()
        probe = getattr(mod, "persistence_available", None)
        if not callable(probe) or not probe():
            return None
        opener = _resolve_attr("persistence_assembly", "open_persistence_reader")
        if not callable(opener):
            return None
        with contextlib.suppress(Exception):
            return opener(Path(path))
        return None

    def profile_scope(self, target: str | Path | None = None) -> Any:
        """``persistence_assembly.profile_scope`` for *target* (``None`` when unsupported)."""
        fn = getattr(self.module(), "profile_scope_for", None)
        if not callable(fn):
            return None
        with contextlib.suppress(Exception):
            return fn(target)
        return None

    def reader(self, path: str | Path | None = None, *, conn: Any = None) -> Any:
        """A :class:`StateReader` over *path* or a caller-owned *conn* (``None`` without glue)."""
        fn = getattr(self.module(), "state_reader", None)
        if not callable(fn):
            return None
        with contextlib.suppress(Exception):
            return fn(path, conn=conn)
        return None

    def reader_for(self, value: Any, *, path: str | Path | None = None) -> Any:
        """Coerce ``None`` / a reader / a caller-owned connection into a reader."""
        fn = getattr(self.module(), "reader_for", None)
        if not callable(fn):
            return None
        with contextlib.suppress(Exception):
            return fn(value, path=path)
        return None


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


class Delegation(HostSeam):
    """Optional companion surface: ``advanced-delegation`` config + backend listing.

    Read-only by design: the swarm never registers a competing ``DelegationProvider``; it reads
    ``ctx.delegation_backends.list_backends()`` / ``hermes_cli.config.load_config_readonly`` so
    ``/delegation`` and ``delegate_task`` prompt caching stay undisturbed.
    """

    name = "delegation"

    def list_backends(self, ctx: Any = None) -> list[dict[str, Any]]:
        """Registered delegation backends (``ctx.delegation_backends`` first), plain data."""
        raw: Any = None
        facade = getattr(ctx, "delegation_backends", None) if ctx is not None else None
        lister = getattr(facade, "list_backends", None) if facade is not None else None
        if callable(lister):
            with contextlib.suppress(Exception):
                raw = lister()
        if raw is None:
            lister = self.symbol("agent.delegation_backends", "list_backends")
            if callable(lister):
                with contextlib.suppress(Exception):
                    raw = lister()
        out: list[dict[str, Any]] = []
        if not isinstance(raw, (list, tuple)):
            return out
        for item in raw:
            if isinstance(item, Mapping):
                name = str(item.get("name") or "").strip()
                label = str(item.get("label") or name).strip()
                desc = str(item.get("description") or "").strip()
                available = bool(item.get("available", True))
                reason = str(item.get("reason") or "").strip()
                keys = item.get("route_keys") or ()
            else:
                name = str(getattr(item, "name", "") or "").strip()
                label = str(getattr(item, "label", name) or name).strip()
                desc = str(getattr(item, "description", "") or "").strip()
                available = bool(getattr(item, "available", True))
                reason = str(getattr(item, "reason", "") or "").strip()
                keys = getattr(item, "route_keys", ()) or ()
            if not name:
                continue
            out.append(
                {
                    "name": name,
                    "label": label,
                    "description": desc,
                    "available": available,
                    "reason": reason,
                    "route_keys": [str(k) for k in keys if isinstance(k, str) and k.strip()],
                }
            )
        return out

    def load_config_readonly(self) -> dict[str, Any]:
        """``hermes_cli.config.load_config_readonly()`` result, or ``{}`` when unavailable."""
        fn = self.symbol("hermes_cli.config", "load_config_readonly")
        if callable(fn):
            with contextlib.suppress(Exception):
                data = fn()
                if isinstance(data, Mapping):
                    return dict(data)
        return {}


class AcpClient(HostSeam):
    """Optional ``agent.acp_client`` seam (per-seat ``driver='acp'`` execution)."""

    name = "acp_client"

    def client_class(self) -> Any:
        """``agent.acp_client.ACPClient`` when this host ships it, else ``None``."""
        return self.symbol("agent.acp_client", "ACPClient")

    def available(self) -> bool:
        return callable(self.client_class())


class PluginLlm(HostSeam):
    """Optional ``ctx.llm`` / ``agent.plugin_llm`` seam for one-shot micro-calls."""

    name = "plugin_llm"

    def trust_error_class(self) -> Any:
        return self.symbol("agent.plugin_llm", "PluginLlmTrustError")

    def complete_fn(self, ctx: Any = None) -> Any:
        llm = getattr(ctx, "llm", None) if ctx is not None else None
        fn = getattr(llm, "complete", None) if llm is not None else None
        return fn if callable(fn) else None


class HostAdapter:
    """The five host interfaces, plus optional Wave 28.2 companion seams and diagnostics."""

    def __init__(self) -> None:
        self.child_runner = ChildRunner()
        self.session_persistence = SessionPersistence()
        self.tool_registry = ToolRegistry()
        self.daemon_executor = DaemonExecutor()
        self.event_sink = EventSink()
        self.sdk = HostSdk()
        # Optional companion-plugin / SDK surfaces (Wave 28.2B). Kept out of ``seams()`` so the
        # five-interface contract and its probe counts stay stable; each degrades to None/[].
        self.delegation = Delegation()
        self.acp_client = AcpClient()
        self.plugin_llm = PluginLlm()

    def seams(self) -> tuple[HostSeam, ...]:
        """The five *host-interface* seams (the SDK glue is separate: see :attr:`sdk`)."""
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
        sdk = self.sdk.probe(force=force)
        return {
            "ok": all(seam.get("ok") for seam in seams.values()) and bool(sdk.get("ok")),
            "seams": seams,
            "sdk": sdk,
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
