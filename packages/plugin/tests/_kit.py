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
    if "." in name:
        parts = name.split(".")
        subpkg_name = f"{PKG}.{'.'.join(parts[:-1])}"
        if subpkg_name not in sys.modules:
            subpkg = types.ModuleType(subpkg_name)
            subpkg.__path__ = [str(PLUGIN_DIR.joinpath(*parts[:-1]))]
            subpkg.__package__ = subpkg_name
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
