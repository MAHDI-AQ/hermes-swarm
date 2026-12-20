"""Deterministic P3/P5/P7 profile end-to-end harness (v25).

These tests exercise the *real* bus and the *real* ``hive_*`` handlers with fake
child agents: no model is called, no subagent process is launched, and every
child is attached through the plugin's own ``subagent_start`` hook (or, for the
flat P3 preset, seeded through the bus because the Vision-Only Primary spawn
guard deliberately forbids a root specialist before a coordinator exists).

What each profile proves, against docs/architecture/08-profile-ladder.md and
``_bus/profiles.py``:

* **P3 Pocket** — flat seats (builder + verifier reporting to Primary), one
  writer claim, level-3 internal escalation (never a human ``needs_you``),
  independent verifier PASS, close gate refuses before PASS and closes verified.
* **P5 Squad** — Primary → coordinator hub → two workers + verifier; workers
  route mail and escalation to the coordinator only (no owner/main-chat wake);
  cooperative claims; per-writer PASS; close gate; verified close.
* **P7 Team** — Primary → coordinator → lead → three workers + verifier; lead
  routes to the coordinator, coordinator to the Primary; the one-rung escalation
  ladder (worker→lead, lead→coordinator, coordinator→Primary) never wakes the
  owner; disjoint claims; three per-step PASS verdicts; close gate; verified
  close; configured logical capacity queues the surplus worker instead of
  failing it.
"""

from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace

import pytest

from _kit import load

init = load("__init__")
bus = load("bus")
tools = load("tools")
board_state = load("board_state")
loop_driver = load("loop_driver")
profiles = load("_bus.profiles")
capacity = load("_bus.capacity")

PRIMARY = "primary"


# --------------------------------------------------------------------------- #
# Host-shaped fake context (records wakes; never drives a model)
# --------------------------------------------------------------------------- #


class _FakeCtx:
    def __init__(self, cwd) -> None:
        self.cwd = str(cwd)
        self.config = {
            "claims_enforce": "refuse",
            "activation_mode": "dynamic",
            "qa_gate_mode": "strict",
        }
        self.tools: list[dict] = []
        self.hooks: dict[str, list] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self._seq = 0

    def register_tool(self, *, name, toolset=None, schema=None, handler=None, **_kw):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, event, fn):
        self.hooks.setdefault(event, []).append(fn)

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def register_delegation_provider(self, provider):
        return None

    def on_unload(self, fn):
        return None

    def session_cwd(self):
        return self.cwd

    def get_config(self, key, default=None):
        return self.config.get(key, default)

    def inject_message(self, content, *, session_key=""):
        self.injected.append((str(session_key or ""), str(content or "")))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self._seq += 1
        if name == "delegate_task":
            return json.dumps({"ok": True, "subagent_id": f"fake-sa-{self._seq}"})
        if name in tools.TOOL_HANDLERS:
            return tools.TOOL_HANDLERS[name](dict(args or {}), session_id=session_id)
        return json.dumps({"ok": False, "error": f"unknown tool {name}"})


@pytest.fixture(autouse=True)
def _fresh_capacity():
    capacity.reset_capacity()
    yield
    capacity.reset_capacity()


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    home.mkdir(parents=True, exist_ok=True)
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv(capacity.CAPACITY_ENV_JSON, raising=False)
    monkeypatch.chdir(ws)

    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx(ws)
    init.register(ctx)
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx

    yield SimpleNamespace(home=home, ws=ws, ctx=ctx)

    with contextlib.suppress(Exception):
        loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    with contextlib.suppress(Exception):
        bus.close_pooled(bus.db_path())


# --------------------------------------------------------------------------- #
# Small harness helpers
# --------------------------------------------------------------------------- #


def _tool(handler, args: dict, session_id: str) -> dict:
    out = handler(dict(args), session_id=session_id)
    assert isinstance(out, str), out
    return json.loads(out)


def _conn(env, owner: str = PRIMARY):
    return bus.db_path_for_owner(owner), bus.connect(bus.db_path_for_owner(owner))


def _query(env, sql: str, params: tuple = (), owner: str = PRIMARY):
    dbp, conn = _conn(env, owner)
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        bus.close_pooled(dbp)


