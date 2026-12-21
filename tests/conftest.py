"""Pytest session isolation for hermes-swarm tests.

1. Prevents ``hermes_bootstrap`` / ``hermes_cli.venv_sync`` from triggering
   ``sys._hermes_relaunched`` when tests import ``hermes_cli.*`` from a local
   ``hermes-agent`` checkout (relaunching ``pytest.__main__`` into a store
   interpreter without ``pytest``).
2. Prevents host Hermes session environment variables (``HERMES_SESSION_KEY``,
   ``HERMES_SESSION_ID``) from leaking into isolated test runs unless a test
   explicitly sets them.
3. Restores the process-global state a test can leak into the next one: the
   environment (including ``HERMES_HOME`` / ``HERMES_SWARM_DB_PATH``), cwd,
   ``sys.path``, the plugin's runtime singleton (``_PLUGIN_CTX``, tool/watchdog
   contexts and the RAM caches behind them), the shared ``RuntimeState`` dataclass
   (``runtime_config``, ``known_cold_sessions``, ``suspended_scopes``, …), the
   runner's lane registry + ``subprocess.Popen`` capture patch, ``EVENT_HUB``
   subscribers, the SQLite pool, and modules imported from an ``hermes-agent``
   checkout while a test had ``HERMES_HOME`` pointed at a throwaway profile.

Why (3) matters: tests that exercise the live host import ``hermes_cli.plugins``,
``agent.title_generator`` and ``agent.tool_snapshot`` under ``HERMES_HOME=tmp``.
Python caches imports in ``sys.modules`` for the whole session, so the *first*
test's throwaway profile decided which home those modules resolved against for
every later test (PluginManager skill metadata, the titler's store probe, the
tool-snapshot refresh). The inverse leak — a stale ``_PLUGIN_CTX`` (a fake ctx
whose ``HERMES_HOME``/DB are gone) left by dozens of fixtures — poisoned
``init.register()``/``_apply_config()`` in a later test. Both made whole-file runs
order-dependent while each test passed in isolation. Fixtures that own this state
should still clean up; this autouse fixture makes forgetting them harmless.

The ordering rule this enforces: **a test observes only what it (or a
fixture it asked for) created.** Anything a test mutates is snapshotted before it
runs and restored afterwards, so a test passes alone, in a file, in the full
suite, and under ``pytest -n auto`` (each xdist worker is its own process, so all
of this state is already per-worker).
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import os
import shutil
import subprocess
import sys
import tempfile
from collections import deque
from typing import Any

import pytest

os.environ.setdefault("HERMES_DISABLE_LAZY_INSTALLS", "1")

_REPO_ROOT = os.path.normcase(
    os.path.realpath(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)


def _is_inside_repo_root(path: str) -> bool:
    if not path:
        return True
    try:
        resolved = os.path.normcase(os.path.realpath(os.path.expanduser(os.path.expandvars(path))))
    except Exception:
        return True
    return resolved == _REPO_ROOT or resolved.startswith(_REPO_ROOT + os.sep)


def _ensure_safe_tempdir() -> str:
    """Keep Python's tempdir strictly outside ``<REPO_ROOT>`` (EL-13).

    On Windows, when ``TEMP``/``TMP``/``TMPDIR`` are unset or point inside the checkout,
    ``tempfile.gettempdir()`` falls back to ``os.getcwd()`` and caches it globally in
    ``tempfile.tempdir``, polluting the repo root with ``swarm-golden-repo-*``,
    ``hermes-swarm-brain-locks``, and ``hermes-swarm-mem-blobs``.
    """
    candidates: list[str] = []
    for key in ("TMPDIR", "TEMP", "TMP"):
        val = (os.environ.get(key) or "").strip()
        if val:
            candidates.append(val)
    local_app = (os.environ.get("LOCALAPPDATA") or "").strip()
    if local_app:
        candidates.append(os.path.join(local_app, "Temp"))
    candidates.append(os.path.join(os.path.expanduser("~"), ".cache", "hermes-swarm-tmp"))
    if sys.platform != "win32":
        candidates.append("/tmp")

    chosen = ""
    for cand in candidates:
        if _is_inside_repo_root(cand):
            continue
        try:
            os.makedirs(cand, exist_ok=True)
            if os.path.isdir(cand) and os.access(cand, os.W_OK):
                chosen = cand
                break
        except OSError:
            continue
    if not chosen:
        chosen = os.path.join(os.path.expanduser("~"), ".cache", "hermes-swarm-tmp")
        os.makedirs(chosen, exist_ok=True)

    for key in ("TMPDIR", "TEMP", "TMP"):
        cur = (os.environ.get(key) or "").strip()
        if not cur or _is_inside_repo_root(cur):
            os.environ[key] = chosen
    if tempfile.tempdir is None or _is_inside_repo_root(str(tempfile.tempdir)):
        tempfile.tempdir = chosen
    return chosen


_ensure_safe_tempdir()

_PLUGIN_PKGS = ("swarm_bus_test_pkg", "plugin")

# Host modules that tests import through a temporary HERMES_HOME/sys.path.  They are
# process-global singletons: if an earlier test shadows or deletes one (e.g. a temp
# ``tools`` package), every later live-host test answers from the wrong module.  Keep
# the exact pre-test objects and restore them after teardown.
_CRITICAL_HOST_MODULES = (
    "tools",
    "tools.user_device",
    "tools.user_device.schema",
    "agent",
    "agent.tool_snapshot",
    "agent.title_generator",
    "hermes_cli",
    "hermes_cli.plugins",
    "persistence_assembly",
    "hermes_constants",
)

# RAM caches/sets on the runtime facade (``init`` re-exports all of them). Every one
# is keyed by session/scope and persisted by production behaviour, so a test that
# fills one changes what a later test observes for the same identifiers.
_RUNTIME_COLLECTIONS = (
    "LIVE_ACTIVITY",
    "_REARM_QUEUE",
    "_REARM",
    "_TERMINAL_OUTPUTS",
    "_FAILURE_STREAK",
    "_CONSEC_ERR",
    "_TIP_ALIASES",
    "_TIP_ALIAS_MAP",
    "_GIT_SHA_CACHE",
    "_SPAWN_CONTEXT",
    "_NON_SWARM_SEEN",
    "_LIVE_LLM_SESSIONS",
    "_SWARM_OPT_IN_SESSIONS",
    "_SLASH_OPT_IN_SESSIONS",
    "_OPT_OUT_SESSIONS",
    "_SWARM_DISCOVERY_SESSIONS",
    "_TURN_STATUS_ONLY_SESSIONS",
    "_STICKY_PROMPT_MODE",
    "_ROLE_HINT_QUEUE",
    "_REPLAY_COOLDOWN",
    "_SEEN_STEERS",
    "_FINAL_NOTICES_DELIVERED",
    "_RECENT_SWARM_SESSIONS",
    "_TITLED_PASTE_SESSIONS",
    "_SESSION_COORDS",
    "_KNOWN_COLD_SESSIONS",
    "_BOOT_RECONCILED_DBS",
    "_BUDGET_FROZEN_SCOPES",
    "_SCOPE_BROWSER_URLS",
    "_PENDING_INTERACTIVE_APPROVALS",
)


def _norm(path: str) -> str:
    """Normalized absolute path without instantiating ``pathlib`` (tests may fake POSIX)."""
    return os.path.normcase(os.path.realpath(os.path.expanduser(os.path.expandvars(str(path)))))


def _hermes_agent_roots() -> tuple[str, ...]:
    """Existing hermes-agent checkouts whose modules capture process-home state."""
    tests_dir = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.abspath(os.path.join(tests_dir, ".."))
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    hermes_home = os.environ.get("HERMES_HOME", "").strip()
    candidates = [
        (os.environ.get("HERMES_AGENT_DIR") or "").strip(),
        os.path.join(os.path.dirname(hermes_home), "hermes-agent") if hermes_home else "",
        os.path.join(local_app, "hermes", "hermes-agent") if local_app else "",
        os.path.join(os.path.expanduser("~"), "AppData", "Local", "hermes", "hermes-agent"),
        os.path.join(os.path.expanduser("~"), ".local", "share", "hermes", "hermes-agent"),
        os.path.join(os.path.expanduser("~"), ".hermes", "hermes-agent"),
        os.path.join(os.path.dirname(repo_root), "hermes-agent"),
        os.path.join(os.path.dirname(os.path.dirname(repo_root)), "hermes-agent"),
    ]
    roots: list[str] = []
    for raw in candidates:
        if not raw:
            continue
        normalized = _norm(raw)
        if os.path.isdir(os.path.join(normalized, "agent")) and normalized not in roots:
            roots.append(normalized)
    return tuple(roots)


def _preimport_host_tools() -> None:
    """``tools`` facade sits at repo root; import host ``tools`` first."""
    for root in _hermes_agent_roots():
        if os.path.isdir(os.path.join(root, "tools")):
            before = list(sys.path)
            sys.path.insert(0, root)
            try:
                __import__("tools")
            except Exception:
                pass
            finally:
                sys.path[:] = before
            return


_preimport_host_tools()


# Third-party install trees a discovered checkout drags along. A hermes-agent root owns
# its own interpreter, so every dependency imported through that root (``fastapi``,
# ``starlette``, ``pydantic``, pytest plugins…) reports a ``__file__`` under
# ``<root>/venv/Lib/site-packages`` or ``<root>/venv/lib/python3.X/site-packages``.
# Those modules are shared class identities for the whole process: dropping one and
# letting it re-import yields a *second* ``FastAPI``/``APIRouter`` class set, and an app
# or router built from the first set then rejects the other's (``include_router`` fails
# or the route answers 404/500). Only the checkout's own packages capture home/state, so
# only those may be forgotten.
_THIRD_PARTY_DIRS = ("site-packages", "dist-packages")


def _is_third_party_normalized(normalized: str) -> bool:
    """True for a path inside a ``site-packages``/``dist-packages`` install tree."""
    parts = normalized.replace("\\", "/").split("/")
    return any(part.lower() in _THIRD_PARTY_DIRS for part in parts)


def _is_agent_normalized(normalized: str, roots: tuple[str, ...]) -> bool:
    """Classify an already-normalized path as belonging to an hermes-agent checkout."""
    if _is_third_party_normalized(normalized):
        return False
    for root in roots:
        if normalized == root or normalized.startswith(root + os.sep):
            return True
    return False


def _is_agent_path(path: str, roots: tuple[str, ...]) -> bool:
    return _is_agent_normalized(_norm(path), roots)


def _is_agent_module(mod: Any, roots: tuple[str, ...]) -> bool:
    file = getattr(mod, "__file__", None)
    return bool(file) and _is_agent_path(str(file), roots)



def _copy_collection(value: Any) -> Any:
    with contextlib.suppress(Exception):
        if isinstance(value, dict):
            return dict(value)
        if isinstance(value, list):
            return list(value)
        if isinstance(value, set):
            return set(value)
    return None


def _restore_collection(live: Any, saved: Any) -> None:
    with contextlib.suppress(Exception):
        if isinstance(live, dict) and isinstance(saved, dict):
            live.clear()
            live.update(saved)
        elif isinstance(live, list) and isinstance(saved, list):
            live[:] = saved
        elif isinstance(live, set) and isinstance(saved, set):
            live.clear()
            live.update(saved)


def _clone_mapping_of_dicts(value: Any) -> Any:
    """Clone ``{key: {inner...}}`` registries one level deep (locks/process records stay shared-safe)."""
    try:
        if isinstance(value, dict) and all(isinstance(v, dict) for v in value.values()):
            return {k: dict(v) for k, v in value.items()}
    except Exception:
        return _clone_value(value)
    return _clone_value(value)


def _clone_value(value: Any) -> Any:
    """Shallow-copy a mutable runtime container, preserving its concrete type.

    ``copy.copy`` keeps an ``OrderedDict`` ordered and a ``deque`` bounded; locks,
    modules, timers and other opaque objects return ``None`` (restored by identity).
    """
    try:
        if isinstance(value, (dict, list, set, deque)):
            return copy.copy(value)
    except Exception:
        return None
    return None


def _restore_value(live: Any, saved: Any) -> None:
    """Put *saved* back into the live container object (identity is preserved for aliases)."""
    with contextlib.suppress(Exception):
        if isinstance(live, dict) and isinstance(saved, dict):
            live.clear()
            live.update(saved)
        elif isinstance(live, list) and isinstance(saved, list):
            live[:] = saved
        elif isinstance(live, set) and isinstance(saved, set):
            live.clear()
            live.update(saved)
        elif isinstance(live, deque) and isinstance(saved, deque):
            live.clear()
            live.extend(saved)


def _plugin_module(suffix: str) -> tuple[str, Any]:
    """Resolve a plugin submodule in either import mode (``<pkg>.suffix`` or bare ``suffix``)."""
    for pkg in _PLUGIN_PKGS:
        name = f"{pkg}.{suffix}"
        mod = sys.modules.get(name)
        if mod is not None:
            return name, mod
    mod = sys.modules.get(suffix)
    if mod is not None and getattr(mod, "__file__", None):
        return suffix, mod
    return "", None


# Modules whose module-level globals are process-wide runtime state: the runner's
# lane registry, the lane env a lease binds for its session, and the Windows selection
# caches. A test that opens a lane (or a hook that does) could leave all of it behind; the
# next test then attributes its own processes to a dead lane or reads a stale PEB scan.
_PLUGIN_GLOBAL_MODULES = (
    (
        "_runner.proc_tree",
        (
            "_ACTIVE_LANES",
            "_LANE_PROCESSES",
            # v28 Wave 28.1B: the lane env a lease binds for its session, plus the two
            # conversation maps that keep it alive across a compaction rotation.
            "_LANE_ENV",
            "_LANE_ENV_BY_CONVERSATION",
            "_CONVERSATION_OF_SESSION",
            "_WIN_LANE_PIDS",
            "_WIN_SELECTION_CACHE",
            "@lane_binding",
        ),
    ),
)


def _snapshot_plugin_globals() -> dict[str, dict[str, tuple[Any, Any]]]:
    snap: dict[str, dict[str, tuple[Any, Any]]] = {}
    for suffix, attrs in _PLUGIN_GLOBAL_MODULES:
        modname, mod = _plugin_module(suffix)
        if mod is not None:
            saved: dict[str, tuple[Any, Any]] = {}
            for attr in attrs:
                if attr == "@lane_binding":
                    # ``_LANE_BINDING`` is a thread-local lease stack: a test that opened a
                    # lane turn on the pytest thread leaves the lease pinned there forever.
                    binding = getattr(mod, "_LANE_BINDING", None)
                    leases = getattr(binding, "leases", None) if binding is not None else None
                    toks = getattr(binding, "cv_tokens", None) if binding is not None else None
                    if isinstance(leases, list):
                        saved[attr] = (leases, (list(leases), list(toks) if isinstance(toks, list) else None))
                    continue
                if hasattr(mod, attr):
                    raw = getattr(mod, attr)
                    saved[attr] = (raw, _clone_mapping_of_dicts(raw))
            snap[modname] = saved
    return snap


def _restore_plugin_globals(snap: dict[str, dict[str, tuple[Any, Any]]]) -> None:
    for modname, saved in snap.items():
        mod = sys.modules.get(modname)
        if mod is None:
            continue
        for attr, (raw, cloned) in saved.items():
            if attr == "@lane_binding":
                lease_stack, tok_stack = cloned if isinstance(cloned, tuple) else (None, None)
                with contextlib.suppress(Exception):
                    setattr(mod._LANE_BINDING, "leases", list(lease_stack or []))
                with contextlib.suppress(Exception):
                    setattr(mod._LANE_BINDING, "cv_tokens", list(tok_stack or []))
                # TOOL-07: the lane identity also travels in a ContextVar. A lease left there by
                # one test attributes the *next* test's spawns to a dead lane, so clear it here
                # instead of trusting the token stack to unwind.
                with contextlib.suppress(Exception):
                    mod._lane_context().set(())
                continue
            live = getattr(mod, attr, None)
            if cloned is not None and live is not None and isinstance(live, type(cloned)):
                _restore_value(live, cloned)
            elif live is not raw:
                with contextlib.suppress(Exception):
                    setattr(mod, attr, raw)


def _restore_popen(popen_init: Any) -> None:
    """Put ``subprocess.Popen.__init__`` back to the exact pre-test object.

    The lane-attribution patch is a *process-global* wrapper, but it is installed
    per plugin module identity (the package alias ``swarm_bus_test_pkg``, the
    ``plugin`` package, and any temp-installed copy each own ``_ORIG_POPEN_INIT``).
    Uninstalling module-by-module can therefore leave a nested wrapper behind whose
    owner believes it is not installed — the next lane lease then never re-arms and
    every spawn goes unattributed. Restoring the one captured object is order-safe:
    no wrapper survives a teardown that did not exist before the test.
    """
    if popen_init is None:
        return
    with contextlib.suppress(Exception):
        if subprocess.Popen.__init__ is not popen_init:
            subprocess.Popen.__init__ = popen_init


def _snapshot_runtime_state() -> dict[str, Any] | None:
    """Snapshot the shared ``RuntimeState`` singleton that every facade aliases.

    ``_RUNTIME_CONFIG``, ``_KNOWN_COLD_SESSIONS``, ``_SUSPENDED_SCOPES``,
    ``_BUDGET_FROZEN_SCOPES`` and the rest of the RAM caches live on one dataclass
    instance shared by every alias in every submodule, so a test that mutates one
    (a ``/swarm`` config refresh, a cold-session probe, a suspend) changes what the
    next test observes for the same session/scope ids.
    """
    state_name, state = _plugin_module("_hooks.state")
    rt = getattr(state, "_rt", None) if state is not None else None
    if rt is None:
        return None
    if dataclasses.is_dataclass(rt):
        names = [f.name for f in dataclasses.fields(rt)]
    else:  # pragma: no cover - RuntimeState is a dataclass
        names = list(vars(rt))
    fields: dict[str, tuple[Any, Any]] = {}
    for name in names:
        if not hasattr(rt, name):
            continue
        value = getattr(rt, name)
        fields[name] = (value, _clone_value(value))
    return {"module": state_name, "rt": rt, "fields": fields}


def _restore_runtime_state(snap: dict[str, Any] | None) -> None:
    if not snap:
        return
    rt = getattr(sys.modules.get(snap["module"]), "_rt", None)
    if rt is None:
        rt = snap["rt"]
    for name, (raw, cloned) in snap["fields"].items():
        live = getattr(rt, name, None)
        if cloned is not None and live is not None and isinstance(live, type(cloned)):
            _restore_value(live, cloned)
        elif live is not raw:
            with contextlib.suppress(Exception):
                setattr(rt, name, raw)


#: ``EVENT_HUB`` is built in the shared live-stream box; the core module and the
#: facade re-export the same object, so any of them may be the module that owns it.
_HUB_MODULES = ("_hub.live_stream", "_hub.core", "event_hub")


def _snapshot_hub() -> dict[str, Any] | None:
    """Snapshot ``EVENT_HUB`` subscriber registries (async queues + sync callbacks)."""
    for suffix in _HUB_MODULES:
        modname, mod = _plugin_module(suffix)
        hub = getattr(mod, "EVENT_HUB", None) if mod is not None else None
        if hub is None:
            continue
        lock = getattr(hub, "_lock", None)
        cm = lock if lock is not None else contextlib.nullcontext()
        try:
            with cm:
                return {
                    "module": modname,
                    "subs": dict(getattr(hub, "_subs", {}) or {}),
                    "sync_subs": dict(getattr(hub, "_sync_subs", {}) or {}),
                }
        except Exception:
            return None
    return None


def _restore_hub(snap: dict[str, Any] | None) -> None:
    if not snap:
        return
    hub = getattr(sys.modules.get(snap["module"]), "EVENT_HUB", None)
    if hub is None:
        return
    lock = getattr(hub, "_lock", None)
    cm = lock if lock is not None else contextlib.nullcontext()
    try:
        with cm:
            for attr, key in (("_subs", "subs"), ("_sync_subs", "sync_subs")):
                live = getattr(hub, attr, None)
                if isinstance(live, dict):
                    live.clear()
                    live.update(snap[key])
    except Exception:
        pass


def _snapshot_pool() -> dict[str, Any] | None:
    """Snapshot the thread-local SQLite connection pool (``_bus.pool._POOL``)."""
    modname, mod = _plugin_module("_bus.pool")
    if mod is not None:
        pool = getattr(mod, "_POOL", None)
        conns = getattr(pool, "conns", None) if pool is not None else None
        return {
            "module": modname,
            # An absent thread-local map means "no pooled handle yet", not "unavailable":
            # the test that opens the first connection must still have it closed.
            "conns": dict(conns) if isinstance(conns, dict) else {},
        }
    return None


def _restore_pool(snap: dict[str, Any] | None) -> None:
    """Close and forget connections this test added; never touch a pre-test handle.

    A handle that predates the test may be owned by a wider-scoped fixture, so it is
    left alone. A handle the test opened is closed here: on Windows an open SQLite
    handle pins the temp directory the next test (or teardown) wants to delete.
    """
    if not snap:
        return
    mod = sys.modules.get(snap["module"])
    pool = getattr(mod, "_POOL", None) if mod is not None else None
    conns = getattr(pool, "conns", None)
    if not isinstance(conns, dict):
        return
    saved = snap["conns"]
    for key in [k for k in list(conns) if k not in saved]:
        conn = conns.pop(key, None)
        with contextlib.suppress(Exception):
            conn.close()
    for key, conn in saved.items():
        if key not in conns:
            conns[key] = conn


def _snapshot_runtime() -> dict[str, Any]:
    snap: dict[str, Any] = {
        "ctx": {}, "collections": {}, "tools_ctx": {}, "watchdog_ctx": {},
        "facade_undo": {}, "scalars": {},
    }
    for pkg in _PLUGIN_PKGS:
        init = sys.modules.get(pkg)
        if init is not None:
            snap["ctx"][pkg] = getattr(init, "_PLUGIN_CTX", None)
            stacks = getattr(init, "_facade_undo", None)
            if isinstance(stacks, dict):
                snap["facade_undo"][pkg] = {name: [list(entry) for entry in stack] for name, stack in stacks.items()}
            for name in _RUNTIME_COLLECTIONS:
                if hasattr(init, name):
                    saved = _copy_collection(getattr(init, name))
                    if saved is not None:
                        snap["collections"][f"{pkg}.{name}"] = saved
        for sub, attrs in (
            ("_watchdog.state", ("_WAKE_PENDING", "_POLL_S", "ZOMBIE_ACTIVE_STALE_S")),
            ("_hooks.state", ()),
        ):
            mod = sys.modules.get(f"{pkg}.{sub}")
            if mod is None:
                continue
            for attr in attrs:
                if hasattr(mod, attr):
                    snap["scalars"][f"{pkg}.{sub}.{attr}"] = getattr(mod, attr)
        tools_mod = sys.modules.get(f"{pkg}.tools")
        if tools_mod is not None:
            getter = getattr(tools_mod, "get_ctx", None)
            snap["tools_ctx"][pkg] = getter() if callable(getter) else getattr(tools_mod, "_CTX", None)
        wd_state = sys.modules.get(f"{pkg}._watchdog.state")
        stop_event = getattr(wd_state, "_STOP_EVENT", None) if wd_state is not None else None
        if stop_event is not None and hasattr(stop_event, "is_set"):
            snap.setdefault("stop_event", {})[pkg] = bool(stop_event.is_set())
        wd_mod = sys.modules.get(f"{pkg}.watchdog")
        if wd_mod is not None and (hasattr(wd_mod, "_PLUGIN_CTX") or hasattr(wd_mod, "_CTX")):
            snap["watchdog_ctx"][pkg] = getattr(wd_mod, "_PLUGIN_CTX", None) or getattr(
                wd_mod, "_CTX", None
            )
    return snap


def _quiesce_runtime(pkg: str) -> None:
    """Stop the per-package watchdog/runtime a leaked context may have started."""
    wd_mod = sys.modules.get(f"{pkg}.watchdog")
    stop = getattr(wd_mod, "stop", None) if wd_mod is not None else None
    if callable(stop):
        with contextlib.suppress(Exception):
            stop(timeout_s=0.5)
    ld_mod = sys.modules.get(f"{pkg}.loop_driver")
    for fn_name in ("shutdown_runtime", "reset_runtime_for_start"):
        fn = getattr(ld_mod, fn_name, None) if ld_mod is not None else None
        if callable(fn):
            with contextlib.suppress(Exception):
                fn()


def _restore_runtime(snap: dict[str, Any]) -> None:
    for pkg, saved_ctx in snap["ctx"].items():
        init = sys.modules.get(pkg)
        if init is None:
            continue
        if getattr(init, "_PLUGIN_CTX", None) is not saved_ctx:
            _quiesce_runtime(pkg)
            with contextlib.suppress(Exception):
                init._PLUGIN_CTX = saved_ctx  # noqa: SLF001 — facade restores submodules too
    for pkg, saved_ctx in snap["tools_ctx"].items():
        tools_mod = sys.modules.get(f"{pkg}.tools")
        setter = getattr(tools_mod, "set_ctx", None) if tools_mod is not None else None
        if callable(setter):
            with contextlib.suppress(Exception):
                setter(saved_ctx)
    for pkg, saved_ctx in snap["watchdog_ctx"].items():
        wd_mod = sys.modules.get(f"{pkg}.watchdog")
        setter = getattr(wd_mod, "set_plugin_ctx", None) if wd_mod is not None else None
        if callable(setter):
            with contextlib.suppress(Exception):
                setter(saved_ctx)
    for key, saved in snap["collections"].items():
        pkg, _, name = key.partition(".")
        init = sys.modules.get(pkg)
        live = getattr(init, name, None) if init is not None else None
        if live is not None and isinstance(live, type(saved)):
            _restore_collection(live, saved)
    for pkg, saved_stacks in snap.get("facade_undo", {}).items():
        init = sys.modules.get(pkg)
        if init is None:
            continue
        live_stacks = init.__dict__.get("_facade_undo")
        if isinstance(live_stacks, dict):
            live_stacks.clear()
            live_stacks.update(
                {name: [list(entry) for entry in stack] for name, stack in saved_stacks.items()}
            )
    for key, saved in snap.get("scalars", {}).items():
        pkg, _, rest = key.partition(".")
        sub, _, attr = rest.rpartition(".")
        mod = sys.modules.get(f"{pkg}.{sub}")
        if mod is not None and getattr(mod, attr, object()) != saved:
            with contextlib.suppress(Exception):
                setattr(mod, attr, saved)
    for pkg, was_set in snap.get("stop_event", {}).items():
        wd_state = sys.modules.get(f"{pkg}._watchdog.state")
        event = getattr(wd_state, "_STOP_EVENT", None) if wd_state is not None else None
        if event is not None and hasattr(event, "is_set") and bool(event.is_set()) != was_set:
            with contextlib.suppress(Exception):
                event.set() if was_set else event.clear()


def _drop_new_agent_modules(before_keys: frozenset[str], roots: tuple[str, ...]) -> None:
    """Forget hermes-agent modules a test imported.

    Their import-time home/state must not answer for the next test: whichever test
    imports them first would otherwise decide ``HERMES_HOME`` for the whole session.
    Existing references stay valid; only the ``sys.modules`` entry is dropped.

    Third-party modules imported *through* the checkout (anything under
    ``site-packages``/``dist-packages``) are deliberately kept: re-importing one hands a
    later test a second class set, which breaks every object built from the first one.
    """
    for name in set(sys.modules) - before_keys:
        mod = sys.modules.get(name)
        if mod is not None and _is_agent_module(mod, roots):
            sys.modules.pop(name, None)


def _restore_sys_path(before: list[str], roots: tuple[str, ...]) -> None:
    """Remove agent-checkout/temp/scripts entries a test appended and never removed."""
    known = set(before)
    raw_temp = os.environ.get("TEMP") or os.environ.get("TMP") or ""
    temp_root = _norm(raw_temp) if raw_temp else ""
    repo_root = _norm(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    scripts_root = os.path.join(repo_root, "scripts")
    keep: list[str] = []
    for entry in sys.path:
        if entry in known or not entry:
            keep.append(entry)
            continue
        is_agent = _is_agent_path(entry, roots)
        resolved = _norm(entry)
        is_temp = bool(temp_root) and (
            resolved == temp_root or resolved.startswith(temp_root + os.sep)
        )
        is_scripts = resolved == scripts_root or resolved.startswith(scripts_root + os.sep)
        if is_agent or is_temp or is_scripts:
            continue  # leaked import path — drop it
        keep.append(entry)
    sys.path[:] = keep


def _restore_environ(before: dict[str, str]) -> None:
    for key in list(os.environ):
        if key not in before:
            os.environ.pop(key, None)
    for key, value in before.items():
        if os.environ.get(key) != value:
            os.environ[key] = value


@pytest.fixture(autouse=True)
def _isolate_hermes_session_env(monkeypatch):
    monkeypatch.delenv("HERMES_SESSION_KEY", raising=False)
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    monkeypatch.setenv("HERMES_DISABLE_LAZY_INSTALLS", "1")


_STATE_SNAPSHOTS: dict[str, dict[str, Any]] = {}


def _snapshot_process() -> dict[str, Any]:
    return {
        "roots": _hermes_agent_roots(),
        "env": dict(os.environ),
        "cwd": os.getcwd(),
        "path": list(sys.path),
        "module_keys": frozenset(sys.modules),
        "popen_init": subprocess.Popen.__init__,
        "critical_modules": {
            name: sys.modules[name]
            for name in _CRITICAL_HOST_MODULES
            if name in sys.modules
        },
        "runtime": _snapshot_runtime(),
        "rt_state": _snapshot_runtime_state(),
        "plugin_globals": _snapshot_plugin_globals(),
        "hub": _snapshot_hub(),
        "pool": _snapshot_pool(),
    }


def _reset_runner_timer_state() -> None:
    """Cancel deferred runner timers (Wave 29.1 resumption queue, idle-exit notice) and watchdog thread."""
    for pkg in _PLUGIN_PKGS:
        ws = sys.modules.get(f"{pkg}._runner.wake_steer")
        reset_fn = getattr(ws, "reset_resumption_retries_for_tests", None) if ws is not None else None
        if callable(reset_fn):
            reset_fn()
        nudges = sys.modules.get(f"{pkg}._watchdog.nudges")
        notice_fn = getattr(nudges, "reset_idle_exit_notice_for_tests", None) if nudges is not None else None
        if callable(notice_fn):
            notice_fn()
        wd = sys.modules.get(f"{pkg}.watchdog")
        if wd is not None:
            stop_fn = getattr(wd, "stop", None)
            if callable(stop_fn):
                with contextlib.suppress(Exception):
                    stop_fn(timeout_s=2.0)
        wd_svc = sys.modules.get(f"{pkg}._watchdog.service")
        if wd_svc is not None:
            stop_fn = getattr(wd_svc, "stop", None)
            if callable(stop_fn):
                with contextlib.suppress(Exception):
                    stop_fn(timeout_s=2.0)
        st = sys.modules.get(f"{pkg}._runner.state")
        if st is not None:
            for sem_name in ("_LEAF_CONCURRENCY_SEM", "_GLOBAL_CONCURRENCY_SEM"):
                sem = getattr(st, sem_name, None)
                cond = getattr(sem, "_cond", None) if sem is not None else None
                if cond is not None:
                    with contextlib.suppress(Exception):
                        with cond:
                            sem._in_use = 0
                            cond.notify_all()
    # Also stop any bare watchdog module if imported directly.
    for mod_name in ("watchdog", "_watchdog.service"):
        wd_bare = sys.modules.get(mod_name)
        if wd_bare is not None:
            stop_fn = getattr(wd_bare, "stop", None)
            if callable(stop_fn):
                with contextlib.suppress(Exception):
                    stop_fn(timeout_s=2.0)


def _restore_process(snap: dict[str, Any]) -> None:
    """Restore after every fixture (including ``monkeypatch``) has torn down."""
    # Fail-safe: a restoration problem must never turn a passing test red.
    for restore in (
        lambda: _reset_runner_timer_state(),
        lambda: _restore_environ(snap["env"]),
        lambda: os.chdir(snap["cwd"]),
        lambda: _restore_critical_modules(snap.get("critical_modules", {})),
        lambda: _drop_new_agent_modules(snap["module_keys"], snap["roots"]),
        lambda: _restore_runtime(snap["runtime"]),
        lambda: _restore_runtime_state(snap.get("rt_state")),
        lambda: _restore_popen(snap.get("popen_init")),
        lambda: _restore_plugin_globals(snap.get("plugin_globals") or {}),
        lambda: _restore_hub(snap.get("hub")),
        lambda: _restore_pool(snap.get("pool")),
        lambda: _restore_sys_path(snap["path"], snap["roots"]),
    ):
        with contextlib.suppress(Exception):
            restore()


def _restore_critical_modules(saved: dict[str, Any]) -> None:
    """Put back host singletons a test shadowed or deleted (e.g. a temp ``tools``)."""
    for name, module in saved.items():
        if sys.modules.get(name) is not module:
            sys.modules[name] = module


def _sweep_stray_lane_env() -> None:
    """Clear lane-env bindings a background lane thread wrote after the previous teardown.

    The per-test snapshot restores the registries on the pytest thread, but a warm-reassignment
    or spawn worker running on its own thread can still finish a turn and register its lane env
    after that restore. Sweeping before every test's snapshot keeps that late write from becoming
    the next test's baseline and leaking into order-independence assertions.
    """
    seen: set[int] = set()
    for name, mod in list(sys.modules.items()):
        if mod is None or id(mod) in seen:
            continue
        if not (name == "_runner.proc_tree" or name.endswith("._runner.proc_tree")):
            continue
        seen.add(id(mod))
        for attr in ("_LANE_ENV", "_LANE_ENV_BY_CONVERSATION", "_CONVERSATION_OF_SESSION"):
            registry = getattr(mod, attr, None)
            if isinstance(registry, dict):
                with contextlib.suppress(Exception):
                    registry.clear()


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    _sweep_stray_lane_env()
    _STATE_SNAPSHOTS[item.nodeid] = _snapshot_process()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item, nextitem):
    yield
    snap = _STATE_SNAPSHOTS.pop(item.nodeid, None)
    if snap is not None:
        _restore_process(snap)


def pytest_configure(config):
    _ensure_safe_tempdir()
    config.addinivalue_line(
        "markers",
        "serial: timing-sensitive test that should run outside heavy parallel load",
    )


def _sweep_repo_root_golden_repos() -> None:
    """Best-effort sweep of stale ``swarm-golden-repo-*`` directories inside ``<REPO_ROOT>``."""
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        entries = list(os.scandir(repo_root))
    except OSError:
        return
    for entry in entries:
        if not entry.name.startswith("swarm-golden-repo-"):
            continue
        if not entry.is_dir(follow_symlinks=False):
            continue
        def _retry(func, target, _exc):
            with contextlib.suppress(Exception):
                os.chmod(target, 0o700)
                func(target)
        try:
            shutil.rmtree(entry.path, onexc=_retry)
        except TypeError:  # Python 3.11 compatibility
            with contextlib.suppress(Exception):
                shutil.rmtree(entry.path, onerror=_retry)


def pytest_sessionfinish(session, exitstatus):
    """Clean up golden git templates on worker/session exit instead of relying solely on atexit."""
    gitkit = sys.modules.get("_gitkit") or sys.modules.get("tests._gitkit")
    cleanup_fn = getattr(gitkit, "cleanup_templates", None) if gitkit is not None else None
    if callable(cleanup_fn):
        with contextlib.suppress(Exception):
            cleanup_fn()
    _sweep_repo_root_golden_repos()
