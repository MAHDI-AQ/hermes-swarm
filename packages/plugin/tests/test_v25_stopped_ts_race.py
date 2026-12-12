"""v25 stopped_ts ordering race: a live waiting/active member carries no ``stopped_ts``.

The macOS CI failure of ``test_v14_end_to_end_vision_primary_qa_gate_restart_reopen_and_cancel``
observed the coordinator as ``state='waiting'`` *with* a ``stopped_ts`` timestamp right after
``hive_post`` reopened the scope and woke it. Two writers can produce that shape:

1. ``roster_park`` treated a clean turn end (``waiting``/``idle``/``sleeping``) as a *stop* and
   stamped ``stopped_ts``. On a slow runner the previous turn's park (or the stop hook running
   on a worker thread) lands *after* the reopen+wake, so the freshly-woken member is re-parked
   carrying a timestamp.
2. The watchdog S1 pass reads roster rows before it opens its recovery transaction. A reopen+
   wake that commits in that window was then overwritten by the stale decision (``state
   IN ('active','spawning')`` still matched the woken row), resurrecting ``stopped_ts``.

Both orderings are reproduced deterministically below (snapshot -> wake -> late write), so the
regression is ordering-only and never depends on scheduler timing. Semantics kept intact: a
retired/crashed/dormant member and a *genuinely* orphaned one still record ``stopped_ts``.
"""

from __future__ import annotations

import json
import time

import pytest

from _kit import load

bus = load("bus")
event_hub = load("event_hub")
init = load("__init__")
loop_driver = load("loop_driver")
tools = load("tools")
watchdog = load("watchdog")


class _Ctx:
    """Minimal PluginContext stand-in for the watchdog pass (bounded nudges, no real wakes)."""

    def __init__(self) -> None:
        self.config: dict[str, str] = {"claims_enforce": "refuse", "max_members": 10}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[tuple[str, dict]] = []
        self.unload_callbacks: list[object] = []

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

    def on_unload(self, fn):
        self.unload_callbacks.append(fn)

    def get_config(self, key, default=None):
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return ""

    def inject_message(self, content, *, session_key=""):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self.dispatched.append((name, dict(args or {})))
        return json.dumps({"ok": True, "subagent_id": f"sa_v25_ts_{len(self.dispatched)}"})


@pytest.fixture()
def ts_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)
    watchdog.reset_state_for_tests()
    loop_driver.reset_runtime_for_start()
    ctx = _Ctx()
    init.register(ctx)
    tools.set_ctx(ctx)
    conn = bus.connect(db)
    try:
        yield tmp_path, db, conn, ctx
    finally:
        watchdog.reset_state_for_tests()
        tools.set_ctx(None)
        init._PLUGIN_CTX = None  # noqa: SLF001
        bus.close_pooled(db)
        event_hub.EVENT_HUB.shutdown()
        loop_driver.shutdown_runtime()


def _open_scope(conn, scope_id: str, owner: str, *, created_ts: float | None = None) -> None:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        tier="B",
        vision_anchor="stopped-ts",
        scope_id=scope_id,
    )
    if created_ts is not None:
        conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (created_ts, scope_id))
        conn.commit()


def _coordinator(conn, scope_id: str, coord_sid: str, owner: str) -> int:
    bus.roster_upsert(
        conn,
        scope_id,
        coord_sid,
        role_name="coordinator",
        role_profile="coordinator",
        parent_session=owner,
    )
    step_id = bus.step_create(conn, scope_id, name="coordinator", role_profile="coordinator")
    bus.step_claim_cas(conn, scope_id, coord_sid, role_name="coordinator", step_id=step_id)
    return step_id


def test_v25_live_park_after_wake_never_stamps_stopped_ts(ts_env):
    """A turn-end park that lands after a wake must leave a live member unstamped."""
    _, _, conn, _ = ts_env
    sid, owner, coord = "sw-v25-ts1", "prim_ts1", "coord_ts1"
    _open_scope(conn, sid, owner)
    _coordinator(conn, sid, coord, owner)

    # Clean turn end: waiting is a turn boundary, not a stop.
    parked = bus.roster_park(conn, sid, coord, next_state="waiting")
    assert parked["parked"] is True
    row = bus.member_row(conn, sid, coord)
    assert row["state"] == "waiting"
    assert row["stopped_ts"] is None, "a live parked teammate must not carry stopped_ts"
    assert row["last_turn_end_ts"] is not None, "the turn-end stamp belongs in last_turn_end_ts"

    # Reopen/wake path (hive_post auto-reopen -> roster_try_wake) makes it live again.
    claimed = bus.roster_try_wake(conn, sid, coord, expected_states=("waiting",), target_state="active")
    assert claimed is not None and claimed["state"] == "active" and claimed["stopped_ts"] is None

    # macOS ordering: the previous turn's park (stop hook on a worker thread) lands *after*
    # the wake. It may park the row, but it must not resurrect a stopped timestamp.
    bus.roster_park(conn, sid, coord, next_state="waiting")
    row = bus.member_row(conn, sid, coord)
    assert row["state"] in ("waiting", "active") and row["stopped_ts"] is None

    # Semantics unchanged for a real stop: a crashed park still records when it stopped.
    bus.roster_park(conn, sid, coord, next_state="error")
    row = bus.member_row(conn, sid, coord)
    assert row["state"] == "error" and row["stopped_ts"] is not None