def _roster(env, scope_id: str, owner: str = PRIMARY) -> list[dict]:
    dbp, conn = _conn(env, owner)
    try:
        return [dict(r) for r in bus.roster_list(conn, scope_id) if r.get("state") != "retired"]
    finally:
        bus.close_pooled(dbp)


def _steps(env, scope_id: str, owner: str = PRIMARY) -> list[dict]:
    return _query(
        env,
        "SELECT step_id, name, lane_key, role_profile, status, child_session FROM steps "
        "WHERE scope_id=? ORDER BY step_id",
        (scope_id,),
        owner,
    )


def _step(env, scope_id: str, name: str, owner: str = PRIMARY) -> dict:
    rows = _query(
        env,
        "SELECT * FROM steps WHERE scope_id=? AND (name=? OR lane_key=?) ORDER BY step_id DESC LIMIT 1",
        (scope_id, name, name),
        owner,
    )
    assert rows, f"step {name!r} not found in {scope_id!r}: {_steps(env, scope_id)}"
    return rows[0]


def _message(env, message_id: int, owner: str = PRIMARY) -> dict:
    rows = _query(env, "SELECT * FROM messages WHERE id=?", (int(message_id),), owner)
    assert rows, f"message {message_id} not found"
    return rows[0]


def _blocked_writers(payload: dict) -> tuple[set[int], set[str]]:
    """Step ids and lane names the close gate reported, across every refusal shape."""
    ids: set[int] = set()
    names: set[str] = set()
    for key in ("blocking_steps", "open", "unverified", "writer_steps"):
        for row in payload.get(key) or []:
            if isinstance(row, dict):
                if row.get("step_id") is not None:
                    ids.add(int(row["step_id"]))
                if row.get("name"):
                    names.add(str(row["name"]).strip().lower())
            else:
                names.add(str(row).split(":")[0].strip().lower())
    return ids, names


def _owner_route_keys(env, root_scope: str) -> set[str]:
    """Every key that would deliver a wake into the owner's main chat."""
    keys = {PRIMARY}
    rows = _query(env, "SELECT owner_session, loop_spec_json FROM scopes WHERE scope_id=?", (root_scope,))
    if rows:
        row = rows[0]
        keys.add(str(row.get("owner_session") or "").strip())
        try:
            spec = json.loads(row.get("loop_spec_json") or "{}")
        except Exception:
            spec = {}
        for key in ("owner_route_key", "owner_session", "route_key"):
            value = str(spec.get(key) or "").strip()
            if value:
                keys.add(value)
    return {k for k in keys if k}


def _assert_no_owner_wake(env, keys: set[str], before: int, *, label: str) -> None:
    new = env.ctx.injected[before:]
    offenders = [(k, text[:120]) for k, text in new if k.strip() in keys]
    assert not offenders, f"{label} woke the owner/main chat: {offenders}"


def _bind(env, scope_id: str, name: str, parent_session: str, owner: str = PRIMARY) -> str:
    """Attach a fake child session to the roster row the real spawn just created."""
    rows = _roster(env, scope_id, owner)
    target = next(
        (r for r in rows if str(r.get("role_name") or "").lower() == name.lower()),
        None,
    )
    assert target is not None, f"roster row {name!r} missing after spawn: {rows}"
    env.ctx._seq += 1
    child = f"sess_{scope_id.replace('-', '_')}_{name}_{env.ctx._seq}"
    for fn in env.ctx.hooks.get("subagent_start", []):
        fn(
            parent_session_id=parent_session,
            child_session_id=child,
            child_subagent_id=str(target.get("subagent_id") or ""),
            child_goal=str(target.get("goal") or ""),
        )
    return child


def _open(env, scope_id: str, owner: str = PRIMARY) -> dict:
    out = _tool(tools.hive_scope, {"action": "open", "scope_id": scope_id, "goal": scope_id}, owner)
    assert out.get("ok") is True, out
    return out


