"""Internal subpackage backing the thin ``tools.py`` facade."""
from __future__ import annotations

import types
from typing import Any

from ._ref import _LiveAttr, tools_ref
from . import (
    common as _common_mod,
    confinement_roots as _confinement_roots_mod,
    confinement as _confinement_mod,
    scope_lifecycle as _scope_lifecycle_mod,
    scope as _scope_mod,
    spawn_warm as _spawn_warm_mod,
    spawn as _spawn_mod,
    messaging as _messaging_mod,
    tasks as _tasks_mod,
    submit as _submit_mod,
    collab as _collab_mod,
)

# Wire public handler registries onto collab submodule
_collab_mod.TOOL_HANDLERS = {
    "hive_scope": _scope_mod.hive_scope,
    "hive_spawn": _spawn_mod.hive_spawn,
    "hive_post": _messaging_mod.hive_post,
    "hive_inbox": _messaging_mod.hive_inbox,
    "hive_task": _tasks_mod.hive_task,
    "hive_submit": _submit_mod.hive_submit,
    "hive_memory": _collab_mod.hive_memory,
    "hive_artifact": _collab_mod.hive_artifact,
    "hive_review": _collab_mod.hive_review,
}
_collab_mod.LEGACY_TOOL_HANDLERS = {
    "hive_wake": _collab_mod.hive_wake,
    "hive_claim": _collab_mod.hive_claim,
    "hive_escalate": _messaging_mod.hive_escalate,
}

SUBMODULES: tuple[types.ModuleType, ...] = (
    _common_mod,
    _confinement_roots_mod,
    _confinement_mod,
    _scope_lifecycle_mod,
    _scope_mod,
    _spawn_warm_mod,
    _spawn_mod,
    _messaging_mod,
    _tasks_mod,
    _submit_mod,
    _collab_mod,
)

LIVE_SCALARS: frozenset[str] = frozenset({
    "_DEFAULT_DB_PATH_FN",
    "_PLUGIN_CTX",
    "_bus",
    "_domain_packs",
    "_driver",
    "_path_utils",
    "_playbooks",
    "_policies",
    "_schemas",
})

_SKIP_EXPORTS = frozenset({"annotations", "_t", "Path", "PurePosixPath", "Any", "_import_parent_sibling"})
_KEEP_MODULES = frozenset({"_bus", "_driver", "_schemas", "_path_utils", "_domain_packs", "_policies", "_playbooks"})

SYMBOL_OWNERS: dict[str, types.ModuleType] = {}
_OWNED_BY_MOD: dict[types.ModuleType, list[str]] = {}
for _mod in SUBMODULES:
    _owned: list[str] = []
    for _k, _v in _mod.__dict__.items():
        if _k.startswith("__") and _k.endswith("__"):
            continue
        if _k in _SKIP_EXPORTS or _k in SYMBOL_OWNERS:
            continue
        if isinstance(_v, types.ModuleType) and _k not in _KEEP_MODULES:
            continue
        SYMBOL_OWNERS[_k] = _mod
        _owned.append(_k)
    _OWNED_BY_MOD[_mod] = _owned

for _parent, _child in (
    (_confinement_mod, _confinement_roots_mod),
    (_scope_mod, _scope_lifecycle_mod),
    (_spawn_mod, _spawn_warm_mod),
):
    for _n in _OWNED_BY_MOD.get(_child, ()):
        setattr(_parent, _n, getattr(_child, _n))

_DEFAULT_NS = types.SimpleNamespace()
for _sym, _owner in SYMBOL_OWNERS.items():
    setattr(_DEFAULT_NS, _sym, getattr(_owner, _sym))
tools_ref._bind(_DEFAULT_NS)


def install_tools_facade(facade_mod: types.ModuleType, *, bus_caps_cls: Any = None, bus_caps: Any = None) -> None:
    """Upgrade ``facade_mod`` in-place into a monkeypatch-propagating facade."""
    if bus_caps_cls is not None:
        _common_mod._BusCaps = bus_caps_cls
        SYMBOL_OWNERS["_BusCaps"] = _common_mod
    if bus_caps is not None:
        _common_mod._BUS_CAPS = bus_caps
        SYMBOL_OWNERS["_BUS_CAPS"] = _common_mod
    mirrors: dict[str, tuple[types.ModuleType, ...]] = {}
    for sym, owner in SYMBOL_OWNERS.items():
        ms = tuple(m for m in SUBMODULES if m is not owner and sym in m.__dict__)
        if ms:
            mirrors[sym] = ms

    cls_ns: dict[str, Any] = {
        "_FACADE_OWNERS": SYMBOL_OWNERS,
        "_FACADE_MIRRORS": mirrors,
        "_FACADE_SUBMODULES": SUBMODULES,
        "_LIVE_SCALARS": LIVE_SCALARS,
    }
    for sym in LIVE_SCALARS:
        owner = SYMBOL_OWNERS.get(sym)
        if owner is not None:
            cls_ns[sym] = _LiveAttr(owner, sym, mirrors.get(sym, ()))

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
        owner = SYMBOL_OWNERS.get(name)
        if owner is not None and hasattr(owner, name):
            delattr(owner, name)
        for m in mirrors.get(name, ()):
            if hasattr(m, name):
                delattr(m, name)
        if name in self.__dict__:
            types.ModuleType.__delattr__(self, name)

    def __dir__(self: Any) -> list[str]:
        return sorted(set(self.__dict__.keys()) | set(SYMBOL_OWNERS.keys()))

    cls_ns["__setattr__"] = __setattr__
    cls_ns["__delattr__"] = __delattr__
    cls_ns["__dir__"] = __dir__

    facade_cls = type("_ToolsFacadeModule", (types.ModuleType,), cls_ns)
    for sym, owner in SYMBOL_OWNERS.items():
        if sym not in LIVE_SCALARS:
            facade_mod.__dict__[sym] = getattr(owner, sym)
    facade_mod.__class__ = facade_cls
    tools_ref._bind(facade_mod)
