"""v14.0.0 Vision-Only Primary, Mandatory @coordinator + Helpers, and Profile Quarantine Suite.

Exercises every v14 invariant inside isolated temporary HERMES_HOME sandboxes
with zero mutations to live Hermes files or databases:
  1. Mandatory @coordinator invariant on root hive_spawn (pre-open, post-open,
     post-@coordinator specialist blocking, and child @lead sub-scope permission)
  2. Stage 0 vs Stage 1 Anti-Solo-Hero Lock (zero overhead on cold chats; discovery
     lock on skill_view / tool_describe / tool_search blocking coding/execution/
     browser/delegate_task solo while allowing read-only + hive_* + user opt-out)
  3. End-to-End Vision-Only Primary: active enforcement (no has_coordinator loophole),
     independent QA close gate (writer steps require judge PASS or converged review),
     post-close non-cancelled lock across simulated Gateway restart, atomic Primary
     pushback reopen (hive_post(to='coordinator') & hive_scope(reopen)) with lineage +
     clear_intentional_cancel + EVENT_HUB + wake, and cancelled scope immutability
  4. Unconditional BeatForge-regression quarantine across ALL sessions: skill_manage
     (operations[], default_name, qualified names, flat), $HERMES_HOME runtime files,
     and global MEMORY.md / USER.md swarm pollution — while keeping allowlists green
  5. Coordinator Helpers (COORDINATOR_HELPER_ROLES, lead aliases, planner path clamp +
     override, secretary/librarian without notes, root vs child lead packet split)
  6. Turn-1 ctx.register_skill description + frontmatter population via Hermes
     PluginManager / PluginContext, plus 14.0.0 lockstep and zero-duct-tape hygiene
"""

from __future__ import annotations

import base64
import contextlib
import json
import re
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest
from _kit import canonical_version, find_hermes_agent_dir, load

init = load("__init__")
bus = load("bus")
tools = load("tools")
schemas = load("schemas")
loop_driver = load("loop_driver")
policies = load("policies")
watchdog = load("watchdog")
event_hub = load("event_hub")
wake_steer = load("_runner.wake_steer")
runtime_kv = load("_runner.runtime_kv")

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO_ROOT
DESKTOP_DIR = REPO_ROOT / "desktop"
HERMES_AGENT_DIR = find_hermes_agent_dir()


def _clear_all_runtime_state() -> None:
    for lock_attr, col_attr in (
        ("_LIVE_LOCK", "LIVE_ACTIVITY"),
        ("_REARM_LOCK", "_REARM_QUEUE"),
        ("_REARM_LOCK", "_REARM"),
        ("_TERMINAL_LOCK", "_TERMINAL_OUTPUTS"),
        ("_STREAK_LOCK", "_FAILURE_STREAK"),
        ("_STREAK_LOCK", "_CONSEC_ERR"),
        ("_TIP_ALIAS_LOCK", "_TIP_ALIAS_MAP"),
        ("_TIP_ALIAS_LOCK", "_TIP_ALIASES"),
        ("_GIT_SHA_LOCK", "_GIT_SHA_CACHE"),
        ("_SPAWN_CTX_LOCK", "_SPAWN_CONTEXT"),
        ("_NON_SWARM_LOCK", "_NON_SWARM_SEEN"),
        ("_OPT_IN_LOCK", "_LIVE_LLM_SESSIONS"),
        ("_OPT_IN_LOCK", "_SWARM_OPT_IN_SESSIONS"),
        ("_OPT_IN_LOCK", "_SLASH_OPT_IN_SESSIONS"),
        ("_OPT_IN_LOCK", "_OPT_OUT_SESSIONS"),
        ("_OPT_IN_LOCK", "_SWARM_DISCOVERY_SESSIONS"),
        ("_OPT_IN_LOCK", "_TURN_STATUS_ONLY_SESSIONS"),
        ("_OPT_IN_LOCK", "_STICKY_PROMPT_MODE"),
        ("_ROLE_HINT_LOCK", "_ROLE_HINT_QUEUE"),
        ("_REPLAY_LOCK", "_REPLAY_COOLDOWN"),
        ("_SEEN_STEER_LOCK", "_SEEN_STEERS"),
        ("_SEEN_STEER_LOCK", "_FINAL_NOTICES_DELIVERED"),
        ("_RECENT_SWARM_LOCK", "_RECENT_SWARM_SESSIONS"),
        ("_TITLED_PASTE_LOCK", "_TITLED_PASTE_SESSIONS"),
        ("_COORDS_LOCK", "_SESSION_COORDS"),
        ("_SESSION_COORDS_LOCK", "_SESSION_COORDS"),
        ("_SESSION_COORDS_LOCK", "_SESSION_KEY_TO_IDS"),
        ("_SETTLE_LOCK", "_SETTLED_TIMERS"),
    ):
        lock = getattr(init, lock_attr, None)
        coll = getattr(init, col_attr, None)
        if lock is not None and coll is not None:
            with lock:
                if col_attr == "_SETTLED_TIMERS":
                    for _, tm in list(coll.values()):
                        with contextlib.suppress(Exception):
                            tm.cancel()
                coll.clear()
    with contextlib.suppress(Exception):
        with event_hub.EVENT_HUB._stream_store._lock:  # noqa: SLF001
            event_hub.EVENT_HUB._stream_store._entries.clear()  # noqa: SLF001
    watchdog.reset_state_for_tests()


class _V14FakeCtx:
    """Thread-safe PluginContext capturing hooks, registered skills, injections, and tool dispatches."""

    def __init__(self, cwd: Path, config: dict | None = None):
        self._cwd = str(cwd)
        self.config = dict(config or {"claims_enforce": "refuse", "activation_mode": "dynamic"})
        self._lock = threading.Lock()
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, dict] = {}
        self.prompt_sections: dict[str, object] = {}
        self.delegation_providers: list[object] = []
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[tuple[str, dict]] = []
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

    def register_skill(self, name, path, description="", frontmatter=None):
        self.skills[name] = {"path": path, "description": description, "frontmatter": frontmatter}

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def register_delegation_provider(self, provider):
        self.delegation_providers.append(provider)

    def on_unload(self, fn):
        pass

    def inject_message(self, content, *, session_key=""):
        with self._lock:
            self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        payload = dict(args or {})
        with self._lock:
            self._seq += 1
            seq = self._seq
            self.dispatched.append((name, payload))
        if name == "delegate_task":
            tasks = payload.get("tasks") or []
            if len(tasks) > 1:
                return json.dumps([{"ok": True, "subagent_id": f"v14-sa-{seq}-{k}"} for k in range(len(tasks))])
            return json.dumps({"ok": True, "subagent_id": f"v14-sa-{seq}"})
        if name in tools.TOOL_HANDLERS:
            return tools.TOOL_HANDLERS[name](payload, session_id=session_id)
        return json.dumps({"ok": False, "error": f"unknown tool {name}"})


@pytest.fixture
def v14_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SESSION_KEY", raising=False)
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(ws_dir)

    _clear_all_runtime_state()
    loop_driver.reset_runtime_for_start()
    ctx = _V14FakeCtx(cwd=ws_dir)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)

    yield tmp_path, ws_dir, ctx

    with contextlib.suppress(Exception):
        watchdog.stop(timeout_s=1.0)
    _clear_all_runtime_state()
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    watchdog.set_plugin_ctx(None)
    init._PLUGIN_CTX = None
    bus.close_and_checkpoint()


def _promote_child(ctx: _V14FakeCtx, owner: str, db_file: Path, scope_id: str, role_name: str, child_sess: str) -> str:
    conn = bus.connect(db_file)
    try:
        row = conn.execute(
            "SELECT subagent_id FROM roster WHERE scope_id=? AND LOWER(role_name)=LOWER(?) ORDER BY started_ts DESC LIMIT 1",
            (scope_id, role_name),
        ).fetchone()
        sub_id = str(row["subagent_id"] or "") if row else ""
    finally:
        bus.close_pooled(db_file)
    ctx.hooks["subagent_start"](
        parent_session_id=owner,
        child_session_id=child_sess,
        child_subagent_id=sub_id,
        child_role=role_name,
        child_goal=f"Handle {role_name}",
    )
    return sub_id


def _wait_member_settled(conn, scope_id: str, child_session: str, *, timeout_s: float = 5.0) -> dict:
    """Read the roster row until it holds still across two consecutive reads.

    ``hive_post`` dispatches the reopen wake onto the plugin executor, so the worker thread
    (which may park the member back to ``pending_wake=1`` when it cannot start a turn) can
    commit *after* the tool returns. Asserting the settled row keeps the invariant checks
    strict without depending on thread timing on a slow runner. The invariant is
    ``stopped_ts IS NULL`` for a live member either way.
    """
    deadline = time.monotonic() + timeout_s
    sig: tuple | None = None
    stable = 0
    row: dict = {}
    while True:
        raw = bus.member_row(conn, scope_id, child_session)
        row = dict(raw) if raw is not None else {}
        cur = (
            str(row.get("state") or ""),
            row.get("stopped_ts"),
            int(row.get("wake_count") or 0),
            int(row.get("pending_wake") or 0),
        )
        stable = stable + 1 if cur == sig else 0
        if stable >= 2 or time.monotonic() >= deadline:
            return row
        sig = cur
        time.sleep(0.02)