def _spawn(env, scope_id: str, caller: str, name: str, role: str, **extra) -> tuple[dict, str]:
    out = _tool(
        tools.hive_spawn,
        {"scope_id": scope_id, "name": name, "role": role, "brief": f"{name} works on {scope_id}", **extra},
        caller,
    )
    assert out.get("ok") is True, out
    if not out.get("launched"):
        return out, ""
    return out, _bind(env, scope_id, str(out.get("name") or name), caller)


def _record_check(env, session_id: str, tag: str) -> None:
    """Simulate the fake child running its acceptance command (real host hooks)."""
    for fn in env.ctx.hooks.get("transform_terminal_output", []):
        with contextlib.suppress(TypeError):
            fn(command="pytest -q", output="1 passed", returncode=0, tool_call_id=tag)
    for fn in env.ctx.hooks.get("post_tool_call", []):
        fn(
            tool_name="terminal",
            args={"command": "pytest -q"},
            result="1 passed",
            session_id=session_id,
            tool_call_id=tag,
            status="ok",
        )


def _submit_done(env, scope_id: str, session_id: str, step_id: int, summary: str, files: list[str] | None = None) -> dict:
    _record_check(env, session_id, f"t{step_id}")
    out = _tool(
        tools.hive_submit,
        {
            "scope_id": scope_id,
            "step_id": step_id,
            "status": "done",
            "summary": summary,
            "files_changed": list(files or []),
            "evidence_refs": ["pytest -q"],
        },
        session_id,
    )
    assert out.get("ok") is True, out
    return out


def _verdict_pass(env, scope_id: str, verifier_session: str, target: str, summary: str) -> dict:
    out = _tool(
        tools.hive_submit,
        {
            "scope_id": scope_id,
            "outcome": "pass",
            "target": target,
            "summary": summary,
            "evidence_refs": ["pytest -q"],
        },
        verifier_session,
    )
    assert out.get("ok") is True, out
    assert out.get("verdict") == "PASS", out
    return out


def _finish_coordinator_lane(
    env,
    scope_id: str,
    coordinator_session: str,
    lead_session: str = "",
) -> None:
    """Close the control lanes (coordinator, optional lead) so only writer/QA steps remain."""
    coord = _step(env, scope_id, "coordinator")
    out = _tool(
        tools.hive_submit,
        {"scope_id": scope_id, "step_id": coord["step_id"], "status": "done", "summary": "coordination complete"},
        coordinator_session,
    )
    assert out.get("ok") is True, out
    if lead_session:
        lead = _step(env, scope_id, "lead")
        out = _tool(
            tools.hive_submit,
            {"scope_id": scope_id, "step_id": lead["step_id"], "status": "done", "summary": "lead review complete"},
            lead_session,
        )
        assert out.get("ok") is True, out


def _close(env, scope_id: str, session_id: str = PRIMARY) -> dict:
    return _tool(
        tools.hive_scope,
        {"action": "close", "scope_id": scope_id, "summary": f"close {scope_id}"},
        session_id,
    )


def _board(env, root_scope: str) -> dict:
    dbp, conn = _conn(env)
    try:
        return board_state.state_payload(conn, root_scope, viewer=PRIMARY)
    finally:
        bus.close_pooled(dbp)


def _assert_no_human_need(env, root_scope: str) -> None:
    awaiting = _board(env, root_scope)["awaiting"]
    assert awaiting["needs_you"] is False, awaiting
    assert awaiting["human_escalations"] == [], awaiting
    human_rows = _query(
        env,
        "SELECT COUNT(*) AS n FROM roster WHERE lower(COALESCE(role_name,''))='human'",
    )
    human_targets = _query(
        env,
        "SELECT COUNT(*) AS n FROM messages WHERE lower(COALESCE(to_session,'')) IN ('human','owner')",
    )
    assert human_rows[0]["n"] == 0, human_rows
    assert human_targets[0]["n"] == 0, human_targets


# --------------------------------------------------------------------------- #
# Profile-preset contracts (seat composition + reporting lines)
# --------------------------------------------------------------------------- #


