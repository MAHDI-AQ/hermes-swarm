"""Load the plugin package the way the host loader does, without an install."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
PKG = "swarm_bus_test_pkg"
_loaded: dict[str, object] = {}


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