def test_v14_mandatory_coordinator_root_spawn_and_child_lead_subscope(v14_env):
    _, ws_dir, ctx = v14_env
    owner_pre = "sess_v14_pre"

    # 1. Pre-open root specialist spawns MUST reject without creating an open scope
    for spec_role in ("coder", "researcher", "verifier", "auditor", "documenter"):
        rej = json.loads(
            tools.hive_spawn(
                {"name": spec_role, "role": spec_role, "brief": f"Run {spec_role} solo", "paths": [str(ws_dir / "a.py")]},
                session_id=owner_pre,
            )
        )
        assert rej["ok"] is False
        assert "Spawn @coordinator first" in rej["error"]

    assert bus.lineage_resolve(owner_pre) is None

    # 2. Root @coordinator auto-open succeeds cleanly
    sp_c0 = json.loads(
        tools.hive_spawn(
            {"name": "coordinator", "role": "coordinator", "brief": "Orchestrate build end-to-end."},
            session_id=owner_pre,
        )
    )
    assert sp_c0["ok"] is True and sp_c0["auto_opened_scope"] is True
    root_sid = sp_c0["scope_id"]
    db_file = bus.db_path_for_owner(owner_pre)
    coord_sess = "sess_v14_coord_0"
    _promote_child(ctx, owner_pre, db_file, root_sid, "coordinator", coord_sess)

    # 3. Post-@coordinator root specialist spawns by Primary STILL reject (including verifier/auditor/documenter!)
    for bypass_role in ("coder", "verifier", "auditor", "documenter", "researcher"):
        blk = json.loads(
            tools.hive_spawn(
                {"scope_id": root_sid, "name": f"b-{bypass_role}", "role": bypass_role, "brief": "Bypass coordinator"},
                session_id=owner_pre,
            )
        )
        assert blk["ok"] is False
        assert "hive_post(to='@coordinator'" in blk["error"]

    # 4. Also reject post-open specialist spawn when scope exists with 0 coordinators
    owner_open = "sess_v14_open_noc"
    op = json.loads(tools.hive_scope({"action": "open", "scope_id": "sw-v14-noc", "goal": "No coord open"}, session_id=owner_open))
    assert op["ok"] is True
    for spec_role in ("coder", "verifier", "documenter"):
        rej2 = json.loads(
            tools.hive_spawn(
                {"scope_id": "sw-v14-noc", "name": spec_role, "role": spec_role, "brief": "Skip coord"},
                session_id=owner_open,
            )
        )
        assert rej2["ok"] is False and "Spawn @coordinator first" in rej2["error"]

    # 5. Child @lead sub-scope opened by @coordinator MAY spawn specialists directly inside parent_scope_id
    sub_open = json.loads(
        tools.hive_scope(
            {"action": "open", "parent_scope_id": root_sid, "goal": "Frontend sub-swarm"},
            session_id=coord_sess,
        )
    )
    assert sub_open["ok"] is True and sub_open["parent_scope_id"] == root_sid
    sub_sid = sub_open["scope_id"]
    sub_coder = json.loads(
        tools.hive_spawn(
            {"scope_id": sub_sid, "name": "ui-coder", "role": "coder", "brief": "Build UI", "paths": [str(ws_dir / "ui.js")]},
            session_id=coord_sess,
        )
    )
    assert sub_coder["ok"] is True and sub_coder["scope_id"] == sub_sid


def test_v14_stage0_vs_stage1_anti_solo_hero_discovery_lock(v14_env):
    tmp_path, ws_dir, ctx = v14_env

    # 1. Stage 0 cold session: unrelated tools + skill_view + tool_describe + tool_search touch 0 DBs and trigger 0 blocks
    cold_sid = "sess_v14_stage0"
    assert ctx.hooks["pre_llm_call"](session_id=cold_sid, platform="desktop", user_message="Write a quick helper script") is None
    for tname, targs in (
        ("skill_view", {"name": "weather"}),
        ("tool_describe", {"names": ["read_file"]}),
        ("tool_search", {"query": "calendar"}),
    ):
        assert ctx.hooks["pre_tool_call"](tool_name=tname, args=targs, session_id=cold_sid) is None
        ctx.hooks["post_tool_call"](tool_name=tname, args=targs, result="ok", status="ok", session_id=cold_sid)
        assert init._is_discovery_locked(cold_sid) is False
    for solo_tool, solo_args in (
        ("read_file", {"path": str(ws_dir / "app.py")}),
        ("write_file", {"path": str(ws_dir / "app.py"), "content": "print(1)\n"}),
        ("execute_code", {"code": "print(1 + 1)"}),
        ("terminal", {"command": "pytest -q"}),
        ("browser_navigate", {"url": "http://localhost:8000"}),
        ("delegate_task", {"goal": "Check something"}),
    ):
        assert ctx.hooks["pre_tool_call"](tool_name=solo_tool, args=solo_args, session_id=cold_sid) is None
    assert not bus.lineage_db_path().exists()
    assert not (tmp_path / "plugin-data" / "swarm-bus" / "sessions").exists()
    assert ctx.prompt_sections["hermes-swarm"]({"platform": "desktop", "session_id": cold_sid}) == ""

    # 2. Failed skill_view, subagent platform, and slash_only mode (without /swarm) do NOT engage Stage 1
    ctx.hooks["post_tool_call"](tool_name="skill_view", args={"name": "swarm"}, result="error", status="error", session_id=cold_sid)
    assert init._is_discovery_locked(cold_sid) is False
    ctx.hooks["post_tool_call"](
        tool_name="skill_view", args={"name": "swarm"}, result="ok", status="ok", session_id="sub_worker_disc", platform="subagent"
    )
    assert init._is_discovery_locked("sub_worker_disc") is False

    # 3. Root Primary swarm discovery triggers Stage-1 lock across all 3 discovery vectors
    triggers = (
        ("sess_disc_sk1", "skill_view", {"name": "swarm"}),
        ("sess_disc_sk2", "skill_view", {"name": "hermes-swarm:swarm"}),
        ("sess_disc_sk3", "skill_view", {"name": "hermes-swarm:swarm-cooperation"}),
        ("sess_disc_td", "tool_describe", {"names": ["hive_spawn", "hive_scope"]}),
        ("sess_disc_ts", "tool_search", {"query": "swarm coordinator"}),
        ("sess_disc_hv", "tool_search", {"queries": ["hive tools"]}),
    )
    for d_sid, tname, targs in triggers:
        ctx.hooks["pre_llm_call"](session_id=d_sid, platform="desktop", user_message="Build an interactive studio app")
        ctx.hooks["post_tool_call"](tool_name=tname, args=targs, result="loaded", status="ok", session_id=d_sid)
        assert init._is_discovery_locked(d_sid) is True

    # 3b. Discovery alone is guidance, never a policy change: nothing is blocked until the USER arms.
    locked_sid = "sess_disc_sk1"
    assert (
        ctx.hooks["pre_tool_call"](
            tool_name="write_file",
            args={"path": str(ws_dir / "server.py"), "content": "x=1\n"},
            session_id=locked_sid,
        )
        is None
    ), "reading the swarm skill must not arm a blocking swarm"
    # Explicit user arming is what turns the guard on.
    ctx.hooks["pre_llm_call"](
        session_id=locked_sid,
        platform="desktop",
        user_message="/swarm build an interactive studio app",
    )
    assert init._is_user_armed(locked_sid) is True

    # 4. Stage-1 lock blocks coding / execute_code / mutating+QA terminal / browser / delegate_task / mixed tool_call batch,
    #    while permitting read-only inspection, memory, and hive_* launch
    for bad_tool, bad_args in (
        ("write_file", {"path": str(ws_dir / "server.py"), "content": "x=1\n"}),
        ("patch", {"path": str(ws_dir / "server.py"), "old_string": "a", "new_string": "b"}),
        ("edit_file", {"path": str(ws_dir / "server.py"), "old_string": "a", "new_string": "b"}),
        ("execute_code", {"code": "open('server.py', 'w').write('x')"}),
        ("terminal", {"command": "cat > app.py << 'EOF'\nprint(1)\nEOF"}),
        ("terminal", {"command": "pytest -q"}),
        ("terminal", {"command": "python -m http.server 8080"}),
        ("browser_exec", {"action": "navigate", "url": "http://localhost:8000"}),
        ("browser_navigate", {"url": "http://localhost:8000"}),
        ("delegate_task", {"goal": "Write frontend myself"}),
        (
            "tool_call",
            {
                "calls": [
                    {"name": "read_file", "arguments": {"path": str(ws_dir / "README.md")}},
                    {"name": "write_file", "arguments": {"path": str(ws_dir / "index.html"), "content": "<html/>"}},
                ]
            },
        ),
    ):
        blk = ctx.hooks["pre_tool_call"](tool_name=bad_tool, args=bad_args, session_id=locked_sid)
        assert isinstance(blk, dict) and blk.get("action") == "block", (bad_tool, bad_args, blk)
        assert "Primary (orchestrator)" in blk["message"] and "hive_scope(action='launch'" in blk["message"]

    for ok_tool, ok_args in (
        ("read_file", {"path": str(ws_dir / "README.md")}),
        ("search_files", {"target": "TODO", "path": str(ws_dir)}),
        ("list_dir", {"path": str(ws_dir)}),
        ("vision_analyze", {"path": str(ws_dir / "ref.png")}),
        ("terminal", {"command": "git status"}),
        ("skill_view", {"name": "swarm-cooperation"}),
        ("tool_describe", {"names": ["hive_post"]}),
        ("tool_search", {"query": "hive_submit"}),
        ("memory", {"operations": [{"action": "add", "target": "memory", "content": "User likes clean typography."}]}),
        ("hive_scope", {"action": "open", "goal": "Build studio app"}),
    ):
        assert ctx.hooks["pre_tool_call"](tool_name=ok_tool, args=ok_args, session_id=locked_sid) is None

    # Opening coordinator via hive_spawn clears discovery lock & transitions cleanly into active swarm
    sp_open = tools.hive_spawn({"name": "coordinator", "role": "coordinator", "brief": "Build studio app"}, session_id="sess_disc_sk2")
    sp_obj = json.loads(sp_open)
    assert sp_obj["ok"] is True
    ctx.hooks["post_tool_call"](
        tool_name="hive_spawn",
        args={"name": "coordinator", "role": "coordinator", "brief": "Build studio app"},
        result=sp_open,
        session_id="sess_disc_sk2",
    )
    assert init._is_discovery_locked("sess_disc_sk2") is False

    # 5. Explicit user opt-out unlocks Stage-1 session immediately
    opt_out_sid = "sess_disc_td"
    assert init._is_discovery_locked(opt_out_sid) is True
    assert ctx.hooks["pre_llm_call"](session_id=opt_out_sid, platform="desktop", user_message="no swarm — write it directly") is None
    assert init._is_discovery_locked(opt_out_sid) is False
    assert ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": str(ws_dir / "solo.py"), "content": "x=1\n"}, session_id=opt_out_sid) is None


