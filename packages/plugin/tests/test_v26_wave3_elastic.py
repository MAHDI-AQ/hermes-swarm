"""v26.0 Wave 3.1 — elastic auto-sizing, fused fast launch, promotion and retrenchment.

What this pins (``docs/v26/AUTONOMIC-SWARM-PLAN.md`` section 3.1):

* ``profile: auto`` (or an unset profile) is chosen by a deterministic turn-0
  blast-radius estimate over the goal, explicit paths and a bounded repo index —
  single file / small bug / direct question -> ``P3``, multi-file one surface ->
  ``P5``/``P7``, multi-surface -> ``P9``/``P12``;
* ``hive_scope(action='launch', goal=…, auto_team=True)`` opens the scope, runs the
  cached preflight, records the sizing, plans the initial DAG and dispatches turn 1
  in a single tool call;
* live elastic promotion may only climb ``P3 → P5 → P7 → P12``, only while the
  disjoint ready fanout exceeds the seats actually active, and surplus idle lanes
  park or retire as a wave converges (control/verify lanes never park);
* ``/swarm <goal>`` uses the fused launch and ``/swarm resize`` renders the elastic
  decision in one digest.

No model is called and no subagent process is launched: dispatch is observed through
the real ``hive_spawn`` handler, whose host seam this harness stubs.
"""

from __future__ import annotations

import contextlib
import json

import pytest

from _kit import load

init = load("__init__")
bus = load("bus")
tools = load("tools")
commands = load("commands")
loop_driver = load("loop_driver")
profiles = load("_bus.profiles")

PRIMARY = "primary"
COORD = "coordinator"


# --------------------------------------------------------------------------- #
# Host-shaped context (records injection; dispatch goes through the real tools)
# --------------------------------------------------------------------------- #


class _Ctx:
    def __init__(self, cwd, config: dict | None = None):
        self._cwd = str(cwd)
        self.config = {
            "claims_enforce": "refuse",
            "activation_mode": "dynamic",
            "qa_gate_mode": "strict",
            **(config or {}),
        }
        self.tools: list[dict] = []
        self.hooks: dict[str, list] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.delegation_providers: list[object] = []
        self.injected: list[tuple[str, str]] = []
        self._seq = 0

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return self._cwd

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
        self.delegation_providers.append(provider)

    def on_unload(self, fn):
        pass

    def inject_message(self, content, *, session_key=""):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        payload = dict(args or {})
        self._seq += 1
        if name == "delegate_task":
            return json.dumps({"ok": True, "subagent_id": f"wx3-sa-{self._seq}"})
        if name in tools.TOOL_HANDLERS:
            return tools.TOOL_HANDLERS[name](payload, session_id=session_id)
        return json.dumps({"ok": False, "error": f"unknown tool {name}"})


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    home.mkdir(parents=True, exist_ok=True)
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.chdir(ws)

    loop_driver.reset_runtime_for_start()
    ctx = _Ctx(cwd=ws)
    init.register(ctx)
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx
    try:
        yield ctx
    finally:
        with contextlib.suppress(Exception):
            loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        tools.set_ctx(None)
        init._PLUGIN_CTX = None
        with contextlib.suppress(Exception):
            bus.close_pooled(bus.db_path())


def _tool(handler, args: dict, sid: str = PRIMARY) -> dict:
    out = handler(dict(args), session_id=sid)
    assert isinstance(out, str), out
    return json.loads(out)


def _conn(owner: str = PRIMARY):
    dbp = bus.db_path_for_owner(owner)
    return dbp, bus.connect(dbp)


def _query(sql: str, params: tuple = (), owner: str = PRIMARY) -> list[dict]:
    dbp, conn = _conn(owner)
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        bus.close_pooled(dbp)


def _loop_spec(scope_id: str, owner: str = PRIMARY) -> dict:
    rows = _query("SELECT loop_spec_json FROM scopes WHERE scope_id=?", (scope_id,), owner)
    assert rows, f"scope {scope_id!r} not found"
    return json.loads(rows[0]["loop_spec_json"] or "{}")


