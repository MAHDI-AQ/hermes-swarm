"""V25.2a: ``watchdog.py`` is a thin facade over ``_watchdog/*`` (separation of concerns).

Proves the three acceptance oracles for the split:

1. shape        - facade <=150 L, every submodule <=1,100 L, exactly the files named in docs/v25/plan.md §3;
2. parity       - ``import watchdog`` (bare) and the package-relative import both expose the full
                  v24 module-level surface, reads forward to the owning submodule, and
                  ``monkeypatch.setattr(watchdog, name, value)`` propagates to that owner;
3. behavior     - ``_sweep_once_from_disk`` still sweeps partitioned open roots and never the legacy
                  default bus DB unless it is passed explicitly.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from _kit import PLUGIN_DIR, load as _kit_load

WATCHDOG_FACADE = PLUGIN_DIR / "watchdog.py"
WATCHDOG_PKG = PLUGIN_DIR / "_watchdog"
FACADE_MAX_LINES = 150
SUBMODULE_MAX_LINES = 1100
# docs/v25/plan.md §3 - the exact set of files the split is allowed to create.
PLAN_SUBMODULES = ("state.py", "discovery.py", "sweep.py", "nudges.py", "retention.py", "service.py")
# Every module-level name v24's watchdog.py exposed (constants, globals, helpers, lifecycle API).
V24_SURFACE = (
    # constants / tuning
    "POLL_DEFAULT_S",
    "SCOPE_GRACE_S",
    "MEMBER_START_GRACE_S",
    "ZOMBIE_ACTIVE_STALE_S",
    "ALL_PARKED_STALE_S",
    "PARKED_ACTIVE_STEP_STALE_S",
    "UNREAD_MENTION_STALE_S",
    "PENDING_WAKE_STALE_S",
    "STALE_ESC_S",
    "IDLE_ABANDONMENT_S",
    "HEARTBEAT_DEFAULT_S",
    "HEARTBEAT_LONG_TOOL_S",
    "WAL_MAINT_INTERVAL_S",
    "WAL_PASSIVE_THRESHOLD_BYTES",
    "NUDGE_BACKOFF_1_TO_2_S",
    "NUDGE_BACKOFF_2_TO_ESC_S",
    "MAX_NUDGES_PER_TARGET",
    "_LONG_RUNNING_TOOLS",
    "_BUDGETS_MAX",
    "_BOOT_TS",
    "_STANDALONE_PKG",
    "_DEFAULT_THRESHOLDS",
    # module globals
    "_STATE_LOCK",
    "_SWEEP_LOCK",
    "_COND",
    "_STOP_EVENT",
    "_THREAD_STOP",
    "_WAKE_PENDING",
    "_THREAD",
    "_CTX",
    "_POLL_S",
    "_BUDGETS",
    "_FROZEN_NOTIFIED",
    "_LAST_WAL_CHECK_TS",
    "_STATS",
    "_log",
    # resolution / config / state helpers
    "_resolve_mod",
    "_stall_threshold",
    "_bus",
    "_loop_driver",
    "_event_hub",
    "_init_mod",
    "_parse_json_obj",
    "_get_ctx",
    "set_plugin_ctx",
    "nudge_wakeup",
    "get_status",
    # discovery / liveness
    "_runtime_snapshot",
    "_live_activity_map",
    "_is_fresh_activity",
    "_has_live_stream_activity",
    "_session_is_live",
    "_has_queued_or_cooldown",
    "_sweep_once_from_disk",
    # sweep
    "_is_superseded_step",
    "_scope_progress_epoch",
    "_last_scope_activity_ts",
    "_has_busy_child_scope",
    "_step_summary_text",
    "_run_scope",
    "run_once",
    # nudges / escalation ladder
    "_emit_hub_event",
    "_active_coordinator",
    "_parent_coordinator_or_owner",
    "_resolve_unsticker_target",
    "_next_escalated_target",
    "_send_nudge_action",
    "_dispatch_with_ladder",
    "_budget_get",
    "_budget_put",
    "purge_scope_budgets",
    "_freeze_key",
    "_is_freeze_notified",
    "_mark_freeze_notified",
    "_epoch_token",
    "_budget_load",
    "_budget_save",
    # retention / WAL
    "_conn_main_db_file",
    "maybe_passive_wal_checkpoint",
    # service lifecycle
    "_watchdog_loop",
    "_is_loop_shutting_down",
    "start",
    "ensure_started",
    "stop",
    "reset_state_for_tests",
)

watchdog = _kit_load("watchdog")
state_mod = _kit_load("_watchdog.state")
discovery_mod = _kit_load("_watchdog.discovery")
nudges_mod = _kit_load("_watchdog.nudges")
retention_mod = _kit_load("_watchdog.retention")
sweep_mod = _kit_load("_watchdog.sweep")
service_mod = _kit_load("_watchdog.service")


def _line_count(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


def test_v25_watchdog_facade_is_thin_and_submodules_are_cohesive():
    assert WATCHDOG_FACADE.is_file()
    assert _line_count(WATCHDOG_FACADE) <= FACADE_MAX_LINES

    for name in PLAN_SUBMODULES:
        fp = WATCHDOG_PKG / name
        assert fp.is_file(), f"missing _watchdog/{name}"
        assert _line_count(fp) <= SUBMODULE_MAX_LINES, f"_watchdog/{name} exceeds {SUBMODULE_MAX_LINES} L"

    # No stray modules: the package is exactly plan.md §3 plus its __init__.
    assert {p.name for p in WATCHDOG_PKG.glob("*.py")} == set(PLAN_SUBMODULES) | {"__init__.py"}


def test_v25_watchdog_facade_preserves_every_v24_module_level_name():
    assert type(watchdog).__name__ == "_FacadeModule"
    missing = [name for name in V24_SURFACE if not hasattr(watchdog, name)]
    assert missing == []

    # Reads forward to the owning submodule (identity, not a copy).
    assert watchdog._STOP_EVENT is state_mod._STOP_EVENT
    assert watchdog._STATS is state_mod._STATS
    assert watchdog._BUDGETS is state_mod._BUDGETS
    assert watchdog.run_once is sweep_mod.run_once
    assert watchdog._sweep_once_from_disk is discovery_mod._sweep_once_from_disk
    assert watchdog.maybe_passive_wal_checkpoint is retention_mod.maybe_passive_wal_checkpoint
    assert watchdog.get_status is service_mod.get_status
    assert watchdog._dispatch_with_ladder is nudges_mod._dispatch_with_ladder
    assert watchdog.POLL_DEFAULT_S == state_mod.POLL_DEFAULT_S == 10.0


def test_v25_watchdog_facade_monkeypatch_propagates_to_owning_submodule(monkeypatch):
    watchdog.set_plugin_ctx(None)
    sentinel_calls: list[float] = []

    def _spy_run_once(conn, **kwargs):  # noqa: ANN001, ANN003 - test double
        sentinel_calls.append(float(kwargs.get("now") or 0.0))
        return []

    monkeypatch.setattr(watchdog, "run_once", _spy_run_once)
    # The write reached the owner *and* the caller-facing read.
    assert sweep_mod.run_once is _spy_run_once
    assert watchdog.run_once is _spy_run_once
    # ``_sweep_once_from_disk`` resolves run_once through the owner, so it sees the patch too.
    assert discovery_mod._sweep.run_once is _spy_run_once
    monkeypatch.undo()

    assert watchdog.run_once is sweep_mod.run_once
    assert watchdog.run_once is not _spy_run_once
    assert sweep_mod.run_once.__module__.endswith("_watchdog.sweep")

    # Constants live in state.py and drive _stall_threshold(globals()) -> patch must reach state.
    monkeypatch.setattr(watchdog, "ZOMBIE_ACTIVE_STALE_S", 7.5)
    assert state_mod.ZOMBIE_ACTIVE_STALE_S == 7.5
    assert watchdog.ZOMBIE_ACTIVE_STALE_S == 7.5
    assert watchdog._stall_threshold("zombie_active_stale_s", "ZOMBIE_ACTIVE_STALE_S") == 7.5
    monkeypatch.undo()

    assert state_mod.ZOMBIE_ACTIVE_STALE_S == 45.0
    assert watchdog._stall_threshold("zombie_active_stale_s", "ZOMBIE_ACTIVE_STALE_S") == 45.0

    # Rebound scalars live in state.py, so the facade mutation is what the loop reads.
    monkeypatch.setattr(watchdog, "_POLL_S", 0.25)
    assert state_mod._POLL_S == 0.25
    monkeypatch.setattr(watchdog, "_WAKE_PENDING", True)
    assert state_mod._WAKE_PENDING is True
    monkeypatch.undo()
    assert state_mod._POLL_S == 10.0
    assert state_mod._WAKE_PENDING is False


def test_v25_watchdog_facade_bare_import_parity(tmp_path):
    """``import watchdog`` from the plugin dir must expose the same surface as the package import."""
    script = "\n".join(
        [
            "import json, sys",
            f"sys.path.insert(0, {str(PLUGIN_DIR)!r})",
            "import watchdog",
            "subs = [m.__name__ for m in watchdog.__dict__.get('_facade_subs', ())]",
            "print(json.dumps({",
            "    'names': sorted(n for n in dir(watchdog) if not n.startswith('__')),",
            "    'subs': subs,",
            "    'file': watchdog.__file__,",
            "    'poll': watchdog.POLL_DEFAULT_S,",
            "    'status': watchdog.get_status(),",
            "    'threshold': watchdog._stall_threshold('poll_s', 'POLL_DEFAULT_S'),",
            "}))",
        ]
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert proc.returncode == 0, proc.stderr[-4000:]
    data = json.loads(proc.stdout.strip().splitlines()[-1])

    assert Path(data["file"]).name == "watchdog.py"
    assert data["poll"] == 10.0
    assert data["threshold"] == 10.0
    assert data["status"]["running"] is False and data["status"]["thread_alive"] is False
    assert data["status"]["sweeps"] == 0 and data["status"]["budgets_count"] == 0
    # Same facade contract, same submodule split, bare module names.
    expected_subs = [f"_watchdog.{stem}" for stem in ("state", "discovery", "nudges", "retention", "sweep", "service")]
    assert sorted(data["subs"]) == sorted(expected_subs)
    bare_names = set(data["names"])
    missing = [name for name in V24_SURFACE if name not in bare_names]
    assert missing == []


class _FakeWatchdogBus:
    """Minimal bus double: records connect() targets and retention passes."""

    def __init__(self, base_db: Path, lineage_db: Path, *, has_open: bool) -> None:
        self._base_db = base_db
        self._lineage_db = lineage_db
        self._has_open = has_open
        self.connections: list[str] = []
        self.conns: list[_FakeConn] = []
        self.retention_calls: list[tuple[object, object]] = []

    def db_path(self):
        return str(self._base_db)

    def lineage_active_roots(self, *, state=None):  # noqa: ANN001, ANN003 - duck-typed
        return [{"db_path": str(self._lineage_db)}]

    def has_open_scopes(self, db_path):  # noqa: ANN001 - duck-typed
        return self._has_open

    def connect(self, db_path, pooled=False):  # noqa: ANN001, ANN003 - duck-typed
        self.connections.append(str(db_path))
        conn = _FakeConn(str(db_path))
        self.conns.append(conn)
        return conn

    def retention_pass(self, conn, **kwargs):  # noqa: ANN001, ANN003 - duck-typed
        self.retention_calls.append((conn, kwargs.get("bus_root")))

    def swarm_bus_root(self, db_path=None):  # noqa: ANN001 - duck-typed
        return self._base_db.parent


class _FakeConn:
    def __init__(self, name: str) -> None:
        self.name = name
        self.closed = False

    def close(self) -> None:
        self.closed = True


def test_v25_watchdog_facade_legacy_root_exclusion_and_explicit_override(tmp_path, monkeypatch):
    legacy_db = tmp_path / "swarm_bus.db"
    lineage_db = tmp_path / "sw-owner-scoped.db"
    for path in (legacy_db, lineage_db):
        path.write_bytes(b"")
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)

    fake_bus = _FakeWatchdogBus(legacy_db, lineage_db, has_open=True)
    monkeypatch.setattr(watchdog, "_bus", lambda: fake_bus)
    swept: list[str] = []
    monkeypatch.setattr(
        watchdog,
        "run_once",
        lambda conn, **kwargs: swept.append(conn.name) or [],  # noqa: ANN001, ANN003 - test double
    )

    # Default sweep: partitioned (lineage) root only - the legacy default bus DB is excluded.
    watchdog._sweep_once_from_disk()
    assert swept == [str(lineage_db)]
    assert str(legacy_db) not in swept
    assert fake_bus.connections == [str(lineage_db)]
    assert [c.closed for c in fake_bus.conns] == [True]

    # Only an explicit db_path override may sweep the legacy root.
    swept.clear()
    fake_bus.connections.clear()
    watchdog._sweep_once_from_disk(db_path=legacy_db)
    assert swept == [str(legacy_db)]
    assert fake_bus.connections == [str(legacy_db)]


def test_v25_watchdog_facade_idle_retention_pass_without_open_roots(tmp_path, monkeypatch):
    legacy_db = tmp_path / "swarm_bus.db"
    legacy_db.write_bytes(b"")
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    fake_bus = _FakeWatchdogBus(legacy_db, tmp_path / "unused.db", has_open=False)
    monkeypatch.setattr(watchdog, "_bus", lambda: fake_bus)
    monkeypatch.setattr(watchdog, "run_once", lambda conn, **kwargs: pytest.fail("no target DB -> no sweep"))

    assert watchdog._sweep_once_from_disk() is None
    assert fake_bus.connections == []
    # Idle pass still runs retention over the bus root directory (conn=None, exactly as before).
    assert [(conn, root) for conn, root in fake_bus.retention_calls] == [(None, tmp_path)]
