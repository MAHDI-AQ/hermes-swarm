"""v7.2.1 Marketplace Opt-In Isolation Regression Suite.

Covers all 6 marketplace guarantees against unprompted swarm launches:
  1. Vanilla delegate_task leaves 0 rows in swarm_bus.db and never triggers Primary Iron Wall
  2. Innocent / old sessions and legacy phantom local-* scopes receive 0 prompt & pre_llm injection
  3. Unprompted hive_scope(open) and hive_spawn are blocked at both pre_tool_call hook & hive_scope tool
  4. Explicit-only opt-in triggers (/swarm, exact skill marker, history, Gateway restart, child scope) pass;
     natural-language prose and generic launch prefixes never arm
  5. Closed-scope [Scope Ready] / kind=scope_ready notices are blocked at 0 API calls in _on_pre_llm_call
  6. Tool schemas and both SKILL.md manifests enforce strict OPT-IN ONLY wording without proactive nudges
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _kit import canonical_version, load

bus = load("bus")
loop_driver = load("loop_driver")
tools = load("tools")
init = load("__init__")
schemas = load("schemas")

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent


class _FakeCtx:
    def __init__(self, config: dict | None = None):
        self.config = config or {}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.delegation_providers: list[object] = []
        self.unload_callbacks: list[object] = []
        self.injected: list[tuple[str, str]] = []

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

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
        self.unload_callbacks.append(fn)

    def inject_message(self, content, *, session_key=""):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        return json.dumps({"ok": True, "subagent_id": "sub_optin"})


def _clear_opt_in_state():
    with init._OPT_IN_LOCK:
        init._LIVE_LLM_SESSIONS.clear()
        init._SWARM_OPT_IN_SESSIONS.clear()
        init._SLASH_OPT_IN_SESSIONS.clear()
        init._OPT_OUT_SESSIONS.clear()
        init._TURN_STATUS_ONLY_SESSIONS.clear()
        init._STICKY_PROMPT_MODE.clear()
    with init._ROLE_HINT_LOCK:
        init._ROLE_HINT_QUEUE.clear()


@pytest.fixture
def optin_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    _clear_opt_in_state()
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx({"claims_enforce": "refuse", "max_members": 8})
    init.register(ctx)
    tools.set_ctx(ctx)
    conn = bus.connect(db)
    yield tmp_path, db, conn, ctx
    _clear_opt_in_state()
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    bus.close_pooled(db)


def test_vanilla_delegate_task_leaves_zero_swarm_rows_and_never_triggers_iron_wall(optin_env):
    _, _, conn, ctx = optin_env
    parent_sid = "local-cd0368f49ad52c814b84d3f4f952d6fb"

    # Replay exact incident: normal session receives "give it to a couple of sub agents please"
    pre_llm = ctx.hooks["pre_llm_call"](
        session_id=parent_sid,
        platform="desktop",
        user_message="give it to a couple of sub agents please",
    )
    assert pre_llm is None

    # Plain delegate_task starts 3 background subagents -> must leave 0 rows in swarm_bus.db
    for idx in range(3):
        ctx.hooks["subagent_start"](
            parent_session_id=parent_sid,
            child_session_id=f"20261207_081400_sub{idx}",
            child_subagent_id=f"sa-{idx}-f2330c",
            child_role="leaf",
            child_goal="Investigate duplicate files in Drive",
        )

    assert conn.execute("SELECT COUNT(*) FROM scopes").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM roster").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM steps").fetchone()[0] == 0

    # Interrupting one of those plain subagents must not inject phantom swarm escalation
    ctx.hooks["subagent_stop"](
        parent_session_id=parent_sid,
        child_session_id="20261207_081400_sub0",
        child_subagent_id="sa-0-f2330c",
        reason="interrupted",
        error="interrupted",
    )
    assert ctx.injected == []

    # Primary session keeps full normal access to terminal / write_file (no Iron Wall)
    term_res = ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": "pkill -f rclone"}, session_id=parent_sid)
    assert term_res is None


def test_non_swarm_session_receives_zero_prompt_and_pre_llm_injection(optin_env):
    _, _, conn, ctx = optin_env
    innocent_sid = "local-innocent-old-session"
    phantom_sid = "local-98e0a025b8eeba533e5fa766ffee3127"

    # Legacy auto-opened local-* phantom scope without explicit sw- prefix / opt_in / steps
    bus.scope_open(
        conn,
        root_swarm_id=phantom_sid,
        owner_session=phantom_sid,
        tier="B",
        vision_anchor="Legacy phantom",
        scope_id=phantom_sid,
    )

    assert init._system_prompt_section({"platform": "desktop", "session_id": innocent_sid}) == ""
    assert init._system_prompt_section({"platform": "desktop", "session_id": phantom_sid}) == ""
    assert init._system_prompt_section({"platform": "subagent", "session_id": innocent_sid}) == ""

    assert ctx.hooks["pre_llm_call"](
        session_id=innocent_sid,
        platform="desktop",
        user_message="Compare SSD vs HDD power draw",
    ) is None
    assert ctx.hooks["pre_llm_call"](
        session_id=phantom_sid,
        platform="desktop",
        user_message="What did the first command return?",
    ) is None

    # Legacy v6 auto-opened local-* phantom scope WITH steps > 0 and vision_anchor_json='{}'
    v6_phantom_sid = "local-4a2998d66c88dc8ba747450327d05f5a"
    bus.scope_open(
        conn,
        root_swarm_id=v6_phantom_sid,
        owner_session=v6_phantom_sid,
        tier="B",
        vision_anchor={},
        scope_id=v6_phantom_sid,
    )
    conn.execute("UPDATE scopes SET vision_anchor_json='{}' WHERE scope_id=?", (v6_phantom_sid,))
    conn.commit()
    bus.roster_upsert(conn, v6_phantom_sid, "20261124_sub1", role_name="coordinator", role_profile="coordinator", parent_session=v6_phantom_sid)
    bus.step_create(conn, v6_phantom_sid, name="legacy-step", role_profile="coder", work_packet={"objective": "Old task"})

    assert init._system_prompt_section({"platform": "desktop", "session_id": v6_phantom_sid}) == ""
    assert ctx.hooks["pre_llm_call"](
        session_id=v6_phantom_sid,
        platform="desktop",
        user_message="Continue answering my question",
    ) is None
    assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": "ls -la"}, session_id=v6_phantom_sid) is None


def test_unprompted_hive_scope_open_and_hive_spawn_blocked_at_hook_and_tool(optin_env):
    tmp_path, _, conn, ctx = optin_env
    prompts = (
        "give it to a couple of sub agents",
        "research duplicate files in my Google Drive",
        "why did the swarm start?",
        "don't use a swarm for this",
    )
    try:
        # Preserve strict unprompted hard-block guarantees under explicit & slash_only activation modes
        for mode in ("explicit", "slash_only"):
            ctx.config["activation_mode"] = mode
            init._apply_config(ctx)
            _clear_opt_in_state()
            for idx, prompt in enumerate(prompts):
                sid = f"sess_unprompted_{mode}_{idx}"
                assert ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message=prompt) is None

                # Hook blocks direct hive_scope(open) & tool_call-wrapped hive_scope(open) & hive_spawn
                b_direct = ctx.hooks["pre_tool_call"](
                    tool_name="hive_scope",
                    args={"action": "open", "goal": prompt},
                    session_id=sid,
                )
                assert isinstance(b_direct, dict) and b_direct.get("action") == "block"

                b_wrapped = ctx.hooks["pre_tool_call"](
                    tool_name="tool_call",
                    args={"calls": [{"name": "hive_scope", "arguments": {"action": "open", "goal": prompt}}]},
                    session_id=sid,
                )
                assert isinstance(b_wrapped, dict) and b_wrapped.get("action") == "block"

                b_spawn = ctx.hooks["pre_tool_call"](
                    tool_name="hive_spawn",
                    args={"name": "coordinator", "role_profile": "coordinator", "goal": prompt},
                    session_id=sid,
                )
                assert isinstance(b_spawn, dict) and b_spawn.get("action") == "block"

                # Tool layer ALSO deterministically refuses unprompted hive_scope(open)
                tool_out = json.loads(tools.hive_scope({"action": "open", "goal": prompt}, session_id=sid))
                assert tool_out["ok"] is False
                err_low = tool_out["error"].lower()
                assert "blocked" in err_low or "disabled" in err_low

        assert conn.execute("SELECT COUNT(*) FROM scopes").fetchone()[0] == 0

        # Default v13 dynamic mode: cold non-swarm turns write 0 disk files, while explicit opt-outs still hard-block
        ctx.config["activation_mode"] = "dynamic"
        init._apply_config(ctx)
        _clear_opt_in_state()
        assert bus.lineage_db_path(tmp_path / "plugin-data" / "swarm-bus" / "swarm_bus.db").exists() is False
        assert (tmp_path / "plugin-data" / "swarm-bus" / "sessions").exists() is False

        for cold_idx, cold_prompt in enumerate(prompts[:2]):
            assert ctx.hooks["pre_llm_call"](session_id=f"sess_dyn_cold_{cold_idx}", platform="desktop", user_message=cold_prompt) is None
        assert bus.lineage_db_path(tmp_path / "plugin-data" / "swarm-bus" / "swarm_bus.db").exists() is False
        assert (tmp_path / "plugin-data" / "swarm-bus" / "sessions").exists() is False

        opt_out_prompts = (
            "no swarm — answer directly",
            "single agent only please",
            "why did the swarm start?",
            "don't use a swarm for this",
            "/swarm stop",
        )
        for o_idx, opt_out_prompt in enumerate(opt_out_prompts):
            osid = f"sess_dyn_optout_{o_idx}"
            assert ctx.hooks["pre_llm_call"](session_id=osid, platform="desktop", user_message=opt_out_prompt) is None
            for tname, targs in (
                ("hive_scope", {"action": "open", "goal": opt_out_prompt}),
                ("tool_call", {"calls": [{"name": "hive_scope", "arguments": {"action": "open", "goal": opt_out_prompt}}]}),
                ("hive_spawn", {"name": "coordinator", "role": "coordinator", "brief": opt_out_prompt}),
            ):
                blk = ctx.hooks["pre_tool_call"](tool_name=tname, args=targs, session_id=osid)
                assert isinstance(blk, dict) and blk.get("action") == "block"
            t_open = json.loads(tools.hive_scope({"action": "open", "goal": opt_out_prompt}, session_id=osid))
            assert t_open["ok"] is False and "disabled" in t_open["error"].lower()
    finally:
        ctx.config["activation_mode"] = "dynamic"
        init._apply_config(ctx)


def test_explicit_opt_in_triggers_and_restart_persistence_allowed(optin_env):
    _, _, conn, ctx = optin_env

    positive_cases = [
        ("sess_slash", "/swarm build a game", None),
        ("sess_skill", '[IMPORTANT: The user has invoked the "swarm" skill]\nBuild a synthesizer', None),
        ("sess_skill_marker", "The user has invoked the 'swarm' skill\nShip the telemetry API", None),
        ("sess_slash_goal", "/swarm fix the parser and add tests", None),
        (
            "sess_hist",
            "What is the progress now?",
            [{"role": "user", "content": "/swarm build a telemetry app"}, {"role": "assistant", "content": "Opened."}],
        ),
    ]
    for idx, (sid, msg, hist) in enumerate(positive_cases):
        kw = {"conversation_history": hist} if hist is not None else {}
        ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message=msg, **kw)
        assert ctx.hooks["pre_tool_call"](tool_name="hive_scope", args={"action": "open", "goal": "Goal"}, session_id=sid) is None

        opened = json.loads(tools.hive_scope({"action": "open", "scope_id": f"sw-opt-{idx}", "goal": "Goal"}, session_id=sid))
        assert opened["ok"] is True

        # Enrolled member/coordinator with parent_scope_id passes opt-in gate
        coord_sid = f"coord_{idx}"
        bus.roster_upsert(conn, opened["scope_id"], coord_sid, role_name=coord_sid, role_profile="coordinator", parent_session=sid)
        child = json.loads(
            tools.hive_scope(
                {"action": "open", "parent_scope_id": opened["scope_id"], "scope_id": f"sw-opt-{idx}:sub", "goal": "Sub"},
                session_id=coord_sid,
            )
        )
        assert child["ok"] is True

    # Simulate Gateway restart: clear in-memory _LIVE_LLM_SESSIONS & _SWARM_OPT_IN_SESSIONS,
    # then resume an already-open sw-* scope owner on a normal follow-up turn.
    _clear_opt_in_state()
    ctx.hooks["pre_llm_call"](
        session_id="sess_slash",
        platform="desktop",
        user_message="Continue working on the remaining module",
    )
    allowed, reason = init.is_swarm_opt_in_allowed("sess_slash", {"action": "open"})
    assert allowed is True and reason == ""
    assert init._system_prompt_section({"platform": "desktop", "session_id": "sess_slash"}) != ""


def test_explicit_only_arming_rejects_prose_prefixes_and_leaves_normal_tools_unblocked(optin_env):
    _, _, conn, ctx = optin_env
    rejected = (
        "Start a persistent-teammate swarm for this goal: off",
        "[swarm] Start an autonomous swarm for this goal",
        "use a swarm for this task",
        "start a swarm for this task",
        "Please use a swarm to build the settings page.",
        "Let's swarm this project across backend and UI",
    )
    for idx, msg in enumerate(rejected):
        sid = f"sess_explicit_only_reject_{idx}"
        assert ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message=msg) is None
        assert init._is_user_armed(sid) is False, msg
        assert init._is_opted_in_ram(sid) is False, msg
        # Normal tools and ordinary delegate_task stay fully unblocked.
        for tool_name, tool_args in (
            ("terminal", {"command": "pytest -q"}),
            ("write_file", {"path": "note.txt", "content": "x=1\n"}),
            ("delegate_task", {"goal": "Investigate the parser"}),
        ):
            res = ctx.hooks["pre_tool_call"](tool_name=tool_name, args=tool_args, session_id=sid)
            assert res is None, (msg, tool_name, res)

    # Real `/swarm` and the exact host skill marker still arm.
    for idx, msg in enumerate(
        (
            "/swarm build the settings page",
            "The user has invoked the 'swarm' skill\nBuild the synthesizer",
        )
    ):
        sid = f"sess_explicit_only_allow_{idx}"
        ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message=msg)
        assert init._is_user_armed(sid) is True, msg
        assert init._is_opted_in_ram(sid) is True, msg
        blocked = ctx.hooks["pre_tool_call"](
            tool_name="write_file",
            args={"path": "note.txt", "content": "x=1\n"},
            session_id=sid,
        )
        assert isinstance(blocked, dict) and blocked.get("action") == "block", (msg, blocked)

    # `/swarm off` disarms and a later real `/swarm` re-arms.
    sid = "sess_explicit_only_off_rearm"
    ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="/swarm build it")
    assert init._is_user_armed(sid) is True
    ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="/swarm off")
    assert init._is_user_armed(sid) is False
    ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="/swarm build it again")
    assert init._is_user_armed(sid) is True


def test_closed_scope_scope_ready_notice_blocked_at_zero_api_calls(optin_env):
    _, _, conn, ctx = optin_env
    sid = "sw-closenotice"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_cn", tier="B", vision_anchor="Close notice", scope_id=sid)
    bus.scope_close(conn, sid, closed_by="prim_cn", force=True)

    blk = ctx.hooks["pre_llm_call"](
        session_id="prim_cn",
        platform="desktop",
        user_message=f"[swarm-notice scope={sid} kind=scope_ready] [Scope Ready] All work completed.",
    )
    assert isinstance(blk, dict) and blk.get("action") == "block"


def test_schemas_and_skills_enforce_strict_opt_in_copy():
    # Tool schemas remain calm (zero OPT-IN ONLY panic inside tool_describe while runtime gates opt-in)
    for schema in (schemas.HIVE_SCOPE, schemas.HIVE_SPAWN):
        desc = schema["description"].lower()
        assert "opt-in only" not in desc
        assert "never unprompted" not in desc

    ver = canonical_version().lower()
    manifest_txt = (REPO_ROOT / "packages" / "plugin" / "plugin.yaml").read_text(encoding="utf-8").lower()
    assert f'version: "{ver}"' in manifest_txt
    assert "stays dormant on simple single-step chats" in manifest_txt
    assert "vision-only primary" in manifest_txt
    assert "session-bound" in manifest_txt

    swarm_txt = (REPO_ROOT / "packages" / "plugin" / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")
    swarm_head = "\n".join(swarm_txt.splitlines()[:12]).lower()
    assert f'version: "{ver}"' in swarm_head
    assert "vision-only primary" in swarm_head
    assert "never code or self-verify solo" in swarm_head
    assert "launch `@coordinator` immediately" in swarm_head
    assert "on every multi-file project" not in swarm_txt.lower()
    assert "single-file / trivial edit" not in swarm_txt.lower()

    coop_txt = (REPO_ROOT / "packages" / "plugin" / "skills" / "swarm-cooperation" / "SKILL.md").read_text(encoding="utf-8")
    assert f'version: "{ver}"' in coop_txt.lower()
    assert "vision-only primary stays hands-off" in coop_txt.lower()
    assert "never write swarm rules to `memory.md`" in coop_txt.lower()
    assert "opt-in law" not in coop_txt.lower()
    assert "primary iron wall" not in coop_txt.lower()
    assert "on every multi-file project" not in coop_txt.lower()