def test_profile_presets_p3_p5_p7_seat_and_reporting_contracts():
    p3 = profiles.profile_spec("P3")
    assert (p3["name"], p3["seats"], p3["topology"]) == ("P3", 3, "flat")
    assert p3["reporting_lines"] == {"builder": "primary", "verifier": "primary"}
    # `wake_human` marks the one rung allowed to mint a human need (the Primary).
    assert p3["escalation"] == [
        {"level": 3, "seat": "primary", "wake_human": True},
        {"level": 4, "seat": "human", "wake_human": False},
    ]
    assert p3["mail"]["topology"] == "direct"
    assert p3["verification"]["verifiers"] == 1 and p3["verification"]["mode"] == "single"
    assert p3["verification"]["self_approval"] == "forbidden"

    p5 = profiles.profile_spec("P5")
    assert (p5["name"], p5["seats"], p5["topology"]) == ("P5", 5, "coordinator_hub")
    assert p5["reporting_lines"] == {
        "coordinator": "primary",
        "worker": "coordinator",
        "verifier": "primary",
    }
    assert [row["seat"] for row in p5["escalation"]] == ["coordinator", "primary", "human"]
    assert p5["mail"]["topology"] == "hub"

    p7 = profiles.profile_spec("P7")
    assert (p7["name"], p7["seats"], p7["topology"]) == ("P7", 7, "single_lead")
    assert p7["reporting_lines"] == {
        "coordinator": "primary",
        "lead": "coordinator",
        "worker": "lead",
        "verifier": "primary",
    }
    assert [row["level"] for row in p7["escalation"]] == [1, 2, 3, 4]
    assert [row["seat"] for row in p7["escalation"]] == ["lead", "coordinator", "primary", "human"]
    assert p7["verification"]["per_step"] is True and p7["verification"]["cross_review"] == "lead"
    assert p7["mail"]["topology"] == "lead_hub"


# --------------------------------------------------------------------------- #
# P3 — Pocket (flat: Primary + builder + independent verifier)
# --------------------------------------------------------------------------- #


def test_p3_flat_profile_end_to_end(env):
    root = "sw-p3-e2e"
    builder, verifier = "sess_p3_builder", "sess_p3_verifier"
    _open(env, root)

    # The plugin's Vision-Only guard forbids a root specialist before a coordinator,
    # so the *flat preset* seats are seeded through the real bus (roster + steps).
    dbp, conn = _conn(env)
    try:
        bus.roster_upsert(conn, root, builder, role_name="builder", role_profile="coder", parent_session=PRIMARY)
        bus.roster_upsert(conn, root, verifier, role_name="verifier", role_profile="verifier", parent_session=PRIMARY)
        build_step = bus.step_create(
            conn, root, name="builder", role_profile="coder", lane_key="builder", requires_verdict=True
        )
        bus.step_claim_cas(conn, root, builder, role_name="builder", step_id=build_step)
        qa_step = bus.step_create(conn, root, name="verifier", role_profile="verifier", lane_key="verifier")
        bus.step_claim_cas(conn, root, verifier, role_name="verifier", step_id=qa_step)
    finally:
        bus.close_pooled(dbp)

    roster = {str(r["role_name"]).lower(): r for r in _roster(env, root)}
    assert set(roster) == {"builder", "verifier"}, roster
    assert roster["builder"]["parent_session"] == PRIMARY
    assert roster["verifier"]["parent_session"] == PRIMARY
    assert roster["verifier"]["role_profile"] == "verifier"

    # One writer per claim (claims are write ACLs).
    claim = _tool(tools.hive_claim, {"action": "claim", "item": "src/p3.py"}, builder)
    assert claim["ok"] is True and claim["holder"] == builder, claim
    conflict = _tool(tools.hive_claim, {"action": "claim", "item": "src/p3.py"}, verifier)
    assert conflict["ok"] is False and conflict["held_by"] == builder, conflict

    # Flat-scope worker mail resolves to the single root authority at level 3;
    # it is internal (no human recipient) but, by design, may reach the Primary.
    post = _tool(tools.hive_post, {"to": "owner", "message": "builder status"}, builder)
    assert post["ok"] is True, post
    stored = _message(env, post["message_id"])
    assert stored["to_session"] == PRIMARY and stored["audience"] == "primary", stored
    assert "@primary" in post.get("woke", []), post

    esc = _tool(
        tools.hive_escalate,
        {"action": "open", "scope_id": root, "step_id": build_step, "question": "which port?", "to": "human"},
        builder,
    )
    assert (esc["level"], esc["audience"], esc["holder"]) == (3, "primary", "owner"), esc
    _assert_no_human_need(env, root)

    # A writer cannot self-verify.
    self_pass = _tool(
        tools.hive_submit,
        {"scope_id": root, "outcome": "pass", "target": "@builder", "summary": "self review"},
        builder,
    )
    assert self_pass.get("ok") is False, self_pass
    # Independence is enforced at the verdict layer: an author cannot judge its own step.
    assert "judge cannot be" in str(self_pass.get("error", "")).lower(), self_pass

    _submit_done(env, root, builder, build_step, "built p3", files=["src/p3.py"])

    refused = _close(env, root)
    assert refused.get("ok") is False and refused.get("error_code") == "verification_gate", refused
    blocked = refused.get("blocking_steps") or refused.get("writer_steps") or []
    assert blocked, refused

    verdict = _verdict_pass(env, root, verifier, "@builder", "builder verified independently")
    verdict_meta = _query(
        env,
        "SELECT producer_session, meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND type='verdict' "
        "ORDER BY id DESC LIMIT 1",
        (root, build_step),
    )[0]
    meta = json.loads(verdict_meta["meta_json"] or "{}")
    assert verdict_meta["producer_session"] == verifier
    assert meta.get("self_verdict") is False and meta.get("verifies") is True, meta

    # The verifier's own QA lane is closed automatically by its first target
    # verdict (the verdict path marks the judge step done), so no extra pass is
    # written that could verify a writer twice.
    closed = _close(env, root)
    assert closed.get("ok") is True and closed.get("verified") is True, closed
    assert all(s["status"] == "done" for s in _steps(env, root)), _steps(env, root)


