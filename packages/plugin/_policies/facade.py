"""Monkeypatch-propagating module facade for the split ``_policies`` package.

Mirrors ``_hooks/facade.py`` / ``_bus/__init__.py``: the thin ``policies.py``
module is upgraded in place to a ``types.ModuleType`` subclass that
  - reads every symbol from its owning submodule (live scalars via descriptors),
  - forwards ``setattr``/``delattr`` (``pytest.MonkeyPatch``) to the owner and to
    every mirror submodule that also holds the name, so patch undo is exact.
"""
from __future__ import annotations

import types
from typing import Any

# Scalars mutated through a submodule's own ``global`` statement: a plain copy in
# the facade dict would go stale, so they are proxied with a data descriptor.
LIVE_SCALARS: frozenset[str] = frozenset({"_RECORD_GLOBS_OVERRIDE", "_PROFILES_MOD"})

# Imported for typing/framework use only; never part of the public surface.
_SKIP_EXPORTS = frozenset({"annotations"})


class _LiveAttr:
    """Data descriptor proxying internally-mutated scalars to their owning submodule."""

    __slots__ = ("owner", "name", "mirrors")

    def __init__(self, owner: types.ModuleType, name: str, mirrors: tuple[types.ModuleType, ...] = ()) -> None:
        self.owner = owner
        self.name = name
        self.mirrors = mirrors

    def __get__(self, obj: Any, objtype: Any = None) -> Any:
        if obj is None:
            return self
        return getattr(self.owner, self.name)

    def __set__(self, obj: Any, value: Any) -> None:
        setattr(self.owner, self.name, value)
        for m in self.mirrors:
            setattr(m, self.name, value)


def index_symbols(
    submodules: tuple[types.ModuleType, ...],
) -> tuple[dict[str, types.ModuleType], dict[str, tuple[types.ModuleType, ...]]]:
    """Return ``(owner, mirrors)`` maps; first submodule in order owns each symbol."""
    owners: dict[str, types.ModuleType] = {}
    for mod in submodules:
        for key in mod.__dict__:
            if key.startswith("__") and key.endswith("__"):
                continue
            if key in _SKIP_EXPORTS or key in owners:
                continue
            owners[key] = mod
    mirrors: dict[str, tuple[types.ModuleType, ...]] = {}
    for sym, owner in owners.items():
        others = tuple(m for m in submodules if m is not owner and sym in m.__dict__)
        if others:
            mirrors[sym] = others
    return owners, mirrors


def install_policies_facade(
    facade_mod: types.ModuleType,
    submodules: tuple[types.ModuleType, ...],
) -> types.ModuleType:
    """Upgrade ``facade_mod`` in place into a monkeypatch-propagating facade."""
    owners, mirrors = index_symbols(submodules)

    def __setattr__(self: Any, name: str, value: Any) -> None:
        desc = getattr(type(self), name, None)
        if isinstance(desc, _LiveAttr):
            desc.__set__(self, value)
            return
        types.ModuleType.__setattr__(self, name, value)
        owner = owners.get(name)
        if owner is not None:
            setattr(owner, name, value)
        for m in mirrors.get(name, ()):
            setattr(m, name, value)

    def __delattr__(self: Any, name: str) -> None:
        owner = owners.get(name)
        if owner is not None and hasattr(owner, name):
            delattr(owner, name)
        for m in mirrors.get(name, ()):
            if hasattr(m, name):
                delattr(m, name)
        if name in self.__dict__:
            types.ModuleType.__delattr__(self, name)

    def __dir__(self: Any) -> list[str]:
        return sorted(set(self.__dict__.keys()) | set(owners.keys()))

    cls_ns: dict[str, Any] = {
        "_FACADE_OWNERS": owners,
        "_FACADE_MIRRORS": mirrors,
        "_FACADE_SUBMODULES": tuple(submodules),
        "__setattr__": __setattr__,
        "__delattr__": __delattr__,
        "__dir__": __dir__,
    }
    for sym in LIVE_SCALARS:
        owner = owners.get(sym)
        if owner is not None:
            cls_ns[sym] = _LiveAttr(owner, sym, mirrors.get(sym, ()))

    facade_cls = type("_PoliciesFacadeModule", (types.ModuleType,), cls_ns)
    for sym, owner in owners.items():
        if sym not in LIVE_SCALARS:
            facade_mod.__dict__[sym] = getattr(owner, sym)
    facade_mod.__class__ = facade_cls
    return facade_mod
