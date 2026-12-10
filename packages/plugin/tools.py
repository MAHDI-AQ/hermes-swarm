"""Fail-safe JSON tool handlers facade: delegates to cohesive ``_tools/*`` submodules.

Every handler follows ``handler(args: dict, **kwargs) -> str``, returns JSON,
and never raises into the agent loop. Supports package imports and bare
top-level imports with live monkeypatch propagation across all submodules.
"""
from __future__ import annotations

import inspect
import sys
import threading
from pathlib import Path
from typing import Any


class _BusCaps:
    """Once-per-callable parameter-name cache eliminating per-call signature reflection."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: dict[int, tuple[Any, frozenset[str], tuple[str, ...]]] = {}

    def params(self, fn: Any) -> frozenset[str]:
        if not callable(fn):
            return frozenset()
        fid = id(fn)
        cached = self._cache.get(fid)
        if cached is not None and cached[0] is fn:
            return cached[1]
        try:
            ordered = tuple(inspect.signature(fn).parameters.keys())
        except Exception:
            ordered = ()
        pset = frozenset(ordered)
        with self._lock:
            if len(self._cache) > 512:
                self._cache.clear()
            self._cache[fid] = (fn, pset, ordered)
        return pset

    def param_names(self, fn: Any) -> tuple[str, ...]:
        if not callable(fn):
            return ()
        fid = id(fn)
        cached = self._cache.get(fid)
        if cached is not None and cached[0] is fn:
            return cached[2]
        self.params(fn)
        cached = self._cache.get(fid)
        return cached[2] if (cached is not None and cached[0] is fn) else ()

    def has(self, fn: Any, name: str) -> bool:
        return name in self.params(fn)

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()


_BUS_CAPS = _BusCaps()

if __package__:
    from ._tools import install_tools_facade as _install_tools_facade
else:
    _plugin_dir = str(Path(__file__).resolve().parent)
    if _plugin_dir not in sys.path:
        sys.path.insert(0, _plugin_dir)
    from _tools import install_tools_facade as _install_tools_facade

_install_tools_facade(sys.modules[__name__], bus_caps_cls=_BusCaps, bus_caps=_BUS_CAPS)