def _roster(scope_id: str, owner: str = PRIMARY) -> list[dict]:
    return _query(
        "SELECT role_name, role_profile, state, child_session FROM roster WHERE scope_id=? ORDER BY role_name",
        (scope_id,),
        owner,
    )


def _steps(scope_id: str, owner: str = PRIMARY) -> list[dict]:
    return _query(
        "SELECT step_id, name, role_profile, status, lane_key, depends_on_json, requires_verdict "
        "FROM steps WHERE scope_id=? ORDER BY step_id",
        (scope_id,),
        owner,
    )


# --------------------------------------------------------------------------- #
# 1. Auto selection — deterministic blast radius
# --------------------------------------------------------------------------- #


def test_auto_spellings_cover_unset_and_auto_only():
    for value in (None, "", "auto", "AUTO", " Auto ", "adaptive", "profile:auto"):
        assert profiles.is_auto_profile(value) is True, value
    for value in ("P5", "p12", "7", "squad", "Studio"):
        assert profiles.is_auto_profile(value) is False, value
    # The config key accepts auto without breaking the pinned-preset spellings.
    assert profiles.validate_profile_config("auto")[0] is True
    assert profiles.validate_profile_config("P6")[0] is False
    assert profiles.validate_profile_config(True)[0] is False


def test_estimate_profile_maps_blast_radius_to_the_ladder():
    single = profiles.estimate_profile("fix a typo in README.md")
    assert (single["profile"], single["band"]) == ("P3", "single")
    assert single["deterministic"] is True and single["ok"] is True
    assert single["seats"] == 3

    couple = profiles.estimate_profile(
        "add a pagination feature",
        paths=["packages/plugin/bus.py", "packages/plugin/tools.py"],
    )
    assert (couple["profile"], couple["band"]) == ("P5", "multi_file")
    assert couple["surfaces"] == ["plugin"]

    team = profiles.estimate_profile(
        "implement a feature across the plugin",
        paths=[f"packages/plugin/_bus/module_{i}.py" for i in range(6)],
    )
    assert (team["profile"], team["band"]) == ("P7", "multi_file")

    program = profiles.estimate_profile("add a wave of pagination across the plugin and the desktop cockpit")
    assert (program["profile"], program["band"]) == ("P9", "multi_surface")
    assert program["surfaces"] == ["desktop", "plugin"]

    studio = profiles.estimate_profile("rewrite the plugin, the desktop cockpit and the gateway api")
    assert (studio["profile"], studio["band"]) == ("P12", "multi_surface")


def test_estimate_profile_is_deterministic_for_the_same_inputs():
    first = profiles.estimate_profile("add tests for the claim wait queue", paths=["packages/plugin/_bus/claims.py"])
    second = profiles.estimate_profile("add tests for the claim wait queue", paths=["packages/plugin/_bus/claims.py"])
    assert first == second
    # A direct question with no file hints stays in the pocket.
    assert profiles.estimate_profile("why does the claim lease expire early?")["profile"] == "P3"


def test_index_repo_is_bounded_and_skips_vendor_trees(tmp_path):
    (tmp_path / "packages" / "plugin").mkdir(parents=True)
    (tmp_path / "packages" / "desktop").mkdir(parents=True)
    (tmp_path / "docs").mkdir()
    the_vendor = tmp_path / "node_modules" / "left-pad"
    the_vendor.mkdir(parents=True)
    (tmp_path / "packages" / "plugin" / "bus.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "packages" / "plugin" / "tools.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "packages" / "desktop" / "panel.js").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "docs" / "README.md").write_text("docs\n", encoding="utf-8")
    (the_vendor / "index.js").write_text("x = 1\n", encoding="utf-8")

    index = profiles.index_repo(str(tmp_path))
    assert index["ok"] is True
    assert index["surfaces"] == ["desktop", "docs", "plugin"]
    assert index["source_files"] == 4  # bus.py, tools.py, panel.js, docs/README.md
    assert "node_modules" not in json.dumps(index)

    # A missing root degrades to an empty index instead of raising.
    missing = profiles.index_repo(str(tmp_path / "nope"))
    assert missing["ok"] is False and missing["surfaces"] == []