def test_v25_stale_sweep_decision_cannot_resurrect_stopped_ts_after_a_wake(ts_env, monkeypatch):
    """Sweep snapshot -> reopen+wake -> stale recovery: the live member must survive."""
    _, _, conn, ctx = ts_env
    t_now = time.time()
    sid, owner = "sw-v25-ts2", "prim_ts2"
    _open_scope(conn, sid, owner, created_ts=t_now - 200)
    bus.roster_upsert(conn, sid, "coord_ts2", role_name="coordinator", role_profile="coordinator", parent_session=owner)
    bus.roster_park(conn, sid, "coord_ts2", next_state="waiting")
    step_id = bus.step_create(conn, sid, name="scout", role_profile="researcher", work_packet={"objective": "Scan"})
    bus.roster_upsert(conn, sid, "dead_ts2", role_name="scout", role_profile="researcher", parent_session="coord_ts2")
    bus.step_claim_cas(conn, sid, "dead_ts2", role_name="scout", step_id=step_id)
    conn.execute(
        "UPDATE roster SET owner_pid=999998, started_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session='dead_ts2'",
        (t_now - 100, t_now - 100, sid),
    )
    conn.commit()
    monkeypatch.setattr(loop_driver, "spawn_step", lambda *_a, **_kw: {"ok": True, "launched": True})

    # Deterministic reproduction of the CI ordering: the pass reads its roster snapshot, and the
    # reopen+wake commits immediately after that read but before the recovery transaction.
    real_roster_list = bus.roster_list
    injected: dict[str, bool] = {"done": False}

    def _roster_list_with_late_wake(conn_arg, scope_id):
        rows = real_roster_list(conn_arg, scope_id)
        if scope_id == sid and not injected["done"]:
            injected["done"] = True
            assert bus.roster_park(conn_arg, sid, "dead_ts2", next_state="waiting")["parked"] is True
            claimed = bus.roster_try_wake(conn_arg, sid, "dead_ts2", expected_states=("waiting",), target_state="active")
            assert claimed is not None and claimed["state"] == "active" and claimed["stopped_ts"] is None
        return rows

    monkeypatch.setattr(bus, "roster_list", _roster_list_with_late_wake)
    watchdog.run_once(conn, ctx=ctx, now=t_now, runtime_snapshot={}, live_activity={})
    monkeypatch.undo()

    assert injected["done"] is True, "the sweep must have taken its snapshot before the late wake"
    row = bus.member_row(conn, sid, "dead_ts2")
    assert row["state"] == "active", "a late stale decision must not re-park a woken member"
    assert row["stopped_ts"] is None, "a live member must not receive a resurrected stopped_ts"
    assert int(row["orphaned"] or 0) == 0

    # The same decision, fenced on the old heartbeat, is a no-op by construction.
    applied = bus.roster_apply_stale_recovery(
        conn,
        sid,
        "dead_ts2",
        observed_last_seen_ts=t_now - 100,
        from_states=("active", "spawning"),
        target_state="waiting",
        pending_wake=0,
        stamp_stopped=True,
        now=t_now,
    )
    assert applied is False
    row = bus.member_row(conn, sid, "dead_ts2")
    assert row["state"] == "active" and row["stopped_ts"] is None


def test_v25_watchdog_still_recovers_a_genuinely_dead_member(ts_env):
    """Positive control: the fence must not disable orphan recovery (stopped_ts retained)."""
    _, _, conn, ctx = ts_env
    t_now = time.time()
    sid, owner = "sw-v25-ts3", "prim_ts3"
    _open_scope(conn, sid, owner, created_ts=t_now - 200)
    bus.roster_upsert(conn, sid, "coord_ts3", role_name="coordinator", role_profile="coordinator", parent_session=owner)
    bus.roster_park(conn, sid, "coord_ts3", next_state="waiting")
    step_id = bus.step_create(conn, sid, name="scout", role_profile="researcher", work_packet={"objective": "Scan"})
    bus.roster_upsert(conn, sid, "dead_ts3", role_name="scout", role_profile="researcher", parent_session="coord_ts3")
    bus.step_claim_cas(conn, sid, "dead_ts3", role_name="scout", step_id=step_id)
    conn.execute(
        "UPDATE roster SET owner_pid=999998, started_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session='dead_ts3'",
        (t_now - 100, t_now - 100, sid),
    )
    conn.commit()
    assert bus.member_row(conn, sid, "dead_ts3")["stopped_ts"] is None

    acts = watchdog.run_once(conn, ctx=ctx, now=t_now, runtime_snapshot={}, live_activity={})
    assert any(a.get("rule") == "zombie_active_member" and a.get("zombie_session") == "dead_ts3" for a in acts)
    row = bus.member_row(conn, sid, "dead_ts3")
    assert row["state"] == "waiting"
    assert row["stopped_ts"] is not None, "an orphaned member keeps the timestamp of its stop"