# --------------------------------------------------------------------------- #
# P5 — Squad (Primary → coordinator hub → 2 workers + verifier)
# --------------------------------------------------------------------------- #


def test_p5_coordinator_hub_end_to_end(env):
    root = "sw-p5-e2e"
    _open(env, root)
    _, coord = _spawn(env, root, PRIMARY, "coordinator", "coordinator")
    _, w1 = _spawn(env, root, coord, "w1", "coder", allowed_paths=[str(env.ws / "w1.py")], requires_verdict=True)
    _, w2 = _spawn(env, root, coord, "w2", "coder", allowed_paths=[str(env.ws / "w2.py")], requires_verdict=True)
    _, verifier = _spawn(env, root, coord, "verifier", "verifier")

    roster = {str(r["role_name"]).lower(): r for r in _roster(env, root)}
    assert set(roster) == {"coordinator", "w1", "w2", "verifier"}, roster
    assert roster["coordinator"]["parent_session"] == PRIMARY
    assert roster["w1"]["parent_session"] == coord and roster["w2"]["parent_session"] == coord
    assert roster["verifier"]["role_profile"] == "verifier"
    # hive_spawn places a verifier under the manager that spawns it; the preset's
    # `verifier -> primary` reporting line is asserted in the preset contract above.
    # What the close gate depends on is independence from every writer, asserted below.
    assert roster["verifier"]["parent_session"] == coord

    owner_keys = _owner_route_keys(env, root)

    # Worker mail routes to the hub, never to the owner/main chat.
    before = len(env.ctx.injected)
    post = _tool(tools.hive_post, {"to": "owner", "message": "w1 blocked"}, w1)
    assert post["ok"] is True, post
    stored = _message(env, post["message_id"])
    assert stored["to_session"] == coord, stored
    assert "@primary" not in post.get("woke", []), post
    _assert_no_owner_wake(env, owner_keys, before, label="P5 worker post")

    before = len(env.ctx.injected)
    worker_esc = _tool(
        tools.hive_escalate,
        {"action": "open", "scope_id": root, "question": "w1 decision", "to": "human"},
        w1,
    )
    assert (worker_esc["level"], worker_esc["audience"], worker_esc["holder"]) == (2, "coordinator", coord), worker_esc
    _assert_no_owner_wake(env, owner_keys, before, label="P5 worker escalation")
    _assert_no_human_need(env, root)

    # The coordinator may reach the Primary at level 3, still internal.
    before = len(env.ctx.injected)
    coord_esc = _tool(
        tools.hive_escalate,
        {"action": "open", "scope_id": root, "question": "split modules?", "to": "human"},
        coord,
    )
    assert (coord_esc["level"], coord_esc["audience"]) == (3, "primary"), coord_esc
    # The coordinator is the top internal rung before the Primary, so it may wake
    # the Primary; only workers and leads are forbidden from doing so.
    assert any(key == PRIMARY for key, _ in env.ctx.injected[before:]), env.ctx.injected[before:]
    _assert_no_human_need(env, root)

    # Cooperative, disjoint claims.
    assert _tool(tools.hive_claim, {"action": "claim", "item": "src/a.py"}, w1)["ok"] is True
    collision = _tool(tools.hive_claim, {"action": "claim", "item": "src/a.py"}, w2)
    assert collision["ok"] is False and collision["held_by"] == w1, collision
    assert _tool(tools.hive_claim, {"action": "claim", "item": "src/b.py"}, w2)["ok"] is True
    listed = _tool(tools.hive_claim, {"action": "list"}, w1)
    claimed = {str(c["item"]).replace("\\", "/").lower() for c in listed["claims"]}
    assert {"src/a.py", "src/b.py"} <= claimed, listed

    w1_step, w2_step = _step(env, root, "w1"), _step(env, root, "w2")
    _submit_done(env, root, w1, w1_step["step_id"], "w1 done", files=["src/a.py"])
    _submit_done(env, root, w2, w2_step["step_id"], "w2 done", files=["src/b.py"])
    _finish_coordinator_lane(env, root, coord)

    refused = _close(env, root)
    assert refused.get("ok") is False and refused.get("error_code") == "verification_gate", refused
    blocked_ids, blocked_names = _blocked_writers(refused)
    assert blocked_ids == {w1_step["step_id"], w2_step["step_id"]} or blocked_names == {"w1", "w2"}, refused

    # One independent PASS verifies exactly one writer step.
    _verdict_pass(env, root, verifier, "@w1", "w1 verified")
    after_one = _close(env, root)
    assert after_one.get("ok") is False, after_one
    still_ids, still_names = _blocked_writers(after_one)
    assert still_ids == {w2_step["step_id"]} or still_names == {"w2"}, after_one
    reasons = [row.get("reason") for row in (after_one.get("open") or []) if row.get("step_id") == w2_step["step_id"]]
    assert any("PASS verdict" in str(r) for r in reasons), after_one

    _verdict_pass(env, root, verifier, "@w2", "w2 verified")

    closed = _close(env, root)
    assert closed.get("ok") is True and closed.get("verified") is True, closed
    assert all(s["status"] == "done" for s in _steps(env, root)), _steps(env, root)


