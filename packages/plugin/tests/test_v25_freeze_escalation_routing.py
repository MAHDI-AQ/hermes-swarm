"""v25 freeze escalation routing — a root-scope P5 freeze must land on the coordinator.

P5 runs ``@coordinator`` and its workers in the *root* scope, which has no
``parent_scope_id``. ``step_retry_or_freeze`` used to fall through to
``audience='primary'`` for every root freeze, so the coordinator could not resolve a
level-3 ask and the tool answered ``internal error: escalation #N cannot be resolved``
while the Primary (asleep) was the only allowed resolver.

Pinned here:

* root freeze from a worker with a live coordinator  -> audience/holder ``coordinator``
  (rank 2) and the coordinator resolves it cleanly.
* root freeze of the coordinator's own step          -> ``primary`` (owner-held).
* root freeze with no lead/coordinator at all        -> ``primary`` (leaderless scope).
* authority mismatch                                 -> typed ``insufficient_authority``
  JSON with ``required_audience``, never ``internal error``.
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest
from _kit import load

bus = load("bus")
tools = load("tools")
board_state = load("board_state")
init = load("__init__")
loop_driver = load("loop_driver")

PRIMARY = "prim_freeze"
COORD = "coord_freeze"
WORKER = "wkr_freeze"

ROOT = "sw_freeze"


class _FakeCtx:
    """Minimal host context: records injected wake text instead of driving a real agent."""

    def __init__(self, config: dict | None = None):
        self.config = config or {}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []

    def register_tool(self, *, name, toolset, schema, handler):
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

    def inject_message(self, content, *, session_key=""):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        return json.dumps({"ok": True})


@pytest.fixture
def freeze_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx({"claims_enforce": "refuse", "max_members": 8})
    init.register(ctx)
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx
    conn = bus.connect(db, pooled=False)
    global ROOT
    ROOT = f"sw_freeze_{uuid.uuid4().hex[:8]}"
    try:
        yield SimpleNamespace(home=tmp_path, db=db, conn=conn, ctx=ctx, root=ROOT)
    finally:
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        tools.set_ctx(None)
        init._PLUGIN_CTX = None
        bus.close_pooled(db)


def _msg(conn, msg_id: int) -> dict:
    row = conn.execute("SELECT * FROM messages WHERE id=?", (int(msg_id),)).fetchone()
    return dict(row) if row is not None else {}


def _board(env) -> dict:
    return board_state.state_payload(env.conn, env.root, viewer=PRIMARY, scope_id="all")


def _step_esc(conn, scope_id: str, step_id: int) -> dict:
    row = conn.execute(
        "SELECT escalation_json FROM steps WHERE scope_id=? AND step_id=?",
        (scope_id, int(step_id)),
    ).fetchone()
    if row is None or not row["escalation_json"]:
        return {}
    return json.loads(row["escalation_json"])


def _root_scope(env, *, with_coord: bool = True) -> int:
    """Root scope shaped like P5: Primary owns it, coordinator + worker live inside it."""
    conn = env.conn
    bus.scope_open(conn, root_swarm_id=env.root, owner_session=PRIMARY, tier="C", vision_anchor="Ship", scope_id=env.root)
    if with_coord:
        bus.roster_upsert(conn, env.root, COORD, role_name="coordinator", role_profile="coordinator", parent_session=PRIMARY)
    bus.roster_upsert(conn, env.root, WORKER, role_name="storage", role_profile="coder", parent_session=COORD)
    return 0


def _frozen_step(env, *, claim_by: str = WORKER, role_name: str = "storage") -> int:
    conn = env.conn
    step_id = bus.step_create(conn, env.root, name=f"{role_name}-work", role_profile="coder", max_attempts=1)
    bus.step_claim_cas(conn, env.root, claim_by, role_name=role_name, step_id=step_id)
    return int(step_id)


# ---------------------------------------------------------------------------
# 1. Root-scope worker freeze -> live coordinator (the P5 fix)
# ---------------------------------------------------------------------------
def test_root_scope_worker_freeze_routes_to_the_live_coordinator(freeze_env):
    env = freeze_env
    _root_scope(env, with_coord=True)
    step_id = _frozen_step(env)

    res = bus.step_retry_or_freeze(env.conn, env.root, step_id, "ImportError on the retry")
    assert res["action"] == "freeze" and res["escalated"] is True, res
    assert (res["holder"], res["audience"], res["level"]) == (COORD, "coordinator", 2), res
    stored = _msg(env.conn, res["message_id"])
    assert (stored["to_session"], stored["audience"]) == (COORD, "coordinator"), stored
    esc = _step_esc(env.conn, env.root, step_id)
    assert (esc["holder"], esc["audience"], esc["level"]) == (COORD, "coordinator", 2), esc
    assert esc["frozen"] is True and esc["state"] == "open"

    board = _board(env)["awaiting"]
    assert board["needs_you"] is False, board
    assert board["human_escalations"] == [], board
    internal = board["internal_escalations"]
    assert internal and internal[0]["waiting_on"] == "coordinator" and internal[0]["level"] == 2, internal

    # The level-2 rung answers without waking the Primary.
    env.ctx.injected.clear()
    resolved = json.loads(
        tools.hive_escalate(
            {"action": "resolve", "scope_id": env.root, "step_id": step_id, "answer": "pin the import"},
            session_id=COORD,
        )
    )
    assert resolved["ok"] is True, resolved
    assert resolved["result"]["state"] == "resolved", resolved
    row = env.conn.execute(
        "SELECT status FROM steps WHERE scope_id=? AND step_id=?", (env.root, step_id)
    ).fetchone()
    assert row["status"] == "active", dict(row)
    assert _step_esc(env.conn, env.root, step_id)["state"] == "resolved"
    assert _board(env)["awaiting"]["internal_escalations"] == []
    assert PRIMARY not in {str(k) for k, _ in env.ctx.injected}


def test_root_scope_coordinator_resolves_the_freeze_message_directly(freeze_env):
    env = freeze_env
    _root_scope(env, with_coord=True)
    step_id = _frozen_step(env)
    res = bus.step_retry_or_freeze(env.conn, env.root, step_id, "flake")

    resolved = json.loads(
        tools.hive_escalate(
            {"action": "resolve", "scope_id": env.root, "message_id": res["message_id"], "answer": "carry on"},
            session_id=COORD,
        )
    )
    assert resolved["ok"] is True, resolved
    stored = _msg(env.conn, res["message_id"])
    assert stored["resolved_by"] == COORD and stored["resolved_ts"] is not None, stored


# ---------------------------------------------------------------------------
# 2. Coordinator's own step frozen -> Primary (one rung up, still internal)
# ---------------------------------------------------------------------------
def test_root_scope_coordinator_freeze_routes_to_the_primary(freeze_env):
    env = freeze_env
    _root_scope(env, with_coord=True)
    step_id = _frozen_step(env, claim_by=COORD, role_name="coordinator")

    res = bus.step_retry_or_freeze(env.conn, env.root, step_id, "coordinator lane failed")
    assert (res["holder"], res["audience"], res["level"]) == (PRIMARY, "primary", 3), res
    stored = _msg(env.conn, res["message_id"])
    assert (stored["to_session"], stored["audience"]) == (PRIMARY, "primary"), stored

    board = _board(env)["awaiting"]
    assert board["needs_you"] is False, board
    assert board["internal_escalations"][0]["waiting_on"] == "primary", board

    resolved = json.loads(
        tools.hive_escalate(
            {"action": "resolve", "scope_id": env.root, "step_id": step_id, "answer": "re-run the lane"},
            session_id=PRIMARY,
        )
    )
    assert resolved["ok"] is True, resolved


# ---------------------------------------------------------------------------
# 3. No coordinator at all -> Primary (leaderless flat scope, unchanged)
# ---------------------------------------------------------------------------
def test_root_scope_freeze_without_a_coordinator_stays_on_the_primary(freeze_env):
    env = freeze_env
    _root_scope(env, with_coord=False)
    step_id = _frozen_step(env)

    res = bus.step_retry_or_freeze(env.conn, env.root, step_id, "no coordinator lane")
    assert (res["holder"], res["audience"], res["level"]) == (PRIMARY, "primary", 3), res
    stored = _msg(env.conn, res["message_id"])
    assert (stored["to_session"], stored["audience"]) == (PRIMARY, "primary"), stored
    assert _board(env)["awaiting"]["internal_escalations"][0]["level"] == 3


# ---------------------------------------------------------------------------
# 4. Authority mismatch is a typed JSON error, never "internal error"
# ---------------------------------------------------------------------------
def test_worker_step_resolve_of_a_primary_held_freeze_is_typed(freeze_env):
    env = freeze_env
    _root_scope(env, with_coord=False)
    step_id = _frozen_step(env)
    bus.step_retry_or_freeze(env.conn, env.root, step_id, "flat freeze")

    out = json.loads(
        tools.hive_escalate(
            {"action": "resolve", "scope_id": env.root, "step_id": step_id, "answer": "mine now"},
            session_id=WORKER,
        )
    )
    assert out["ok"] is False, out
    assert out["error_code"] == "insufficient_authority", out
    assert out["code"] == "insufficient_authority", out
    assert out["required_audience"] == "primary", out
    assert out["required_level"] == 3, out
    assert out["retryable"] is False, out
    assert "internal error" not in out["error"].lower(), out
    assert _step_esc(env.conn, env.root, step_id)["state"] == "open"


def test_worker_message_resolve_of_a_coordinator_held_freeze_is_typed(freeze_env):
    env = freeze_env
    _root_scope(env, with_coord=True)
    step_id = _frozen_step(env)
    res = bus.step_retry_or_freeze(env.conn, env.root, step_id, "coordinator freeze")

    # hive_post(resolves=...) is the path that used to answer `internal error: escalation #N ...`.
    out = json.loads(
        tools.hive_post(
            {"scope_id": env.root, "resolves": int(res["message_id"]), "message": "worker tries to answer"},
            session_id=WORKER,
        )
    )
    assert out["ok"] is False, out
    assert out["error_code"] == "insufficient_authority", out
    assert out["required_audience"] == "coordinator", out
    assert out["required_level"] == 2, out
    assert out["message_id"] == int(res["message_id"]), out
    assert "internal error" not in out["error"].lower(), out
    assert _msg(env.conn, res["message_id"])["resolved_ts"] is None

    # A worker cannot answer a human-rung ask either, and that is typed too.
    human = json.loads(
        tools.hive_post(
            {"scope_id": env.root, "to": "human", "kind": "need_decision", "message": "Ship it?"},
            session_id=PRIMARY,
        )
    )
    assert human["ok"] is True, human
    blocked = json.loads(
        tools.hive_post(
            {"scope_id": env.root, "resolves": int(human["message_id"]), "message": "approved"},
            session_id=WORKER,
        )
    )
    assert blocked["ok"] is False and blocked["required_audience"] == "human", blocked
    assert blocked["required_level"] == 4, blocked
    assert "internal error" not in blocked["error"].lower(), blocked


def test_permission_error_remains_a_permission_error_at_the_bus_layer(freeze_env):
    """Bus callers keep a ``PermissionError`` (now typed); the JSON error is a tool-layer contract."""
    env = freeze_env
    _root_scope(env, with_coord=False)
    step_id = _frozen_step(env)
    bus.step_retry_or_freeze(env.conn, env.root, step_id, "flat freeze")

    with pytest.raises(PermissionError) as excinfo:
        bus.escalation_resolve(env.conn, env.root, step_id, WORKER, "nope")
    err = excinfo.value
    assert getattr(err, "code", "") == "insufficient_authority"
    assert err.required_audience == "primary"
