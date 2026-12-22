"""Facade module proxy and bare/package import helpers for hermes-swarm subpackages."""

from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path
from typing import Any

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent


def ensure_plugin_root_on_path() -> None:
    """Ensure packages/plugin root is importable when modules are loaded bare."""
    root_s = str(_PLUGIN_ROOT)
    if root_s not in sys.path:
        sys.path.insert(0, root_s)


def import_plugin_module(subpkg: str | None, name: str) -> Any:
    """Import a top-level plugin module from inside _hooks/* or _guard/* (package & bare safe)."""
    pkg = str(subpkg or "").strip()
    if pkg and "." in pkg:
        parent = pkg.rsplit(".", 1)[0]
        return importlib.import_module(f".{name}", package=parent)
    ensure_plugin_root_on_path()
    return importlib.import_module(name)


def _make_rt_prop(field_name: str) -> property:
    def _get(self: Any) -> Any:
        rt = object.__getattribute__(self, "__dict__").get("_facade_rt")
        return getattr(rt, field_name)

    def _set(self: Any, value: Any) -> None:
        rt = object.__getattribute__(self, "__dict__").get("_facade_rt")
        setattr(rt, field_name, value)

    return property(_get, _set)


class _FacadeModule(types.ModuleType):
    """PEP 562 module facade that forwards reads via __getattr__ and propagates
    monkeypatch setattr/delattr mutations cleanly across owning submodules."""

    def _facade_has(self, name: str) -> bool:
        cls_attr = getattr(type(self), name, None)
        if cls_attr is not None and hasattr(cls_attr, "__set__"):
            return True
        d = object.__getattribute__(self, "__dict__")
        if name in d:
            return True
        for sub in d.get("_facade_subs") or ():
            if sub is None or sub is self:
                continue
            if isinstance(sub, _FacadeModule):
                if sub._facade_has(name):
                    return True
            else:
                sub_d = getattr(sub, "__dict__", None)
                if sub_d is not None and name in sub_d:
                    return True
        return False

    def __getattr__(self, name: str) -> Any:
        d = object.__getattribute__(self, "__dict__")
        for sub in d.get("_facade_subs") or ():
            if sub is None or sub is self:
                continue
            try:
                return getattr(sub, name)
            except AttributeError:
                continue
        raise AttributeError(f"module {self.__name__!r} has no attribute {name!r}")

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_facade_") or (name.startswith("__") and name.endswith("__")):
            super().__setattr__(name, value)
            return
        cls_attr = getattr(type(self), name, None)
        if cls_attr is not None and hasattr(cls_attr, "__set__"):
            cls_attr.__set__(self, value)
            return
        d = object.__getattribute__(self, "__dict__")
        targets: list[Any] = []
        for sub in d.get("_facade_subs") or ():
            if sub is None or sub is self:
                continue
            if isinstance(sub, _FacadeModule):
                if sub._facade_has(name):
                    targets.append(sub)
            else:
                sub_d = getattr(sub, "__dict__", None)
                if sub_d is not None and name in sub_d:
                    # Never let Python's submodule import binding (e.g. `from ._watchdog import ...`
                    # setting pkg._watchdog = <module>) clobber a non-module callable helper of the
                    # same name inside _hooks.state / _hooks.db_queries.
                    existing = sub_d.get(name)
                    if isinstance(value, types.ModuleType) and callable(existing) and not isinstance(existing, types.ModuleType):
                        continue
                    targets.append(sub)
        if targets:
            stacks: dict[str, list[list[tuple[Any, Any]]]] = d.setdefault("_facade_undo", {})
            stk = stacks.setdefault(name, [])
            saved = [(t, getattr(t, name)) for t in targets]
            if stk and len(stk[-1]) == len(saved) and all(
                t is st and value is sv for (t, _), (st, sv) in zip(saved, stk[-1])
            ):
                stk.pop()
            else:
                stk.append(saved)
            for t in targets:
                setattr(t, name, value)
            if name in d:
                super().__setattr__(name, value)
            return
        super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        d = object.__getattribute__(self, "__dict__")
        stacks = d.get("_facade_undo")
        if stacks and stacks.get(name):
            saved = stacks[name].pop()
            for t, old_val in saved:
                setattr(t, name, old_val)
            if name in d:
                super().__setattr__(name, saved[0][1])
            return
        if name in d:
            super().__delattr__(name)
            return
        raise AttributeError(name)

    def __dir__(self) -> list[str]:
        d = object.__getattribute__(self, "__dict__")
        names = set(d.keys())
        for attr in dir(type(self)):
            if isinstance(getattr(type(self), attr, None), property):
                names.add(attr)
        for sub in d.get("_facade_subs") or ():
            if sub is None or sub is self:
                continue
            names.update(dir(sub))
        return sorted(n for n in names if not n.startswith("_facade_"))


class _RuntimeFacade(_FacadeModule):
    """Facade module exposing RuntimeState singleton scalar fields as real data descriptors."""

    _BOOT_TS = _make_rt_prop("boot_ts")
    _ATEXIT_REGISTERED = _make_rt_prop("atexit_registered")
    _PLUGIN_CTX = _make_rt_prop("plugin_ctx")
    _CLAIMS_ENFORCE_OVERRIDE = _make_rt_prop("claims_enforce_override")
    _ACTIVATION_MODE = _make_rt_prop("activation_mode")
    _CONFIG_LAST_REFRESH_TS = _make_rt_prop("config_last_refresh_ts")
    _CONFIG_YAML_MTIME = _make_rt_prop("config_yaml_mtime")
    _LIVE_REV = _make_rt_prop("live_rev")
    _SETTLE_SEQ = _make_rt_prop("settle_seq")
    _SETTLE_GRACE_SECONDS = _make_rt_prop("settle_grace_seconds")


def install_facade(
    module_name: str,
    submodules: tuple[Any, ...],
    *,
    runtime_state: Any = None,
) -> Any:
    """Upgrade ``sys.modules[module_name]`` in place to a facade over ``submodules``."""
    mod = sys.modules[module_name]
    mod.__dict__["_facade_subs"] = tuple(submodules)
    mod.__dict__.setdefault("_facade_undo", {})
    if runtime_state is not None:
        mod.__dict__["_facade_rt"] = runtime_state
        mod.__class__ = _RuntimeFacade
    else:
        mod.__class__ = _FacadeModule
    return mod
