"""Google-Swarm-style deterministic anti-stall monitor (zero LLM overhead while healthy).

Thin facade over the cohesive ``_watchdog/*`` subpackage (``state``, ``discovery``,
``sweep``, ``nudges``, ``retention``, ``service``). Every public and private
module-level name that v24 exposed is preserved: reads forward to the owning
submodule and ``monkeypatch.setattr(watchdog, name, value)`` propagates to it, so
callers and tests keep working unchanged.
"""
from __future__ import annotations

import sys
from pathlib import Path

if __package__:
    from ._watchdog import SUBMODULES as _SUBMODULES
    from ._watchdog import install_watchdog_facade as _install_watchdog_facade
else:  # bare ``import watchdog`` (host loader / standalone pkg)
    _plugin_dir = str(Path(__file__).resolve().parent)
    if _plugin_dir not in sys.path:
        sys.path.insert(0, _plugin_dir)
    from _watchdog import SUBMODULES as _SUBMODULES  # type: ignore[no-redef]
    from _watchdog import install_watchdog_facade as _install_watchdog_facade  # type: ignore[no-redef]

_install_watchdog_facade(sys.modules[__name__])