# --------------------------------------------------------------------------- #
# P7 — Team (Primary → coordinator → lead → 3 workers + verifier)
# --------------------------------------------------------------------------- #


def _build_p7_tree(env, root: str) -> dict[str, str]:
    _open(env, root)
    _, coord = _spawn(env, root, PRIMARY, "coordinator", "coordinator")
    _, lead = _spawn(env, root, coord, "lead", "lead")
    _, w1 = _spawn(env, root, lead, "w1", "coder", allowed_paths=[str(env.ws / "w1.py")], requires_verdict=True)
    _, w2 = _spawn(env, root, lead, "w2", "coder", allowed_paths=[str(env.ws / "w2.py")], requires_verdict=True)
    _, w3 = _spawn(env, root, lead, "w3", "coder", allowed_paths=[str(env.ws / "w3.py")], requires_verdict=True)
    # The verifier is independent of the writing team; the coordinator hosts its lane.
    _, verifier = _spawn(env, root, coord, "verifier", "verifier")
    return {"coordinator": coord, "lead": lead, "w1": w1, "w2": w2, "w3": w3, "verifier": verifier}


def test_p7_lead_layer_end_to_end(env):
    root = "sw-p7-e2e"
    sids = _build_p7_tree(env, root)

    roster = {str(r["role_name"]).lower(): r for r in _roster(env, root)}
    assert set(roster) == {"coordinator", "lead", "w1", "w2", "w3", "verifier"}, roster
    assert roster["coordinator"]["parent_session"] == PRIMARY
    assert roster["lead"]["parent_session"] == sids["coordinator"]
    for worker in ("w1", "w2", "w3"):
        assert roster[worker]["parent_session"] == sids["lead"], roster[worker]
    assert roster["verifier"]["role_profile"] == "verifier"
    # The verifier lane is hosted by the coordinator; its independence from the
    # writing team (not its parent pointer) is what the close gate enforces.
    assert roster["verifier"]["parent_session"] == sids["coordinator"]

    owner_keys = _owner_route_keys(env, root)

    # Worker → lead, lead → coordinator; neither reaches the owner's main chat.
    before = len(env.ctx.injected)
    post = _tool(tools.hive_post, {"to": "owner", "message": "worker status"}, sids["w1"])
    assert post["ok"] is True, post
    stored = _message(env, post["message_id"])
    assert stored["to_session"] == sids["lead"], stored
    assert "@primary" not in post.get("woke", []), post
    _assert_no_owner_wake(env, owner_keys, before, label="P7 worker post")

    before = len(env.ctx.injected)
    lead_post = _tool(tools.hive_post, {"to": "owner", "message": "lead status"}, sids["lead"])
    assert lead_post["ok"] is True, lead_post
    lead_stored = _message(env, lead_post["message_id"])
    assert lead_stored["to_session"] == sids["coordinator"], lead_stored
    assert "@primary" not in lead_post.get("woke", []), lead_post
    _assert_no_owner_wake(env, owner_keys, before, label="P7 lead post")

    # One-rung escalation ladder: worker(1) → lead, lead(2) → coordinator,
    # coordinator(3) → Primary; none mints a human need.
    ladder = (
        (sids["w1"], 1, "lead", sids["lead"]),
        (sids["lead"], 2, "coordinator", sids["coordinator"]),
        (sids["coordinator"], 3, "primary", "owner"),
    )
    for session, level, audience, holder in ladder:
        before = len(env.ctx.injected)
        esc = _tool(
            tools.hive_escalate,
            {"action": "open", "scope_id": root, "question": f"level {level}", "to": "human"},
            session,
        )
        assert (esc["level"], esc["audience"], esc["holder"]) == (level, audience, holder), esc
        if level < 3:
            # Workers (level 1) and leads (level 2) never wake the owner's main chat.
            _assert_no_owner_wake(env, owner_keys, before, label=f"P7 escalation level {level}")
        else:
            # The coordinator may reach the Primary (level 3), still internal.
            assert any(key == PRIMARY for key, _ in env.ctx.injected[before:]), env.ctx.injected[before:]
    _assert_no_human_need(env, root)

    # Disjoint claims across the lead's three workers; overlapping writes refuse.
    assert _tool(tools.hive_claim, {"action": "claim", "item": "src/a.py"}, sids["w1"])["ok"] is True
    collision = _tool(tools.hive_claim, {"action": "claim", "item": "src/a.py"}, sids["w2"])
    assert collision["ok"] is False and collision["held_by"] == sids["w1"], collision
    assert _tool(tools.hive_claim, {"action": "claim", "item": "src/b.py"}, sids["w2"])["ok"] is True
    assert _tool(tools.hive_claim, {"action": "claim", "item": "src/c.py"}, sids["w3"])["ok"] is True
    listed = _tool(tools.hive_claim, {"action": "list"}, sids["w1"])
    claimed = {str(c["item"]).replace("\\", "/").lower() for c in listed["claims"]}
    assert {"src/a.py", "src/b.py", "src/c.py"} <= claimed, listed

    steps = {name: _step(env, root, name) for name in ("w1", "w2", "w3")}
    _submit_done(env, root, sids["w1"], steps["w1"]["step_id"], "w1 done", files=["src/a.py"])
    _submit_done(env, root, sids["w2"], steps["w2"]["step_id"], "w2 done", files=["src/b.py"])
    _submit_done(env, root, sids["w3"], steps["w3"]["step_id"], "w3 done", files=["src/c.py"])

    refused = _close(env, root)
    assert refused.get("ok") is False and refused.get("error_code") == "verification_gate", refused
    blocked_ids, blocked_names = _blocked_writers(refused)
    want_ids = {steps[n]["step_id"] for n in steps}
    assert blocked_ids == want_ids or blocked_names == {"w1", "w2", "w3"}, refused

    # Per-step PASS, one verdict per writer.
    for name in ("w1", "w2", "w3"):
        _verdict_pass(env, root, sids["verifier"], f"@{name}", f"{name} verified independently")
    _finish_coordinator_lane(env, root, sids["coordinator"], lead_session=sids["lead"])

    closed = _close(env, root)
    assert closed.get("ok") is True and closed.get("verified") is True, closed
    assert all(s["status"] == "done" for s in _steps(env, root)), _steps(env, root)

    verdicts = _query(
        env,
        "SELECT step_id, producer_session, meta_json FROM artifacts WHERE scope_id=? AND type='verdict' ORDER BY id",
        (root,),
    )
    writer_ids = {steps[n]["step_id"] for n in steps}
    independent = [
        json.loads(v["meta_json"] or "{}")
        for v in verdicts
        if v["step_id"] in writer_ids and v["producer_session"] == sids["verifier"]
    ]
    assert len(independent) == 3, (
        [(v["step_id"], v["producer_session"], json.loads(v["meta_json"] or "{}")) for v in verdicts],
        independent,
        writer_ids,
    )
    assert all(m.get("verifies") is True and m.get("self_verdict") is False for m in independent), independent