def test_auto_team_plan_materialises_the_preset_composition():
    pocket = profiles.auto_team_plan("P3")
    assert [lane["name"] for lane in pocket["lanes"]] == ["builder-1"]
    assert [judge["name"] for judge in pocket["judges"]] == ["verifier-1"]
    assert pocket["first_turn"]["role"] == "coder"
    assert pocket["requires_coordinator_first"] is False

    squad = profiles.auto_team_plan("P5")
    assert [lane["name"] for lane in squad["lanes"]] == ["coder-1", "coder-2"]
    assert squad["first_turn"]["role"] == "coordinator"

    team = profiles.auto_team_plan("P7")
    assert len(team["lanes"]) == 3 and team["seats"] == 7


# --------------------------------------------------------------------------- #
# 2. Fused fast launch
# --------------------------------------------------------------------------- #


def test_fused_launch_opens_preflights_plans_and_dispatches_in_one_call(env):
    out = _tool(
        tools.hive_scope,
        {"action": "launch", "goal": "add a settings page with tests", "wait": False},
        PRIMARY,
    )
    assert out["ok"] is True, out
    assert out["action"] == "launch"
    scope_id = out["scope_id"]

    # Sized automatically as a Tier-1 Lean Direct Graph (v0.31.0 Cut 1).
    assert out["requested_profile"] == "primary_direct"
    assert out["profile"]["source"] == "primary_direct"
    assert out["profile"]["profile"] in profiles.PROFILE_NAMES
    assert _loop_spec(scope_id, PRIMARY)["profile"] == out["profile"]["profile"]
    assert _loop_spec(scope_id, PRIMARY)["ui_surface"] == out["profile"]["ui_surface"]

    # The 200 ms preflight already ran inside open; the launch reports it.
    assert out["preflight"]["ran"] is True
    assert out["preflight"]["cap_ms"] == 200

    # The initial DAG was planned from the preset: writer lanes + a dependent judge.
    steps = _steps(scope_id)
    planned = [s for s in steps if str(s["name"]) in set(out["team"]["lanes"]) | set(out["team"]["judges"])]
    assert planned, steps
    assert len(planned) == len(out["team"]["lanes"]) + len(out["team"]["judges"])
    judge = [s for s in planned if str(s["name"]).startswith("verifier")]
    assert judge and json.loads(judge[0]["depends_on_json"] or "[]"), judge

    # Turn 1 was dispatched by the same call: a live coordinator lane exists.
    assert out["dispatch"]["attempted"] is True
    assert out["dispatch"]["mode"] == "direct_spawn"
    assert out["dispatch"]["ok"] is True and out["dispatch"]["launched"] is True
    roster = _roster(scope_id)
    assert any(str(r["role_name"]) == "maker" for r in roster), roster
    assert "end your turn" in out["next"].lower()


def test_fused_launch_pocket_sizes_p3_and_dispatches_the_builder(env):
    out = _tool(tools.hive_scope, {"action": "launch", "goal": "fix a typo in README.md", "wait": False}, PRIMARY)
    assert out["ok"] is True, out
    assert out["profile"]["profile"] == "P3"
    assert out["profile"]["ui_surface"] == "status"
    assert out["team"]["lanes"] == ["maker"]
    assert out["plan"]["planned"] is True and len(out["plan"]["created_step_ids"]) == 2
    # A flat pocket has no coordinator seat, so Primary dispatches the builder lane itself
    # (v26.0 Wave 3.3 pocket allowance) instead of dead-ending on the Vision-Only guard.
    assert out["dispatch"]["attempted"] is True
    assert out["dispatch"]["ok"] is True, out["dispatch"]
    assert out["dispatch"]["mode"] == "direct_spawn"
    assert out["dispatch"]["launched"] is True
    assert out["dispatch"]["role"] == "coder" and out["dispatch"]["name"] == "maker"
    roster = _roster(out["scope_id"])
    assert any(str(r["role_name"]) == "maker" for r in roster), roster
    assert "end your turn" in out["next"].lower()


