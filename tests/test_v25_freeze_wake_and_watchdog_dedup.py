"""v25 freeze wake routing + watchdog freeze-notify de-dup.

Two regressions locked here, both fallout from the ranking fix in
``_bus.steps.step_retry_or_freeze``:

1. **Root-scope P5 freeze wake.** P5 runs ``@coordinator`` and its workers inside the
   *root* scope, which has no ``parent_scope_id``. ``outer_loop._escalate_freeze`` still
   addressed ``scope.owner_session`` with ``audience='primary'``, so the wake went to the
   (asleep) Primary even though the bus had already routed the ask to the live
   coordinator. The wake must follow the same route: coordinator/lead when one is present
   in the scope, Primary only when the frozen step *is* the coordinator's own work or no
   coordinator is left.

2. **Watchdog S1 freeze-notify de-dup.** ``sweep._run_scope`` compared the retry result
   against ``action == 'frozen'`` while ``step_retry_or_freeze`` returns ``'freeze'``. The
   comparison never matched, ``_mark_freeze_notified`` was never armed, and S5 re-nudged
   the same frozen escalation on every later pass. De-dup must arm on the real token.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from types import SimpleNamespace

import pytest
from _kit import load

bus = load("bus")
init = load("__init__")
tools = load("tools")
loop_driver = load("loop_driver")
watchdog = load("watchdog")

PRIMARY = "prim_wake"
COORD = "coord_wake"
LEAD = "lead_wake"
WORKER = "wkr_wake"


class _Ctx:
    """Minimal PluginContext stand-in: records deliveries instead of driving a real agent."""

    def __init__(self) -> None:
        self.config: dict = {"claims_enforce": "refuse", "max_members": 10}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[tuple[str, dict]] = []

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

    def register_delegation_provider(self, provider):
        pass

    def on_unload(self, fn):
        pass

    def get_config(self, key, default=None):
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return ""

    def inject_message(self, content, *, session_key=""):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self.dispatched.append((name, dict(args or {})))
        return json.dumps({"ok": True})


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)
    watchdog.reset_state_for_tests()
    loop_driver.reset_runtime_for_start()
    monkeypatch.setattr(loop_driver, "spawn_step", lambda *_a, **_kw: {"ok": True, "launched": True})
    ctx = _Ctx()
    init.register(ctx)
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx  # noqa: SLF001 - mirrors the host lifecycle
    conn = bus.connect(db, pooled=False)
    root = f"sw_wake_{uuid.uuid4().hex[:8]}"
    try:
        yield SimpleNamespace(conn=conn, ctx=ctx, root=root, db=db)
    finally:
        watchdog.reset_state_for_tests()
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        tools.set_ctx(None)
        init._PLUGIN_CTX = None  # noqa: SLF001
        bus.close_pooled(db)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _root_scope(env, *, coord: str = COORD, lead: str = "") -> str:
    """Root scope shaped like P5: Primary owns it, coordinator/lead live inside it."""
    bus.scope_open(
        env.conn,
        root_swarm_id=env.root,
        owner_session=PRIMARY,
        tier="C",
        vision_anchor="Ship the release",
        scope_id=env.root,
    )
    if lead:
        bus.roster_upsert(env.conn, env.root, lead, role_name="lead", role_profile="lead", parent_session=PRIMARY)
    if coord:
        bus.roster_upsert(env.conn, env.root, coord, role_name="coordinator", role_profile="coordinator", parent_session=PRIMARY)
    bus.roster_upsert(
        env.conn,
        env.root,
        WORKER,
        role_name="storage",
        role_profile="coder",
        parent_session=lead or coord or PRIMARY,
    )
    return env.root


def _failed_step(env, *, claim_by: str = WORKER, role_name: str = "storage", role_profile: str = "coder") -> int:
    conn = env.conn
    step_id = bus.step_create(
        conn,
        env.root,
        name=f"{role_name}-work",
        role_profile=role_profile,
        max_attempts=1,
        work_packet={"objective": "Ship the lane"},
    )
    bus.step_claim_cas(conn, env.root, claim_by, role_name=role_name, step_id=step_id)
    conn.execute(
        "UPDATE steps SET status='failed', attempt=1, ended_ts=? WHERE scope_id=? AND step_id=?",
        (time.time(), env.root, int(step_id)),
    )
    conn.commit()
    return int(step_id)


def _recorder(monkeypatch):
    calls: list[dict] = []

    def _fake(conn, root_swarm_id, scope_id, target_session, message, **kwargs):
        calls.append(
            {
                "root": root_swarm_id,
                "scope_id": scope_id,
                "target": target_session,
                "audience": kwargs.get("audience"),
                "message": message,
            }
        )
        return {"ok": True, "woke": False, "recorded": True}

    monkeypatch.setattr(loop_driver, "notify_owner_or_wake", _fake)
    return calls


def _escalation(conn, scope_id: str, step_id: int) -> dict:
    row = conn.execute(
        "SELECT escalation_json FROM steps WHERE scope_id=? AND step_id=?",
        (scope_id, int(step_id)),
    ).fetchone()
    if row is None or not row["escalation_json"]:
        return {}
    return json.loads(row["escalation_json"])


def _freeze_messages(conn, scope_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM messages WHERE scope_id=? AND kind='need_decision' "
        "AND LOWER(body) LIKE '%frozen%' ORDER BY id ASC",
        (scope_id,),
    ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# 1. Root P5: a worker freeze must wake the live coordinator, not the Primary
# ---------------------------------------------------------------------------
def test_root_p5_worker_freeze_wakes_the_live_coordinator(env, monkeypatch):
    _root_scope(env)
    step_id = _failed_step(env)
    calls = _recorder(monkeypatch)

    res = loop_driver.on_step_completed(env.ctx, env.conn, env.root, step_id)
    assert res["ok"] is True and res["action"] == "frozen_escalated", res
    assert res["retry"]["action"] == "freeze", res["retry"]

    # The bus ask and the outer-loop wake must agree on rank 2.
    esc = _escalation(env.conn, env.root, step_id)
    assert (esc["holder"], esc["audience"], esc["level"]) == (COORD, "coordinator", 2), esc
    msgs = _freeze_messages(env.conn, env.root)
    assert msgs and msgs[0]["to_session"] == COORD and msgs[0]["audience"] == "coordinator", msgs

    assert len(calls) == 1, calls
    assert calls[0]["target"] == COORD, calls
    assert calls[0]["audience"] == "coordinator", calls
    assert calls[0]["scope_id"] == env.root, calls
    assert PRIMARY not in {c["target"] for c in calls}, calls


def test_root_p5_lead_is_the_rank2_wake_target_when_no_coordinator(env, monkeypatch):
    _root_scope(env, coord="", lead=LEAD)
    step_id = _failed_step(env)
    calls = _recorder(monkeypatch)

    res = loop_driver.on_step_completed(env.ctx, env.conn, env.root, step_id)
    assert res["ok"] is True and res["action"] == "frozen_escalated", res

    esc = _escalation(env.conn, env.root, step_id)
    assert (esc["holder"], esc["audience"]) == (LEAD, "lead"), esc
    assert [c["target"] for c in calls] == [LEAD], calls
    assert calls[0]["audience"] == "lead", calls


# ---------------------------------------------------------------------------
# 2. Root P5: the coordinator's own step keeps the Primary (one rung up)
# ---------------------------------------------------------------------------
def test_root_p5_coordinator_own_freeze_keeps_the_primary(env, monkeypatch):
    _root_scope(env)
    step_id = _failed_step(env, claim_by=COORD, role_name="coordinator", role_profile="coordinator")
    calls = _recorder(monkeypatch)

    scope = bus.scope_get(env.conn, env.root)
    res = loop_driver._retry_or_freeze_coder(  # noqa: SLF001 - the freeze path under test
        env.ctx, env.conn, scope, step_id, "coordinator lane failed", failure_delta="crashed"
    )
    assert res["ok"] is True and res["action"] == "frozen_escalated", res

    esc = _escalation(env.conn, env.root, step_id)
    assert (esc["holder"], esc["audience"], esc["level"]) == (PRIMARY, "primary", 3), esc
    assert [c["target"] for c in calls] == [PRIMARY], calls
    assert calls[0]["audience"] == "primary", calls


# ---------------------------------------------------------------------------
# 3. Root scope with no coordinator at all: unchanged, the Primary keeps it
# ---------------------------------------------------------------------------
def test_root_p5_freeze_without_any_coordinator_stays_on_the_primary(env, monkeypatch):
    _root_scope(env, coord="")
    step_id = _failed_step(env)
    calls = _recorder(monkeypatch)

    res = loop_driver.on_step_completed(env.ctx, env.conn, env.root, step_id)
    assert res["ok"] is True and res["action"] == "frozen_escalated", res
    assert [c["target"] for c in calls] == [PRIMARY], calls
    assert calls[0]["audience"] == "primary", calls


# ---------------------------------------------------------------------------
# 4. Child scope: routing is untouched (scoped owner, coordinator audience)
# ---------------------------------------------------------------------------
def test_child_scope_freeze_wake_still_targets_its_owner(env, monkeypatch):
    _root_scope(env)
    child = f"{env.root}:child"
    bus.scope_open(
        env.conn,
        root_swarm_id=env.root,
        parent_scope_id=env.root,
        owner_session=COORD,
        tier="B",
        vision_anchor="Child lane",
        scope_id=child,
    )
    bus.roster_upsert(env.conn, child, "wkr_child", role_name="child-coder", role_profile="coder", parent_session=COORD)
    step_id = bus.step_create(
        env.conn, child, name="child-coder-work", role_profile="coder", max_attempts=1, work_packet={"objective": "Child"}
    )
    bus.step_claim_cas(env.conn, child, "wkr_child", role_name="child-coder", step_id=step_id)
    env.conn.execute(
        "UPDATE steps SET status='failed', attempt=1, ended_ts=? WHERE scope_id=? AND step_id=?",
        (time.time(), child, int(step_id)),
    )
    env.conn.commit()
    calls = _recorder(monkeypatch)

    res = loop_driver.on_step_completed(env.ctx, env.conn, child, step_id)
    assert res["ok"] is True and res["action"] == "frozen_escalated", res

    # Two hops: parent-scope coordinator ask, then the child's own owner wake - both
    # unchanged from before the root-P5 fix.
    assert [(c["scope_id"], c["target"], c["audience"]) for c in calls] == [
        (env.root, COORD, "coordinator"),
        (child, COORD, "coordinator"),
    ], calls
    assert PRIMARY not in {c["target"] for c in calls}, calls


# ---------------------------------------------------------------------------
# 5. Real notify path: the coordinator member is actually woken
# ---------------------------------------------------------------------------
def test_root_p5_freeze_actually_wakes_the_coordinator_member(env):
    _root_scope(env)
    step_id = _failed_step(env)

    res = loop_driver.on_step_completed(env.ctx, env.conn, env.root, step_id)
    assert res["ok"] is True and res["action"] == "frozen_escalated", res

    coord_row = bus.member_row(env.conn, env.root, COORD)
    assert str(coord_row["state"]) == "active", dict(coord_row)
    assert PRIMARY not in {key for key, _ in env.ctx.injected}, env.ctx.injected


# ---------------------------------------------------------------------------
# 6. Watchdog: S1 freeze arms the notify de-dup that S5 honors
# ---------------------------------------------------------------------------
def _watchdog_scope(env, *, now_ts: float) -> int:
    """Open scope with a silently-dead worker (pid alive, heartbeat stale) at max_attempts=1."""
    conn = env.conn
    bus.scope_open(
        conn,
        root_swarm_id=env.root,
        owner_session=PRIMARY,
        tier="B",
        vision_anchor="Freeze de-dup",
        scope_id=env.root,
    )
    conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (now_ts - 200.0, env.root))
    conn.commit()
    bus.roster_upsert(conn, env.root, COORD, role_name="coordinator", role_profile="coordinator", parent_session=PRIMARY)
    bus.roster_park(conn, env.root, COORD, next_state="waiting")
    step_id = bus.step_create(
        conn,
        env.root,
        name="storage-lane",
        role_profile="coder",
        max_attempts=1,
        work_packet={"objective": "Ship the lane"},
    )
    bus.roster_upsert(conn, env.root, WORKER, role_name="storage", role_profile="coder", parent_session=COORD)
    bus.step_claim_cas(conn, env.root, WORKER, role_name="storage", step_id=step_id)
    # Same PID (so not a restart orphan) but a stale heartbeat -> plain stale_active death,
    # which is the path that must freeze once and only notify once.
    conn.execute(
        "UPDATE roster SET owner_pid=?, started_ts=?, last_seen_ts=?, pending_wake=0 "
        "WHERE scope_id=? AND child_session=?",
        (os.getpid(), now_ts - 100.0, now_ts - 100.0, env.root, WORKER),
    )
    conn.commit()
    return int(step_id)


def test_watchdog_s1_freeze_arms_dedup_and_s5_never_renudges(env):
    now_ts = time.time()
    step_id = _watchdog_scope(env, now_ts=now_ts)

    acts = watchdog.run_once(env.conn, ctx=env.ctx, now=now_ts, runtime_snapshot={}, live_activity={})
    assert any(
        a.get("rule") == "zombie_active_member" and a.get("zombie_session") == WORKER for a in acts
    ), acts

    row = env.conn.execute(
        "SELECT status, escalation_json FROM steps WHERE scope_id=? AND step_id=?",
        (env.root, step_id),
    ).fetchone()
    assert row["status"] == "waiting", dict(row)
    esc = json.loads(row["escalation_json"] or "{}")
    assert esc.get("state") == "open" and esc.get("frozen") is True, esc

    # The fix: the retry result says "freeze", so the notify de-dup must be armed.
    # (``_is_freeze_notified`` reads this RAM key first on every later pass.)
    assert watchdog._is_freeze_notified(env.conn, env.root, step_id, 1) is True  # noqa: SLF001

    msgs_before = _freeze_messages(env.conn, env.root)
    assert len(msgs_before) == 1, msgs_before

    # The coordinator ends its turn without resolving: parked again, freeze message read.
    bus.roster_park(env.conn, env.root, COORD, next_state="waiting")
    bus.roster_advance_wake_seq(env.conn, env.root, COORD, 1)

    # Past the stale-escalation window S5 used to re-nudge the same frozen ask because the
    # S1 comparison never matched. With the de-dup armed it must stay silent.
    later = now_ts + 90.0
    acts2 = watchdog.run_once(env.conn, ctx=env.ctx, now=later, runtime_snapshot={}, live_activity={})
    re_nudged = [
        a
        for a in acts2
        if str(a.get("rule") or "").startswith("stale_non_human_escalation")
        and int(a.get("step_id") or 0) == step_id
    ]
    assert re_nudged == [], acts2
    assert len(_freeze_messages(env.conn, env.root)) == len(msgs_before)
    assert watchdog._is_freeze_notified(env.conn, env.root, step_id, 1) is True  # noqa: SLF001
