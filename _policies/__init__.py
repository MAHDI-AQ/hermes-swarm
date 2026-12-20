"""Internal subpackage backing the thin ``policies.py`` facade.

Cohesive split of the former 1,446-line module:

- ``profiles``   — ``RoleProfile`` and the canonical role table + resolution
- ``aliases``    — the role-alias table and avatar/role normalization
- ``config``     — ``CONFIG_CHOICES`` / ``CONFIG_DEFAULTS``, record globs, coercion
- ``capability`` — write/shell/publish policy, path globs, toolsets, model routing
"""
from __future__ import annotations

import types

from . import aliases as _aliases_mod
from . import capability as _capability_mod
from . import config as _config_mod
from . import facade as facade
from . import profiles as _profiles_mod

POLICIES_SUBMODULES: tuple[types.ModuleType, ...] = (
    _profiles_mod,
    _aliases_mod,
    _config_mod,
    _capability_mod,
)

install_policies_facade = facade.install_policies_facade

__all__ = ["POLICIES_SUBMODULES", "install_policies_facade"]
