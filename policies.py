"""Single source of truth for swarm role profiles, write policies, capabilities, and config defaults.

Thin facade over the cohesive ``_policies/*`` subpackage (profiles, aliases,
config, capability). Preserves 100% of the former public/private exports, bare &
package import modes, and monkeypatch propagation across submodules.
"""
from __future__ import annotations

import sys
from pathlib import Path

if __package__:
    from ._policies import POLICIES_SUBMODULES as _POLICIES_SUBMODULES
    from ._policies.facade import install_policies_facade as _install_policies_facade
else:
    _dir_s = str(Path(__file__).resolve().parent)
    if _dir_s not in sys.path:
        sys.path.insert(0, _dir_s)
    from _policies import POLICIES_SUBMODULES as _POLICIES_SUBMODULES  # type: ignore[no-redef]
    from _policies.facade import install_policies_facade as _install_policies_facade  # type: ignore[no-redef]

_install_policies_facade(sys.modules[__name__], _POLICIES_SUBMODULES)