# --------------------------------------------------------------------------- #
# P7 — configured logical capacity queues the surplus seat (never rejects)
# --------------------------------------------------------------------------- #


def test_p7_configured_capacity_queues_surplus_worker(env):
    root = "sw-p7-cap"
    _open(env, root)

    # 4 logical active seats: control, lead, verify are reserved; one elastic worker.
    capacity.configure_room(
        root,
        {
            "profile": "e2e",
            "active_sessions": 4,
            "profiles": {"e2e": {"decode_slots": 4, "context_limit": 64_000}},
            "control_reserve": 1,
            "verify_reserve": 1,
            "lead_reserve": 1,
            "max_parked": 0,
            "restore_latency_s": 1.0,
            "auto_pump": False,
        },
    )

    coord_out, coord = _spawn(env, root, PRIMARY, "coordinator", "coordinator")
    assert coord_out.get("launched") is True, coord_out
    lead_out, lead = _spawn(env, root, coord, "lead", "lead")
    assert lead_out.get("launched") is True, lead_out
    ver_out, verifier = _spawn(env, root, coord, "verifier", "verifier")
    assert ver_out.get("launched") is True, ver_out

    first_out, first = _spawn(env, root, lead, "w1", "coder", allowed_paths=[str(env.ws / "w1.py")])
    assert first_out.get("launched") is True, first_out

    queued, queued_session = _spawn(env, root, lead, "w2", "coder", allowed_paths=[str(env.ws / "w2.py")])
    assert queued_session == "", queued
    assert queued.get("ok") is True, queued
    assert queued.get("launched") is False and queued.get("status") == "queued", queued
    assert queued.get("queued") is True and queued.get("queue") == "capacity", queued
    assert queued.get("position") == 1, queued
    assert queued.get("capacity_reason") == "active_sessions_full", queued
    assert queued["capacity"]["active"] == 4 and queued["capacity"]["active_sessions"] == 4, queued

    step = _step(env, root, "w2")
    assert step["status"] == "pending" and not step["child_session"], step
    packet = json.loads(step["work_packet_json"] or "{}")
    assert packet["capacity_queued"]["position"] == 1, packet

    board = capacity.board_capacity(root)
    assert board["active"] == 4 and board["queued"] == 1, board
    assert board["used_by_class"]["control"] >= 1 and board["used_by_class"]["lead"] >= 1, board
    assert board["used_by_class"]["verify"] >= 1, board