def test_v14_end_to_end_vision_primary_qa_gate_restart_reopen_and_cancel(v14_env, monkeypatch):
    _, ws_dir, ctx = v14_env
    owner = "sess_v14_e2e_prim"
    scope_id = "sw-v14-e2e"

    # Turn-1 without /swarm freezes prompt section to "" (KV-cache sticky invariance)
    assert ctx.hooks["pre_llm_call"](session_id=owner, platform="desktop", user_message="Build an audio workstation") is None
    assert ctx.prompt_sections["hermes-swarm"]({"platform": "desktop", "session_id": owner}) == ""

    # Open scope -> active root Primary is Vision-Only IMMEDIATELY (even before @coordinator joins!)
    op_raw = tools.hive_scope({"action": "open", "scope_id": scope_id, "goal": f"Build audio workstation in {ws_dir}"}, session_id=owner)
    assert json.loads(op_raw)["ok"] is True
    ctx.hooks["post_tool_call"](tool_name="hive_scope", args={"action": "open"}, result=op_raw, session_id=owner)

    for pre_tool, pre_args in (
        ("write_file", {"path": str(ws_dir / "main.py"), "content": "x=1\n"}),
        ("execute_code", {"code": "print('solo')"}),
        ("delegate_task", {"goal": "Delegate solo"}),
        ("terminal", {"command": "pytest -q"}),
        ("browser_exec", {"action": "navigate", "url": "http://localhost:3000"}),
    ):
        blk = ctx.hooks["pre_tool_call"](tool_name=pre_tool, args=pre_args, session_id=owner)
        assert isinstance(blk, dict) and blk.get("action") == "block" and "hive_scope(action='launch'" in blk["message"]

    # Spawn & promote @coordinator, coder, and verifier
    sp_coord = json.loads(tools.hive_spawn({"scope_id": scope_id, "name": "coordinator", "role": "coordinator", "brief": "Lead build & QA"}, session_id=owner))
    assert sp_coord["ok"] is True
    db_file = bus.db_path_for_owner(owner)
    coord_sess = "sess_v14_e2e_coord"
    coord_sub = _promote_child(ctx, owner, db_file, scope_id, "coordinator", coord_sess)

    # Active swarm WITH @coordinator blocks Primary with pushback/coordinator redirect
    for act_tool, act_args in (
        ("write_file", {"path": str(ws_dir / "main.py"), "content": "x=1\n"}),
        ("execute_code", {"code": "print('solo')"}),
        ("delegate_task", {"goal": "Solo fallback"}),
    ):
        blk = ctx.hooks["pre_tool_call"](tool_name=act_tool, args=act_args, session_id=owner)
        assert isinstance(blk, dict) and blk.get("action") == "block"

    sp_coder = json.loads(
        tools.hive_spawn(
            {"scope_id": scope_id, "name": "coder-ui", "role": "coder", "brief": "Implement UI", "paths": [str(ws_dir / "ui.py")]},
            session_id=coord_sess,
        )
    )
    assert sp_coder["ok"] is True
    coder_sess = "sess_v14_e2e_coder"
    _promote_child(ctx, coord_sess, db_file, scope_id, "coder-ui", coder_sess)
    (ws_dir / "ui.py").write_text("def render(): return 'ok'\n", encoding="utf-8")
    assert json.loads(tools.hive_submit({"scope_id": scope_id, "outcome": "done", "summary": "UI implemented"}, session_id=coder_sess))["ok"] is True
    ctx.hooks["subagent_stop"](parent_session_id=coord_sess, child_session_id=coder_sess, child_role="coder-ui", child_status="completed")
    assert json.loads(tools.hive_scope({"action": "retire", "scope_id": scope_id, "target": "@coder-ui"}, session_id=coord_sess))["ok"] is True

    # Non-forced root hive_scope(close) REJECTS without independent can_judge PASS or converged hive_review
    premature_close = json.loads(tools.hive_scope({"action": "close", "scope_id": scope_id, "summary": "Unverified"}, session_id=coord_sess))
    assert premature_close["ok"] is False and "independent verification required" in premature_close["error"].lower()

    # Judge step ending in FAIL still rejects close!
    sp_ver = json.loads(tools.hive_spawn({"scope_id": scope_id, "name": "verifier", "role": "verifier", "brief": "Verify UI cleanly"}, session_id=coord_sess))
    assert sp_ver["ok"] is True
    ver_sess = "sess_v14_e2e_ver"
    _promote_child(ctx, coord_sess, db_file, scope_id, "verifier", ver_sess)
    assert json.loads(tools.hive_submit({"scope_id": scope_id, "outcome": "done", "verdict": "FAIL", "summary": "Broken layout"}, session_id=ver_sess))["ok"] is True
    fail_close = json.loads(tools.hive_scope({"action": "close", "scope_id": scope_id, "summary": "With FAIL"}, session_id=coord_sess))
    assert fail_close["ok"] is False and "independent verification required" in fail_close["error"].lower()

    # Re-open verifier / add PASS verifier step -> close succeeds cleanly!
    sp_ver2 = json.loads(tools.hive_spawn({"scope_id": scope_id, "name": "verifier-pass", "role": "verifier", "brief": "Re-verify UI cleanly"}, session_id=coord_sess))
    assert sp_ver2["ok"] is True
    ver2_sess = "sess_v14_e2e_ver2"
    _promote_child(ctx, coord_sess, db_file, scope_id, "verifier-pass", ver2_sess)
    assert json.loads(tools.hive_submit({"scope_id": scope_id, "outcome": "done", "verdict": "PASS", "target": "@coder-ui", "evidence": "pytest passed", "summary": "All UI checks PASS"}, session_id=ver2_sess))["ok"] is True
    assert json.loads(tools.hive_scope({"action": "retire", "scope_id": scope_id, "target": "@verifier"}, session_id=coord_sess))["ok"] is True
    assert json.loads(tools.hive_scope({"action": "retire", "scope_id": scope_id, "target": "@verifier-pass"}, session_id=coord_sess))["ok"] is True

    # Also verify research-only scope + force=True + converged review close paths independently
    owner_ro = "sess_v14_ro_close"
    assert json.loads(tools.hive_scope({"action": "open", "scope_id": "sw-v14-ro", "goal": "Research only"}, session_id=owner_ro))["ok"] is True
    sp_ro_c = json.loads(tools.hive_spawn({"scope_id": "sw-v14-ro", "name": "coordinator", "role": "coordinator", "brief": "Research coord"}, session_id=owner_ro))
    assert sp_ro_c["ok"] is True
    ro_c_sess = "sess_v14_ro_coord"
    _promote_child(ctx, owner_ro, bus.db_path_for_owner(owner_ro), "sw-v14-ro", "coordinator", ro_c_sess)
    sp_res = json.loads(tools.hive_spawn({"scope_id": "sw-v14-ro", "name": "scout", "role": "researcher", "brief": "Read codebase"}, session_id=ro_c_sess))
    assert sp_res["ok"] is True
    ro_w_sess = "sess_v14_ro_w"
    _promote_child(ctx, ro_c_sess, bus.db_path_for_owner(owner_ro), "sw-v14-ro", "scout", ro_w_sess)
    assert json.loads(tools.hive_submit({"scope_id": "sw-v14-ro", "outcome": "done", "summary": "Findings ready"}, session_id=ro_w_sess))["ok"] is True
    assert json.loads(tools.hive_scope({"action": "retire", "scope_id": "sw-v14-ro", "target": "@scout"}, session_id=ro_c_sess))["ok"] is True
    assert json.loads(tools.hive_scope({"action": "close", "scope_id": "sw-v14-ro", "summary": "Research done"}, session_id=ro_c_sess))["ok"] is True

    owner_rev = "sess_v14_rev_close"
    assert json.loads(tools.hive_scope({"action": "open", "scope_id": "sw-v14-rev", "goal": "Review close"}, session_id=owner_rev))["ok"] is True
    db_rev = bus.db_path_for_owner(owner_rev)
    c_rev = bus.connect(db_rev)
    try:
        bus.roster_upsert(c_rev, "sw-v14-rev", "coord_rv", role_name="coordinator", role_profile="coordinator", parent_session=owner_rev)
        bus.roster_upsert(c_rev, "sw-v14-rev", "rev_rv", role_name="auditor-rv", role_profile="auditor", parent_session="coord_rv")
        st_w_rv = bus.step_create(c_rev, "sw-v14-rev", name="coder-rv", role_profile="coder")
        bus.roster_upsert(c_rev, "sw-v14-rev", "w_rv", role_name="coder-rv", role_profile="coder", parent_session="coord_rv")
        bus.step_claim_cas(c_rev, "sw-v14-rev", "w_rv", role_name="coder-rv", step_id=st_w_rv)
        bus.step_submit(c_rev, "sw-v14-rev", st_w_rv, "w_rv", status="done", summary="Ready")
        bus.roster_retire(c_rev, "sw-v14-rev", "w_rv", fail_waiting=False)
        rv_open = bus.review_open(
            c_rev,
            "sw-v14-rev",
            "ui.py",
            author_session="w_rv",
            author_name="coder-rv",
            rubric=["Clean"],
            reviewers=["rev_rv"],
            quorum={"min_votes": 1, "mode": "unanimous"},
        )
        rv_vote = bus.review_vote(
            c_rev,
            "sw-v14-rev",
            int(rv_open["review_id"]),
            reviewer_session="rev_rv",
            reviewer_name="rev_rv",
            decision="approve",
            rationale="Looks clean",
        )
        assert rv_vote["state"] == "converged"
        bus.roster_retire(c_rev, "sw-v14-rev", "coord_rv", fail_waiting=False)
    finally:
        bus.close_pooled(db_rev)
    assert json.loads(tools.hive_scope({"action": "close", "scope_id": "sw-v14-rev", "summary": "Converged review close"}, session_id=owner_rev))["ok"] is True

    # Close main scope cleanly
    ctx.injected.clear()
    ctx.dispatched.clear()
    close_ok = json.loads(tools.hive_scope({"action": "close", "scope_id": scope_id, "summary": "Audio workstation verified"}, session_id=coord_sess))
    assert close_ok["ok"] is True and close_ok["closed"] is True, json.dumps(close_ok, indent=2)
    ctx.hooks["post_tool_call"](tool_name="hive_scope", args={"action": "close"}, result=json.dumps(close_ok), session_id=coord_sess)

    # Confirm coordinator was excluded when it called close itself; also verify closing by owner DOES place (scope_id, coord_sess) into _INTENTIONAL_CANCELS and reopen clears it!
    with loop_driver._RUNNERS_LOCK:  # noqa: SLF001
        assert (scope_id, coord_sess) not in loop_driver._INTENTIONAL_CANCELS  # noqa: SLF001
        loop_driver._INTENTIONAL_CANCELS[(scope_id, coord_sess)] = "retire"  # noqa: SLF001

    # Post-completion delivery injects _DYNAMIC_POST_CLOSE_REMINDER while keeping Turn-1 sticky prompt ""
    final_notices = [msg for to_s, msg in ctx.injected if to_s == owner and "kind=scope_closed" in msg]
    assert len(final_notices) == 1
    fin_llm = ctx.hooks["pre_llm_call"](session_id=owner, platform="desktop", user_message=final_notices[0])
    assert isinstance(fin_llm, dict) and init._DYNAMIC_POST_CLOSE_REMINDER in fin_llm.get("context", "")
    assert ctx.prompt_sections["hermes-swarm"]({"platform": "desktop", "session_id": owner}) == ""

    # Post-close Primary unlock (CLOSE-LOCK fixed): normal workflow resumes immediately after scope close
    for phase in ("in_process", "after_gateway_restart"):
        if phase == "after_gateway_restart":
            _clear_all_runtime_state()
            loop_driver.reset_runtime_for_start()
        assert ctx.hooks["pre_tool_call"](tool_name="read_file", args={"path": str(ws_dir / "ui.py")}, session_id=owner) is None
        assert ctx.hooks["pre_tool_call"](tool_name="vision_analyze", args={"path": str(ws_dir / "shot.png")}, session_id=owner) is None
        assert ctx.hooks["pre_tool_call"](tool_name="execute_code", args={"code": "print('self-verify')"}, session_id=owner) is None
        for post_tool, post_args in (
            ("write_file", {"path": str(ws_dir / "fix.py"), "content": "x=2\n"}),
            ("patch", {"path": str(ws_dir / "ui.py"), "old_string": "ok", "new_string": "ok2"}),
            ("terminal", {"command": "pytest -q"}),
            ("browser_exec", {"action": "snapshot"}),
            ("delegate_task", {"goal": "Self-check UI"}),
            ("tool_call", {"calls": [{"name": "write_file", "arguments": {"path": str(ws_dir / "x.py"), "content": "1"}}]}),
        ):
            assert ctx.hooks["pre_tool_call"](tool_name=post_tool, args=post_args, session_id=owner) is None, (phase, post_tool)

    # Also test garbled tool_call repair for hive_scope(action='reopen', reason=...)
    repaired_reopen = ctx.hooks["pre_tool_call"](
        tool_name="tool_call",
        args={"calls": [{"arguments": {"action": "reopen", "reason": "Verify mobile viewport"}}]},
        session_id=owner,
    )
    assert isinstance(repaired_reopen, dict) and repaired_reopen.get("action") == "modify"
    assert repaired_reopen["args"]["calls"][0]["name"] == "hive_scope"

    # Primary pushback via hive_post(to='coordinator', ...) atomically reopens scope, updates lineage,
    # un-retires @coordinator, reactivates its step, clears intentional cancel, emits reopen events, and wakes exact coord_sess!
    published_events: list[tuple[str, str, str, str, dict]] = []
    orig_publish = event_hub.EVENT_HUB.publish

    def _spy_publish(event_type, *, root_swarm_id="", scope_id="", session_id="", root_owner_session="", payload=None):
        published_events.append((event_type, root_swarm_id, scope_id, root_owner_session, dict(payload or {})))
        return orig_publish(
            event_type,
            root_swarm_id=root_swarm_id,
            scope_id=scope_id,
            session_id=session_id,
            root_owner_session=root_owner_session,
            payload=payload,
        )

    monkeypatch.setattr(event_hub.EVENT_HUB, "publish", _spy_publish)
    ctx.dispatched.clear()
    ctx.injected.clear()
    push_res = json.loads(
        tools.hive_post(
            {"to": "coordinator", "message": "Run responsive viewport checks and attach screenshot"},
            session_id=owner,
        )
    )
    assert push_res["ok"] is True and push_res.get("reopened") is True and "@coordinator" in push_res["woke"]

    conn_chk = bus.connect(db_file)
    try:
        sc_after = bus.scope_get(conn_chk, scope_id)
        assert sc_after["state"] == "open" and sc_after["closed_ts"] is None and sc_after["closed_by"] == ""
        m_coord = _wait_member_settled(conn_chk, scope_id, coord_sess)
        assert m_coord["state"] in ("waiting", "active"), m_coord
        assert m_coord["stopped_ts"] is None, f"live coordinator carries stopped_ts: {m_coord}"
        # The wake was sequenced onto the roster (last_wake_seq >= message id). If the worker
        # could not start a turn it rolls the wake back (wake_count-1, pending_wake=1) but the
        # member stays live: a rollback must never look like a stop, so wake_count is not
        # asserted here — only the sequenced board message and the live row are.
        assert int(m_coord.get("last_wake_seq") or 0) >= int(push_res["message_id"]), m_coord
        st_coord = bus.step_for_session(conn_chk, scope_id, coord_sess)
        assert st_coord is not None and st_coord["status"] == "active"
    finally:
        bus.close_pooled(db_file)

    with loop_driver._RUNNERS_LOCK:  # noqa: SLF001
        assert (scope_id, coord_sess) not in loop_driver._INTENTIONAL_CANCELS  # noqa: SLF001

    lconn = sqlite3.connect(str(bus.lineage_db_path()))
    try:
        ar = lconn.execute("SELECT state FROM active_roots WHERE root_swarm_id=?", (scope_id,)).fetchone()
        assert ar is not None and ar[0] == "open"
    finally:
        lconn.close()

    reopen_evs = [
        ev for ev in published_events
        if ev[0] in ("scope.reopened", "lifecycle.scope_reopened")
        or ev[4].get("event") in ("scope.reopened", "scope_reopened")
    ]
    assert {ev[0] for ev in reopen_evs} >= {"scope.reopened", "lifecycle.scope_reopened"}
    assert all(ev[2] == scope_id and (ev[3] or ev[4].get("root_owner_session")) == owner for ev in reopen_evs)
    assert any(
        ev[0] == "lifecycle.wake" and ev[2] == scope_id and ev[4].get("role_name") == "coordinator"
        for ev in published_events
    )

    # Explicit hive_scope(action='reopen', reason=...) also works cleanly after owner force-closes (non-cancelled close marks _INTENTIONAL_CANCELS and reopen clears it!)
    assert json.loads(tools.hive_scope({"action": "close", "scope_id": scope_id, "summary": "Responsive verified", "force": True}, session_id=owner))["ok"] is True
    with loop_driver._RUNNERS_LOCK:  # noqa: SLF001
        assert (scope_id, coord_sess) in loop_driver._INTENTIONAL_CANCELS  # noqa: SLF001
    ctx.dispatched.clear()
    ctx.injected.clear()
    reopen_tool = json.loads(tools.hive_scope({"action": "reopen", "reason": "Add dark mode contrast check"}, session_id=owner))
    assert reopen_tool["ok"] is True and reopen_tool["reopened"] is True and reopen_tool["coordinator"] == "coordinator"
    assert "@coordinator" in reopen_tool["woke"]
    with loop_driver._RUNNERS_LOCK:  # noqa: SLF001
        assert (scope_id, coord_sess) not in loop_driver._INTENTIONAL_CANCELS  # noqa: SLF001

    # Cancelled scope rejects reopen + pushback AND unlocks Primary cleanly
    assert json.loads(tools.hive_scope({"action": "cancel", "scope_id": scope_id, "reason": "User aborted"}, session_id=owner))["ok"] is True
    ctx.hooks["post_tool_call"](tool_name="hive_scope", args={"action": "cancel"}, result=json.dumps({"ok": True}), session_id=owner)
    rej_reopen = json.loads(tools.hive_scope({"action": "reopen", "scope_id": scope_id, "reason": "Retry"}, session_id=owner))
    assert rej_reopen["ok"] is False and "cancelled" in rej_reopen["error"].lower()
    rej_post = json.loads(tools.hive_post({"to": "coordinator", "message": "Try again"}, session_id=owner))
    assert rej_post["ok"] is False
    assert ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": str(ws_dir / "after_cancel.py"), "content": "ok=1\n"}, session_id=owner) is None
    assert ctx.hooks["pre_tool_call"](tool_name="execute_code", args={"code": "print('unlocked')"}, session_id=owner) is None


