"""The board's payload, in one place, with no transport attached.

This module is the public facade for the read side of the desktop half: given an
open bus connection and a room, it answers the Board API v3 document the panel
renders. Implementation lives in cohesive submodules under ``_board/``; this
facade preserves 100% of top-level symbols, supports both package and bare
imports, and propagates attribute monkeypatches across all ``_board`` submodules.
"""

from __future__ import annotations

from pathlib import Path
import sys
import types
from typing import Any

if __package__:
    from ._board import (
        _DYNAMIC_SCALARS,
        _EXPORTED_NAMES,
        _OWNING_EXPORTS,
        _SUBMODULES,
        room_auth as _room_auth,
    )
else:
    _plugin_dir = str(Path(__file__).resolve().parent)
    if _plugin_dir not in sys.path:
        sys.path.insert(0, _plugin_dir)
    from _board import (  # type: ignore[no-redef]
        _DYNAMIC_SCALARS,
        _EXPORTED_NAMES,
        _OWNING_EXPORTS,
        _SUBMODULES,
        room_auth as _room_auth,
    )

_g = globals()
for _owner_mod, _names in _OWNING_EXPORTS:
    for _sym in _names:
        if _sym not in _DYNAMIC_SCALARS:
            _g[_sym] = getattr(_owner_mod, _sym)

__all__ = list(_EXPORTED_NAMES)


class _FacadeModule(types.ModuleType):
    """In-place module proxy that keeps dynamic cache scalars live and propagates monkeypatches."""

    def __getattr__(self, name: str) -> Any:
        if name in _DYNAMIC_SCALARS:
            return getattr(_room_auth, name)
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    def __setattr__(self, name: str, value: Any) -> None:
        if name in _DYNAMIC_SCALARS:
            setattr(_room_auth, name, value)
        else:
            types.ModuleType.__setattr__(self, name, value)
        for mod in types.ModuleType.__getattribute__(self, "_FACADE_SUBMODULES"):
            if name in mod.__dict__:
                setattr(mod, name, value)

    def __delattr__(self, name: str) -> None:
        # Never delete canonical symbols from underlying submodules via facade delattr.
        if name not in _DYNAMIC_SCALARS and name in self.__dict__:
            types.ModuleType.__delattr__(self, name)
        else:
            raise AttributeError(name)

    def __dir__(self) -> list[str]:
        return sorted(set(types.ModuleType.__dir__(self)) | set(_DYNAMIC_SCALARS))


_mod = sys.modules.get(__name__)
if _mod is not None:
    _mod._FACADE_SUBMODULES = _SUBMODULES
    _mod.__class__ = _FacadeModule
