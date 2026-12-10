"""Pytest session isolation for hermes-swarm tests.

1. Prevents ``hermes_bootstrap`` / ``hermes_cli.venv_sync`` from triggering
   ``sys._hermes_relaunched`` when tests import ``hermes_cli.*`` from a local
   ``hermes-agent`` checkout (relaunching ``pytest.__main__`` into a store
   interpreter without ``pytest``).
2. Prevents host Hermes session environment variables (``HERMES_SESSION_KEY``,
   ``HERMES_SESSION_ID``) from leaking into isolated test runs unless a test
   explicitly sets them.
"""

from __future__ import annotations

import os
import pytest

os.environ.setdefault("HERMES_DISABLE_LAZY_INSTALLS", "1")


@pytest.fixture(autouse=True)
def _isolate_hermes_session_env(monkeypatch):
    monkeypatch.delenv("HERMES_SESSION_KEY", raising=False)
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    monkeypatch.setenv("HERMES_DISABLE_LAZY_INSTALLS", "1")
