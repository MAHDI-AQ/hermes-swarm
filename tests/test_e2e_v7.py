"""End-to-end integration test:
register(ctx) -> /swarm -> hive_scope(plan) -> hive_spawn -> hooks (subagent_start,
pre_tool_call, transform_terminal_output, post_tool_call, post_api_request,
api_request_error, pre_verify, subagent_stop) -> hive_submit -> board_state & plugin_api.
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest
from _kit import load

init = load("__init__")
bus = load("bus")
tools = load("tools")
board_state = load("board_state")
plugin_api = load("dashboard.plugin_api")


class FakePluginContext:
    def __init__(self, config: dict | None = None):
        self.config = config or {}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.delegation_providers: list[object] = []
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
        self.delegation_providers.append(provider)

    def inject_message(self, content, *, session_key=""):
        self.injected = getattr(self, "injected", [])
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        args = args or {}
        if name == "delegate_task":
            return json.dumps({"ok": True, "subagent_id": "sub_e2e_delegated"})
        if name in tools.TOOL_HANDLERS:
            return tools.TOOL_HANDLERS[name](args, session_id=session_id)
        return json.dumps({"ok": False, "error": f"unknown tool {name}"})


def test_full_v7_e2e_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    primary_sess = "sess_primary_e2e"
    monkeypatch.setenv("HERMES_SESSION_ID", primary_sess)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)

    ctx = FakePluginContext(config={"claims_enforce": "refuse", "max_members": 4})
    init.register(ctx)

    # Verify registration counts (9 static v12 public tools; legacy tools stay callable on tools.LEGACY_TOOL_HANDLERS)
    assert {t["name"] for t in ctx.tools} == {
        "hive_submit",
        "hive_inbox",
        "hive_post",
        "hive_memory",
        "hive_artifact",
        "hive_task",
        "hive_review",
        "hive_scope",
        "hive_spawn",
    }
    assert set(tools.LEGACY_TOOL_HANDLERS) == {"hive_wake", "hive_claim", "hive_escalate"}
    assert len(ctx.hooks) == 21
    # v28 Wave 28.1B: conversation-room / lane-env bindings must die with their session, so the
    # host's delete and finalize events are part of the registered contract too.
    assert {"on_session_reset", "on_session_delete", "on_session_finalize"} <= set(ctx.hooks)
    assert "swarm-status" in ctx.commands
    assert "swarm" in ctx.commands, "the /swarm entry point the skills advertise must be registered"
    assert "swarm" in ctx.skills
    assert "swarm-cooperation" in ctx.skills
    assert "hermes-swarm" in ctx.prompt_sections

    # 1. Utility /swarm-status command reports status cleanly without creating orphan scope -> Primary opens real scope
    cmd_out = ctx.commands["swarm-status"]["fn"]("status")
    assert "swarm" in cmd_out.lower()
    assert not bus.db_path().endswith("missing")

    # Simulate user invoking /swarm before Primary opens scope
    assert (
        ctx.hooks["pre_llm_call"](
            session_id=primary_sess,
            platform="desktop",
            user_message="/swarm Build checkout endpoint",
        )
        is None
    )

    conn = bus.connect(db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM scopes").fetchone()[0] == 0
        opened = json.loads(
            tools.hive_scope(
                {"action": "open", "tier": "B", "goal": "Build checkout endpoint"},
                session_id=primary_sess,
            )
        )
        assert opened["ok"] is True
        sid = bus.scope_of_session(conn, primary_sess, prefer_owned=True)
        assert sid == opened["scope_id"]
        sc = bus.scope_get(conn, sid)
        root = sc["root_swarm_id"]

        # 2. Mandatory @coordinator at root -> @coordinator spawns checkout-api coder & attaches child session
        sp_coord = json.loads(
            tools.hive_spawn(
                {
                    "scope_id": sid,
                    "name": "coordinator",
                    "role_profile": "coordinator",
                    "brief": "Coordinate checkout endpoint implementation and verification.",
                },
                session_id=primary_sess,
            )
        )
        assert sp_coord["ok"] is True
        coord_row = conn.execute("SELECT subagent_id FROM roster WHERE scope_id=? AND role_name='coordinator'", (sid,)).fetchone()
        coord_sess = "sess_coord_e2e"
        ctx.hooks["subagent_start"](
            parent_session_id=primary_sess,
            child_session_id=coord_sess,
            child_subagent_id=str(coord_row["subagent_id"] or ""),
            child_role="coordinator",
            child_goal="Coordinate checkout endpoint",
        )
        # Direct specialist spawn by Primary once @coordinator exists redirects cleanly
        direct_blk = json.loads(
            tools.hive_spawn(
                {"scope_id": sid, "name": "rogue-coder", "role_profile": "coder", "goal": "Bypass"},
                session_id=primary_sess,
            )
        )
        assert direct_blk["ok"] is False and "hive_post" in direct_blk["error"]

        sp = json.loads(
            tools.hive_spawn(
                {
                    "scope_id": sid,
                    "name": "checkout-api",
                    "role_profile": "coder",
                    "goal": "Implement checkout POST",
                    "allowed_paths": [str(tmp_path / "checkout.py")],
                    "durable": True,
                },
                session_id=coord_sess,
            )
        )
        assert sp["ok"] is True

        # 3. Subagent start attaches child session & claims step + pre-bound allowed_paths
        child_sess = "sess_coder_e2e"
        ctx.hooks["subagent_start"](
            parent_session_id=coord_sess,
            child_session_id=child_sess,
            child_subagent_id="sub_e2e_1",
            child_role="checkout-api",
            child_goal="Implement checkout POST",
        )

        # Prompt section shows live scope for both coordinator and coder
        assert init._system_prompt_section({"session_id": primary_sess})
        assert init._system_prompt_section({"session_id": child_sess})

        # 4. Coder writes allowed path, runs test via hooks, records telemetry
        target_py = tmp_path / "checkout.py"
        assert ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": str(target_py)}, session_id=child_sess) is None
        target_py.write_text("def checkout(): return 200\n", encoding="utf-8")
        ctx.hooks["post_tool_call"](
            tool_name="write_file", args={"path": str(target_py)}, result="ok", session_id=child_sess, tool_call_id="w1", status="ok"
        )
        ctx.hooks["transform_terminal_output"](command="pytest -q", output="1 passed", returncode=0, tool_call_id="t1")
        ctx.hooks["post_tool_call"](
            tool_name="terminal", args={"command": "pytest -q"}, result="1 passed", session_id=child_sess, tool_call_id="t1", status="ok"
        )

        # Telemetry hooks (post_api_request + api_request_error) including float cost_usd (#47 item 7)
        ctx.hooks["post_api_request"](
            session_id=child_sess,
            model="gpt-5-mini",
            provider="openai",
            usage={"input_tokens": 1200, "output_tokens": 300, "estimated_cost_usd": 0.0125},
        )
        ctx.hooks["api_request_error"](
            session_id=child_sess, model="gpt-5-mini", provider="openai", status_code=429, reason="rate_limit"
        )
        lt = init.get_live_telemetry(root)
        assert lt["totals"]["api_calls"] >= 1
        assert lt["totals"]["api_errors"] >= 1
        assert lt["totals"]["rate_limit_429s"] >= 1
        assert lt["totals"]["cost_usd"] == pytest.approx(0.0125)

        # 5. Coder submits & passes pre_verify & subagent_stop
        step_row = conn.execute("SELECT step_id FROM steps WHERE scope_id=? AND child_session=?", (sid, child_sess)).fetchone()
        assert step_row is not None
        sub = json.loads(
            tools.hive_submit(
                {
                    "scope_id": sid,
                    "step_id": step_row["step_id"],
                    "status": "done",
                    "summary": "Checkout implemented",
                    "files_changed": [str(target_py)],
                    "evidence_refs": ["pytest -q"],
                },
                session_id=child_sess,
            )
        )
        assert sub["ok"] is True
        assert ctx.hooks["pre_verify"](session_id=child_sess, coding=True, final_response="Done", changed_paths=[str(target_py)]) is None
        ctx.hooks["subagent_stop"](
            parent_session_id=coord_sess, child_session_id=child_sess, child_role="checkout-api", child_status="completed"
        )

        # 6. Board state & plugin_api reflect full run
        bs = board_state.state_payload(conn, root, viewer=primary_sess)
        assert bs["v"] == 3
        api_state = plugin_api.state(viewer=primary_sess, swarm=root)
        assert api_state["ok"] is True
        api_tel = plugin_api.telemetry(viewer=primary_sess, scope_id=sid)
        assert api_tel["ok"] is True
        assert api_tel["totals"]["cost"] >= 0.0125
    finally:
        tools.set_ctx(None)
        init._PLUGIN_CTX = None
        bus.close_pooled(db)


def test_wave3_self_explaining_prompts_and_swarm_command(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SESSION_ID", "sess_primary_prompts")
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    loop_driver = load("loop_driver")

    conn = bus.connect(db)
    try:
        sc = bus.scope_open(conn, root_swarm_id="sw_prompt", owner_session="sess_primary_prompts", tier="C", vision_anchor="Prompt check", scope_id="sw_prompt")
        sid = sc["scope_id"]
        for role in ("coordinator", "lead"):
            st = bus.step_create(conn, sid, name=f"{role}-step", role_profile=role, work_packet={"objective": f"Coordinate {role}"})
            pkt = loop_driver.compile_work_packet(conn, sid, st)
            assert "coordinating this team" in pkt
            assert "COORDINATOR PLAYBOOK" not in pkt
            assert "hive_wake" not in pkt
            for kw in ("hive_scope", "hive_spawn", "hive_post", "workstream", "retire"):
                assert kw in pkt
            # Iter 1-3 added concise safety/DAG/Windows hints (~1234 tok); keep bounded under 1400.
            assert len(pkt) // 4 <= 1400

        st_br = bus.step_create(conn, sid, name="env-briefer", role_profile="briefer", work_packet={"objective": "Scout repo"})
        br_pkt = loop_driver.compile_work_packet(conn, sid, st_br)
        assert "read-only" in br_pkt.lower() and "hive_submit" in br_pkt
        assert len(br_pkt) // 4 <= 1200

        st_leaf = bus.step_create(conn, sid, name="leaf-step", role_profile="coder", work_packet={"objective": "Write x.py"})
        leaf_pkt = loop_driver.compile_work_packet(conn, sid, st_leaf)
        assert "COORDINATOR PLAYBOOK" not in leaf_pkt
        assert "hive_scope" not in leaf_pkt and "hive_spawn" not in leaf_pkt
        assert len(leaf_pkt) // 4 <= 1200

        # Root vs subagent prompt section (v9 strict opt-in: empty unless session owns/belongs to open sw-* scope)
        assert init._system_prompt_section({"platform": "desktop"}) == ""
        assert init._system_prompt_section({"platform": "desktop", "session_id": "innocent_no_swarm"}) == ""
        root_sec = init._system_prompt_section({"platform": "desktop", "session_id": "sess_primary_prompts"})
        assert root_sec and len(root_sec) <= 1200
        assert "@coordinator" in root_sec.lower()
        assert "end your turn" in root_sec.lower()
        assert "hive_scope(action='close')" in root_sec
        assert not re.search(r"\b(?:CEO|CTO)\b", root_sec)
        assert init._system_prompt_section({"platform": "subagent", "session_id": "sess_primary_prompts"}) == ""

        # /swarm-status utility command: help prints usage; colon ref inspects scope status without injecting
        ctx = FakePluginContext()
        init.register(ctx)
        usage = ctx.commands["swarm-status"]["fn"]("help")
        assert "/swarm status" in usage and "/swarm-status" not in usage

        # Scope status ref with colon resolves cleanly (does NOT queue another kickoff)
        child = bus.scope_open(
            conn, root_swarm_id="sw_prompt", parent_scope_id=sid, owner_session="coord_child", tier="B", vision_anchor="Sub", scope_id="sw-abc:12345678"
        )
        prev_len = len(ctx.injected)
        status_out = ctx.commands["swarm-status"]["fn"](child["scope_id"])
        assert len(ctx.injected) == prev_len
        assert "sw-abc:12345678" in status_out
    finally:
        tools.set_ctx(None)
        init._PLUGIN_CTX = None
        bus.close_pooled(db)


def test_public_release_zero_ceo_cto_surface(tmp_path, monkeypatch):
    import re
    from pathlib import Path

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    schemas = load("schemas")
    loop_driver = load("loop_driver")
    repo_root = Path(__file__).resolve().parent.parent
    bad_re = re.compile(r"\b(CEO|CTO)\b")

    conn = bus.connect(db)
    try:
        sc = bus.scope_open(conn, root_swarm_id="sw_clean", owner_session="primary", tier="C", vision_anchor="Clean", scope_id="sw_clean")
        packets = []
        for role in ("coordinator", "lead", "briefer", "coder"):
            st = bus.step_create(conn, sc["scope_id"], name=f"{role}-1", role_profile=role, work_packet={"objective": f"Do {role}"})
            packets.append((f"packet:{role}", loop_driver.compile_work_packet(conn, sc["scope_id"], st)))
    finally:
        bus.close_pooled(db)

    surfaces = [
        ("_ROOT_PROMPT_PREFIX", init._ROOT_PROMPT_PREFIX),
        ("_SWARM_LAUNCH_TEXT", init._SWARM_LAUNCH_TEXT),
        ("SKILL.md", (repo_root / "skills" / "swarm-cooperation" / "SKILL.md").read_text(encoding="utf-8")),
        ("schemas.py", json.dumps(schemas.ALL_SCHEMAS)),
        ("plugin.js", (repo_root / "desktop" / "plugin.js").read_text(encoding="utf-8")),
        ("ARCHITECTURE.md", (repo_root / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")),
        ("BOARD-API.md", (repo_root / "docs" / "BOARD-API.md").read_text(encoding="utf-8")),
        *packets,
    ]
    for label, text in surfaces:
        assert not bad_re.search(text), f"Corporate slop CEO/CTO found in {label}"


def test_swarm_command_and_notify_parent_route_via_session_key(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    loop_driver = load("loop_driver")

    ctx = FakePluginContext()
    init.register(ctx)
    handler = ctx.commands["swarm-status"]["fn"]

    conn = bus.connect(db)
    try:
        # 1. Free-form text to /swarm-status returns usage without creating orphan scopes
        out_help = handler(
            "Build pulse",
            session_key="agent:main:local:dm:local-xyz",
            session_id="local-xyz",
        )
        assert "/swarm" in out_help
        assert conn.execute("SELECT COUNT(*) FROM scopes").fetchone()[0] == 0

        # 2. Env setup: HERMES_SESSION_KEY persists on hive_scope(open); /swarm-status resolves via HERMES_SESSION_ID
        monkeypatch.setenv("HERMES_SESSION_ID", "local-env")
        monkeypatch.setenv("HERMES_SESSION_KEY", "agent:main:local:dm:local-env")

        # 3. Opted-in hive_scope(open) persists owner_route_key from HERMES_SESSION_KEY; /swarm-status status resolves via HERMES_SESSION_ID
        assert (
            ctx.hooks["pre_llm_call"](
                session_id="local-env",
                platform="desktop",
                user_message="/swarm Env wave",
            )
            is None
        )
        opened = json.loads(
            tools.hive_scope(
                {"action": "open", "tier": "B", "goal": "Env wave"},
                session_id="local-env",
            )
        )
        assert opened["ok"] is True
        sc = bus.scope_get(conn, opened["scope_id"])
        assert json.loads(sc["loop_spec_json"])["owner_route_key"] == "agent:main:local:dm:local-env"

        status_out = handler("status")
        assert opened["scope_id"] in status_out
        # UX-01: the digest speaks plain English ("running"), never the raw state word ("open").
        assert "running" in status_out and "tier" not in status_out.lower()

        # 4. _notify_parent prefers loop_spec.owner_route_key and falls back to owner_session when absent
        prev_len = len(ctx.injected)
        loop_driver._notify_parent(ctx, sc, "[Scope Ready] all done")
        assert len(ctx.injected) == prev_len + 1
        assert ctx.injected[-1][0] == "agent:main:local:dm:local-env"

        sc_fallback = bus.scope_open(
            conn, root_swarm_id="sw_fb", owner_session="owner_plain", tier="A", vision_anchor="Plain", scope_id="sw_fb"
        )
        loop_driver._notify_parent(ctx, sc_fallback, "[Scope Ready] plain")
        assert ctx.injected[-1][0] == "owner_plain"
    finally:
        tools.set_ctx(None)
        init._PLUGIN_CTX = None
        bus.close_pooled(db)
