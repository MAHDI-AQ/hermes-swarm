"""Facade proxy and live-attribute descriptor for the decomposed tools subpackage."""
from __future__ import annotations

import types
from typing import Any


class _ModuleProxy:
    """Zero-cycle dynamic reference to the bound ``tools`` facade module."""

    __slots__ = ("_target",)

    def __init__(self) -> None:
        object.__setattr__(self, "_target", None)

    def _bind(self, target: Any) -> None:
        object.__setattr__(self, "_target", target)

    def __getattr__(self, name: str) -> Any:
        target = object.__getattribute__(self, "_target")
        if target is None:
            raise RuntimeError(f"tools facade not bound while accessing {name!r}")
        return getattr(target, name)

    def __setattr__(self, name: str, value: Any) -> None:
        target = object.__getattribute__(self, "_target")
        if target is None:
            raise RuntimeError(f"tools facade not bound while setting {name!r}")
        setattr(target, name, value)


class _LiveAttr:
    """Data descriptor proxying internally-mutated globals/deps to their owning submodule."""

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


tools_ref = _ModuleProxy()