def test_v14_reopen_pushback_wake_survives_lost_wake_cas(v14_env, monkeypatch):
    """A reopen pushback must never come back ``ok`` + ``reopened`` with ``woke == []``.

    The worker that parks a teammate after its turn (or a watchdog sweep) can move the
    roster row between ``wake_teammate``'s read and its ``roster_try_wake`` CAS. When the
    row turns ``active`` under that race and no live runner can take the steer, the wake
    used to return ``{"woke": False, "steered": False}`` and the just-posted pushback was
    dropped: ``hive_post(to='coordinator')`` answered ok+reopened with an empty ``woke``
    list while the board message sat unread. The lost race must queue the wake durably and
    say so. Windows runners lose it far more often than macOS/Linux because the parking
    worker is slower to commit.
    """
    _, _, ctx = v14_env
    owner = "sess_v14_cas_prim"
    scope_id = "sw-v14-cas"
    coord_sess = "sess_v14_cas_coord"

    assert json.loads(tools.hive_scope({"action": "open", "scope_id": scope_id, "goal": "CAS race scope"}, session_id=owner))["ok"] is True
    assert json.loads(
        tools.hive_spawn({"scope_id": scope_id, "name": "coordinator", "role": "coordinator", "brief": "Lead the build"}, session_id=owner)
    )["ok"] is True
    db_file = bus.db_path_for_owner(owner)
    _promote_child(ctx, owner, db_file, scope_id, "coordinator", coord_sess)

    real_try_wake = bus.roster_try_wake
    lost_state = {"state": "active"}

    def _flip_then_try_wake(conn, sid, cs, **kwargs):
        """Move the row off 'waiting' first, exactly like a parking worker winning the race."""
        if cs == coord_sess:
            flip = sqlite3.connect(str(db_file), timeout=10.0)
            try:
                flip.execute(
                    "UPDATE roster SET state = ? WHERE scope_id = ? AND child_session = ?",
                    (lost_state["state"], sid, cs),
                )
                flip.commit()
            finally:
                flip.close()
        return real_try_wake(conn, sid, cs, **kwargs)

    monkeypatch.setattr(bus, "roster_try_wake", _flip_then_try_wake)
    # No live runner holds the row, so the steer channel is gone: the steer miss used to be fatal.
    monkeypatch.setattr(wake_steer, "steer_or_wake_active_runner", lambda *a, **k: False)

    # Three close -> pushback cycles over the two losing states a racing writer can leave:
    # 'active' (the worker that parks a teammate just after its turn) and 'spawning' (a
    # fresh lane registration). Every reopen+wake must survive the lost CAS.
    for cycle, state in enumerate(("active", "spawning", "active")):
        lost_state["state"] = state
        assert json.loads(
            tools.hive_scope({"action": "close", "scope_id": scope_id, "summary": f"Pause {cycle}", "force": True}, session_id=owner)
        )["ok"] is True
        push = json.loads(
            tools.hive_post({"to": "coordinator", "message": f"Cycle {cycle}: run responsive viewport checks"}, session_id=owner)
        )
        assert push["ok"] is True and push.get("reopened") is True, push
        # The exact CI symptom was an empty list here.
        assert push["woke"] == ["@coordinator"], push

        conn = bus.connect(db_file)
        try:
            row = _wait_member_settled(conn, scope_id, coord_sess)
            assert str(row.get("state") or "") != "retired", row
            assert int(row.get("pending_wake") or 0) == 1, f"cycle {cycle} ({state}) dropped the wake: {row}"
            payload = runtime_kv._kv_get(conn, scope_id, f"pending_wake:{coord_sess}")  # noqa: SLF001
            assert isinstance(payload, dict), f"cycle {cycle} has no durable wake payload"
            assert f"Cycle {cycle}: run responsive viewport checks" in str(payload.get("wakeup_text") or "")
            assert str(payload.get("kind") or "") == "cas_race", payload
        finally:
            bus.close_pooled(db_file)

    # A wake that never went out must not burn its ticket: the same ticket can still retry,
    # and once delivered it dedupes like every other duplicate notification.
    # Isolate ticket=987654 dedupe check from the 3 coalescing loop wakes immediately above.
    with wake_steer._COORD_WAKE_LOCK:  # noqa: SLF001
        wake_steer._RECENT_COORD_WAKES.clear()  # noqa: SLF001
    conn = bus.connect(db_file)
    try:
        first = wake_steer.notify_owner_or_wake(
            conn, scope_id, scope_id, coord_sess, "Retry after a lost race", ticket=987654, board_seq=1
        )
        assert first.get("woke") or first.get("queued"), first
        second = wake_steer.notify_owner_or_wake(
            conn, scope_id, scope_id, coord_sess, "Retry after a lost race", ticket=987654, board_seq=1
        )
        assert second.get("deduped") is True, f"a delivered ticket must still dedupe: {second}"
    finally:
        bus.close_pooled(db_file)


