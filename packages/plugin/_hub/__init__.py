"""Internal subpackage backing the thin ``event_hub.py`` facade.

Submodules (dependency order, also the symbol-ownership order):

* ``sidecar``    — ``live_state.json`` locking, throttled atomic write, fresh read
* ``core``       — coalescing constants, bridge priorities, ``EventHub`` (EVENT_HUB)
* ``telemetry``  — in-process activity/telemetry snapshot + telemetry mirroring
* ``live_stream``— ``LiveMemberStreamStore`` (LIVE_MEMBER_STREAM), singletons, ``stream_*`` API
"""
from __future__ import annotations

import types
from typing import Any

from . import sidecar as _sidecar_mod
from . import core as _core_mod
from . import telemetry as _telemetry_mod
from . import live_stream as _live_stream_mod

SUBMODULES: tuple[types.ModuleType, ...] = (
    _sidecar_mod,
    _core_mod,
    _telemetry_mod,
    _live_stream_mod,
)

# Module globals that are rebound or mutated at runtime: always read the owner's live value.
LIVE_SCALARS: frozenset[str] = frozenset({
    "_SIDECAR_DEFAULT_DIR",
    "_SIDECAR_BOUND_DIRS",
    "_SIDECAR_LAST_WRITE",
})

# Incidental imports of the historical single-module layout; never part of the public surface.
_SKIP_EXPORTS = frozenset({"annotations"})

# Module-valued names that are still part of the historical namespace (the shared singleton box).
_EXTRA_EXPORTS = frozenset({"_BOX"})

SYMBOL_OWNERS: dict[str, types.ModuleType] = {}
for _mod in SUBMODULES:
    for _key, _val in list(_mod.__dict__.items()):
        if _key.startswith("__") and _key.endswith("__"):
            continue
        if _key in _SKIP_EXPORTS or _key in SYMBOL_OWNERS:
            continue
        if isinstance(_val, types.ModuleType) and _key not in _EXTRA_EXPORTS:
            continue
        SYMBOL_OWNERS[_key] = _mod


class _LiveAttr:
    """Data descriptor forwarding facade reads/writes to the owning submodule global."""

    __slots__ = ("_owner", "_name")

    def __init__(self, owner: types.ModuleType, name: str) -> None:
        self._owner = owner
        self._name = name

    def __get__(self, obj: Any, objtype: Any = None) -> Any:
        return getattr(self._owner, self._name)

    def __set__(self, obj: Any, value: Any) -> None:
        setattr(self._owner, self._name, value)

    def __delete__(self, obj: Any) -> None:
        delattr(self._owner, self._name)


def install_hub_facade(facade_mod: types.ModuleType) -> None:
    """Upgrade ``facade_mod`` in-place into a monkeypatch-propagating facade over ``_hub/*``."""
    mirrors: dict[str, tuple[types.ModuleType, ...]] = {}
    for sym, owner in SYMBOL_OWNERS.items():
        others = tuple(m for m in SUBMODULES if m is not owner and sym in m.__dict__)
        if others:
            mirrors[sym] = others

    cls_ns: dict[str, Any] = {
        "_FACADE_OWNERS": SYMBOL_OWNERS,
        "_FACADE_MIRRORS": mirrors,
        "_FACADE_SUBMODULES": SUBMODULES,
    }
    for sym in LIVE_SCALARS:
        owner = SYMBOL_OWNERS.get(sym)
        if owner is not None:
            cls_ns[sym] = _LiveAttr(owner, sym)

    def __getattr__(self: Any, name: str) -> Any:
        for m in SUBMODULES:
            sub_dict = getattr(m, "__dict__", None)
            if sub_dict is not None and name in sub_dict:
                return sub_dict[name]
        try:
            mod_name = types.ModuleType.__getattribute__(self, "__name__")
        except Exception:  # pragma: no cover - defensive
            mod_name = "<event_hub>"
        raise AttributeError(f"module {mod_name!r} has no attribute {name!r}")

    def __setattr__(self: Any, name: str, value: Any) -> None:
        desc = getattr(type(self), name, None)
        if isinstance(desc, _LiveAttr):
            desc.__set__(self, value)
            return
        types.ModuleType.__setattr__(self, name, value)
        owner = SYMBOL_OWNERS.get(name)
        if owner is not None:
            setattr(owner, name, value)
        for m in mirrors.get(name, ()):
            setattr(m, name, value)

    def __delattr__(self: Any, name: str) -> None:
        desc = getattr(type(self), name, None)
        if isinstance(desc, _LiveAttr):
            desc.__delete__(self)
            return
        owner = SYMBOL_OWNERS.get(name)
        if owner is not None and hasattr(owner, name):
            delattr(owner, name)
        for m in mirrors.get(name, ()):
            if hasattr(m, name):
                delattr(m, name)
        if name in types.ModuleType.__getattribute__(self, "__dict__"):
            types.ModuleType.__delattr__(self, name)

    def __dir__(self: Any) -> list[str]:
        return sorted(set(types.ModuleType.__getattribute__(self, "__dict__")) | set(SYMBOL_OWNERS))

    cls_ns["__getattr__"] = __getattr__
    cls_ns["__setattr__"] = __setattr__
    cls_ns["__delattr__"] = __delattr__
    cls_ns["__dir__"] = __dir__

    facade_cls = type("_HubFacadeModule", (types.ModuleType,), cls_ns)
    for sym, owner in SYMBOL_OWNERS.items():
        if sym not in LIVE_SCALARS:
            facade_mod.__dict__[sym] = getattr(owner, sym)
    facade_mod.__class__ = facade_cls
