"""Thin facade over ``_guard`` shell/AST/JS/storage/Primary guard submodules.

Preserves 100% of public/private exports, bare & package import modes,
and monkeypatch propagation across submodules via ``_FacadeModule``.
"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__:
    from ._guard import GUARD_SUBMODULES as _GUARD_SUBMODULES
    from ._hooks import facade as _facade
else:
    _dir_s = str(Path(__file__).resolve().parent)
    if _dir_s not in sys.path:
        sys.path.insert(0, _dir_s)
    from _guard import GUARD_SUBMODULES as _GUARD_SUBMODULES  # type: ignore[no-redef]
    from _hooks import facade as _facade  # type: ignore[no-redef]

__all__ = sorted(
    {
        name
        for sub in _GUARD_SUBMODULES
        for name in sub.__dict__
        if not name.startswith("_")
    }
)

_facade.install_facade(__name__, _GUARD_SUBMODULES)
