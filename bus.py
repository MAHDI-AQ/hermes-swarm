"""Swarm bus v8 storage facade: delegates to cohesive ``_bus/*`` submodules.

Supports package imports (``swarm_bus_test_pkg.bus``, ``plugin.bus``) and bare
top-level imports (``import bus``), with live monkeypatch propagation across all
submodules via an in-place ``types.ModuleType`` facade subclass.
"""
from __future__ import annotations

import sys
from pathlib import Path

if __package__:
    from ._bus import install_bus_facade as _install_bus_facade
else:
    _plugin_dir = str(Path(__file__).resolve().parent)
    if _plugin_dir not in sys.path:
        sys.path.insert(0, _plugin_dir)
    from _bus import install_bus_facade as _install_bus_facade

_install_bus_facade(sys.modules[__name__])