def test_pocket_primary_dispatches_its_specialist_directly(env):
    launch = _launch_pocket(env, auto_team=False)
    scope_id = launch["scope_id"]
    spawned = _tool(
        tools.hive_spawn,
        {"name": "builder-1", "role": "coder", "brief": "fix the README typo", "scope_id": scope_id},
        PRIMARY,
    )
    assert spawned["ok"] is True, spawned
    assert spawned["launched"] is True
    # The allowance is reported, not silent: the guard knew this was a pocket.
    assert spawned["pocket_allowance"]["profile"] == "P3"
    assert spawned["pocket_allowance"]["allowed"] is True
    assert spawned["pocket_allowance"]["live_specialists"] == 0


def test_pocket_refuses_lanes_past_its_specialist_seats(env):
    launch = _launch_pocket(env, auto_team=False)
    scope_id = launch["scope_id"]
    _seed_lane(scope_id, "builder-1", "coder", state="active")
    _seed_lane(scope_id, "verifier-1", "verifier", state="idle")
    out = _tool(
        tools.hive_spawn,
        {"name": "coder-2", "role": "coder", "brief": "one more lane", "scope_id": scope_id},
        PRIMARY,
    )
    assert out["ok"] is False, out
    assert out.get("error_code") == "pocket_full"
    assert out["pocket_allowance"]["live_specialists"] == 2
    assert out["pocket_allowance"]["allowance"] == 2


def test_coordinator_presets_keep_the_vision_only_guard(env):
    launch = _tool(
        tools.hive_scope,
        {"action": "launch", "goal": "add a settings page", "profile": "P5", "auto_team": False, "wait": False},
        PRIMARY,
    )
    scope_id = launch["scope_id"]
    blocked = _tool(
        tools.hive_spawn,
        {"name": "coder-1", "role": "coder", "brief": "build the settings page", "scope_id": scope_id},
        PRIMARY,
    )
    assert blocked["ok"] is False, blocked
    assert "Vision-Only" in blocked["error"]
    assert blocked.get("error_code") != "pocket_full"
    assert "pocket_allowance" not in blocked


def test_fused_launch_honours_an_explicit_profile_and_auto_team_false(env):
    out = _tool(
        tools.hive_scope,
        {"action": "launch", "goal": "add a settings page", "profile": "P7", "auto_team": False, "wait": False},
        PRIMARY,
    )
    assert out["ok"] is True, out
    assert out["profile"]["profile"] == "P7" and out["profile"]["source"] == "explicit"
    assert out["estimate"] is None
    assert out["plan"]["planned"] is False
    assert out["dispatch"]["mode"] == "none"
    assert _steps(out["scope_id"]) == []


def test_fused_launch_reuses_a_live_scope_without_replanning(env):
    first = _tool(tools.hive_scope, {"action": "launch", "goal": "add a settings page", "wait": False}, PRIMARY)
    before = _steps(first["scope_id"])
    second = _tool(tools.hive_scope, {"action": "launch", "goal": "add a settings page", "wait": False}, PRIMARY)
    assert second["ok"] is True
    assert second["scope_id"] == first["scope_id"]
    assert second.get("reused_existing") is True
    assert second["dispatch"]["mode"] == "already_running"
    assert _steps(first["scope_id"]) == before


# --------------------------------------------------------------------------- #
# 3. Live elastic promotion and retrenchment
# --------------------------------------------------------------------------- #


def test_promotion_only_climbs_the_chain_when_fanout_exceeds_seats():
    assert profiles.promotion_decision("P3", ready_fanout=2, active_seats=3)["promote"] is False
    up = profiles.promotion_decision("P3", ready_fanout=4, active_seats=3)
    assert (up["promote"], up["to"]) == (True, "P5")
    assert up["chain"] == ["P3", "P5", "P7", "P12"]

    # One rung per evaluation, and the ladder stops at P12.
    assert profiles.promotion_decision("P5", ready_fanout=9, active_seats=5)["to"] == "P7"
    assert profiles.promotion_decision("P7", ready_fanout=99, active_seats=1)["to"] == "P12"
    top = profiles.promotion_decision("P12", ready_fanout=99, active_seats=1)
    assert top["promote"] is False and "top" in top["reason"]

    # Presets outside the elastic chain never promote (no silent jumps to P16+).
    outside = profiles.promotion_decision("P16", ready_fanout=99, active_seats=1)
    assert outside["promote"] is False and outside["to"] == "P16"


