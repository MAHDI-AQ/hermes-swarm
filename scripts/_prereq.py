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
import sys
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


def require(
    *,
    stream=None,
    required: Iterable[tuple[str, str, str]] = REQUIRED,
) -> int:
    """Typed preflight for an entry point: print the block, return the exit code.

    Callers start ``main()`` with::

        rc = _prereq.require()
        if rc:
            return rc

    so every script reports a missing dependency the same way (``0`` when nothing
    is missing, ``EXIT_DEPENDENCY`` after printing the actionable block). This
    exists so a new entry point cannot forget the check and leak a raw
    ``ModuleNotFoundError`` traceback instead.
    """
    missing = missing_requirements(required)
    if not missing:
        return 0
    print(format_missing(missing), file=stream or sys.stderr)
    return EXIT_DEPENDENCY


def is_dependency_traceback(text: str) -> bool:
    """True when *text* shows a child process dying on a missing module.

    Used to convert a subprocess gate's traceback into the typed envelope instead
    of echoing ``ModuleNotFoundError`` at the user.
    """
    return any(
        marker in text for marker in ("DEPENDENCY_MISSING", "ModuleNotFoundError", "No module named")
    )
