"""Shared plugin-local module loader for hermes-swarm.

Consolidates sibling/package imports across package mode (``hermes_swarm.foo``),
flat plugin-directory mode (``foo``), and test-kit namespace packages without
scanning ``sys.modules`` by ``__file__`` or duplicating ``spec_from_file_location``
boilerplate in every caller.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

PLUGIN_ROOT: Path = Path(__file__).resolve().parent


def root_package(package: str | None = None) -> str:
    """Return the top-level package name for ``package``, or ``""`` in flat mode."""
    pkg = str(package if package is not None else (__package__ or "")).strip()
    return pkg.split(".", 1)[0] if pkg else ""


def import_plugin_module(name: str, *, package: str | None = None, optional: bool = False) -> ModuleType | None:
    """Import a module relative to the plugin root.

    Tries ``<root_package>.<name>`` first when running inside a package, then
    falls back to flat top-level ``<name>`` with ``PLUGIN_ROOT`` on ``sys.path``.
    Raises ``ImportError`` when missing unless ``optional=True``.
    """
    mod_name = str(name or "").strip().lstrip(".")
    if not mod_name:
        if optional:
            return None
        raise ValueError("module name must be non-empty")
    pkg = str(package if package is not None else (__package__ or "")).strip()
    root_pkg = root_package(pkg)
    candidates: list[str] = []
    if pkg:
        candidates.append(f"{pkg}.{mod_name}")
    if root_pkg and root_pkg != pkg:
        candidates.append(f"{root_pkg}.{mod_name}")
    candidates.append(mod_name)
    root_s = str(PLUGIN_ROOT)
    if root_s not in sys.path:
        sys.path.insert(0, root_s)
    last_exc: Exception | None = None
    for cand in candidates:
        try:
            mod = importlib.import_module(cand)
            if isinstance(mod, ModuleType):
                return mod
        except ImportError as exc:
            last_exc = exc
            continue
    if optional:
        return None
    if last_exc is not None:
        raise last_exc
    raise ImportError(f"cannot import plugin module {mod_name!r}")


def import_sibling(name: str, caller_package: str | None, *, optional: bool = False) -> Any:
    """Import a sibling module inside ``caller_package`` (or flat plugin root)."""
    mod_name = str(name or "").strip().lstrip(".")
    pkg = str(caller_package or "").strip()
    if pkg:
        try:
            return importlib.import_module(f"{pkg}.{mod_name}")
        except ImportError:
            pass
    return import_plugin_module(mod_name, package=pkg, optional=optional)


__all__ = ["PLUGIN_ROOT", "import_plugin_module", "import_sibling", "root_package"]