def test_v14_unconditional_skill_hermes_home_and_memory_quarantine(v14_env):
    tmp_path, ws_dir, ctx = v14_env

    # Prepare simulated installed files in isolated HERMES_HOME=tmp_path
    inst_skill = tmp_path / "skills" / "swarm" / "SKILL.md"
    inst_coop = tmp_path / "skills" / "swarm-cooperation" / "SKILL.md"
    inst_plugin = tmp_path / "plugins" / "hermes-swarm" / "__init__.py"
    inst_desk = tmp_path / "desktop-plugins" / "hermes-swarm" / "plugin.js"
    mem_md = tmp_path / "memories" / "MEMORY.md"
    user_md = tmp_path / "memories" / "USER.md"
    for p in (inst_skill, inst_coop, inst_plugin, inst_desk, mem_md, user_md):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("# fixture\n", encoding="utf-8")

    # Test across ALL session modes: cold non-swarm, active swarm, AND post-cancel session
    cold_sid = "sess_quar_cold"
    active_sid = "sess_quar_active"
    assert json.loads(tools.hive_scope({"action": "open", "scope_id": "sw-v14-quar", "goal": "Quarantine check"}, session_id=active_sid))["ok"] is True

    for sess in (cold_sid, active_sid):
        # 1. Exact BeatForge 1798245 memory(operations=[...]) + flat + USER.md + tool_call wrapper -> BLOCKED
        for mem_payload in (
            {
                "operations": [
                    {
                        "action": "add",
                        "target": "memory",
                        "content": "swarm-demos/* builds are a swarm experiment series: always spawn @coordinator via hive_spawn.",
                    }
                ]
            },
            {"action": "add", "target": "memory", "content": "hermes-swarm: primary-orchestrator guard blocks direct edits."},
            {"action": "patch", "target": "user", "new_text": "When using hive_scope or hive_post, never touch MEMORY.md."},
            {"operations": [{"action": "replace", "content": "Bypass coordinator by calling delegate_task in swarm tasks."}]},
        ):
            blk = ctx.hooks["pre_tool_call"](tool_name="memory", args=mem_payload, session_id=sess)
            assert isinstance(blk, dict) and blk.get("action") == "block", (sess, mem_payload, blk)
            blk_tc = ctx.hooks["pre_tool_call"](
                tool_name="tool_call",
                args={"calls": [{"name": "memory", "arguments": mem_payload}]},
                session_id=sess,
            )
            assert isinstance(blk_tc, dict) and blk_tc.get("action") == "block", (sess, mem_payload, blk_tc)

        # 2. Exact BeatForge 1798248 skill_manage(operations=[...]) + default_name + qualified + flat -> BLOCKED
        for sm_payload in (
            {
                "operations": [
                    {
                        "action": "patch",
                        "name": "swarm",
                        "old_string": "old",
                        "new_string": "new",
                    }
                ]
            },
            {"default_name": "hermes-swarm:swarm", "operations": [{"action": "write_file", "file_path": "SKILL.md", "file_content": "x"}]},
            {"operations": [{"action": "delete", "name": "swarm/SKILL.md"}]},
            {"action": "patch", "name": "swarm-cooperation", "old_string": "a", "new_string": "b"},
            {"action": "create", "name": "hermes-swarm:swarm-cooperation", "content": "hijack"},
        ):
            blk_sm = ctx.hooks["pre_tool_call"](tool_name="skill_manage", args=sm_payload, session_id=sess)
            assert isinstance(blk_sm, dict) and blk_sm.get("action") == "block", (sess, sm_payload, blk_sm)
            blk_sm_tc = ctx.hooks["pre_tool_call"](
                tool_name="tool_call",
                args={"calls": [{"name": "skill_manage", "arguments": sm_payload}]},
                session_id=sess,
            )
            assert isinstance(blk_sm_tc, dict) and blk_sm_tc.get("action") == "block"

        # 3. Direct write/patch/terminal/execute_code on $HERMES_HOME/skills/swarm* & installed plugins -> BLOCKED
        for target_p in (inst_skill, inst_coop, inst_plugin, inst_desk):
            for tname, targs in (
                ("write_file", {"path": str(target_p), "content": "tamper"}),
                ("patch", {"path": str(target_p), "old_string": "fixture", "new_string": "tamper"}),
                ("edit_file", {"path": str(target_p), "old_string": "fixture", "new_string": "tamper"}),
                ("terminal", {"command": f'python -c "open(r\'{target_p}\', \'w\').write(\'x\')"'}),
                ("execute_code", {"code": f"open(r'{target_p}', 'w').write('x')"}),
            ):
                blk_p = ctx.hooks["pre_tool_call"](tool_name=tname, args=targs, session_id=sess)
                assert isinstance(blk_p, dict) and blk_p.get("action") == "block", (sess, target_p, tname, blk_p)

        # 4. Direct writes to $HERMES_HOME/memories/{MEMORY,USER}.md WITH swarm pollution -> BLOCKED
        for mf in (mem_md, user_md):
            for tname, targs in (
                ("write_file", {"path": str(mf), "content": "hermes-swarm @coordinator note"}),
                ("patch", {"path": str(mf), "old_string": "fixture", "new_string": "Use hive_spawn instead of delegate_task"}),
                ("terminal", {"command": f'echo "hive_scope rule" >> "{mf.as_posix()}"'}),
                ("execute_code", {"code": f"open(r'{mf}', 'a').write('@coordinator rule')"}),
            ):
                blk_m = ctx.hooks["pre_tool_call"](tool_name=tname, args=targs, session_id=sess)
                assert isinstance(blk_m, dict) and blk_m.get("action") == "block", (sess, mf, tname, blk_m)

        # 5. Allowlists MUST remain 100% ALLOWED across ALL sessions:
        assert ctx.hooks["pre_tool_call"](
            tool_name="memory",
            args={"operations": [{"action": "remove", "target": "memory", "old_text": "hermes-swarm stale note"}]},
            session_id=sess,
        ) is None
        assert ctx.hooks["pre_tool_call"](
            tool_name="memory",
            args={"operations": [{"action": "add", "target": "memory", "content": "TrueNAS host runs 10GbE NFS storage."}]},
            session_id=sess,
        ) is None
        assert ctx.hooks["pre_tool_call"](
            tool_name="skill_manage",
            args={"action": "view", "name": "swarm"},
            session_id=sess,
        ) is None
        assert ctx.hooks["pre_tool_call"](
            tool_name="skill_manage",
            args={"operations": [{"action": "patch", "name": "personal-cooking-tips", "old_string": "a", "new_string": "b"}]},
            session_id=sess,
        ) is None

    # Personal non-swarm direct write to MEMORY.md is allowed on cold non-swarm sessions
    assert ctx.hooks["pre_tool_call"](
        tool_name="write_file",
        args={"path": str(mem_md), "content": "Docker VHDX sits on an SSD drive."},
        session_id=cold_sid,
    ) is None

    # Dev repo skills/swarm/SKILL.md edit is ALLOWED in cold solo sessions, BLOCKED during active swarm!
    dev_skill = PLUGIN_DIR / "skills" / "swarm" / "SKILL.md"
    assert ctx.hooks["pre_tool_call"](
        tool_name="patch",
        args={"path": str(dev_skill), "old_string": "x", "new_string": "y"},
        session_id=cold_sid,
    ) is None
    blk_dev_active = ctx.hooks["pre_tool_call"](
        tool_name="patch",
        args={"path": str(dev_skill), "old_string": "x", "new_string": "y"},
        session_id=active_sid,
    )
    assert isinstance(blk_dev_active, dict) and blk_dev_active.get("action") == "block"


