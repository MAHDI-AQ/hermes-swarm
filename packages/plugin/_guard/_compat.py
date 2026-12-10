"""Bare- and package-import safe loader for top-level plugin modules from _guard/*."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent


def import_plugin_module(subpkg: str | None, name: str) -> Any:
    pkg = str(subpkg or "").strip()
    if pkg and "." in pkg:
        parent = pkg.rsplit(".", 1)[0]
        return importlib.import_module(f".{name}", package=parent)
    root_s = str(_PLUGIN_ROOT)
    if root_s not in sys.path:
        sys.path.insert(0, root_s)
    return importlib.import_module(name)
