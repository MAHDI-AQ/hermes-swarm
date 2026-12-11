"""v25 authority-aware escalation routing — escalation levels, mentions and human-only needs_you.

The pyramid must self-resolve, so this file pins the routing matrix:

| level | rung                     | audience      | human? |
|-------|--------------------------|---------------|--------|
| 0     | self / peer              | (peer name)   | no     |
| 1     | worker → lead            | ``lead``      | no     |
| 2     | lead → coordinator       | ``coordinator`` | no   |
| 3     | coordinator → Primary    | ``primary``   | no     |
| 4     | Primary → human          | ``human``     | yes    |

Non-negotiables pinned here:

* ``@owner`` / ``@primary`` / ``@human`` and ``to=owner|primary|human`` from a worker or lead
  resolve to their lead, else coordinator — they never skip a live internal authority to reach
  the root Primary session. In a leaderless flat scope (Primary + workers, no lead/coordinator)
  the next authority *is* the root Primary: level 3, internal, ``needs_you=false``.
* A coordinator reaches the Primary (level 3, still internal). Only the Primary mints a level-4
  human need: ``audience=human``, ``needs_you=true`` and no session row (the human is this chat).
* ``hive_escalate(action='up')`` moves exactly one rung and refuses to skip.
* Internal escalations never set ``needs_you``; closed scopes are always false.
* ``@parent``, peer mentions, ``@all`` and ``@#channel`` keep working.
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

PRIMARY = "prim_route"
COORD = "coord_route"
LEAD = "lead_route"
WORKER = "wkr_route"
PEER = "peer_route"

ROOT = "sw_route"
MID = "sw_route:mid"
LEAF = "sw_route:mid:leaf"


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
def route_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx({"claims_enforce": "refuse", "max_members": 8})
    init.register(ctx)
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx
    conn = bus.connect(db, pooled=False)
    # Unique root per test: the wake de-duplicator keys notices on (root_swarm_id, ticket).
    global ROOT, MID, LEAF
    ROOT = f"sw_route_{uuid.uuid4().hex[:8]}"
    MID = f"{ROOT}:mid"
    LEAF = f"{ROOT}:mid:leaf"
    yield SimpleNamespace(home=tmp_path, db=db, conn=conn, ctx=ctx, root=ROOT, mid=MID, leaf=LEAF, step_id=0)
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None


def _tree(env) -> int:
    """Primary → coordinator → lead → worker/peer, with a claimed step for the worker."""
    conn = env.conn
    bus.scope_open(conn, root_swarm_id=ROOT, owner_session=PRIMARY, tier="C", vision_anchor="Route", scope_id=ROOT)
    bus.roster_upsert(conn, ROOT, COORD, role_name="coordinator", role_profile="coordinator", parent_session=PRIMARY)
    bus.scope_open(conn, root_swarm_id=ROOT, parent_scope_id=ROOT, owner_session=COORD, tier="B", vision_anchor="Mid", scope_id=MID)
    bus.roster_upsert(conn, MID, LEAD, role_name="lead", role_profile="lead", parent_session=COORD)
    bus.scope_open(conn, root_swarm_id=ROOT, parent_scope_id=MID, owner_session=LEAD, tier="A", vision_anchor="Leaf", scope_id=LEAF)
    bus.roster_upsert(conn, LEAF, WORKER, role_name="storage", role_profile="coder", parent_session=LEAD)
    bus.roster_upsert(conn, LEAF, PEER, role_name="web", role_profile="coder", parent_session=LEAD)
    step_id = bus.step_create(conn, LEAF, name="storage-work", role_profile="coder")
    bus.step_claim_cas(conn, LEAF, WORKER, role_name="storage", step_id=step_id)
    env.step_id = step_id
    return step_id


def _msg(conn, msg_id: int):
    row = conn.execute("SELECT * FROM messages WHERE id=?", (int(msg_id),)).fetchone()
    return dict(row) if row is not None else {}


def _injected_sessions(env) -> set[str]:
    return {str(k).strip() for k, _ in env.ctx.injected if str(k).strip()}


def _board(env, scope_id: str = "all") -> dict:
    return board_state.state_payload(env.conn, ROOT, viewer=PRIMARY, scope_id=scope_id)


# ---------------------------------------------------------------------------
# 1. Workers/leads never target or wake the root Primary (main chat)
# ---------------------------------------------------------------------------
def test_worker_and_lead_owner_aliases_never_reach_the_primary_chat(route_env):
    conn, ctx = route_env.conn, route_env.ctx
    _tree(route_env)

    for body, to in (("@owner look", None), ("@primary look", None), ("@human look", None),
                     (None, "owner"), (None, "primary"), (None, "human")):
        ctx.injected.clear()
        args: dict = {"message": body or "worker ask"}
        if to:
            args["to"] = to
        out = json.loads(tools.hive_post(args, session_id=WORKER))
        assert out["ok"] is True, out
        stored = _msg(conn, out["message_id"])
        assert stored["to_session"] == LEAD, (body, to, stored)
        assert stored["to_session"] != PRIMARY
        assert "@primary" not in out.get("woke", []), (body, to, out)
        assert PRIMARY not in _injected_sessions(route_env), (body, to, route_env.ctx.injected)
        if to == "human":
            # A worker "human" ask is a level-1 lead decision, never a human one.
            assert stored["kind"] == "need_decision"
            assert stored["audience"] == "lead", stored

    # A lead's owner aliases clamp one rung up, to its coordinator — still not the Primary.
    for to in ("owner", "primary", "human"):
        ctx.injected.clear()
        out = json.loads(tools.hive_post({"to": to, "message": "lead ask"}, session_id=LEAD))
        assert out["ok"] is True, out
        stored = _msg(conn, out["message_id"])
        assert stored["to_session"] == COORD, (to, stored)
        assert "@primary" not in out.get("woke", [])
        assert PRIMARY not in _injected_sessions(route_env)

    # No message authored below the coordinator may ever be addressed to the primary in this tree.
    offenders = conn.execute(
        "SELECT scope_id, to_session FROM messages WHERE kind!='verdict' AND lower(COALESCE(to_session,''))=?",
        (PRIMARY,),
    ).fetchall()
    assert offenders == []
    assert _board(route_env)["awaiting"]["needs_you"] is False


def test_worker_human_escalation_is_internal_and_resolved_by_the_lead(route_env):
    env = route_env
    conn = env.conn
    _tree(env)

    esc = json.loads(tools.hive_escalate(
        {"action": "open", "scope_id": env.leaf, "step_id": env.step_id, "question": "Which DB port?", "to": "human"},
        session_id=WORKER,
    ))
    assert esc["ok"] is True, esc
    assert (esc["level"], esc["audience"], esc["holder"]) == (1, "lead", LEAD), esc
    assert _msg(conn, esc["message_id"])["to_session"] == LEAD
    board = _board(env)
    assert board["awaiting"]["needs_you"] is False
    assert board["awaiting"]["human_escalations"] == []
    assert board["awaiting"]["internal_escalations"][0]["waiting_on"] == "lead"
    assert board["awaiting"]["internal_escalations"][0]["level"] == 1

    # The pyramid self-resolves: the lead answers without ever involving the Primary.
    resolved = json.loads(tools.hive_escalate(
        {"action": "resolve", "scope_id": env.leaf, "step_id": env.step_id, "answer": "5432"},
        session_id=LEAD,
    ))
    assert resolved["ok"] is True, resolved
    after = _board(env)["awaiting"]
    assert after["internal_escalations"] == [] and after["human_escalations"] == []
    assert after["needs_you"] is False


# ---------------------------------------------------------------------------
# 2. Coordinator → Primary is allowed and internal
# ---------------------------------------------------------------------------
def test_coordinator_reaches_the_primary_but_never_the_human(route_env):
    conn = route_env.conn
    _tree(route_env)

    out = json.loads(tools.hive_post({"to": "primary", "message": "@primary need your call"}, session_id=COORD))
    assert out["ok"] is True, out
    stored = _msg(conn, out["message_id"])
    assert stored["to_session"] == PRIMARY
    assert stored["audience"] == "primary"

    esc = json.loads(tools.hive_escalate(
        {"action": "open", "scope_id": MID, "question": "Split the modules?", "to": "human"},
        session_id=COORD,
    ))
    assert esc["ok"] is True, esc
    assert (esc["level"], esc["audience"], esc["holder"]) == (3, "primary", "owner"), esc
    msg = _msg(conn, esc["message_id"])
    assert (msg["to_session"], msg["audience"]) == (PRIMARY, "primary")

    board = _board(route_env)
    assert board["awaiting"]["needs_you"] is False, board["awaiting"]
    assert board["awaiting"]["human_escalations"] == []
    internal = board["awaiting"]["internal_escalations"]
    assert internal and all(e["audience"] == "primary" and e["level"] == 3 for e in internal)


# ---------------------------------------------------------------------------
# 3. Only the Primary mints a level-4 human need (same chat, no session row)
# ---------------------------------------------------------------------------
def test_only_the_primary_mints_a_human_need(route_env):
    conn = route_env.conn
    _tree(route_env)

    out = json.loads(tools.hive_post(
        {"to": "human", "kind": "need_decision", "message": "Approve the v2 schema migration?"},
        session_id=PRIMARY,
    ))
    assert out["ok"] is True, out
    stored = _msg(conn, out["message_id"])
    assert stored["audience"] == "human"
    assert stored["to_session"] in (None, "")
    assert stored["to_session"] != "human"

    board = _board(route_env)
    assert board["awaiting"]["needs_you"] is True
    human = board["awaiting"]["human_escalations"]
    assert len(human) == 1 and human[0]["audience"] == "human" and human[0]["level"] == 4

    # A human is an intent, not a member: no roster row, no session, no message addressed to it.
    assert conn.execute("SELECT COUNT(*) FROM roster WHERE lower(role_name)='human'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE lower(COALESCE(to_session,'')) IN ('human','owner')").fetchone()[0] == 0

    # The Primary's own non-human open question stays internal.
    esc = json.loads(tools.hive_escalate({"action": "open", "scope_id": ROOT, "question": "Which plan?"}, session_id=PRIMARY))
    assert (esc["level"], esc["audience"]) == (3, "primary"), esc
    assert _msg(conn, esc["message_id"])["audience"] == "primary"


def test_closed_scope_suppresses_needs_you(route_env):
    conn = route_env.conn
    _tree(route_env)
    json.loads(tools.hive_post({"to": "human", "kind": "need_decision", "message": "Approve?"}, session_id=PRIMARY))
    assert _board(route_env)["awaiting"]["needs_you"] is True

    bus.scope_close(conn, ROOT, closed_by=PRIMARY, force=True)
    board = _board(route_env)
    assert board["awaiting"]["needs_you"] is False
    assert board["awaiting"]["human_escalations"] == []
    assert board["awaiting"]["internal_escalations"] == []


# ---------------------------------------------------------------------------
# 4. hive_escalate(up) walks exactly one rung, never skipping
# ---------------------------------------------------------------------------
def test_escalate_up_increments_one_level_and_never_skips(route_env):
    conn = route_env.conn
    step_id = _tree(route_env)

    opened = json.loads(tools.hive_escalate(
        {"action": "open", "scope_id": LEAF, "step_id": step_id, "question": "Port?"}, session_id=WORKER))
    assert (opened["level"], opened["audience"]) == (1, "lead"), opened

    up1 = json.loads(tools.hive_escalate({"action": "up", "scope_id": LEAF, "step_id": step_id}, session_id=LEAD))
    assert up1["ok"] is True and up1["level"] == 2 and up1["audience"] == "coordinator", up1
    assert up1["target_scope"] == MID
    assert _msg(conn, up1["message_id"])["to_session"] == COORD

    up2 = json.loads(tools.hive_escalate({"action": "up", "scope_id": LEAF, "step_id": step_id}, session_id=COORD))
    assert up2["ok"] is True and up2["level"] == 3 and up2["audience"] == "primary", up2
    assert _msg(conn, up2["message_id"])["to_session"] == PRIMARY

    # A coordinator may not mint the human rung; only the Primary moves level 3 → 4.
    refused = json.loads(tools.hive_escalate({"action": "up", "scope_id": LEAF, "step_id": step_id}, session_id=COORD))
    assert refused["ok"] is False and "primary" in refused["error"].lower(), refused

    up3 = json.loads(tools.hive_escalate({"action": "up", "scope_id": LEAF, "step_id": step_id}, session_id=PRIMARY))
    assert up3["ok"] is True and up3["level"] == 4 and up3["audience"] == "human", up3
    human_msg = _msg(conn, up3["message_id"])
    assert human_msg["to_session"] in (None, "") and human_msg["audience"] == "human"
    assert _board(route_env)["awaiting"]["needs_you"] is True

    exhausted = json.loads(tools.hive_escalate({"action": "up", "scope_id": LEAF, "step_id": step_id}, session_id=PRIMARY))
    assert exhausted["ok"] is False and "human" in exhausted["error"].lower(), exhausted


def test_internal_rungs_never_set_needs_you(route_env):
    step_id = _tree(route_env)
    opened = json.loads(tools.hive_escalate(
        {"action": "open", "scope_id": LEAF, "step_id": step_id, "question": "Port?"}, session_id=WORKER))
    assert opened["level"] == 1
    assert _board(route_env)["awaiting"]["needs_you"] is False

    json.loads(tools.hive_escalate({"action": "up", "scope_id": LEAF, "step_id": step_id}, session_id=LEAD))
    board2 = _board(route_env)
    assert board2["awaiting"]["needs_you"] is False
    assert any(e["audience"] == "coordinator" for e in board2["awaiting"]["internal_escalations"])

    json.loads(tools.hive_escalate({"action": "up", "scope_id": LEAF, "step_id": step_id}, session_id=COORD))
    board3 = _board(route_env)
    assert board3["awaiting"]["needs_you"] is False
    assert any(e["audience"] == "primary" and e["level"] == 3 for e in board3["awaiting"]["internal_escalations"])
    assert board3["awaiting"]["human_escalations"] == []


# ---------------------------------------------------------------------------
# 5. Legitimate peer/broadcast/channel/parent traffic is untouched
# ---------------------------------------------------------------------------
def test_peer_broadcast_channel_and_parent_routing_preserved(route_env):
    env = route_env
    conn = env.conn
    _tree(route_env)

    peer = json.loads(tools.hive_post({"message": "@web can you review the patch?"}, session_id=WORKER))
    assert peer["ok"] is True and _msg(conn, peer["message_id"])["to_session"] == PEER
    assert "@web" in peer["woke"]

    everyone = json.loads(tools.hive_post({"message": "@all standup in five"}, session_id=WORKER))
    assert everyone["ok"] is True
    assert _msg(conn, everyone["message_id"])["to_session"] in (None, "")
    assert everyone["woke"] == []

    channel = json.loads(tools.hive_post({"message": "ops note @#ops"}, session_id=WORKER))
    assert channel["ok"] is True
    assert _msg(conn, channel["message_id"])["channel"] == "ops"

    # @parent stays the parent scope's managing coordinator/lead (cross-scope), not the root Primary.
    parent = json.loads(tools.hive_post({"message": "@parent status please"}, session_id=WORKER))
    assert parent["ok"] is True, parent
    assert parent["scope_id"] == MID
    assert _msg(conn, parent["message_id"])["to_session"] == LEAD
    assert PRIMARY not in _injected_sessions(env)


# ---------------------------------------------------------------------------
# 6. Bus-level resolution (post_msg / next_authority) matches the tool layer
# ---------------------------------------------------------------------------
def test_bus_layer_clamps_mentions_and_explicit_targets(route_env):
    conn = route_env.conn
    _tree(route_env)

    worker = bus.next_authority(conn, LEAF, WORKER, "primary")
    assert (worker["level"], worker["audience"], worker["session"]) == (1, "lead", LEAD)
    assert worker["clamped"] is True

    lead = bus.next_authority(conn, LEAF, LEAD, "human")
    assert (lead["level"], lead["audience"], lead["session"]) == (2, "coordinator", COORD)

    coord = bus.next_authority(conn, MID, COORD, "owner")
    assert (coord["level"], coord["audience"], coord["session"]) == (3, "primary", PRIMARY)

    primary = bus.next_authority(conn, ROOT, PRIMARY, "human")
    assert primary["level"] == 4 and primary["audience"] == "human" and primary["session"] == ""
    assert bus.next_authority(conn, ROOT, PRIMARY, "owner")["self"] is True

    # post_msg itself clamps both a mention and an explicit root-Primary session.
    mention_ref = bus.post_msg(conn, LEAF, WORKER, "storage", "info", "@primary ping")
    assert _msg(conn, int(mention_ref))["to_session"] == LEAD
    explicit_ref = bus.post_msg(conn, LEAF, WORKER, "storage", "info", "ping", to_session=PRIMARY)
    assert _msg(conn, int(explicit_ref))["to_session"] == LEAD
    coord_ref = bus.post_msg(conn, MID, COORD, "coordinator", "info", "ping", to_session=PRIMARY)
    assert _msg(conn, int(coord_ref))["to_session"] == PRIMARY


# ---------------------------------------------------------------------------
# 7. Leaderless flat scope: the root Primary is the next authority (level 3)
# ---------------------------------------------------------------------------
def _flat_tree(env) -> int:
    """Primary + one worker in a single flat root scope: no lead and no coordinator."""
    conn = env.conn
    bus.scope_open(conn, root_swarm_id=ROOT, owner_session=PRIMARY, tier="C", vision_anchor="Flat", scope_id=ROOT)
    bus.roster_upsert(conn, ROOT, WORKER, role_name="storage", role_profile="coder", parent_session=PRIMARY)
    step_id = bus.step_create(conn, ROOT, name="flat-work", role_profile="coder")
    bus.step_claim_cas(conn, ROOT, WORKER, role_name="storage", step_id=step_id)
    env.step_id = step_id
    return step_id


def _no_human_rows(conn) -> None:
    """The human is an audience, never a member or an addressee."""
    assert conn.execute("SELECT COUNT(*) FROM roster WHERE lower(role_name)='human'").fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM messages WHERE lower(COALESCE(to_session,'')) IN ('human','owner')"
    ).fetchone()[0] == 0


def test_flat_scope_worker_owner_aliases_resolve_to_the_primary(route_env):
    env = route_env
    conn = env.conn
    _flat_tree(env)

    # Bus layer: no internal rung exists, so @owner/@primary/@human land on the Primary at level 3.
    for want in ("owner", "primary", "human"):
        res = bus.next_authority(conn, ROOT, WORKER, want)
        assert (res["level"], res["audience"], res["session"]) == (3, "primary", PRIMARY), (want, res)
        assert res["self"] is False, (want, res)
    assert bus.next_authority(conn, ROOT, WORKER, "human")["clamped"] is True
    # The rung is internal: no human appears on the worker's ladder.
    assert not any(r["audience"] == "human" for r in bus.authority_chain(conn, ROOT, WORKER))
    assert [r["audience"] for r in bus.escalation_ladder(conn, ROOT, WORKER)] == ["primary", "human"]

    # Tool layer: mentions and explicit `to=` both deliver to — and wake — the Primary.
    for body, to in (
        ("@owner route the call", None),
        ("@primary route the call", None),
        ("@human route the call", None),
        (None, "owner"),
        (None, "primary"),
        (None, "human"),
    ):
        env.ctx.injected.clear()
        args: dict = {"message": body or "worker ask", "kind": "need_decision"}
        if to:
            args["to"] = to
        out = json.loads(tools.hive_post(args, session_id=WORKER))
        assert out["ok"] is True, out
        stored = _msg(conn, out["message_id"])
        assert stored["to_session"] == PRIMARY, (body, to, stored)
        assert stored["audience"] == "primary", (body, to, stored)
        assert stored["kind"] == "need_decision", (body, to, stored)
        assert PRIMARY in _injected_sessions(env), (body, to, env.ctx.injected)

    board = _board(env)["awaiting"]
    assert board["needs_you"] is False, board
    assert board["human_escalations"] == [], board
    assert any(e["audience"] == "primary" and e["level"] == 3 for e in board["internal_escalations"]), board
    _no_human_rows(conn)


def test_flat_scope_worker_escalate_open_reaches_the_primary_internally(route_env):
    env = route_env
    conn = env.conn
    step_id = _flat_tree(env)

    esc = json.loads(tools.hive_escalate(
        {"action": "open", "scope_id": ROOT, "step_id": step_id, "question": "Which region?", "to": "human"},
        session_id=WORKER,
    ))
    assert esc["ok"] is True, esc
    assert (esc["level"], esc["audience"], esc["holder"]) == (3, "primary", "owner"), esc
    msg = _msg(conn, esc["message_id"])
    assert (msg["to_session"], msg["audience"]) == (PRIMARY, "primary"), msg

    board = _board(env)["awaiting"]
    assert board["needs_you"] is False, board
    assert board["human_escalations"] == []
    assert board["internal_escalations"][0]["audience"] == "primary"
    assert board["internal_escalations"][0]["level"] == 3

    # The Primary answers; the worker's step resumes without ever involving a human.
    resolved = json.loads(tools.hive_escalate(
        {"action": "resolve", "scope_id": ROOT, "step_id": step_id, "answer": "eu-west-1"}, session_id=PRIMARY))
    assert resolved["ok"] is True, resolved
    after = _board(env)["awaiting"]
    assert after["internal_escalations"] == [] and after["human_escalations"] == []
    assert after["needs_you"] is False
    # A worker can never walk its own level-3 ask to the human rung.
    up = json.loads(tools.hive_escalate({"action": "up", "scope_id": ROOT, "step_id": step_id}, session_id=WORKER))
    assert up["ok"] is False, up
    _no_human_rows(conn)


def test_leaderless_lead_resolves_to_the_primary_not_the_human(route_env):
    env = route_env
    conn = env.conn
    # Primary at the root, a lead owning a depth-1 scope: nobody between the lead and Primary.
    bus.scope_open(conn, root_swarm_id=ROOT, owner_session=PRIMARY, tier="C", vision_anchor="Root", scope_id=ROOT)
    bus.scope_open(conn, root_swarm_id=ROOT, parent_scope_id=ROOT, owner_session=LEAD, tier="A",
                   vision_anchor="Lead", scope_id=MID)
    bus.roster_upsert(conn, MID, LEAD, role_name="lead", role_profile="lead", parent_session=PRIMARY)
    bus.roster_upsert(conn, MID, WORKER, role_name="storage", role_profile="coder", parent_session=LEAD)

    lead = bus.next_authority(conn, MID, LEAD, "owner")
    assert (lead["level"], lead["audience"], lead["session"]) == (3, "primary", PRIMARY), lead
    assert bus.next_authority(conn, MID, LEAD, "human")["audience"] == "primary"
    # ... while its worker still resolves to the lead (the pyramid is not flattened arbitrarily).
    assert bus.next_authority(conn, MID, WORKER, "owner")["session"] == LEAD

    env.ctx.injected.clear()
    out = json.loads(tools.hive_post(
        {"to": "primary", "kind": "need_decision", "message": "split the modules?"}, session_id=LEAD))
    assert out["ok"] is True, out
    stored = _msg(conn, out["message_id"])
    assert (stored["to_session"], stored["audience"]) == (PRIMARY, "primary"), stored
    assert PRIMARY in _injected_sessions(env), env.ctx.injected

    esc = json.loads(tools.hive_escalate(
        {"action": "open", "scope_id": MID, "question": "who owns the API?", "to": "human"}, session_id=LEAD))
    assert esc["ok"] is True, esc
    assert (esc["level"], esc["audience"], esc["holder"]) == (3, "primary", "owner"), esc
    assert _msg(conn, esc["message_id"])["to_session"] == PRIMARY

    # A worker's level-1 ask climbs to the Primary through the lead (no coordinator rung to skip).
    wstep = bus.step_create(conn, MID, name="lead-decision", role_profile="coder")
    wesc = json.loads(tools.hive_escalate(
        {"action": "open", "scope_id": MID, "step_id": wstep, "question": "which queue?", "to": "human"},
        session_id=WORKER))
    assert (wesc["level"], wesc["audience"]) == (1, "lead"), wesc
    refused = json.loads(tools.hive_escalate(
        {"action": "up", "scope_id": MID, "step_id": wstep}, session_id=WORKER))
    assert refused["ok"] is False, refused
    up = json.loads(tools.hive_escalate(
        {"action": "up", "scope_id": MID, "step_id": wstep}, session_id=LEAD))
    assert up["ok"] is True and (up["level"], up["audience"]) == (3, "primary"), up
    assert _msg(conn, up["message_id"])["to_session"] == PRIMARY

    board = _board(env)["awaiting"]
    assert board["needs_you"] is False, board
    assert board["human_escalations"] == []
    assert all(e["level"] == 3 and e["audience"] == "primary" for e in board["internal_escalations"]), board
    _no_human_rows(conn)


def test_parent_post_from_a_depth_one_scope_lands_on_the_primary_as_level_three(route_env):
    env = route_env
    conn = env.conn
    bus.scope_open(conn, root_swarm_id=ROOT, owner_session=PRIMARY, tier="C", vision_anchor="Root", scope_id=ROOT)
    bus.scope_open(conn, root_swarm_id=ROOT, parent_scope_id=ROOT, owner_session=LEAD, tier="A",
                   vision_anchor="Lead", scope_id=MID)
    bus.roster_upsert(conn, MID, LEAD, role_name="lead", role_profile="lead", parent_session=PRIMARY)

    env.ctx.injected.clear()
    out = json.loads(tools.hive_post(
        {"message": "@parent which compliance regime applies?", "kind": "need_decision"}, session_id=LEAD))
    assert out["ok"] is True, out
    assert out["scope_id"] == ROOT, out
    stored = _msg(conn, out["message_id"])
    assert (stored["to_session"], stored["audience"]) == (PRIMARY, "primary"), stored
    assert PRIMARY in _injected_sessions(env), env.ctx.injected

    board = _board(env)["awaiting"]
    assert board["needs_you"] is False, board
    assert board["human_escalations"] == []
    assert any(e["audience"] == "primary" and e["level"] == 3 for e in board["internal_escalations"]), board
    _no_human_rows(conn)


def test_primary_mints_the_only_human_need_in_a_flat_scope(route_env):
    env = route_env
    conn = env.conn
    _flat_tree(env)

    out = json.loads(tools.hive_post(
        {"to": "human", "kind": "need_decision", "message": "Approve the eu-west-1 cutover?"}, session_id=PRIMARY))
    assert out["ok"] is True, out
    stored = _msg(conn, out["message_id"])
    assert stored["audience"] == "human"
    assert stored["to_session"] in (None, "")

    board = _board(env)["awaiting"]
    assert board["needs_you"] is True
    assert [e["level"] for e in board["human_escalations"]] == [4]
    assert board["internal_escalations"] == []
    _no_human_rows(conn)

    # Only the Primary climbs level 3 → 4; a worker's ask never raises needs_you.
    step_id = bus.step_create(conn, ROOT, name="worker-ask", role_profile="coder")
    esc = json.loads(tools.hive_escalate(
        {"action": "open", "scope_id": ROOT, "step_id": step_id, "question": "retry budget?", "to": "human"},
        session_id=WORKER))
    assert esc["level"] == 3 and esc["audience"] == "primary", esc
    board2 = _board(env)["awaiting"]
    assert board2["needs_you"] is True  # still only the Primary's level-4 ask
    assert [e["level"] for e in board2["human_escalations"]] == [4]
    assert [e["level"] for e in board2["internal_escalations"]] == [3]
    up = json.loads(tools.hive_escalate({"action": "up", "scope_id": ROOT, "step_id": step_id}, session_id=PRIMARY))
    assert up["ok"] is True and up["level"] == 4 and up["audience"] == "human", up
    assert _msg(conn, up["message_id"])["to_session"] in (None, "")
    assert len(_board(env)["awaiting"]["human_escalations"]) == 2
    _no_human_rows(conn)