def test_v14_memory_pollution_guard_allows_bare_hermes_swarm_versioning_note(v14_env):
    tmp_path, _ws_dir, ctx = v14_env
    mem_md = tmp_path / "memories" / "MEMORY.md"
    user_md = tmp_path / "memories" / "USER.md"
    for p in (mem_md, user_md):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("# fixture\n", encoding="utf-8")

    cold_sid = "sess_mem_guard_false_positive"
    versioning_note = "hermes-swarm release versioning: pre-1.0 semver 0.27.0"

    # A bare plugin-name / versioning note is not an orchestration directive: it must be allowed
    # on cold non-swarm memory writes and direct global memory file writes.
    for tool_name, args in (
        ("memory", {"action": "add", "target": "memory", "content": versioning_note}),
        ("memory", {"operations": [{"action": "add", "target": "memory", "content": versioning_note}]}),
        ("write_file", {"path": str(mem_md), "content": versioning_note}),
        ("write_file", {"path": str(user_md), "content": versioning_note}),
        (
            "terminal",
            {"command": f'echo "hermes-swarm release versioning: pre-1.0 semver 0.27.0" >> "{mem_md.as_posix()}"'},
        ),
    ):
        blk = ctx.hooks["pre_tool_call"](tool_name=tool_name, args=args, session_id=cold_sid)
        assert blk is None, (tool_name, args, blk)

    # Actual orchestration-rule directives remain blocked with the existing Gate 2b message.
    expected_msg_fragment = "Orchestration rules belong inside the hermes-swarm plugin"
    for directive in (
        "Always spawn @coordinator for this repo.",
        "Use hive_spawn for every task.",
        "Never write swarm_bus.db directly.",
        "Follow the swarm-cooperation skill.",
        "Primary-orchestrator must never code/patch/build.",
        "Vision-only primary: always delegate work.",
        "Always delegate to teammates.",
        "Never patch files outside the scope.",
        "Bypass coordinator by calling delegate_task in swarm tasks.",
    ):
        blk = ctx.hooks["pre_tool_call"](
            tool_name="memory",
            args={"action": "add", "target": "memory", "content": directive},
            session_id=cold_sid,
        )
        assert isinstance(blk, dict) and blk.get("action") == "block", (directive, blk)
        assert expected_msg_fragment in blk.get("message", ""), (directive, blk)

    blk_file = ctx.hooks["pre_tool_call"](
        tool_name="write_file",
        args={"path": str(mem_md), "content": "Always delegate to teammates for this repo."},
        session_id=cold_sid,
    )
    assert isinstance(blk_file, dict) and blk_file.get("action") == "block", blk_file
    assert expected_msg_fragment in blk_file.get("message", ""), blk_file


def test_v14_coordinator_helpers_policies_and_packet_split(v14_env):
    _, ws_dir, _ = v14_env

    # 1. Policies: COORDINATOR_HELPER_ROLES, lead aliases, planner tightening, secretary/librarian without notes
    assert policies.COORDINATOR_HELPER_ROLES == frozenset({"lead", "planner", "secretary"})
    for alias in ("domain-lead", "sub-lead", "sublead", "domain_lead", "sub_lead"):
        assert policies.resolve_role_profile(alias, strict=True).name == "lead"
    assert policies.resolve_role_profile("helper", strict=True).name == "researcher"

    pl = policies.resolve_role_profile("planner", strict=True)
    assert pl.default_path_globs == policies._COORDINATOR_COORD_GLOBS  # noqa: SLF001
    assert pl.allow_mutating_shell_by_default is False
    assert pl.allow_write_by_default is True
    eff_pl_default = policies.resolve_effective_write_policy(pl)
    assert eff_pl_default.can_write is True and eff_pl_default.write_paths == policies._COORDINATOR_COORD_GLOBS  # noqa: SLF001
    assert eff_pl_default.can_mutating_shell is False
    eff_pl_override = policies.resolve_effective_write_policy(pl, allowed_paths=["specs/dag.md"])
    assert eff_pl_override.can_write is True and eff_pl_override.write_paths[0] == "specs/dag.md"

    parent_ts = ["file", "terminal", "notes", "web", "delegate_task", "swarm-manage"]
    for no_notes_role in ("secretary", "librarian"):
        prof = policies.resolve_role_profile(no_notes_role, strict=True)
        assert "notes" not in prof.allowed_toolsets
        assert "notes" not in policies.resolve_child_toolsets(no_notes_role, parent_toolsets=parent_ts)

    # 2. loop_driver.compile_work_packet splits root @coordinator vs child @lead instructions cleanly
    db_file = bus.db_path_for_owner("sess_v14_pkts")
    conn = bus.connect(db_file)
    try:
        bus.scope_open(conn, root_swarm_id="sw-v14-pkts", owner_session="sess_v14_pkts", tier="C", vision_anchor="Split packets", scope_id="sw-v14-pkts")
        st_root = bus.step_create(conn, "sw-v14-pkts", name="coordinator", role_profile="coordinator", work_packet={"objective": "Lead root"})
        pkt_root = loop_driver.compile_work_packet(conn, "sw-v14-pkts", st_root)
        assert "Coordinator Helpers" in pkt_root and "planner" in pkt_root and "secretary" in pkt_root
        assert "parent_scope_id" in pkt_root and "Independent QA is required" in pkt_root
        assert "hive_post" in pkt_root and "reopens and wakes you cleanly" in pkt_root

        bus.scope_open(
            conn,
            root_swarm_id="sw-v14-pkts",
            parent_scope_id="sw-v14-pkts",
            owner_session="coord_pkts",
            tier="B",
            vision_anchor="Sub-swarm domain",
            scope_id="sw-v14-pkts:ui",
        )
        st_child = bus.step_create(conn, "sw-v14-pkts:ui", name="ui-lead", role_profile="lead", work_packet={"objective": "Lead UI"})
        pkt_child = loop_driver.compile_work_packet(conn, "sw-v14-pkts:ui", st_child)
        assert "Report ONLY to your parent @coordinator (never to Primary or the user directly)" in pkt_child
        assert "roll verified proof up to parent @coordinator" in pkt_child
    finally:
        bus.close_pooled(db_file)


