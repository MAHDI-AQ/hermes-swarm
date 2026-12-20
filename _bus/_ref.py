"""Facade proxy and live-attribute descriptor for the decomposed bus subpackage."""
from __future__ import annotations

import types
from typing import Any


class _ModuleProxy:
    """Zero-cycle dynamic reference to the bound ``bus`` facade module."""

    __slots__ = ("_target",)

    def __init__(self) -> None:
        object.__setattr__(self, "_target", None)

    def _bind(self, target: Any) -> None:
        object.__setattr__(self, "_target", target)

    def __getattr__(self, name: str) -> Any:
        target = object.__getattribute__(self, "_target")
        if target is None:
            raise RuntimeError(f"bus facade not bound while accessing {name!r}")
        return getattr(target, name)

    def __setattr__(self, name: str, value: Any) -> None:
        target = object.__getattribute__(self, "_target")
        if target is None:
            raise RuntimeError(f"bus facade not bound while setting {name!r}")
        setattr(target, name, value)


class _LiveAttr:
    """Data descriptor proxying internally-mutated scalars to their owning submodule.

    Being a data descriptor ensures ``pytest.MonkeyPatch.setattr`` captures and
    restores the real underlying value instead of deleting on undo.
    """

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


bus_ref = _ModuleProxy()
