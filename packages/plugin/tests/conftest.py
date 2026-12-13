"""Pytest session isolation for hermes-swarm tests.

1. Prevents ``hermes_bootstrap`` / ``hermes_cli.venv_sync`` from triggering
   ``sys._hermes_relaunched`` when tests import ``hermes_cli.*`` from a local
   ``hermes-agent`` checkout (relaunching ``pytest.__main__`` into a store
   interpreter without ``pytest``).
2. Prevents host Hermes session environment variables (``HERMES_SESSION_KEY``,
   ``HERMES_SESSION_ID``) from leaking into isolated test runs unless a test
   explicitly sets them.
3. Restores the process-global state a test can leak into the next one: the
   environment, cwd, ``sys.path``, the plugin's runtime singleton (``_PLUGIN_CTX``,
   tool/watchdog contexts and the RAM caches behind them), and modules imported
   from an ``hermes-agent`` checkout while a test had ``HERMES_HOME`` pointed at a
   throwaway profile.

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
"""

from __future__ import annotations

import contextlib
import os
import sys
from typing import Any

import pytest

os.environ.setdefault("HERMES_DISABLE_LAZY_INSTALLS", "1")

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
    repo_root = os.path.abspath(os.path.join(tests_dir, "..", "..", ".."))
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
    """Bind ``tools`` to the hermes-agent package before the plugin dir shadows it.

    ``packages/plugin/tools.py`` is a facade for bare plugin imports; the plugin
    facades put their directory first on ``sys.path``, so a later live-host import
    of ``tools.user_device`` would resolve to that module instead of the package.
    Import the real package once, before any test can change the path.
    """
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
    repo_root = _norm(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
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
        "critical_modules": {
            name: sys.modules[name]
            for name in _CRITICAL_HOST_MODULES
            if name in sys.modules
        },
        "runtime": _snapshot_runtime(),
    }


def _restore_process(snap: dict[str, Any]) -> None:
    """Restore after every fixture (including ``monkeypatch``) has torn down."""
    # Fail-safe: a restoration problem must never turn a passing test red.
    for restore in (
        lambda: _restore_environ(snap["env"]),
        lambda: os.chdir(snap["cwd"]),
        lambda: _restore_critical_modules(snap.get("critical_modules", {})),
        lambda: _drop_new_agent_modules(snap["module_keys"], snap["roots"]),
        lambda: _restore_runtime(snap["runtime"]),
        lambda: _restore_sys_path(snap["path"], snap["roots"]),
    ):
        with contextlib.suppress(Exception):
            restore()


def _restore_critical_modules(saved: dict[str, Any]) -> None:
    """Put back host singletons a test shadowed or deleted (e.g. a temp ``tools``)."""
    for name, module in saved.items():
        if sys.modules.get(name) is not module:
            sys.modules[name] = module


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    _STATE_SNAPSHOTS[item.nodeid] = _snapshot_process()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item, nextitem):
    yield
    snap = _STATE_SNAPSHOTS.pop(item.nodeid, None)
    if snap is not None:
        _restore_process(snap)
