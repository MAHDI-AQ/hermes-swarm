"""OPS-06: the watchdog's own health has a consumer, and a closing-only partition is swept.

Two residuals from ``docs/v25/findings/ops.json`` (OPS-06, P1):

1. ``_watchdog/service.health()`` computed ``healthy``/``reason``/``degraded`` and nothing
   outside tests read it, so a wedged or dead daemon was invisible: a hung swarm looked like
   a hung product. ``/swarm status`` now renders the health verdict when the daemon that has
   already run is no longer healthy (and a watchdog that was never started stays silent).
2. Discovery only selects partitions that hold an **open** scope, so a DB whose only work is
   a two-phase close that crashed between ``scope_mark_closing`` and ``scope_close`` was never
   swept and needed an explicit close/reopen. The sweep now reopens those rows on boot, on
   every periodic tick, and inside every ``run_once`` pass - without ever touching steps,
   verdicts, evidence or artifacts, and never stealing a close that is genuinely in flight.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from _kit import load

init = load("__init__")
bus = load("bus")
commands = load("commands")
loop_driver = load("loop_driver")
tools = load("tools")
watchdog = load("watchdog")


class _Ctx:
    """Minimal PluginContext stand-in: registers handlers and fakes wakes/spawns."""

    def __init__(self, cwd: Path | None = None) -> None:
        self._cwd = str(cwd or "")
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.config: dict[str, str] = {"claims_enforce": "refuse"}
        self._seq = 0

    def session_cwd(self) -> str:
        return self._cwd

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def register_tool(self, *, name, toolset="", schema=None, handler=None, **_kw):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def inject_message(self, content, *, session_key="", **_kw):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self._seq += 1
        return json.dumps({"ok": True, "subagent_id": f"sa-ops06-{self._seq}"})


_SESSIONS = ("ops_pri", "ops_coord", "ops_worker")


@pytest.fixture()
def ops_env(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HERMES_SWARM_DB", raising=False)
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SWARM_BUS_DB", raising=False)

    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)

    loop_driver.reset_runtime_for_start()
    watchdog.reset_state_for_tests()
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    ctx = _Ctx(cwd=ws)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    for sess in _SESSIONS:
        init.mark_swarm_opt_in(sess)
    conn = bus.connect(db)
    try:
        yield {"db": db, "conn": conn, "ctx": ctx, "ws": ws, "tmp": tmp_path}
    finally:
        bus.set_limits(spawn_depth=0)
        watchdog.stop(timeout_s=1.0)
        watchdog.reset_state_for_tests()
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        tools.set_ctx(None)
        watchdog.set_plugin_ctx(None)
        init._PLUGIN_CTX = None  # noqa: SLF001
        bus.close_pooled(db)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _open_root(conn, scope_id: str, owner: str = "ops_pri") -> None:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        scope_id=scope_id,
        owner_session=owner,
        tier="B",
        vision_anchor=scope_id,
    )


def _writer_step(conn, scope_id: str, *, session: str, name: str) -> int:
    bus.roster_upsert(conn, scope_id, session, role_name=name, role_profile="coder", parent_session="ops_coord")
    step_id = bus.step_create(conn, scope_id, name=name, role_profile="coder", lane_key=name)
    bus.step_claim_cas(conn, scope_id, session, role_name=name, lane_key=name, step_id=step_id)
    bus.artifact_add(conn, scope_id, session, f"{name}.diff", type_value="delta", body="diff --git", step_id=step_id, attempt=1)
    bus.evidence_record(conn, scope_id, step_id, 1, session, "pytest -q", 0, git_tree_sha="")
    bus.step_submit(conn, scope_id, step_id, session, "done", summary=f"{name} implemented",
                    files_changed=[f"src/{name}.py"], git_tree_sha="")
    return step_id


def _judge_step(conn, scope_id: str, *, session: str = "ops_ver", name: str = "qa") -> int:
    bus.roster_upsert(conn, scope_id, session, role_name=name, role_profile="verifier", parent_session="ops_coord")
    step_id = bus.step_create(conn, scope_id, name=name, role_profile="verifier", lane_key=name)
    bus.step_claim_cas(conn, scope_id, session, role_name=name, lane_key=name, step_id=step_id)
    conn.execute("UPDATE steps SET status='done', ended_ts=? WHERE scope_id=? AND step_id=?", (time.time(), scope_id, step_id))
    conn.commit()
    return step_id


def _park_roster(conn, scope_id: str) -> None:
    conn.execute("UPDATE roster SET state='waiting' WHERE scope_id=?", (scope_id,))
    conn.commit()


def _state_of(conn, scope_id: str) -> str:
    row = conn.execute("SELECT state FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
    return str(row["state"] if row is not None else "")


def _strand_closing(conn, scope_id: str) -> None:
    """Leave the row exactly as a crash between phase 1 and phase 2 would: 'closing', no mark."""
    conn.execute("UPDATE scopes SET state='closing' WHERE scope_id=?", (scope_id,))
    conn.commit()
    bus._ACTIVE_CLOSING_MARKS.clear()


def _create_closing_partition(tmp_path: Path, base_db: str, scope_id: str) -> str:
    """A live partition DB whose only work is a scope stranded in 'closing'.

    The partition has no open scope, so ``discovery._sweep_once_from_disk`` never selects it.
    """
    part_dir = tmp_path / "partitions" / "ops_06"
    part_dir.mkdir(parents=True, exist_ok=True)
    part = str(part_dir / "swarm.db")
    pconn = bus.connect(part)
    try:
        bus.scope_open(
            pconn,
            root_swarm_id=scope_id,
            scope_id=scope_id,
            owner_session="ops_pri",
            tier="B",
            vision_anchor=scope_id,
        )
        _writer_step(pconn, scope_id, session="ops_worker", name="api")
        _judge_step(pconn, scope_id)
        step_row = pconn.execute("SELECT step_id FROM steps WHERE scope_id=? AND name='api'", (scope_id,)).fetchone()
        bus.verdict_record(pconn, scope_id, int(step_row["step_id"]), 1, "ops_ver", "PASS", "api verified independently")
        _strand_closing(pconn, scope_id)
    finally:
        bus.close_pooled(part)
    bus.lineage_register(
        "ops_pri",
        "ops_pri",
        scope_id,
        scope_id,
        state="open",
        db_path=part,
        base_db_path=base_db,
    )
    return part


def _read_partition_state(part: str, scope_id: str) -> str:
    conn = bus.connect(part, pooled=False)
    try:
        return _state_of(conn, scope_id)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1. health() has a real consumer: /swarm status
# ---------------------------------------------------------------------------
def test_ops06_status_surfaces_a_wedged_watchdog(ops_env):
    """A daemon that ran and then stalled is named in /swarm status, not silently swallowed."""
    conn = ops_env["conn"]
    _open_root(conn, "sw-ops06-health")

    # A watchdog that has never run must stay silent (no swarm yet / fresh gateway).
    watchdog.reset_state_for_tests()
    quiet = commands._render_digest({"goal": "ship it", "scope_id": "sw-ops06-health"})
    assert "Watchdog" not in quiet, quiet

    # It ran, then the loop died: health() is unhealthy and status must say so.
    with watchdog._STATE_LOCK:
        watchdog._STATS["iterations"] = 7
        watchdog._STATS["sweeps"] = 6
    health = watchdog.health()
    assert health["healthy"] is False and health["reason"] == "thread_dead", health
    consumed = commands._watchdog_health()
    assert consumed is not None and consumed["healthy"] is False, consumed
    assert consumed["reason"] == health["reason"]

    digest = commands._render_digest({"goal": "ship it", "scope_id": "sw-ops06-health"})
    assert "Watchdog" in digest and "stopped" in digest, digest
    assert "Needs you" in digest and "Next" in digest, digest

    detail = commands._render_detail({"scope_id": "sw-ops06-health"})
    assert "Watchdog:" in detail and "degraded (thread_dead)" in detail, detail

    # A wedged (but alive) loop renders its own phrasing; a healthy one stays quiet.
    stalled = {"healthy": False, "reason": "sweep_stalled", "iterations": 7, "thread_alive": True, "sweep_age_s": 300.0}
    assert "no sweep for 300s" in commands._watchdog_health_line(stalled)
    assert commands._watchdog_health_line({"healthy": True, "reason": "", "iterations": 7}) == ""


# ---------------------------------------------------------------------------
# 2. every sweep pass reopens a stranded close, touching nothing else
# ---------------------------------------------------------------------------
def test_ops06_run_once_recovers_stuck_closing_without_touching_steps(ops_env):
    conn = ops_env["conn"]
    root = "sw-ops06-sweep"
    _open_root(conn, root)
    step_id = _writer_step(conn, root, session="ops_worker", name="api")
    _judge_step(conn, root)
    bus.verdict_record(conn, root, step_id, 1, "ops_ver", "PASS", "api verified independently")
    _park_roster(conn, root)
    _strand_closing(conn, root)

    steps_before = conn.execute("SELECT COUNT(*) AS n FROM steps WHERE scope_id=?", (root,)).fetchone()["n"]
    verdicts_before = conn.execute("SELECT COUNT(*) AS n FROM artifacts WHERE scope_id=? AND type='verdict'", (root,)).fetchone()["n"]

    acts = watchdog.run_once(conn, now=time.time(), runtime_snapshot={}, live_activity={})
    assert _state_of(conn, root) == "open", acts
    assert watchdog.get_status()["closing_recovered"] >= 1
    assert conn.execute("SELECT COUNT(*) AS n FROM steps WHERE scope_id=?", (root,)).fetchone()["n"] == steps_before
    assert str(conn.execute("SELECT status FROM steps WHERE scope_id=? AND step_id=?", (root, step_id)).fetchone()["status"]) == "done"
    assert conn.execute("SELECT COUNT(*) AS n FROM artifacts WHERE scope_id=? AND type='verdict'", (root,)).fetchone()["n"] == verdicts_before
    # Recovery restores state only: the gate still evaluates from scratch.
    assert bus.scope_verification_summary(conn, root)["has_judge_pass"] is True
    assert bus.scope_qa_gate(conn, root)["ok"] is True


def test_ops06_run_once_never_steals_an_inflight_close(ops_env):
    """A close running in this process owns the row: the new caller must not reopen it."""
    conn = ops_env["conn"]
    root = "sw-ops06-inflight"
    _open_root(conn, root)
    _park_roster(conn, root)
    _strand_closing(conn, root)
    bus._set_closing_mark(conn, root, True)
    try:
        watchdog.run_once(conn, now=time.time(), runtime_snapshot={}, live_activity={})
        assert _state_of(conn, root) == "closing"
    finally:
        bus._set_closing_mark(conn, root, False)
    watchdog.run_once(conn, now=time.time(), runtime_snapshot={}, live_activity={})
    assert _state_of(conn, root) == "open"


# ---------------------------------------------------------------------------
# 3. a closing-only partition: discovery skips it, the new pass recovers it
# ---------------------------------------------------------------------------
def test_ops06_closing_only_partition_is_swept_without_a_user_call(ops_env):
    tmp_path = ops_env["tmp"]
    base_db = ops_env["db"]
    root = "sw-ops06-partition"
    part = _create_closing_partition(tmp_path, base_db, root)
    assert _read_partition_state(part, root) == "closing"

    # The documented gap: open-scope discovery never selects a DB with only closing rows.
    assert watchdog._sweep_once_from_disk() is None
    assert _read_partition_state(part, root) == "closing"

    out = watchdog.reconcile_stuck_closing_partitions()
    assert out["recovered"] == [root], out
    assert any(str(p) == part for p in out["partitions"]), out
    assert _read_partition_state(part, root) == "open"

    # The recovered partition now sweeps like any other open partition (verdicts intact).
    pconn = bus.connect(part, pooled=False)
    try:
        assert bus.scope_verification_summary(pconn, root)["has_judge_pass"] is True
        assert bus.scope_qa_gate(pconn, root)["ok"] is True
    finally:
        pconn.close()
    assert watchdog.get_status()["closing_recovered"] >= 1


# ---------------------------------------------------------------------------
# 4. the daemon itself sweeps it on boot (no caller, no poll wait needed)
# ---------------------------------------------------------------------------
def test_ops06_watchdog_loop_sweeps_closing_partition_at_boot(ops_env):
    tmp_path = ops_env["tmp"]
    base_db = ops_env["db"]
    root = "sw-ops06-boot"
    part = _create_closing_partition(tmp_path, base_db, root)
    assert _read_partition_state(part, root) == "closing"

    assert watchdog.start(ops_env["ctx"], poll_s=0.05) is True
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if _read_partition_state(part, root) == "open":
                break
            time.sleep(0.05)
        assert _read_partition_state(part, root) == "open", "the boot sweep never reopened the partition"
        # The daemon is still healthy after doing that work.
        assert watchdog.get_status()["consecutive_errors"] == 0, watchdog.get_status()
    finally:
        watchdog.stop(timeout_s=2.0)