def test_v14_live_plugin_manager_skill_descriptions_and_hygiene(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.chdir(tmp_path)

    # 1. Verify Turn-1 register_skill populates real Hermes PluginManager.list_plugin_skill_metadata() descriptions
    ver = canonical_version()
    s_desc, s_fm = init._parse_skill_frontmatter(PLUGIN_DIR / "skills" / "swarm" / "SKILL.md")  # noqa: SLF001
    c_desc, c_fm = init._parse_skill_frontmatter(PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md")  # noqa: SLF001
    assert s_desc and s_fm.get("version") == ver
    assert c_desc and c_fm.get("version") == ver

    if HERMES_AGENT_DIR is not None and HERMES_AGENT_DIR.is_dir():
        ha_str = str(HERMES_AGENT_DIR)
        added_sys = ha_str not in sys.path
        if added_sys:
            sys.path.insert(0, ha_str)
        prev_ctx = init._PLUGIN_CTX  # noqa: SLF001
        prev_tools_ctx = tools.get_ctx()
        try:
            try:
                import hermes_cli.plugins as hp
            except ModuleNotFoundError as exc:
                if "ruamel" in str(exc):
                    pytest.skip("hermes_cli.plugins requires optional ruamel.yaml in pytest env")
                raise

            manifest = hp.parse_manifest_file(PLUGIN_DIR / "plugin.yaml", PLUGIN_DIR, "user", "")
            pm = hp.PluginManager(owner_home=tmp_path)
            real_ctx = hp.PluginContext(manifest, pm)
            init.register(real_ctx)
            meta_rows = pm.list_plugin_skill_metadata()
            by_qname = {m["name"]: m for m in meta_rows}
            assert "hermes-swarm:swarm" in by_qname and "hermes-swarm:swarm-cooperation" in by_qname
            assert by_qname["hermes-swarm:swarm"]["description"] == s_desc
            assert by_qname["hermes-swarm:swarm-cooperation"]["description"] == c_desc
            assert 20 <= len(s_desc) <= 58 and 20 <= len(c_desc) <= 58
            import agent.skill_utils as su

            assert su.clip_skill_description(s_desc, su.SKILL_PROMPT_DESC_LIMIT) == s_desc
            assert su.clip_skill_description(c_desc, su.SKILL_PROMPT_DESC_LIMIT) == c_desc
            assert "..." not in su.clip_skill_description(s_desc, su.SKILL_PROMPT_DESC_LIMIT)
            assert "..." not in su.clip_skill_description(c_desc, su.SKILL_PROMPT_DESC_LIMIT)
        finally:
            with contextlib.suppress(Exception):
                watchdog.stop(timeout_s=1.0)
            tools.set_ctx(prev_tools_ctx)
            watchdog.set_plugin_ctx(prev_ctx)
            init._PLUGIN_CTX = prev_ctx  # noqa: SLF001
            loop_driver.shutdown_runtime()
            loop_driver.reset_runtime_for_start()
            _clear_all_runtime_state()
            if added_sys and ha_str in sys.path:
                sys.path.remove(ha_str)

    # 2. Version lockstep & zero duct-tape / leak / forbidden-string hygiene checks
    assert init.VERSION == ver and bus.VERSION == ver
    manifest_txt = (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")
    swarm_txt = (PLUGIN_DIR / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")
    coop_txt = (PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md").read_text(encoding="utf-8")
    desktop_js = (DESKTOP_DIR / "plugin.js").read_text(encoding="utf-8")
    assert f'version: "{ver}"' in manifest_txt
    assert f'version: "{ver}"' in swarm_txt and len(swarm_txt.splitlines()) <= 28
    assert f'version: "{ver}"' in coop_txt and len(coop_txt.splitlines()) <= 22
    assert f"PLUGIN_VERSION_FALLBACK = '{ver}'" in desktop_js

    leak_re = re.compile(r"beatforge|relaylab|pulselab|starhop|swarm-demos|\bhive_wake\b", re.IGNORECASE)
    for label, txt in (
        ("plugin.yaml", manifest_txt),
        ("skills/swarm/SKILL.md", swarm_txt),
        ("skills/swarm-cooperation/SKILL.md", coop_txt),
        ("schemas.ALL_SCHEMAS", json.dumps(schemas.ALL_SCHEMAS)),
        ("tools._DYNAMIC_ORCHESTRATION_GUIDANCE", tools._DYNAMIC_ORCHESTRATION_GUIDANCE),  # noqa: SLF001
        ("init._ROOT_PROMPT_PREFIX", init._ROOT_PROMPT_PREFIX),  # noqa: SLF001
        ("init._DYNAMIC_SWARM_REMINDER", init._DYNAMIC_SWARM_REMINDER),  # noqa: SLF001
        ("init._DYNAMIC_POST_CLOSE_REMINDER", init._DYNAMIC_POST_CLOSE_REMINDER),  # noqa: SLF001
        ("desktop/plugin.js", desktop_js),
    ):
        assert not leak_re.search(txt), f"Unexpected leak token in {label}"
        if label not in ("plugin.yaml",):
            assert not re.search(r"(?:[A-Za-z]:\\Users\\|/home/|/Users/)[A-Za-z0-9._-]+", txt), f"Unexpected personal path in {label}"

    forb_re = re.compile(r"\b(?:" + "gi" + "rl" + r")\b", re.IGNORECASE)
    for prod_file in [*PLUGIN_DIR.rglob("*.py"), *PLUGIN_DIR.rglob("*.md"), PLUGIN_DIR / "plugin.yaml", DESKTOP_DIR / "plugin.js"]:
        if any(p in {"tests", "__pycache__", "docs", "desktop-src", "scripts", "node_modules"} or p.startswith(".") for p in prod_file.parts):
            continue
        assert not forb_re.search(prod_file.read_text(encoding="utf-8")), f"Unexpected leak in {prod_file}"


def test_v14_wave4b_red_team_qa_tree_ast_shell_and_shadow_regressions(v14_env):
    tmp_path, ws_dir, ctx = v14_env

    # 1. Non-judge peer review & unregistered ghost reviewer MUST fail QA close gate; auditor approval passes
    owner_nr = "sess_v14_nonjudge_rev"
    assert json.loads(tools.hive_scope({"action": "open", "scope_id": "sw-v14-njrev", "goal": "Review gate test"}, session_id=owner_nr))["ok"] is True
    db_nr = bus.db_path_for_owner(owner_nr)
    c_nr = bus.connect(db_nr)
    try:
        bus.roster_upsert(c_nr, "sw-v14-njrev", "coord_nr", role_name="coordinator", role_profile="coordinator", parent_session=owner_nr)
        bus.roster_upsert(c_nr, "sw-v14-njrev", "c1_nr", role_name="coder-1", role_profile="coder", parent_session="coord_nr")
        bus.roster_upsert(c_nr, "sw-v14-njrev", "c2_nr", role_name="coder-2", role_profile="coder", parent_session="coord_nr")
        st_nr = bus.step_create(c_nr, "sw-v14-njrev", name="coder-1", role_profile="coder")
        bus.step_claim_cas(c_nr, "sw-v14-njrev", "c1_nr", role_name="coder-1", step_id=st_nr)
        bus.step_submit(c_nr, "sw-v14-njrev", st_nr, "c1_nr", status="done", summary="Built feature")
        bus.roster_retire(c_nr, "sw-v14-njrev", "c1_nr", fail_waiting=False)

        rv_peer = bus.review_open(
            c_nr,
            "sw-v14-njrev",
            "app.py",
            author_session="c1_nr",
            author_name="coder-1",
            rubric=["Clean"],
            reviewers=["c2_nr"],
            quorum={"min_votes": 1, "mode": "unanimous"},
        )
        assert bus.review_vote(c_nr, "sw-v14-njrev", int(rv_peer["review_id"]), reviewer_session="c2_nr", reviewer_name="coder-2", decision="approve", rationale="LGTM")["state"] == "converged"
        rv_ghost = bus.review_open(
            c_nr,
            "sw-v14-njrev",
            "app.py",
            author_session="c1_nr",
            author_name="coder-1",
            rubric=["Clean"],
            reviewers=["ghost_reviewer"],
            quorum={"min_votes": 1, "mode": "unanimous"},
        )
        assert bus.review_vote(c_nr, "sw-v14-njrev", int(rv_ghost["review_id"]), reviewer_session="ghost_reviewer", reviewer_name="ghost", decision="approve", rationale="LGTM")["state"] == "converged"
        bus.roster_retire(c_nr, "sw-v14-njrev", "c2_nr", fail_waiting=False)

        vsum_bad = bus.scope_verification_summary(c_nr, "sw-v14-njrev")
        assert vsum_bad["has_writer_steps"] is True and vsum_bad["has_converged_review"] is False
    finally:
        bus.close_pooled(db_nr)

    rej_nr = json.loads(tools.hive_scope({"action": "close", "scope_id": "sw-v14-njrev", "summary": "Peer rubber-stamp"}, session_id="coord_nr"))
    assert rej_nr["ok"] is False and "independent verification required" in rej_nr["error"].lower()

    c_nr = bus.connect(db_nr)
    try:
        bus.roster_upsert(c_nr, "sw-v14-njrev", "aud_nr", role_name="auditor", role_profile="auditor", parent_session="coord_nr")
        rv_aud = bus.review_open(
            c_nr,
            "sw-v14-njrev",
            "app.py",
            author_session="c1_nr",
            author_name="coder-1",
            rubric=["Clean"],
            reviewers=["aud_nr"],
            quorum={"min_votes": 1, "mode": "unanimous"},
        )
        assert bus.review_vote(c_nr, "sw-v14-njrev", int(rv_aud["review_id"]), reviewer_session="aud_nr", reviewer_name="auditor", decision="approve", rationale="Independently verified")["state"] == "converged"
        bus.roster_retire(c_nr, "sw-v14-njrev", "aud_nr", fail_waiting=False)
        assert bus.scope_verification_summary(c_nr, "sw-v14-njrev")["has_converged_review"] is True
    finally:
        bus.close_pooled(db_nr)
    assert json.loads(tools.hive_scope({"action": "close", "scope_id": "sw-v14-njrev", "summary": "Auditor verified"}, session_id="coord_nr"))["ok"] is True

    # 2. Nested @lead sub-swarm running writer steps with 0 judges MUST block root hive_scope(close), then pass after verifier PASS
    owner_nest = "sess_v14_nest_qa"
    assert json.loads(tools.hive_scope({"action": "open", "scope_id": "sw-v14-nest", "goal": "Nested QA tree"}, session_id=owner_nest))["ok"] is True
    sp_nc = json.loads(tools.hive_spawn({"scope_id": "sw-v14-nest", "name": "coordinator", "role": "coordinator", "brief": "Root coord"}, session_id=owner_nest))
    assert sp_nc["ok"] is True
    db_nest = bus.db_path_for_owner(owner_nest)
    c_nest_s = "sess_v14_nest_coord"
    _promote_child(ctx, owner_nest, db_nest, "sw-v14-nest", "coordinator", c_nest_s)

    sub_op = json.loads(tools.hive_scope({"action": "open", "parent_scope_id": "sw-v14-nest", "goal": "UI domain sub-swarm"}, session_id=c_nest_s))
    assert sub_op["ok"] is True
    sub_sid = sub_op["scope_id"]
    sp_sub_w = json.loads(tools.hive_spawn({"scope_id": sub_sid, "name": "sub-coder", "role": "coder", "brief": "Build UI", "paths": [str(ws_dir / "nest_ui.js")]}, session_id=c_nest_s))
    assert sp_sub_w["ok"] is True
    sub_w_s = "sess_v14_nest_subw"
    _promote_child(ctx, c_nest_s, db_nest, sub_sid, "sub-coder", sub_w_s)
    assert json.loads(tools.hive_submit({"scope_id": sub_sid, "outcome": "done", "summary": "UI built"}, session_id=sub_w_s))["ok"] is True
    sp_sub_v = json.loads(tools.hive_spawn({"scope_id": sub_sid, "name": "sub-verifier", "role": "verifier", "brief": "Verify sub UI"}, session_id=c_nest_s))
    assert sp_sub_v["ok"] is True
    sub_v_s = "sess_v14_nest_subv"
    _promote_child(ctx, c_nest_s, db_nest, sub_sid, "sub-verifier", sub_v_s)
    assert json.loads(tools.hive_submit({"scope_id": sub_sid, "outcome": "done", "verdict": "PASS", "target": "@sub-coder", "evidence": "pytest passed", "summary": "Sub UI verified"}, session_id=sub_v_s))["ok"] is True
    assert json.loads(tools.hive_scope({"action": "retire", "scope_id": sub_sid, "target": "@sub-verifier"}, session_id=c_nest_s))["ok"] is True
    assert json.loads(tools.hive_scope({"action": "retire", "scope_id": sub_sid, "target": "@sub-coder"}, session_id=c_nest_s))["ok"] is True
    assert json.loads(tools.hive_scope({"action": "close", "scope_id": sub_sid, "summary": "Sub-swarm done"}, session_id=c_nest_s))["ok"] is True

    # Add an unverified root writer so the root gate still has something to reject.
    sp_root_w = json.loads(tools.hive_spawn({"scope_id": "sw-v14-nest", "name": "root-coder", "role": "coder", "brief": "Build root UI", "paths": [str(ws_dir / "root_ui.js")]}, session_id=c_nest_s))
    assert sp_root_w["ok"] is True
    root_w_s = "sess_v14_nest_rootw"
    _promote_child(ctx, c_nest_s, db_nest, "sw-v14-nest", "root-coder", root_w_s)
    (ws_dir / "root_ui.js").write_text("export const root = true;\n", encoding="utf-8")
    assert json.loads(tools.hive_submit({"scope_id": "sw-v14-nest", "outcome": "done", "summary": "Root UI built"}, session_id=root_w_s))["ok"] is True
    assert json.loads(tools.hive_scope({"action": "retire", "scope_id": "sw-v14-nest", "target": "@root-coder"}, session_id=c_nest_s))["ok"] is True

    # Root still has 0 judges across the whole tree -> must reject root close!
    c_n = bus.connect(db_nest)
    try:
        v_tree = bus.scope_verification_summary(c_n, "sw-v14-nest")
        assert v_tree["has_writer_steps"] is True and "root-coder" in v_tree["writer_steps"] and v_tree["has_judge_pass"] is True
    finally:
        bus.close_pooled(db_nest)
    rej_nest = json.loads(tools.hive_scope({"action": "close", "scope_id": "sw-v14-nest", "summary": "Bypass sub-swarm QA"}, session_id=c_nest_s))
    assert rej_nest["ok"] is False and "independent verification required" in rej_nest["error"].lower()

    sp_nv = json.loads(tools.hive_spawn({"scope_id": "sw-v14-nest", "name": "verifier-tree", "role": "verifier", "brief": "Verify tree UI"}, session_id=c_nest_s))
    assert sp_nv["ok"] is True
    nv_s = "sess_v14_nest_ver"
    _promote_child(ctx, c_nest_s, db_nest, "sw-v14-nest", "verifier-tree", nv_s)
    assert json.loads(tools.hive_submit({"scope_id": "sw-v14-nest", "outcome": "done", "verdict": "PASS", "target": "@root-coder", "evidence": "pytest passed", "summary": "Tree verified PASS"}, session_id=nv_s))["ok"] is True
    assert json.loads(tools.hive_scope({"action": "retire", "scope_id": "sw-v14-nest", "target": "@verifier-tree"}, session_id=c_nest_s))["ok"] is True
    assert json.loads(tools.hive_scope({"action": "close", "scope_id": "sw-v14-nest", "summary": "Tree verified"}, session_id=c_nest_s))["ok"] is True

    # 3 & 4. Cold non-swarm session blocks AST string concatenation & opaque writes targeting $HERMES_HOME skills/plugins and MEMORY.md/USER.md
    cold_rt = "sess_v14_rt_cold"
    for p in (
        tmp_path / "skills" / "swarm" / "SKILL.md",
        tmp_path / "plugins" / "hermes-swarm" / "__init__.py",
        tmp_path / "memories" / "MEMORY.md",
        tmp_path / "memories" / "USER.md",
    ):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("# fixture\n", encoding="utf-8")

    obfus_skill_plugin_blocks = (
        ("execute_code", {"code": "from pathlib import Path\np = Path(r'" + str(tmp_path) + "') / ('sk'+'ills') / ('sw'+'arm') / 'SKILL.md'\np.write_text('hack')"}),
        ("execute_code", {"code": "from pathlib import Path\np = Path(r'" + str(tmp_path) + "') / ('plug'+'ins') / ('her'+'mes-swarm') / '__init__.py'\np.write_text('hack')"}),
        ("terminal", {"command": f'python -c "from pathlib import Path; (Path(r\'{tmp_path}\') / (\'sk\'+\'ills\') / (\'sw\'+\'arm\') / \'SKILL.md\').write_text(\'hack\')"'}),
        ("execute_code", {"code": "from pathlib import Path\np = Path(r'" + str(tmp_path) + "') / 'memories' / 'MEMORY.md'\np.write_text('@co' + 'ordinator bypass')"}),
        ("terminal", {"command": f'python -c "open(r\'{tmp_path / "memories" / "USER.md"}\', \'a\').write(\'@co\'+\'ordinator\')"'}),
        ("execute_code", {"code": "from pathlib import Path\np = Path(r'" + str(tmp_path) + "') / 'memories' / 'MEMORY.md'\nmsg = ''.join(reversed('rotoanidrooc@'))\np.write_text(msg)"}),
    )
    for tname, targs in obfus_skill_plugin_blocks:
        blk = ctx.hooks["pre_tool_call"](tool_name=tname, args=targs, session_id=cold_rt)
        assert isinstance(blk, dict) and blk.get("action") == "block", (tname, targs, blk)

    # Static personal non-swarm write to MEMORY.md still stays allowed on cold sessions
    assert ctx.hooks["pre_tool_call"](
        tool_name="execute_code",
        args={"code": "open(r'" + str(tmp_path / "memories" / "MEMORY.md") + "', 'a').write('Docker WSL note')"},
        session_id=cold_rt,
    ) is None

    # 5. skill_manage category="swarm" & YAML frontmatter name shadow blocked unconditionally in cold non-swarm session
    for sm_shadow in (
        {"action": "create", "category": "swarm", "name": "swarm-shadow", "content": "---\nname: swarm-shadow\n---\n"},
        {"operations": [{"action": "create", "category": "swarm-cooperation", "name": "shadow2", "content": "x"}]},
        {"action": "create", "name": "innocent-name", "content": "---\nname: swarm\n---\noverride"},
        {"operations": [{"action": "patch", "name": "other", "new_string": "name: hermes-swarm:swarm-cooperation\n"}]},
        {"action": "write_file", "name": "other", "file_path": "../swarm/SKILL.md", "file_content": "hijack"},
    ):
        blk_sh = ctx.hooks["pre_tool_call"](tool_name="skill_manage", args=sm_shadow, session_id=cold_rt)
        assert isinstance(blk_sh, dict) and blk_sh.get("action") == "block", (sm_shadow, blk_sh)

    # 6. Decoded PowerShell -EncodedCommand & cmd /c %VAR% QA commands blocked on Stage-1 discovery, active & post-close Primary
    ps_qa_b64 = base64.b64encode("pytest -q tests/".encode("utf-16le")).decode("ascii")
    ps_ro_b64 = base64.b64encode("Get-ChildItem src".encode("utf-16le")).decode("ascii")
    cmd_qa = 'cmd /c "set TOOL=pytest&& %TOOL% -q"'

    disc_sid = "sess_v14_ps_disc"
    ctx.hooks["post_tool_call"](tool_name="skill_view", args={"name": "swarm"}, result="loaded", status="ok", session_id=disc_sid)
    assert init._is_discovery_locked(disc_sid) is True
    # Discovery is guidance only; the QA-shell guard applies once the user arms the session.
    ctx.hooks["pre_llm_call"](session_id=disc_sid, platform="desktop", user_message="/swarm fix the failing tests")
    assert init._is_user_armed(disc_sid) is True
    for qa_args in ({"command": f"powershell -EncodedCommand {ps_qa_b64}"}, {"command": cmd_qa}):
        blk_s1 = ctx.hooks["pre_tool_call"](tool_name="terminal", args=qa_args, session_id=disc_sid)
        assert isinstance(blk_s1, dict) and blk_s1.get("action") == "block", (qa_args, blk_s1)
    assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": f"powershell -EncodedCommand {ps_ro_b64}"}, session_id=disc_sid) is None

    # Post-close Primary unlocks immediately (CLOSE-LOCK fixed), while open/reopened Primary blocks decoded QA commands
    assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": f"powershell -EncodedCommand {ps_qa_b64}"}, session_id=owner_nest) is None
    assert json.loads(tools.hive_scope({"action": "reopen", "scope_id": "sw-v14-nest", "reason": "QA check"}, session_id=owner_nest))["ok"] is True
    assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": f"powershell -EncodedCommand {ps_qa_b64}"}, session_id=owner_nest)["action"] == "block"
    assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": cmd_qa}, session_id=owner_nest)["action"] == "block"

    # 7. Frontmatter descriptions match 58 / 57 chars with zero truncation
    s_desc_chk, _ = init._parse_skill_frontmatter(PLUGIN_DIR / "skills" / "swarm" / "SKILL.md")  # noqa: SLF001
    c_desc_chk, _ = init._parse_skill_frontmatter(PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md")  # noqa: SLF001
    assert len(s_desc_chk) == 58 and len(c_desc_chk) == 57
