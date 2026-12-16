"""Load the plugin package the way the host loader does, without an install."""

from __future__ import annotations

import importlib.util
import os
import re
import sys
import types
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = PLUGIN_DIR.parent.parent
PKG = "swarm_bus_test_pkg"
_loaded: dict[str, object] = {}


def canonical_version() -> str:
    """Return the canonical semver declared in ``packages/plugin/plugin.yaml``."""
    text = (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")
    match = re.search(r'^version:\s*["\']?([^"\'\r\n#]+)["\']?', text, re.MULTILINE)
    if not match:
        raise AssertionError("plugin.yaml declares no version")
    return match.group(1).strip()


def find_hermes_agent_dir() -> Path | None:
    """Locate a local hermes-agent checkout portably without hardcoded user paths."""
    env_dir = (os.environ.get("HERMES_AGENT_DIR") or "").strip()
    local_app = (os.environ.get("LOCALAPPDATA") or "").strip()
    hermes_home = (os.environ.get("HERMES_HOME") or "").strip()
    candidates = [
        Path(env_dir) if env_dir else None,
        (Path(hermes_home).parent / "hermes-agent") if hermes_home else None,
        (Path(local_app) / "hermes" / "hermes-agent") if local_app else None,
        Path.home() / "AppData" / "Local" / "hermes" / "hermes-agent",
        Path.home() / ".local" / "share" / "hermes" / "hermes-agent",
        Path.home() / ".hermes" / "hermes-agent",
        REPO_ROOT.parent / "hermes-agent",
        REPO_ROOT.parent.parent / "hermes-agent",
    ]
    for cand in candidates:
        if cand is not None and (cand / "tools" / "deferral.py").is_file():
            return cand
    return None


def authed_app(app):
    """Simulate the gateway's authentication seam for a bare ``TestClient`` app.

    Hermes' dashboard middleware verifies the caller and attaches the session to
    ``request.state`` before a plugin router runs; a bare ``TestClient(app)`` has no
    such seam, so every mutation would (correctly) be refused as unauthenticated.
    This wrapper stamps ``scope["state"]["session_id"]`` from an explicit
    ``x-hermes-session-id`` header, else from the JSON body's ``viewer`` — i.e. it
    plays the role of the gateway for tests that exercise authenticated mutations.
    Production requests never traverse this wrapper.
    """
    import json as _json

    async def _wrapped(scope, receive, send):
        if scope.get("type") != "http":
            return await app(scope, receive, send)

        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in (scope.get("headers") or [])
        }
        session_id = (headers.get("x-hermes-session-id") or "").strip()
        if session_id:
            new_scope = {**scope, "state": {**scope.get("state", {}), "session_id": session_id}}
            return await app(new_scope, receive, send)

        body = b""
        buffered = []
        while True:
            message = await receive()
            buffered.append(message)
            if message.get("type") == "http.disconnect":
                break
            body += message.get("body", b"")
            if not message.get("more_body", False):
                break
        try:
            payload = _json.loads(body or b"{}")
        except Exception:
            payload = {}
        if isinstance(payload, dict):
            session_id = str(payload.get("viewer") or "").strip()

        replayed = False

        async def _replay():
            nonlocal replayed
            if replayed:
                return {"type": "http.disconnect"}
            replayed = True
            return {"type": "http.request", "body": body, "more_body": False}

        state = dict(scope.get("state") or {})
        if session_id:
            state["session_id"] = session_id
        return await app({**scope, "state": state}, _replay, send)

    return _wrapped


def load(name: str):
    """Import ``__init__``, ``bus``, ``store_schema``, ``loop_driver``, ``tools``, ``schemas``, ``board_state``, or ``dashboard.plugin_api``."""
    pkg = sys.modules.get(PKG)
    if pkg is None:
        pkg = types.ModuleType(PKG)
        pkg.__path__ = [str(PLUGIN_DIR)]
        pkg.__package__ = PKG
        pkg.__swarm_test_placeholder__ = True
        sys.modules[PKG] = pkg
    if name in _loaded:
        return _loaded[name]
    modname = PKG if name == "__init__" else f"{PKG}.{name}"
    existing = sys.modules.get(modname)
    if existing is not None and not getattr(existing, "__swarm_test_placeholder__", False):
        _loaded[name] = existing
        return existing
    # A bare ``load("_bus.capacity")`` leaves a placeholder ``<pkg>._bus`` whose
    # ``__init__`` never ran; a top-level module's ``from ._bus import ...`` needs
    # the real package, so drop those placeholders before importing one.
    if "." not in name:
        for sub in (
            "_bus", "_hooks", "_board", "_tools", "_policies", "_hub", "_watchdog",
            "_runner", "_brain", "_devops", "_guard", "_host", "_hygiene", "_oracles",
            "_protocols", "_se", "_spaces", "_stewards",
        ):
            placeholder = sys.modules.get(f"{PKG}.{sub}")
            if placeholder is not None and getattr(placeholder, "__swarm_test_placeholder__", False):
                sys.modules.pop(f"{PKG}.{sub}", None)
    if "." in name:
        parts = name.split(".")
        subpkg_name = f"{PKG}.{'.'.join(parts[:-1])}"
        if subpkg_name not in sys.modules:
            subpkg = types.ModuleType(subpkg_name)
            subpkg.__path__ = [str(PLUGIN_DIR.joinpath(*parts[:-1]))]
            subpkg.__package__ = subpkg_name
            subpkg.__swarm_test_placeholder__ = True
            sys.modules[subpkg_name] = subpkg
        path = PLUGIN_DIR.joinpath(*parts[:-1], f"{parts[-1]}.py")
        kwargs = {}
    else:
        path = PLUGIN_DIR / ("__init__.py" if name == "__init__" else f"{name}.py")
        kwargs = {"submodule_search_locations": [str(PLUGIN_DIR)]} if name == "__init__" else {}
    spec = importlib.util.spec_from_file_location(modname, path, **kwargs)
    module = importlib.util.module_from_spec(spec)
    sys.modules[modname] = module
    spec.loader.exec_module(module)
    _loaded[name] = module
    return module
