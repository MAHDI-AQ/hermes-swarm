"""v0.35.4 escalation routing — never self-escalate/self-wake Primary; clean owner->teammate & owner->human routing.

Pinned invariants (domain-agnostic, serving software engineering and knowledge work equally):

1. Never self-wake the caller: ``_open_decision_escalation_impl`` never invokes
   ``notify_owner_or_wake`` when ``notify_target`` resolves to the caller itself
   (including legacy ``hive_escalate(action='open')`` or explicit ``to='primary'/'owner'``).
2. Root owner -> teammate/coordinator ``need_decision``: ``hive_post(kind='need_decision', to=...)``
   or leading ``@teammate`` mention routes directly to the addressed teammate
   (``coordinator`` -> level 2, ``lead`` -> level 1, specialist/reviewer/editor -> level 0),
   sets ``to_session`` and ``holder`` to that teammate, wakes that teammate (including across
   scope auto-reopen), and never returns ``holder='owner', audience='primary', level=3``.
3. Root owner -> human (or unaddressed ``need_decision``): ``to='human'``, ``to='@human'``,
   ``to=''`` (no teammate target), ``to='all'``, or ``audience='human'`` opens a level-4 human
   escalation (``audience='human', holder='owner', to_session=None``) surfaced in ``needs_you``,
   never waking Primary itself and never hijacked by mid-sentence ``@mentions``.
4. Full subordinate escalation ladder preserved: worker -> lead (1) -> coordinator (2) ->
   primary (3, internal, wakes Primary) -> human (4, Primary-only).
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

PRIMARY = "prim_v354"
COORD = "coord_v354"
LEAD = "lead_v354"
REVIEWER = "rev_v354"
WORKER = "wkr_v354"


class _FakeCtx:
    """Minimal host context capturing injected wakes and delegate_task dispatches."""

    def __init__(self, config: dict | None = None):
        self.config = config or {}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[tuple[str, dict]] = []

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
        self.dispatched.append((name, dict(args or {})))
        return json.dumps({"ok": True})


@pytest.fixture
def esc_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx({"claims_enforce": "refuse", "max_members": 8})
    init.register(ctx)
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx
    conn = bus.connect(db, pooled=False)

    root = f"sw_v354_{uuid.uuid4().hex[:8]}"
    mid = f"{root}:mid"
    leaf = f"{root}:mid:leaf"

    wake_calls: list[dict] = []
    orig_notify = loop_driver.notify_owner_or_wake

    def _spy_notify(c, root_swarm_id, scope_id, target_session, message, **kwargs):
        wake_calls.append(
            {
                "root_swarm_id": root_swarm_id,
                "scope_id": scope_id,
                "target": target_session,
                "message": message,
                "audience": kwargs.get("audience", ""),
                "by_session": kwargs.get("by_session", ""),
            }
        )
        return orig_notify(c, root_swarm_id, scope_id, target_session, message, **kwargs)

    monkeypatch.setattr(loop_driver, "notify_owner_or_wake", _spy_notify)
    try:
        yield SimpleNamespace(
            home=tmp_path,
            db=db,
            conn=conn,
            ctx=ctx,
            root=root,
            mid=mid,
            leaf=leaf,
            wake_calls=wake_calls,
        )
    finally:
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        tools.set_ctx(None)
        init._PLUGIN_CTX = None
        bus.close_pooled(db)


def _msg(conn, msg_id: int) -> dict:
    row = conn.execute("SELECT * FROM messages WHERE id=?", (int(msg_id),)).fetchone()
    return dict(row) if row is not None else {}


def _board(env, scope_id: str = "all") -> dict:
    return board_state.state_payload(env.conn, env.root, viewer=PRIMARY, scope_id=scope_id)


def _setup_root_team(env, *, coord_name: str = "coordinator") -> None:
    """Root scope with Primary owner, a coordinator, a lead, and a domain-agnostic reviewer."""
    conn = env.conn
    bus.scope_open(
        conn,
        root_swarm_id=env.root,
        owner_session=PRIMARY,
        tier="C",
        vision_anchor="Deliver verified work",
        scope_id=env.root,
    )
    bus.roster_upsert(
        conn,
        env.root,
        COORD,
        role_name=coord_name,
        role_profile="coordinator",
        parent_session=PRIMARY,
    )
    bus.roster_upsert(
        conn,
        env.root,
        LEAD,
        role_name="lead",
        role_profile="lead",
        parent_session=COORD,
    )
    bus.roster_upsert(
        conn,
        env.root,
        REVIEWER,
        role_name="reviewer",
        role_profile="reviewer",
        parent_session=COORD,
    )
    bus.roster_upsert(
        conn,
        env.root,
        WORKER,
        role_name="analyst",
        role_profile="analyst",
        parent_session=LEAD,
    )


# ---------------------------------------------------------------------------
# 1. Owner -> Coordinator/Teammate need_decision (live & reopened scopes)
# ---------------------------------------------------------------------------
def test_owner_reopen_need_decision_to_coordinator_wakes_coordinator_never_primary(esc_env):
    """Exact live-transcript regression (`sw-7fd7a4dd4c`): Primary reopens and sends need_decision to coordinator."""
    env = esc_env
    _setup_root_team(env)
    # Close the scope cleanly so Primary's follow-up triggers auto-reopen.
    bus.scope_close(env.conn, env.root, closed_by=PRIMARY, force=True)
    assert bus.scope_get(env.conn, env.root)["state"] == "closed"

    env.wake_calls.clear()
    env.ctx.injected.clear()
    out = json.loads(
        tools.hive_post(
            {
                "scope_id": env.root,
                "to": "coordinator",
                "kind": "need_decision",
                "message": "Reopen scope and fix the two failing checks before closing.",
            },
            session_id=PRIMARY,
        )
    )
    assert out["ok"] is True, out
    assert out.get("reopened") is True, out
    assert (out["level"], out["audience"], out["holder"]) == (2, "coordinator", COORD), out

    stored = _msg(env.conn, out["message_id"])
    assert stored["kind"] == "need_decision"
    assert stored["to_session"] == COORD, stored
    assert stored["audience"] == "coordinator", stored

    # Coordinator is woken cleanly; Primary is NEVER woken by its own directive.
    assert [w["target"] for w in env.wake_calls] == [COORD], env.wake_calls
    assert PRIMARY not in {k for k, _ in env.ctx.injected}, env.ctx.injected

    board = _board(env)["awaiting"]
    assert board["needs_you"] is False, board
    assert board["human_escalations"] == [], board
    assert any(e["waiting_on"] == "coordinator" and e["level"] == 2 for e in board["internal_escalations"]), board

    # Coordinator resolves the directive cleanly without insufficient_authority.
    res = json.loads(
        tools.hive_post(
            {"scope_id": env.root, "resolves": int(out["message_id"]), "message": "On it — rerunning lane."},
            session_id=COORD,
        )
    )
    assert res["ok"] is True, res
    assert _msg(env.conn, out["message_id"])["resolved_by"] == COORD


def test_owner_need_decision_inline_at_coordinator_routes_to_coordinator(esc_env):
    """Primary calling hive_post(kind='need_decision', message='@coordinator ...') without explicit to=."""
    env = esc_env
    _setup_root_team(env)
    bus.scope_close(env.conn, env.root, closed_by=PRIMARY, force=True)

    env.wake_calls.clear()
    env.ctx.injected.clear()
    out = json.loads(
        tools.hive_post(
            {
                "scope_id": env.root,
                "kind": "need_decision",
                "message": "@coordinator Please reopen and audit section 3 citations.",
            },
            session_id=PRIMARY,
        )
    )
    assert out["ok"] is True, out
    assert out.get("reopened") is True, out
    assert (out["level"], out["audience"], out["holder"]) == (2, "coordinator", COORD), out
    assert _msg(env.conn, out["message_id"])["to_session"] == COORD
    assert [w["target"] for w in env.wake_calls] == [COORD], env.wake_calls
    assert PRIMARY not in {k for k, _ in env.ctx.injected}


def test_owner_need_decision_to_lead_reviewer_and_custom_named_coordinator(esc_env):
    """Owner addressing @lead, @reviewer, or a custom-named coordinator routes to that exact teammate."""
    env = esc_env
    _setup_root_team(env, coord_name="dispatch")

    # 1. to="coordinator" still finds the custom-named coordinator by role_profile.
    env.wake_calls.clear()
    out_c = json.loads(
        tools.hive_post(
            {"scope_id": env.root, "to": "coordinator", "kind": "need_decision", "message": "Confirm wave 2 scope"},
            session_id=PRIMARY,
        )
    )
    assert out_c["ok"] is True, out_c
    assert (out_c["level"], out_c["audience"], out_c["holder"]) == (2, "coordinator", COORD), out_c
    assert _msg(env.conn, out_c["message_id"])["to_session"] == COORD
    assert [w["target"] for w in env.wake_calls] == [COORD]

    # 2. to="@lead" routes to lead (level 1, audience="lead").
    env.wake_calls.clear()
    out_l = json.loads(
        tools.hive_post(
            {"scope_id": env.root, "to": "@lead", "kind": "need_decision", "message": "Prioritize outline A or B?"},
            session_id=PRIMARY,
        )
    )
    assert out_l["ok"] is True, out_l
    assert (out_l["level"], out_l["audience"], out_l["holder"]) == (1, "lead", LEAD), out_l
    assert _msg(env.conn, out_l["message_id"])["to_session"] == LEAD
    assert [w["target"] for w in env.wake_calls] == [LEAD]

    # 3. to="@reviewer" routes to specialist teammate (level 0, holder=REVIEWER, never level 3/primary).
    env.wake_calls.clear()
    out_r = json.loads(
        tools.hive_post(
            {"scope_id": env.root, "to": "@reviewer", "kind": "need_decision", "message": "Confirm rubric pass?"},
            session_id=PRIMARY,
        )
    )
    assert out_r["ok"] is True, out_r
    assert (out_r["level"], out_r["audience"], out_r["holder"]) == (0, "", REVIEWER), out_r
    assert _msg(env.conn, out_r["message_id"])["to_session"] == REVIEWER
    assert [w["target"] for w in env.wake_calls] == [REVIEWER]
    assert PRIMARY not in {k for k, _ in env.ctx.injected}
    assert _board(env)["awaiting"]["needs_you"] is False

    # Reviewer (holder) can resolve it; unrelated worker cannot.
    denied = json.loads(
        tools.hive_post(
            {"scope_id": env.root, "resolves": int(out_r["message_id"]), "message": "worker hijack"},
            session_id=WORKER,
        )
    )
    assert denied["ok"] is False and denied["error_code"] == "insufficient_authority", denied

    ok_rev = json.loads(
        tools.hive_post(
            {"scope_id": env.root, "resolves": int(out_r["message_id"]), "message": "Confirmed pass."},
            session_id=REVIEWER,
        )
    )
    assert ok_rev["ok"] is True, ok_rev


# ---------------------------------------------------------------------------
# 2. Owner -> Human (explicit or unaddressed) surfaces needs_you, zero self-wake
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "extra_args,msg",
    [
        ({"to": "human"}, "Approve external publication?"),
        ({"to": "@human"}, "Approve budget cap?"),
        ({"to": ""}, "Should we adopt option A or option B?"),
        ({}, "Should we keep @reviewer's stricter rubric or the baseline?"),
        ({"audience": "human"}, "@coordinator draft is ready — approve?"),
        ({"to": "all"}, "Approve final release cutover?"),
    ],
)
def test_owner_human_or_unaddressed_need_decision_routes_to_human_without_waking_primary(esc_env, extra_args, msg):
    env = esc_env
    _setup_root_team(env)

    env.wake_calls.clear()
    env.ctx.injected.clear()
    payload = {"scope_id": env.root, "kind": "need_decision", "message": msg, **extra_args}
    out = json.loads(tools.hive_post(payload, session_id=PRIMARY))
    assert out["ok"] is True, out
    assert (out["level"], out["audience"], out["holder"]) == (4, "human", "owner"), out

    stored = _msg(env.conn, out["message_id"])
    assert stored["audience"] == "human", stored
    assert stored["to_session"] in (None, ""), stored

    # Zero wakes at all — neither Primary nor any teammate is woken.
    assert env.wake_calls == [], env.wake_calls
    assert env.ctx.injected == [], env.ctx.injected

    board = _board(env)["awaiting"]
    assert board["needs_you"] is True, board
    assert len(board["human_escalations"]) == 1
    assert board["human_escalations"][0]["level"] == 4
    assert board["human_escalations"][0]["audience"] == "human"


def test_bus_escalation_open_unaddressed_owner_defaults_to_human_explicit_primary_stays_level3(esc_env):
    env = esc_env
    _setup_root_team(env)

    esc_unaddr = bus.escalation_open(env.conn, env.root, asked_by=PRIMARY, question="Proceed with plan B?")
    assert (esc_unaddr["level"], esc_unaddr["audience"], esc_unaddr["holder"]) == (4, "human", "owner"), esc_unaddr
    assert _msg(env.conn, esc_unaddr["message_id"])["to_session"] in (None, "")

    # Explicit audience='primary' remains internal level 3 (e.g. autonomic self-question).
    esc_self = bus.escalation_open(
        env.conn, env.root, asked_by=PRIMARY, question="Internal checkpoint?", audience="primary"
    )
    assert (esc_self["level"], esc_self["audience"], esc_self["holder"]) == (3, "primary", "owner"), esc_self
    assert _msg(env.conn, esc_self["message_id"])["to_session"] in (None, "")


# ---------------------------------------------------------------------------
# 3. Hard never-self-wake invariant (even on explicit primary/owner/self targets)
# ---------------------------------------------------------------------------
def test_never_self_wakes_caller_across_legacy_explicit_primary_and_self_roster_edge_cases(esc_env):
    env = esc_env
    _setup_root_team(env)
    # Edge case: Primary also has a coordinator-profiled roster row (must never match itself).
    bus.roster_upsert(
        env.conn, env.root, PRIMARY, role_name="primary", role_profile="coordinator", parent_session=PRIMARY
    )

    # 1. Legacy hive_escalate(action='open') without to= stays level 3 internal, but NEVER wakes Primary.
    env.wake_calls.clear()
    env.ctx.injected.clear()
    leg = json.loads(
        tools.hive_escalate({"action": "open", "scope_id": env.root, "question": "Internal plan?"}, session_id=PRIMARY)
    )
    assert leg["ok"] is True and (leg["level"], leg["audience"]) == (3, "primary"), leg
    assert env.wake_calls == [], env.wake_calls
    assert env.ctx.injected == [], env.ctx.injected

    # 2. Primary passing to='primary' or to='owner' NEVER self-wakes.
    for target in ("primary", "owner"):
        env.wake_calls.clear()
        env.ctx.injected.clear()
        out = json.loads(
            tools.hive_post(
                {"scope_id": env.root, "to": target, "kind": "need_decision", "message": "Self check"},
                session_id=PRIMARY,
            )
        )
        assert out["ok"] is True, out
        assert env.wake_calls == [], (target, env.wake_calls)
        assert env.ctx.injected == [], (target, env.ctx.injected)

    # 3. Primary passing to='coordinator' skips Primary's own roster row and picks COORD.
    env.wake_calls.clear()
    out_c = json.loads(
        tools.hive_post(
            {"scope_id": env.root, "to": "coordinator", "kind": "need_decision", "message": "Take over"},
            session_id=PRIMARY,
        )
    )
    assert out_c["ok"] is True and out_c["holder"] == COORD, out_c
    assert [w["target"] for w in env.wake_calls] == [COORD]

    # 4. Worker addressing its own role_name never self-wakes (escalates up to authority).
    env.wake_calls.clear()
    out_w = json.loads(
        tools.hive_post(
            {"scope_id": env.root, "to": "@analyst", "kind": "need_decision", "message": "Need help"},
            session_id=WORKER,
        )
    )
    assert out_w["ok"] is True, out_w
    assert out_w["holder"] != WORKER
    assert all(w["target"] != WORKER for w in env.wake_calls), env.wake_calls


# ---------------------------------------------------------------------------
# 4. Subordinate hierarchy preserved (worker -> lead -> coordinator -> primary -> human)
# ---------------------------------------------------------------------------
def test_subordinate_escalation_ladder_preserved_end_to_end(esc_env):
    env = esc_env
    conn = env.conn
    bus.scope_open(conn, root_swarm_id=env.root, owner_session=PRIMARY, tier="C", vision_anchor="Root", scope_id=env.root)
    bus.roster_upsert(conn, env.root, COORD, role_name="coordinator", role_profile="coordinator", parent_session=PRIMARY)
    bus.scope_open(conn, root_swarm_id=env.root, parent_scope_id=env.root, owner_session=COORD, tier="B", vision_anchor="Mid", scope_id=env.mid)
    bus.roster_upsert(conn, env.mid, LEAD, role_name="lead", role_profile="lead", parent_session=COORD)
    bus.scope_open(conn, root_swarm_id=env.root, parent_scope_id=env.mid, owner_session=LEAD, tier="A", vision_anchor="Leaf", scope_id=env.leaf)
    bus.roster_upsert(conn, env.leaf, WORKER, role_name="analyst", role_profile="analyst", parent_session=LEAD)
    st = bus.step_create(conn, env.leaf, name="research-step", role_profile="analyst")
    bus.step_claim_cas(conn, env.leaf, WORKER, role_name="analyst", step_id=st)

    # Worker asking human clamps to level 1 (lead).
    env.wake_calls.clear()
    w = json.loads(
        tools.hive_post(
            {"scope_id": env.leaf, "to": "human", "audience": "human", "kind": "need_decision", "message": "Which source?"},
            session_id=WORKER,
        )
    )
    assert (w["level"], w["audience"], w["holder"]) == (1, "lead", LEAD), w
    assert [x["target"] for x in env.wake_calls] == [LEAD]

    # Lead asking human clamps to level 2 (coordinator).
    env.wake_calls.clear()
    ld = json.loads(
        tools.hive_post(
            {"scope_id": env.mid, "to": "human", "kind": "need_decision", "message": "Scope expansion?"},
            session_id=LEAD,
        )
    )
    assert (ld["level"], ld["audience"], ld["holder"]) == (2, "coordinator", COORD), ld
    assert [x["target"] for x in env.wake_calls] == [COORD]

    # Coordinator asking human clamps to level 3 (primary) and legitimately wakes Primary.
    env.wake_calls.clear()
    co = json.loads(
        tools.hive_post(
            {"scope_id": env.root, "to": "human", "kind": "need_decision", "message": "Need primary decision"},
            session_id=COORD,
        )
    )
    assert (co["level"], co["audience"], co["holder"]) == (3, "primary", "owner"), co
    assert [x["target"] for x in env.wake_calls] == [PRIMARY]
    assert _board(env)["awaiting"]["needs_you"] is False

    # Only Primary mints level 4 (human).
    env.wake_calls.clear()
    pr = json.loads(
        tools.hive_post(
            {"scope_id": env.root, "to": "human", "kind": "need_decision", "message": "Approve final scope?"},
            session_id=PRIMARY,
        )
    )
    assert (pr["level"], pr["audience"], pr["holder"]) == (4, "human", "owner"), pr
    assert env.wake_calls == []
    assert _board(env)["awaiting"]["needs_you"] is True
