"""Thin facade over ``_hooks`` lifecycle, pre/post tool, Tier-3/oracle, pre-LLM, and telemetry submodules.

Preserves 100% of public/private exports, bare & package import modes,
and monkeypatch propagation across submodules via ``_FacadeModule``.
"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__:
    from ._hooks import (
        facade as _facade,
        lifecycle as _lifecycle,
        opt_in as _opt_in,
        post_tool as _post_tool,
        pre_llm as _pre_llm,
        pre_tool as _pre_tool,
        telemetry_budget as _telemetry_budget,
        tier3_oracle as _tier3_oracle,
    )
else:
    _dir_s = str(Path(__file__).resolve().parent)
    if _dir_s not in sys.path:
        sys.path.insert(0, _dir_s)
    from _hooks import (  # type: ignore[no-redef]
        facade as _facade,
        lifecycle as _lifecycle,
        opt_in as _opt_in,
        post_tool as _post_tool,
        pre_llm as _pre_llm,
        pre_tool as _pre_tool,
        telemetry_budget as _telemetry_budget,
        tier3_oracle as _tier3_oracle,
    )

_HOOK_SUBMODULES = (
    _opt_in,
    _tier3_oracle,
    _telemetry_budget,
    _post_tool,
    _pre_tool,
    _pre_llm,
    _lifecycle,
)

__all__ = sorted(
    {
        name
        for sub in _HOOK_SUBMODULES
        for name in sub.__dict__
        if not name.startswith("_")
    }
)

_facade.install_facade(__name__, _HOOK_SUBMODULES)
