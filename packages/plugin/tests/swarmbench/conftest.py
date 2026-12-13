"""Shared SwarmBench fixtures: import path, isolated temp tree, record directory."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent.parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))


@pytest.fixture(scope="session")
def record_dir(tmp_path_factory) -> Path:
    """Where scenario records land for this run (env override wins for CI artifacts)."""
    raw = (os.environ.get("SWARMBENCH_RECORD_DIR") or "").strip()
    if raw:
        target = Path(raw)
        try:
            target.mkdir(parents=True, exist_ok=True)
            probe = target / ".swarmbench-write-probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return target
        except OSError:
            # A sandboxed checkout can make an out-of-tree artifact dir unwritable; the run
            # must still produce records rather than fail on reporting.
            pass
    return tmp_path_factory.mktemp("swarmbench-records")


@pytest.fixture()
def bench_root(tmp_path) -> Path:
    """A fresh directory per scenario: ``bench_root/project`` and ``bench_root/hermes_home``."""
    root = tmp_path / "bench"
    root.mkdir(parents=True, exist_ok=True)
    return root


@pytest.fixture(scope="session")
def records_seen() -> list[dict]:
    """Accumulates written records so the gate test can check the whole run at once."""
    return []


def dump(obj) -> str:
    return json.dumps(obj, indent=2, sort_keys=True, default=str)