def test_retrenchment_parks_or_retires_surplus_and_never_control_or_verify():
    lanes = [
        {"name": "coordinator", "role": "coordinator", "state": "active"},
        {"name": "verifier-1", "role": "verifier", "state": "idle"},
        {"name": "coder-1", "role": "coder", "state": "active"},
        {"name": "coder-2", "role": "coder", "state": "idle"},
        {"name": "coder-3", "role": "coder", "state": "done"},
        {"name": "coder-4", "role": "coder", "state": "idle"},
    ]
    busy = profiles.retrench_decision(lanes, profile="P3", ready_fanout=4)
    assert busy["park"] == [] and busy["retire"] == []
    assert busy["converging"] is False

    converged = profiles.retrench_decision(lanes, profile="P3", ready_fanout=0)
    assert converged["converging"] is True
    parked = {row["name"] for row in converged["park"]}
    retired = {row["name"] for row in converged["retire"]}
    kept = {row["name"] for row in converged["keep"]}
    assert "coordinator" in kept and "verifier-1" in kept  # control/verify never park
    assert "coder-1" in kept  # busy lanes are never parked mid-step
    assert "coder-3" in retired  # already finished -> retire, not park
    assert {"coder-2", "coder-4"} & (parked | retired)
    assert converged["surplus"] == 3

    # P5 keeps two worker seats, so one of the three extra coders survives.
    wider = profiles.retrench_decision(lanes, profile="P5", ready_fanout=0)
    assert wider["profile"] == "P5"
    assert len([row for row in wider["keep"] if row["role"] == "coder"]) >= 2


def test_elastic_resize_is_composable_and_idempotent_for_the_same_inputs():
    lanes = [{"name": "coder-1", "role": "coder", "state": "active"}]
    first = profiles.elastic_resize("P3", ready_fanout=7, active_seats=3, lanes=lanes)
    second = profiles.elastic_resize("P3", ready_fanout=7, active_seats=3, lanes=lanes)
    assert first == second
    assert first["promotion"]["promote"] is True
    assert first["profile"] == "P5"


def _launch_pocket(env, goal: str = "fix a typo in README.md", **extra) -> dict:
    return _tool(tools.hive_scope, {"action": "launch", "goal": goal, "wait": False, **extra}, PRIMARY)


def _seed_lane(scope_id: str, name: str, role: str, state: str = "idle", owner: str = PRIMARY) -> None:
    dbp, conn = _conn(owner)
    try:
        bus.roster_upsert(
            conn,
            scope_id,
            f"sess-{name}",
            role_name=name,
            role_profile=role,
            parent_session=owner,
            state=state,
        )
    finally:
        bus.close_pooled(dbp)


def _plan_lanes(scope_id: str, names: list[str], owner: str = PRIMARY) -> None:
    dbp, conn = _conn(owner)
    try:
        res = bus.plan_steps(
            conn,
            scope_id,
            [{"name": name, "role": "coder", "kind": "lane", "lane_key": name} for name in names],
            actor_session=owner,
        )
        assert res.get("ok") is True, res
    finally:
        bus.close_pooled(dbp)


