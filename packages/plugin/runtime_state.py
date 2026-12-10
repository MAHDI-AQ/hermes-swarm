"""Thin facade over ``_hooks`` runtime state, config, DB pool, activity, and telemetry submodules.

Preserves 100% of public/private attributes, bare & package import modes,
``RuntimeState`` singleton sharing via ``sys.modules["_hermes_swarm_shared_runtime_v24"]``,
and monkeypatch propagation across submodules.
"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__:
    from ._hooks import RUNTIME_SUBMODULES as _RUNTIME_SUBMODULES
    from ._hooks import facade as _facade
    from ._hooks import state as _state
else:
    _dir_s = str(Path(__file__).resolve().parent)
    if _dir_s not in sys.path:
        sys.path.insert(0, _dir_s)
    from _hooks import RUNTIME_SUBMODULES as _RUNTIME_SUBMODULES  # type: ignore[no-redef]
    from _hooks import facade as _facade  # type: ignore[no-redef]
    from _hooks import state as _state  # type: ignore[no-redef]

RuntimeState = _state.RuntimeState
get_runtime_state = _state.get_runtime_state
_rt = _state._rt

__all__ = sorted(
    {
        "RuntimeState",
        "get_runtime_state",
        *(
            name
            for sub in _RUNTIME_SUBMODULES
            for name in sub.__dict__
            if not name.startswith("_")
        ),
    }
)

_facade.install_facade(__name__, _RUNTIME_SUBMODULES, runtime_state=_rt)
