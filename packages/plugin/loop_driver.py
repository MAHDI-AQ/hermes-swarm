"""Execution engine, PersistentRunner & outer loop driver for hermes-swarm.

Thin facade over ``_runner/*`` supporting both package imports
(``from plugin import loop_driver`` / ``_kit.load("loop_driver")``) and bare
imports (``import loop_driver`` / ``load_sibling_module``), with in-place
``_FacadeModule`` monkeypatch propagation across all submodules and ``RunnerState``.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

if __package__:
    from . import _runner as _runner_pkg
    from ._runner import EXPORTS as _EXPORTS
    from ._runner import _SUBMODULES as _SUBMODULES
    from ._runner import state as _st
else:
    _plugin_dir = str(Path(__file__).resolve().parent)
    if _plugin_dir not in sys.path:
        sys.path.insert(0, _plugin_dir)
    import _runner as _runner_pkg
    from _runner import EXPORTS as _EXPORTS
    from _runner import _SUBMODULES as _SUBMODULES
    from _runner import state as _st

# Populate facade globals with every exported symbol (functions, classes, constants,
# shared mutable containers/locks, and stdlib aliases) for 100% backward compatibility.
globals().update(_EXPORTS)
__all__ = sorted(_EXPORTS.keys())

_ALL_SYNC_MODULES: tuple[types.ModuleType, ...] = _SUBMODULES + (_runner_pkg,)


class _FacadeModule(types.ModuleType):
    """In-place module subclass propagating ``setattr`` / ``delattr`` across submodules."""

    def __setattr__(self, name: str, value: Any) -> None:
        types.ModuleType.__setattr__(self, name, value)
        for mod in types.ModuleType.__getattribute__(self, "_FACADE_SUBMODULES"):
            if name in mod.__dict__:
                setattr(mod, name, value)
        _sync_state = types.ModuleType.__getattribute__(self, "_FACADE_STATE_SYNC")
        if _sync_state is not None:
            _sync_state(name, value)

    def __delattr__(self, name: str) -> None:
        types.ModuleType.__delattr__(self, name)
        for mod in types.ModuleType.__getattribute__(self, "_FACADE_SUBMODULES"):
            if name in mod.__dict__:
                delattr(mod, name)


_mod = sys.modules.get(__name__)
if _mod is not None:
    _mod._FACADE_SUBMODULES = _ALL_SYNC_MODULES
    _mod._FACADE_STATE_SYNC = _st.sync_facade_setattr
    _st.register_facade(_mod)
    _mod.__class__ = _FacadeModule