def test_v25_reopen_clears_stale_stopped_ts_and_watchdog_keeps_it_clear(ts_env):
    """Close -> reopen -> restart reconcile -> watchdogsweep: a live coordinator stays unstamped."""
    _, _, conn, ctx = ts_env
    sid, owner, coord = "sw-v25-ts4", "prim_ts4", "coord_ts4"
    _open_scope(conn, sid, owner)
    _coordinator(conn, sid, coord, owner)

    # Closing parks every member as dormant *with* a stop timestamp.
    closed = bus.scope_close(conn, sid, closed_by=owner, force=True)
    assert closed["ok"] is True and closed["closed"] is True
    row = bus.member_row(conn, sid, coord)
    assert row["state"] == "dormant" and row["stopped_ts"] is not None

    # Reopen (hive_post pushback path) clears the stale stamp on the live coordinator.
    reopened = bus.scope_reopen(conn, sid, reopened_by=owner, reason="Add viewport checks")
    assert reopened["ok"] is True and reopened["reopened"] is True
    row = bus.member_row(conn, sid, coord)
    assert row["state"] == "waiting" and row["stopped_ts"] is None

    # Gateway restart reconciliation must not invent a stop for a live, just-touched row.
    bus.reconcile_stale_active_on_boot(conn, time.time())
    row = bus.member_row(conn, sid, coord)
    assert row["stopped_ts"] is None and int(row["orphaned"] or 0) == 0

    # A sweep immediately after the reopen sees a fresh heartbeat: nothing to recover.
    watchdog.run_once(conn, ctx=ctx, now=None, runtime_snapshot={}, live_activity={})
    row = bus.member_row(conn, sid, coord)
    assert row["state"] in ("waiting", "active") and row["stopped_ts"] is None

    # Retired semantics remain: an explicit retire stamps the stop.
    assert bus.roster_retire(conn, sid, coord, fail_waiting=False) is True
    row = bus.member_row(conn, sid, coord)
    assert row["state"] == "retired" and row["stopped_ts"] is not None


def test_v25_rollback_after_reopen_wake_never_stamps_a_live_member(ts_env):
    """Reopen -> wake -> late worker rollback ("no live parent") must leave stopped_ts NULL.

    ``hive_post`` reopens the scope and dispatches the coordinator wake onto the plugin
    executor; that worker can decide it cannot start a turn *after* the reopen committed and
    call ``roster_rollback_wake(next_state='waiting')``. Stamping the stop there produced the
    Linux CI shape ``state='waiting'`` with ``stopped_ts`` set on a live, just-woken member.
    """
    _, _, conn, _ = ts_env
    sid, owner, coord = "sw-v25-ts5", "prim_ts5", "coord_ts5"
    _open_scope(conn, sid, owner)
    _coordinator(conn, sid, coord, owner)

    # Close parks the member dormant *with* a stop stamp; reopen clears it.
    assert bus.scope_close(conn, sid, closed_by=owner, force=True)["closed"] is True
    assert bus.member_row(conn, sid, coord)["stopped_ts"] is not None
    assert bus.scope_reopen(conn, sid, reopened_by=owner, reason="Pushback")["reopened"] is True
    claimed = bus.roster_try_wake(conn, sid, coord, expected_states=("waiting",), target_state="active")
    assert claimed is not None and int(claimed["wake_count"] or 0) == 1 and claimed["stopped_ts"] is None

    # The dispatched worker could not start a turn and rolled the member back to waiting.
    rolled = bus.roster_rollback_wake(conn, sid, coord, next_state="waiting", summary="no live parent on wake")
    assert rolled is not None and rolled["state"] == "waiting"
    assert rolled["stopped_ts"] is None, "a deferred wake is not a stop"
    assert int(rolled["wake_count"] or 0) == 0

    # Same shape via a second ordering: the late rollback lands after a clean park.
    bus.roster_park(conn, sid, coord, next_state="waiting")
    bus.roster_rollback_wake(conn, sid, coord, next_state="waiting", summary="queued wake cancelled")
    row = bus.member_row(conn, sid, coord)
    assert row["state"] == "waiting" and row["stopped_ts"] is None

    # Positive control: a hard-failure rollback is a real stop and stamps the timestamp.
    err = bus.roster_rollback_wake(conn, sid, coord, next_state="error", summary="persistent runner unavailable")
    assert err is not None and err["state"] == "error" and err["stopped_ts"] is not None

    # Resuming the live member clears the stale stop again.
    bus.roster_park(conn, sid, coord, next_state="waiting")
    row = bus.member_row(conn, sid, coord)
    assert row["state"] == "waiting" and row["stopped_ts"] is None

