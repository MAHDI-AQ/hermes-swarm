"""Compatibility entry point for the MCP stdio suite.

The canonical test file lives at ``packages/mcp/tests/test_mcp_stdio.py`` so
``pytest packages/mcp`` collects it. This module re-exports the same tests for
callers that look for ``tests/mcp/test_mcp_stdio.py``.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_SOURCE = (
    Path(__file__).resolve().parents[2]
    / "packages"
    / "mcp"
    / "tests"
    / "test_mcp_stdio.py"
)

_spec = importlib.util.spec_from_file_location("mcp_stdio_contract", _SOURCE)
assert _spec is not None and _spec.loader is not None
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)

for _name, _value in vars(_module).items():
    if not _name.startswith("_"):
        globals()[_name] = _value
