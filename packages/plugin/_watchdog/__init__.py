"""Internal subpackage backing the thin ``watchdog.py`` facade (V25.2a split).

Each concern the v24 monolithic module owned now lives in exactly one cohesive
sibling:

* ``state``     - module globals, thresholds/config, locks, budget persistence
* ``discovery`` - live runtime/activity snapshots, partitioned roots, legacy-root exclusion,
                  and the per-scope eligibility guards (LIFE2-07 vanished root, SILENT-05
                  paused pods, SILENT-04 campaign epoch advancement)
* ``sweep``     - S1-S5 stall heuristics, ``_run_scope`` and ``run_once``
* ``nudges``    - bounded nudge ladder, human-mute ceiling, escalation routing/text
* ``retention`` - hourly retention pass and passive WAL checkpoint policy
* ``service``   - daemon thread lifecycle, status reporting, test reset

``SUBMODULES`` is ordered so that the facade forwards reads to the owning module
first (``state`` owns the module globals and constants).
"""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from typing import Any

_PLUGIN_DIR = Path(__file__).resolve().parent.parent
_FACADE_HELPERS_MOD = "_hermes_swarm_watchdog_facade_helpers"

from . import state as _state_mod  # noqa: E402
from . import retention as _retention_mod  # noqa: E402
from . import discovery as _discovery_mod  # noqa: E402
from . import nudges as _nudges_mod  # noqa: E402
from . import sweep as _sweep_mod  # noqa: E402
from . import service as _service_mod  # noqa: E402

SUBMODULES: tuple[types.ModuleType, ...] = (
    _state_mod,
    _discovery_mod,
    _nudges_mod,
    _retention_mod,
    _sweep_mod,
    _service_mod,
)


def _facade_helpers() -> Any:
    """Load the stdlib-only ``_hooks/facade.py`` helper without importing ``_hooks``."""
    cached = sys.modules.get(_FACADE_HELPERS_MOD)
    if cached is not None:
        return cached
    fp = _PLUGIN_DIR / "_hooks" / "facade.py"
    spec = importlib.util.spec_from_file_location(_FACADE_HELPERS_MOD, fp)
    if spec is None or spec.loader is None:  # pragma: no cover - packaging error
        raise RuntimeError(f"cannot load watchdog facade helpers from {fp}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[_FACADE_HELPERS_MOD] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:  # pragma: no cover - keep sys.modules clean on failure
        sys.modules.pop(_FACADE_HELPERS_MOD, None)
        raise
    return mod


def install_watchdog_facade(facade_mod: types.ModuleType) -> types.ModuleType:
    """Upgrade ``facade_mod`` in place into a monkeypatch-propagating facade."""
    helpers = _facade_helpers()
    return helpers.install_facade(facade_mod.__name__, SUBMODULES)