def test_resize_promotes_on_ready_fanout_and_records_the_new_profile(env):
    launch = _launch_pocket(env, auto_team=False)
    assert launch["ok"] is True and launch["profile"]["profile"] == "P3"
    scope_id = launch["scope_id"]
    _plan_lanes(scope_id, [f"lane{i}" for i in range(5)])

    out = _tool(tools.hive_scope, {"action": "resize"}, PRIMARY)
    assert out["ok"] is True, out
    assert out["by"] == "owner"
    assert out["fanout"] == 5 and out["pending_steps"] == 5
    assert out["promotion"]["promote"] is True
    assert (out["from_profile"], out["profile"]) == ("P3", "P5")
    assert out["applied"]["promoted"] is True
    assert _loop_spec(scope_id, PRIMARY)["profile"] == "P5"
    assert _loop_spec(scope_id, PRIMARY)["profile_source"] == "elastic"

    # A dry run changes nothing but still reports the decision.
    dry = _tool(tools.hive_scope, {"action": "resize", "apply": False}, PRIMARY)
    assert dry["ok"] is True and dry["applied"]["promoted"] is False
    assert _loop_spec(scope_id, PRIMARY)["profile"] == "P5"


def test_resize_retrenches_surplus_lanes_at_convergence(env):
    launch = _launch_pocket(env, auto_team=False)
    scope_id = launch["scope_id"]
    _seed_lane(scope_id, "coordinator", "coordinator", state="active")
    _seed_lane(scope_id, "verifier-1", "verifier", state="idle")
    for idx in range(1, 5):
        _seed_lane(scope_id, f"coder-{idx}", "coder", state="idle")

    out = _tool(tools.hive_scope, {"action": "resize", "converging": True}, PRIMARY)
    assert out["ok"] is True, out
    assert out["retrenchment"]["converging"] is True
    parked = {row["name"] for row in out["retrenchment"]["park"]}
    retired = {row["name"] for row in out["retrenchment"]["retire"]}
    assert parked | retired, out["retrenchment"]
    assert {"coordinator", "verifier-1"}.isdisjoint(parked | retired)

    after = {str(row["role_name"]): str(row["state"]) for row in _roster(scope_id)}
    assert after["coordinator"] == "active"
    for name in parked:
        assert after.get(name) == "sleeping", after
    for name in retired:
        assert after.get(name) == "retired", after


def test_resize_is_owner_or_coordinator_only(env):
    launch = _launch_pocket(env, auto_team=False)
    scope_id = launch["scope_id"]
    _seed_lane(scope_id, "coder-9", "coder", state="idle")
    # A live worker lane resolves to this scope, so the refusal is authorization, not lookup.
    out = _tool(tools.hive_scope, {"action": "resize"}, "sess-coder-9")
    assert out["ok"] is False
    assert out.get("error_code") == "unauthorized"
    assert "coordinator" in out["error"].lower()


# --------------------------------------------------------------------------- #
# 4. Commands: fused /swarm and /swarm resize
# --------------------------------------------------------------------------- #


def test_swarm_command_hands_goal_and_workspace_facts_to_primary(env):
    handler = init._commands._make_swarm_launch_handler(env)
    out = handler("add a settings page with tests", session_key="key-w31", session_id="sess-w31")
    assert "launch queued" in out.lower(), out
    assert "Primary" in out and "Workspace facts" in out, out
    # Wave 29.3: Python no longer guesses a profile or spawns @coordinator before Primary reasons.
    scopes = _query("SELECT scope_id FROM scopes WHERE owner_session=?", ("sess-w31",), owner="sess-w31")
    assert scopes == [], scopes
    assert env.injected, "Primary turn was not delivered"
    content = env.injected[-1][1]
    assert "add a settings page with tests" in content
    assert "<workspace_facts>" in content and "</workspace_facts>" in content
    assert "hive_scope(action='launch'" in content and "needs_coordinator" in content
    assert "already launched" not in content


def test_swarm_help_stays_one_word_per_intention():
    """Elastic sizing rides the fused /swarm launch; help stays one line per intention."""
    usage = commands._swarm_usage()
    assert commands._CANONICAL_VERBS == (
        "status", "history", "stop", "pause", "resume", "undo", "harvest", "export", "import", "help",
    )
    assert usage.count("\n") <= 14, usage
    assert "resize" not in usage
    # A verb only wins when it is the whole argument, so real goals still launch.
    assert commands._split_verb("resize the onboarding flow") == ("", False)
    assert commands._split_verb("status") == ("status", False)
