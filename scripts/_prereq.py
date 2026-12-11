#!/usr/bin/env python3
"""Dependency preflight shared by the installer and the recovery scripts.

The audit (OPS-01) found that a host without PyYAML got a raw
``ModuleNotFoundError`` traceback instead of an instruction. Importing this
module is always safe: it never imports an optional dependency at module scope
and it never raises. Callers ask :func:`missing_requirements` *before* touching
the filesystem and print :func:`format_missing` when the list is non-empty.

Exit-code convention used by ``uninstall.py`` and ``rollback.py``:
``2`` = DEPENDENCY_MISSING (nothing was changed).
"""

from __future__ import annotations

import importlib
from typing import Iterable

EXIT_DEPENDENCY = 2

# (import name, distribution/display name, one-line install command)
REQUIRED: tuple[tuple[str, str, str], ...] = (
    ("yaml", "PyYAML", "python -m pip install pyyaml"),
)


def _importable(name: str) -> bool:
    try:
        importlib.import_module(name)
        return True
    except Exception:
        return False


def missing_requirements(required: Iterable[tuple[str, str, str]] = REQUIRED) -> list[dict[str, str]]:
    """Return ``[{module, name, install, reason}]`` for every missing requirement."""
    out: list[dict[str, str]] = []
    for module, display, command in required:
        if _importable(module):
            continue
        out.append(
            {
                "module": module,
                "name": display,
                "install": command,
                "reason": f"python cannot import {module!r}",
            }
        )
    return out


def format_missing(missing: list[dict[str, str]], *, exit_code: int = EXIT_DEPENDENCY) -> str:
    """Render the typed, actionable block printed on a missing dependency."""
    lines = [f"ERROR: missing dependency (exit {exit_code} / DEPENDENCY_MISSING)"]
    for item in missing:
        lines.append(f"  - {item['name']} is required ({item['reason']}).")
        lines.append(f"    install it: {item['install']}")
    lines.append("  - Nothing was changed: no installed file or config was touched.")
    return "\n".join(lines)


def exit_code_for(missing: list[dict[str, str]]) -> int:
    return EXIT_DEPENDENCY if missing else 0
