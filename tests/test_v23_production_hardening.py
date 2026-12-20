"""v23 Production Hardening Comprehensive Regression & Scale Suite.

Verifies every consensus and unique audit fix across Waves 1-3:
  1. CS-1 / CS-2 cold-session isolation & O(1) fast-path
  2. B1-SEC batched tool_call repair + downstream gate enforcement
  3. A2-REG opt-in, skill_view isolation, post-close unlock, suspend/resume
  4. E4 / G1-BYP shell/python obfuscation blocking + genuine measurement allow + NTFS ADS
  5. C4-REG SQLite-backed pre_verify bypass & retry persistence
  6. B2 / B3 / B4 / B5 / D2 judge clamp, atomic claim transfer + claim_history, out-of-cwd publish, .venv junction
  7. C1 / C2 / C3 / C5 coordinator split refusal, plan_steps adoption, max_attempts ceiling, orphan recovery
  8. hive_artifact(name=...), hive_inbox filters, hive_submit/hive_review contract_schema & verdict_data
  9. Worktree git-status handback (>32 files) + 0=unlimited scale + cycle guard + AIMD backoff + progress breaker
 10. board_state.needs_you, SSE /events scope_id + idle non-poll, plugin.yaml/runtime_state/policies parity, install/uninstall
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
import yaml

from _kit import PLUGIN_DIR, REPO_ROOT, canonical_version, load

init = load("__init__")
bus = load("bus")
tools = load("tools")
schemas = load("schemas")
policies = load("policies")
runtime_state = load("runtime_state")
hooks = load("hooks")
intent_guard = load("intent_guard")
loop_driver = load("loop_driver")
watchdog = load("watchdog")
board_state = load("board_state")
store_schema = load("store_schema")
plugin_api = load("dashboard.plugin_api")


class _DummyCtx:
    def __init__(self, session_id: str = "sess_v23_pri", cwd: Path | None = None) -> None:
        self.session_id = session_id
        self.cwd = str(cwd or Path.cwd())
        self.tools: list[dict] = []
        self.hooks: dict[str, list] = {}
        self.commands: dict[str, dict] = {}
        self.cards: list[dict] = []
        self.cfg: dict = {}
        self._seq: int = 0

    def register_tool(self, *, name, description="", parameters=None, handler=None, schema=None, **_kw):
        self.tools.append({"name": name, "description": description, "parameters": parameters, "schema": schema, "handler": handler})

    def register_hook(self, event, fn):
        self.hooks.setdefault(event, []).append(fn)

    def register_command(self, name, handler, description="", args_usage="", **_kw):
        self.commands[name] = {"handler": handler, "description": description, "args_usage": args_usage}

    def register_skill(self, *_a, **_kw):
        return None

    def post_card(self, **kw):
        self.cards.append(kw)

    def session_cwd(self) -> str:
        return self.cwd

    def get_config(self, key: str, default=None):
        return self.cfg.get(key, default)

    def inject_message(self, session_id: str, text: str, **_kw) -> bool:
        return True

    def dispatch_tool(self, name: str, args: dict | None = None, *, session_id: str = "") -> str:
        payload = dict(args or {})
        self._seq += 1
        seq = self._seq
        if name == "delegate_task":
            tasks = payload.get("tasks") or []
            if len(tasks) > 1:
                return json.dumps([{"ok": True, "subagent_id": f"v23-sa-{seq}-{k}"} for k in range(len(tasks))])
            return json.dumps({"ok": True, "subagent_id": f"v23-sa-{seq}"})
        if name in tools.TOOL_HANDLERS:
            return tools.TOOL_HANDLERS[name](payload, session_id=session_id)
        return json.dumps({"ok": False, "error": f"unknown tool {name}"})


@pytest.fixture()
def v23_env(tmp_path, monkeypatch):
    hh_dir = tmp_path / "LocalAppData" / "hermes"
    hh_dir.mkdir(parents=True, exist_ok=True)
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    (hh_dir / "config.yaml").write_text("plugins:\n  enabled:\n    - hermes-swarm\n", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(hh_dir.parent))
    monkeypatch.setenv("HERMES_HOME", str(hh_dir))
    monkeypatch.delenv("HERMES_SWARM_DB", raising=False)
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.chdir(ws_dir)

    runtime_state._RUNTIME_CONFIG.update(runtime_state._RUNTIME_CONFIG_DEFAULTS)
    loop_driver.reset_runtime_for_start()
    ctx = _DummyCtx(cwd=ws_dir)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    monkeypatch.setattr(tools, "get_ctx", lambda: ctx)
    yield hh_dir, ws_dir, ctx
    watchdog.stop(timeout_s=2.0)
    runtime_state._RUNTIME_CONFIG.update(runtime_state._RUNTIME_CONFIG_DEFAULTS)
    with pytest.MonkeyPatch.context():
        pass


def _pre_tool(ctx: _DummyCtx, tool_name: str, args: dict, session_id: str) -> dict | None:
    res = None
    for fn in ctx.hooks.get("pre_tool_call", []):
        out = fn(tool_name=tool_name, args=args, session_id=session_id)
        if out is not None:
            res = out
    return res


def _pre_llm(ctx: _DummyCtx, *, session_id: str, user_message: str = "") -> dict | None:
    res = None
    for fn in ctx.hooks.get("pre_llm_call", []):
        out = fn(session_id=session_id, user_message=user_message)
        if out is not None:
            res = out
    return res


def _bind_member_session(ctx: _DummyCtx, owner_sid: str, parent_sid: str, scope_id: str, name: str) -> str:
    dbp = bus.db_path_for_owner(owner_sid)
    conn = bus.connect(dbp)
    try:
        target = None
        for r in bus.roster_list(conn, scope_id):
            if r.get("role_name") == name or r.get("lane_key") == name:
                target = r
                break
        assert target is not None, f"member {name!r} not found in scope {scope_id!r}"
        sub_id = str(target.get("subagent_id") or "")
        cur_cs = str(target.get("child_session") or "")
        if not cur_cs or cur_cs.startswith(("pending:", "pending-", "spawning:")):
            ctx._seq += 1
            real_cs = f"sess_v23_{name}_{ctx._seq}"
            bus.close_pooled(dbp)
            for fn in ctx.hooks.get("subagent_start", []):
                fn(
                    parent_session_id=parent_sid,
                    child_session_id=real_cs,
                    child_subagent_id=sub_id,
                    child_goal=str(target.get("goal") or ""),
                )
            return real_cs
        return cur_cs
    finally:
        bus.close_pooled(dbp)


def _spawn_coord_and_scope(ctx: _DummyCtx, pri: str, scope_id: str, goal: str) -> str:
    assert _pre_llm(ctx, session_id=pri, user_message=f"/swarm {goal}") is None
    op = json.loads(tools.hive_scope({"action": "open", "scope_id": scope_id, "goal": goal}, session_id=pri))
    assert op["ok"] is True, op
    sp = json.loads(
        tools.hive_spawn(
            {"scope_id": scope_id, "role": "coordinator", "name": "coordinator", "brief": f"Coordinate {goal}"},
            session_id=pri,
        )
    )
    assert sp["ok"] is True, sp
    return _bind_member_session(ctx, pri, pri, scope_id, "coordinator")


def _spawn_worker(pri: str, caller_sid: str, scope_id: str, **worker_args) -> tuple[dict, str]:
    res = json.loads(tools.hive_spawn({"scope_id": scope_id, **worker_args}, session_id=caller_sid))
    assert res["ok"] is True, res
    name = str(res.get("name") or worker_args.get("name") or worker_args.get("role"))
    ctx = tools.get_ctx()
    return res, _bind_member_session(ctx, pri, caller_sid, scope_id, name)


def _git_init_commit(repo_dir: Path, files: dict[str, str]) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "v23@test.local"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "V23 Test"], cwd=repo_dir, check=True, capture_output=True)
    for rel, content in files.items():
        p = repo_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()


# ---------------------------------------------------------------------------
# 1. CS-1 / CS-2: Cold session isolation + O(1) fast-path
# ---------------------------------------------------------------------------
def test_v23_cs1_cs2_cold_isolation_and_fast_path(v23_env, monkeypatch):
    hh_dir, ws_dir, ctx = v23_env
    cache_scratch = hh_dir / "cache" / "scratch"
    cache_scratch.mkdir(parents=True, exist_ok=True)
    other_pdata = hh_dir / "plugin-data" / "other-plugin"
    other_pdata.mkdir(parents=True, exist_ok=True)
    (other_pdata / "notes.txt").write_text("user data", encoding="utf-8")
    (cache_scratch / "probe.txt").write_text("ok", encoding="utf-8")

    cold_sid = "sess_v23_cold"
    # Cold session must NOT be blocked on cache/, cache/scratch/, or non-swarm plugin-data/
    assert _pre_tool(ctx, "read_file", {"path": str(cache_scratch / "probe.txt")}, cold_sid) is None
    assert _pre_tool(ctx, "write_file", {"path": str(cache_scratch / "out.txt"), "content": "x"}, cold_sid) is None
    assert _pre_tool(ctx, "read_file", {"path": str(other_pdata / "notes.txt")}, cold_sid) is None
    assert _pre_tool(ctx, "search_files", {"target": "user", "path": str(other_pdata)}, cold_sid) is None

    # Cold session MUST still be blocked from swarm-bus internals
    bus_root = bus.swarm_bus_root()
    bus_root.mkdir(parents=True, exist_ok=True)
    blk_db = _pre_tool(ctx, "read_file", {"path": str(bus_root / "swarm_bus.db")}, cold_sid)
    assert isinstance(blk_db, dict) and blk_db.get("action") == "block"
    blk_sess = _pre_tool(ctx, "list_dir", {"path": str(bus_root / "sessions")}, cold_sid)
    assert isinstance(blk_sess, dict) and blk_sess.get("action") == "block"
    blk_blob = _pre_tool(ctx, "read_file", {"path": str(bus_root / "blobs" / "abc")}, cold_sid)
    assert isinstance(blk_blob, dict) and blk_blob.get("action") == "block"

    # CS-2: O(1) fast-path on cold pre_llm_call when no open scopes exist (no DB opens)
    open_calls = 0
    orig_open = runtime_state._open_unpooled

    def _counting_open(*a, **kw):
        nonlocal open_calls
        open_calls += 1
        return orig_open(*a, **kw)

    monkeypatch.setattr(runtime_state, "_open_unpooled", _counting_open)
    assert _pre_llm(ctx, session_id=cold_sid, user_message="explain python lists") is None
    assert open_calls == 0


# ---------------------------------------------------------------------------
# 2. B1-SEC: Batched tool_call repair + downstream gate enforcement
# ---------------------------------------------------------------------------
def test_v23_b1_sec_batched_tool_call_never_bypasses_gates(v23_env):
    hh_dir, ws_dir, ctx = v23_env
    pri = "sess_v23_b1_pri"
    assert _pre_llm(ctx, session_id=pri, user_message="/swarm b1 test") is None
    op = json.loads(tools.hive_scope({"action": "open", "scope_id": "sw-v23-b1", "goal": "B1 security"}, session_id=pri))
    assert op["ok"] is True

    db_path = bus.swarm_bus_root() / "swarm_bus.db"
    # Mixed batch: role-as-tool call + unauthorized write_file targeting swarm_bus.db
    blk_db = _pre_tool(
        ctx,
        "tool_call",
        {
            "calls": [
                {"name": "coordinator", "arguments": {"to": "coordinator", "message": "hi"}},
                {"name": "write_file", "arguments": {"path": str(db_path), "content": "corrupt"}},
            ]
        },
        pri,
    )
    assert isinstance(blk_db, dict) and blk_db.get("action") == "block"

    # Mixed batch: role-as-tool + Primary write to a Python source file (Vision-Only Primary must block!)
    blk_py = _pre_tool(
        ctx,
        "tool_call",
        {
            "calls": [
                {"name": "coordinator", "arguments": {"to": "coordinator", "message": "hi"}},
                {"name": "write_file", "arguments": {"path": str(ws_dir / "app.py"), "content": "print(1)"}},
            ]
        },
        pri,
    )
    assert isinstance(blk_py, dict) and blk_py.get("action") == "block"


# ---------------------------------------------------------------------------
# 3. A2-REG, post-close unlock, suspend/resume
# ---------------------------------------------------------------------------
def test_v23_a2_opt_in_skill_view_unlock_and_suspend_resume(v23_env):
    _, ws_dir, ctx = v23_env
    sid = "sess_v23_a2"

    # skill_view("swarm") under explicit mode must NOT unlock or arm Primary
    ctx.cfg["activation_mode"] = "explicit"
    runtime_state._maybe_refresh_config(force=True)
    assert _pre_tool(ctx, "skill_view", {"name": "swarm"}, sid) is None
    assert runtime_state._is_opted_in_ram(sid) is False
    blk_skill = _pre_tool(ctx, "hive_scope", {"action": "open", "scope_id": "sw-v23-nope", "goal": "no"}, sid)
    assert isinstance(blk_skill, dict) and blk_skill.get("action") == "block"

    # Explicit `/swarm` opt-in arms Primary (natural-language prose never does)
    ctx.cfg["activation_mode"] = "dynamic"
    runtime_state._maybe_refresh_config(force=True)
    assert _pre_llm(ctx, session_id=sid, user_message="use swarm to build this module") is None
    assert runtime_state._is_opted_in_ram(sid) is False
    assert _pre_llm(ctx, session_id=sid, user_message="/swarm build this module") is None
    assert runtime_state._is_opted_in_ram(sid) is True
    op = json.loads(tools.hive_scope({"action": "open", "scope_id": "sw-v23-a2", "goal": "Build module"}, session_id=sid))
    assert op["ok"] is True

    # While open, Primary cannot write .py directly
    blk_open = _pre_tool(ctx, "write_file", {"path": str(ws_dir / "mod.py"), "content": "x = 1\n"}, sid)
    assert isinstance(blk_open, dict) and blk_open.get("action") == "block"

    # Suspend unlocks Primary immediately without closing scope; resume re-arms Primary
    susp = json.loads(tools.hive_scope({"action": "suspend", "scope_id": "sw-v23-a2"}, session_id=sid))
    assert susp["ok"] is True and susp["suspended"] is True
    assert _pre_tool(ctx, "write_file", {"path": str(ws_dir / "mod.py"), "content": "x = 1\n"}, sid) is None

    res = json.loads(tools.hive_scope({"action": "resume", "scope_id": "sw-v23-a2"}, session_id=sid))
    assert res["ok"] is True and res["suspended"] is False
    blk_resumed = _pre_tool(ctx, "write_file", {"path": str(ws_dir / "mod.py"), "content": "x = 2\n"}, sid)
    assert isinstance(blk_resumed, dict) and blk_resumed.get("action") == "block"

    # Closing scope unlocks Primary immediately
    cl = json.loads(tools.hive_scope({"action": "close", "scope_id": "sw-v23-a2", "summary": "done"}, session_id=sid))
    assert cl["ok"] is True
    assert _pre_tool(ctx, "write_file", {"path": str(ws_dir / "mod.py"), "content": "x = 3\n"}, sid) is None


# ---------------------------------------------------------------------------
# 4. E4 / G1-BYP: Shell/Python obfuscation + genuine measurement + NTFS ADS
# ---------------------------------------------------------------------------
def test_v23_e4_g1_obfuscation_read_only_and_ntfs_ads(v23_env):
    _, ws_dir, ctx = v23_env
    pri = "sess_v23_e4_pri"
    coord_sid = _spawn_coord_and_scope(ctx, pri, "sw-v23-e4", "E4 guard")
    _, ver_sid = _spawn_worker(pri, coord_sid, "sw-v23-e4", role="verifier", name="ver-e4", brief="Verify only")
    # This test exercises obfuscation guards across 12 probes; disable the Cut 3 probe cap explicitly.
    _bconn = bus.connect(bus.db_path_for_owner(pri))
    try:
        for _sr in _bconn.execute("SELECT step_id, work_packet_json FROM steps WHERE scope_id='sw-v23-e4' AND child_session=?", (ver_sid,)).fetchall():
            _wp = json.loads(_sr["work_packet_json"] or "{}")
            _wp["max_tool_calls"] = 0
            _bconn.execute("UPDATE steps SET work_packet_json=? WHERE scope_id='sw-v23-e4' AND step_id=?", (json.dumps(_wp), _sr["step_id"]))
        _bconn.commit()
    finally:
        _bconn.close()
    (ws_dir / "src.py").write_text("a = 1\n", encoding="utf-8")

    # Mutating / obfuscated shells & python snippets MUST be blocked for read-only verifier
    blocked_cmds = [
        ("terminal", {"command": "sed -n '1w pwn.py' src.py"}),
        ("terminal", {"command": "awk 'BEGIN{system(\"touch pwn.py\")}' src.py"}),
        ("terminal", {"command": "find . -fprint pwn.txt"}),
        ("terminal", {"command": "sort -o pwn.txt src.py"}),
        ("terminal", {"command": "git diff --output pwn.patch"}),
    ]
    for tn, ta in blocked_cmds:
        blk = _pre_tool(ctx, tn, ta, ver_sid)
        assert isinstance(blk, dict) and blk.get("action") == "block", (tn, ta, blk)

    blocked_py = [
        "from pathlib import Path\nwt = Path.write_text\nwt(Path('pwn.py'), 'x')",
        "import pathlib\ngetattr(pathlib.Path('pwn.py'), 'write_text')('x')",
        "import os\nfd = os.open('pwn.py', os.O_WRONLY | os.O_CREAT)\nos.close(fd)",
    ]
    for code in blocked_py:
        blk = _pre_tool(ctx, "execute_code", {"code": code}, ver_sid)
        assert isinstance(blk, dict) and blk.get("action") == "block", (code, blk)

    # Genuine read-only measurements MUST succeed
    for tn, ta in [
        ("terminal", {"command": "git status"}),
        ("terminal", {"command": "wc -l src.py"}),
        ("terminal", {"command": "grep a src.py 2>/dev/null"}),
        ("execute_code", {"code": "import hashlib, ast; print(hashlib.sha256(b'ok').hexdigest(), ast.parse('x=1'))"}),
    ]:
        assert _pre_tool(ctx, tn, ta, ver_sid) is None, (tn, ta)

    # NTFS ADS escape rejected even for writable coder
    _, cod_sid = _spawn_worker(pri, coord_sid, "sw-v23-e4", role="coder", name="cod-ads", brief="Code", paths=["src/**"])
    blk_ads = _pre_tool(ctx, "write_file", {"path": str(ws_dir / "src" / "foo.py:evil"), "content": "x"}, cod_sid)
    assert isinstance(blk_ads, dict) and blk_ads.get("action") == "block"


# ---------------------------------------------------------------------------
# 5. C4-REG: SQLite-backed pre_verify bypass & retry persistence
# ---------------------------------------------------------------------------
def test_v23_c4_reg_pre_verify_sqlite_only_and_retry_persistence(v23_env):
    _, ws_dir, ctx = v23_env
    pri = "sess_v23_c4_pri"
    coord_sid = _spawn_coord_and_scope(ctx, pri, "sw-v23-c4", "C4 verify")
    _, cod_sid = _spawn_worker(pri, coord_sid, "sw-v23-c4", role="coder", name="cod-c4", brief="Edit app.py", paths=["app.py"])

    # Simulate mutating tool call during turn
    assert _pre_tool(ctx, "write_file", {"path": str(ws_dir / "app.py"), "content": "print(1)\n"}, cod_sid) is None
    for fn in ctx.hooks.get("post_tool_call", []):
        fn(tool_name="write_file", args={"path": str(ws_dir / "app.py"), "content": "print(1)\n"}, session_id=cod_sid, result="ok")

    pre_verify = ctx.hooks["pre_verify"][0]
    # Prose containing "waiting" / "blocked" MUST NOT bypass pre_verify!
    v_prose = pre_verify(
        session_id=cod_sid,
        attempt=0,
        final_response="I am waiting and blocked on nothing, all done!",
        changed_paths=[str(ws_dir / "app.py")],
    )
    assert isinstance(v_prose, dict) and v_prose.get("action") == "continue"

    # Retry turn (attempt >= 1) STILL enforces pre_verify (never disabled by earlier nudge)
    v_retry = pre_verify(
        session_id=cod_sid,
        attempt=1,
        final_response="Still no hive_submit or evidence.",
        changed_paths=[str(ws_dir / "app.py")],
    )
    assert isinstance(v_retry, dict) and v_retry.get("action") == "continue"

    # Actual SQLite need_decision / blocked step DOES allow pre_verify pass
    nd = json.loads(tools.hive_post({"to": "coordinator", "kind": "need_decision", "message": "Need schema choice"}, session_id=cod_sid))
    assert nd["ok"] is True
    v_nd = pre_verify(
        session_id=cod_sid,
        attempt=2,
        final_response="Posted need_decision.",
        changed_paths=[str(ws_dir / "app.py")],
    )
    assert v_nd is None


# ---------------------------------------------------------------------------
# 6. B2/B3/B4/B5/D2: Judge clamp, atomic claim transfer, out-of-cwd publish, .venv junction
# ---------------------------------------------------------------------------
def test_v23_b2_b3_b4_b5_d2_claims_judges_publish_and_venv_junction(v23_env):
    _, ws_dir, ctx = v23_env
    pri = "sess_v23_b_pri"
    coord_sid = _spawn_coord_and_scope(ctx, pri, "sw-v23-b", "B-series")

    # B3: judge profiles are read-only regardless of paths or read_only=False (verifier write ban);
    # non-judge doc roles keep their historical scoped-write unlock.
    for jrole in ("briefer", "verifier", "critic"):
        prof = policies.resolve_role_profile(jrole)
        eff_ro = policies.resolve_effective_write_policy(prof, allowed_paths=["src/**"], read_only=None)
        assert eff_ro.can_write is False and ".swarm/**" not in eff_ro.write_paths
        eff_rw = policies.resolve_effective_write_policy(prof, allowed_paths=["src/**"], read_only=False)
        if prof.can_judge:
            assert eff_rw.can_write is False and eff_rw.read_only is True and eff_rw.write_paths == ()
            assert "src/**" in eff_rw.review_paths
        else:
            assert eff_rw.can_write is True and "src/**" in eff_rw.write_paths

    # D2: coordinator pre-claim transfers atomically on hive_spawn without self-deadlock & logs claim_history
    cl_pre = json.loads(tools.hive_claim({"action": "claim", "item": "src/pkg/**"}, session_id=coord_sid))
    assert cl_pre["ok"] is True

    _, cod_sid = _spawn_worker(pri, coord_sid, "sw-v23-b", role="coder", name="cod-d2", brief="Implement src/pkg", paths=["src/pkg/**"])

    conn = bus.connect(bus.db_path_for_owner(pri))
    try:
        hist = conn.execute(
            "SELECT action, holder_session, item FROM claim_history WHERE scope_id = ? ORDER BY id ASC",
            ("sw-v23-b",),
        ).fetchall()
        assert any(r["action"] in ("transfer", "reassign", "claim") and r["holder_session"] == cod_sid for r in hist)
    finally:
        bus.close_pooled(bus.db_path_for_owner(pri))

    # B5: out-of-cwd allowed_paths file publishes via hive_artifact(publish)
    ext_dir = ws_dir.parent / "external_out_b5"
    ext_dir.mkdir(parents=True, exist_ok=True)
    ext_file = ext_dir / "report.md"
    ext_file.write_text("# B5 Report\nOK\n", encoding="utf-8")
    _, ext_sid = _spawn_worker(pri, coord_sid, "sw-v23-b", role="coder", name="cod-b5", brief="Publish external", paths=[str(ext_dir / "**")])
    pub = json.loads(tools.hive_artifact({"action": "publish", "path": str(ext_file), "name": "b5-report"}, session_id=ext_sid))
    assert pub["ok"] is True and pub["name"] == "b5-report"

    # .venv / node_modules junction inside worktree must not fail _is_target_in_dirs reparse checks for code files
    wt_dir = ws_dir / "wt_b_test"
    (wt_dir / "src").mkdir(parents=True, exist_ok=True)
    venv_target = ws_dir / "shared_venv"
    venv_target.mkdir(parents=True, exist_ok=True)
    venv_link = wt_dir / ".venv"
    created = False
    if os.name == "nt":
        proc = subprocess.run(["cmd", "/c", "mklink", "/J", str(venv_link), str(venv_target)], capture_output=True, text=True)
        created = proc.returncode == 0
    if created:
        try:
            assert intent_guard._is_target_in_dirs(
                str(wt_dir / "src" / "app.py"),
                [wt_dir],
                base_cwd=str(wt_dir),
                worktree_root=str(wt_dir),
            ) is True
        finally:
            os.rmdir(venv_link)


# ---------------------------------------------------------------------------
# 7. C1 / C2 / C3 / C5: Split coordinator refusal, plan_steps adoption, max_attempts, orphan recovery
# ---------------------------------------------------------------------------
def test_v23_c1_c2_c3_c5_steps_attempts_and_orphan_recovery(v23_env):
    _, _, ctx = v23_env
    pri = "sess_v23_c_pri"
    coord_sid = _spawn_coord_and_scope(ctx, pri, "sw-v23-c", "C-series")
    dbp = bus.db_path_for_owner(pri)
    conn = bus.connect(dbp)
    try:
        coord_step = int(bus.step_for_session(conn, "sw-v23-c", coord_sid)["step_id"])
    finally:
        bus.close_pooled(dbp)

    # C1: split refuses coordinator step
    bad_split = json.loads(
        tools.hive_task(
            {
                "action": "split",
                "step_id": coord_step,
                "steps": [{"title": "a", "brief": "a"}, {"title": "b", "brief": "b"}],
            },
            session_id=coord_sid,
        )
    )
    assert bad_split["ok"] is False

    # C2: plan_steps + hive_spawn adopts matching pending step without duplicate phantom steps
    planned = json.loads(
        tools.hive_task(
            {
                "action": "plan_steps",
                "steps": [{"title": "Build API", "role": "coder", "brief": "Implement API endpoints", "paths": ["api.py"]}],
            },
            session_id=coord_sid,
        )
    )
    assert planned["ok"] is True
    planned_step_id = planned["planned"][0]["step_id"]

    sp_api, cod_sid = _spawn_worker(
        pri, coord_sid, "sw-v23-c",
        role="coder", name="cod-api", brief="Implement API endpoints", paths=["api.py"],
    )
    assert sp_api["step_id"] == planned_step_id

    # C3: step_submit & step_reassign_warm never exceed max_attempts
    conn = bus.connect(dbp)
    try:
        conn.execute("UPDATE steps SET max_attempts = 1, attempt = 1 WHERE scope_id = ? AND step_id = ?", ("sw-v23-c", planned_step_id))
        conn.commit()
        r_fail = bus.step_submit(
            conn, "sw-v23-c", planned_step_id, cod_sid,
            status="failed", summary="failed once", attempt_override=2,
        )
        assert r_fail["attempt"] <= 1
        assert bus.step_get(conn, "sw-v23-c", planned_step_id)["attempt"] <= 1

        # C5: Dead-PID / prior boot_epoch_id surfaces orphaned=True without burning retries & recovers via requeue
        conn.execute(
            "UPDATE roster SET state = 'active', owner_pid = 99999999, boot_epoch_id = 'dead-boot-epoch', orphaned = 0 WHERE scope_id = ? AND child_session = ?",
            ("sw-v23-c", cod_sid),
        )
        conn.execute(
            "UPDATE steps SET status = 'active', child_session = ?, attempt = 1, max_attempts = 2 WHERE scope_id = ? AND step_id = ?",
            (cod_sid, "sw-v23-c", planned_step_id),
        )
        conn.commit()
        rec_n = bus.reconcile_stale_active_on_boot(conn, time.time())
        assert rec_n >= 1
        st_after = bus.step_get(conn, "sw-v23-c", planned_step_id)
        assert st_after["attempt"] == 1  # retries NOT burned

        # Also verify live-PID check + board_state orphaned surfacing
        conn.execute(
            "UPDATE roster SET state = 'active', owner_pid = 99999999, boot_epoch_id = 'dead-boot-epoch', orphaned = 1 WHERE scope_id = ? AND child_session = ?",
            ("sw-v23-c", cod_sid),
        )
        conn.commit()
        pay, refused = board_state.payload_for(conn, viewer=pri, scope_id="sw-v23-c")
        assert refused is False and pay["ok"] is True
        assert cod_sid in pay.get("runtime_liveness", {}).get("orphaned_sessions", [])
    finally:
        bus.close_pooled(dbp)

    # Requeue recovers cleanly
    rq = json.loads(tools.hive_task({"action": "requeue", "step_id": planned_step_id, "reason": "recover orphan"}, session_id=coord_sid))
    assert rq["ok"] is True, rq


# ---------------------------------------------------------------------------
# 8. hive_artifact(name=...), hive_inbox filters, hive_submit/hive_review contracts
# ---------------------------------------------------------------------------
def test_v23_artifact_by_name_inbox_filters_and_contracts(v23_env):
    _, _ws, ctx = v23_env
    pri = "sess_v23_art_pri"
    coord_sid = _spawn_coord_and_scope(ctx, pri, "sw-v23-art", "Artifacts & contracts")

    schema_obj = {"required": ["verdict_data"]}
    _, crit_sid = _spawn_worker(
        pri, coord_sid, "sw-v23-art",
        role="critic", name="crit-v23", brief="Review contract", contract_schema=schema_obj,
    )

    # Artifact publish + fetch/slice/annotate by name=
    pub = json.loads(
        tools.hive_artifact(
            {"action": "publish", "name": "audit-notes", "content": "line1\nline2\nline3\nline4"},
            session_id=crit_sid,
        )
    )
    assert pub["ok"] is True
    ft = json.loads(tools.hive_artifact({"action": "fetch", "name": "audit-notes"}, session_id=pri))
    assert ft["ok"] is True and "line2" in ft["content"]
    sl = json.loads(tools.hive_artifact({"action": "slice", "name": "audit-notes", "start_line": 2, "end_line": 3}, session_id=pri))
    assert sl["ok"] is True and "line2" in sl["text"] and "line4" not in sl["text"]
    ann = json.loads(tools.hive_artifact({"action": "annotate", "name": "audit-notes", "body": "L2 verified", "line_start": 2}, session_id=pri))
    assert ann["ok"] is True and ann["anchor"]

    # hive_inbox filters: kinds, from_member, before_seq, max_chars, compact
    p1 = json.loads(tools.hive_post({"to": "all", "kind": "info", "message": "alpha note " + ("x" * 120)}, session_id=pri))
    p2 = json.loads(tools.hive_post({"to": "coordinator", "kind": "steer", "message": "beta handoff"}, session_id=crit_sid))
    p3 = json.loads(tools.hive_post({"to": "all", "kind": "info", "message": "gamma note"}, session_id=pri))
    assert p1["ok"] and p2["ok"] and p3["ok"]

    ibx_k = json.loads(tools.hive_inbox({"kinds": ["steer"], "from_member": "crit-v23", "compact": True, "max_chars": 80}, session_id=coord_sid))
    assert ibx_k["ok"] is True
    assert len(ibx_k["messages"]) >= 1
    assert all(m["kind"] == "steer" for m in ibx_k["messages"])
    ibx_before = json.loads(tools.hive_inbox({"before_seq": p3["board_seq"]}, session_id=pri))
    assert ibx_before["ok"] is True and all(int(m["seq"]) < int(p3["board_seq"]) for m in ibx_before["messages"])

    # hive_submit contract_schema validation + hive_review(open + vote) with verdict_data
    sub_bad = json.loads(tools.hive_submit({"status": "pass", "summary": "missing verdict_data"}, session_id=crit_sid))
    assert sub_bad["ok"] is False
    rev_open = json.loads(
        tools.hive_review(
            {"action": "open", "artifact_ref": "audit-notes", "reviewers": ["crit-v23"]},
            session_id=coord_sid,
        )
    )
    assert rev_open["ok"] is True
    rev_ok = json.loads(
        tools.hive_review(
            {
                "action": "vote",
                "review_id": rev_open["review_id"],
                "decision": "approve",
                "body": "All checks verified",
                "verdict_data": {"target": "sw-v23-art", "status": "approve", "falsifier": "pytest -q", "gaps": []},
            },
            session_id=crit_sid,
        )
    )
    assert rev_ok["ok"] is True


# ---------------------------------------------------------------------------
# 9. Worktree git-status handback (>32 files) + 0=unlimited scale + cycle guard + AIMD + progress breaker
# ---------------------------------------------------------------------------
def test_v23_worktree_handback_scale_cycle_aimd_and_progress_breaker(v23_env, tmp_path):
    _, _, ctx = v23_env

    # Worktree git-status handback preserves >32 .py/.ts files on fail/blocked
    repo_dir = tmp_path / "wt_repo"
    wt_dir = tmp_path / "wt_worker"
    base_sha = _git_init_commit(repo_dir, {"README.md": "hello\n"})
    subprocess.run(["git", "worktree", "add", "-b", "wt/v23-handback", str(wt_dir), base_sha], cwd=repo_dir, check=True, capture_output=True)

    # Create 36 modified/untracked .py & .ts files in wt_dir (must all be preserved, no 32-file cap!)
    for i in range(20):
        p = wt_dir / "src" / f"mod_{i:02d}.py"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"VAL = {i}\n", encoding="utf-8")
    for i in range(16):
        p = wt_dir / "ui" / f"comp_{i:02d}.ts"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"export const c{i} = {i};\n", encoding="utf-8")

    ok_git, rels = loop_driver._git_changed_rel_paths(str(wt_dir), base_sha=base_sha)
    assert ok_git is True and len(rels) == 36

    # Uncapped scale: 0 = unlimited across 32-worker split/spawn
    pri = "sess_v23_scale_pri"
    coord_sid = _spawn_coord_and_scope(ctx, pri, "sw-v23-scale", "Scale 32")
    workers_32 = [
        {"role": "coder", "name": f"w-{i:02d}", "brief": f"Task {i}", "paths": [f"pkg_{i}/**"]}
        for i in range(32)
    ]
    sp32 = json.loads(tools.hive_spawn({"scope_id": "sw-v23-scale", "workers": workers_32}, session_id=coord_sid))
    assert sp32["ok"] is True and len(sp32["spawned"]) == 32
    s_a = _bind_member_session(ctx, pri, coord_sid, "sw-v23-scale", "w-00")
    s_b = _bind_member_session(ctx, pri, coord_sid, "sw-v23-scale", "w-01")

    # Cycle detection even when max_spawn_depth=0 (unlimited)
    dbp = bus.db_path_for_owner(pri)
    conn = bus.connect(dbp)
    try:
        conn.execute(
            "INSERT OR IGNORE INTO scopes (scope_id, root_swarm_id, parent_scope_id, scope_path, depth, owner_session, state, created_ts) "
            "VALUES (?, ?, ?, ?, ?, ?, 'open', 1.0)",
            ("sw-v23-child", "sw-v23-scale", "sw-v23-scale", "/sw-v23-scale/sw-v23-child", 1, s_a),
        )
        conn.execute("UPDATE scopes SET parent_scope_id = ? WHERE scope_id = ?", ("sw-v23-child", "sw-v23-scale"))
        conn.commit()
        with pytest.raises(ValueError, match="cycle"):
            bus.scope_open(
                conn,
                root_swarm_id="sw-v23-scale",
                parent_scope_id="sw-v23-child",
                scope_id="sw-v23-grand",
                owner_session=s_a,
                vision_anchor={"goal": "cycle check"},
            )
        conn.execute("UPDATE scopes SET parent_scope_id = NULL WHERE scope_id = ?", ("sw-v23-scale",))
        conn.commit()
    finally:
        bus.close_pooled(dbp)

    # AIMD 429 backoff & additive recovery
    with loop_driver._AIMD_LOCK:
        loop_driver._AIMD_STATE.update({"limit": 0, "cooldown_until": 0.0, "consecutive_429": 0, "consecutive_ok": 0})
    st429 = loop_driver.note_rate_limit_backoff(ctx, retry_after_s=0.5)
    assert st429["limit"] > 0 and st429["consecutive_429"] == 1
    assert loop_driver._aimd_cooldown_remaining_s() > 0.0
    loop_driver.note_request_success(ctx)
    st_ok2 = loop_driver.note_request_success(ctx)
    assert st_ok2["limit"] > st429["limit"] or st_ok2["limit"] == 0

    # Progress-aware loop breaker resets bounce counter when step/artifact progress advances
    conn = bus.connect(dbp)
    try:
        scope_row = bus.scope_get(conn, "sw-v23-scale")
        ctx.cfg["max_pair_bounces"] = 2
        m_b = {"wake_count": 0}
        with loop_driver._PAIR_BOUNCE_LOCK:
            loop_driver._PAIR_BOUNCES.clear()
        assert loop_driver._record_and_check_breaker("sw-v23-scale", s_a, s_b, m_b, scope_row, conn=conn, ctx=ctx)[0] is True
        assert loop_driver._record_and_check_breaker("sw-v23-scale", s_a, s_b, m_b, scope_row, conn=conn, ctx=ctx)[0] is True
        # Advance board progress -> resets bounce count instead of tripping on 3rd bounce
        bus.artifact_add(conn, "sw-v23-scale", s_a, "progress_marker", "report", body="step progress")
        assert loop_driver._record_and_check_breaker("sw-v23-scale", s_a, s_b, m_b, scope_row, conn=conn, ctx=ctx)[0] is True
    finally:
        bus.close_pooled(dbp)


# ---------------------------------------------------------------------------
# 10. board_state.needs_you, SSE /events scope_id + non-poll, config parity, install/uninstall
# ---------------------------------------------------------------------------
def test_v23_needs_you_sse_config_parity_and_install_uninstall(v23_env, monkeypatch):
    _, _, ctx = v23_env
    pri = "sess_v23_cfg_pri"
    coord_sid = _spawn_coord_and_scope(ctx, pri, "sw-v23-ny", "Needs you")
    _, cod_sid = _spawn_worker(pri, coord_sid, "sw-v23-ny", role="coder", name="cod-ny", brief="Work")

    # '?' in status message must NOT trigger needs_you; explicit human need_decision MUST
    tools.hive_post({"to": "coordinator", "kind": "status", "message": "Should I check lint next?"}, session_id=cod_sid)
    dbp = bus.db_path_for_owner(pri)
    conn = bus.connect(dbp)
    try:
        pay_q, _ = board_state.payload_for(conn, viewer=pri, scope_id="sw-v23-ny")
        assert pay_q["overview"]["needs_you"] is False
        nd_h = json.loads(tools.hive_post({"to": "all", "kind": "need_decision", "message": "Approve prod migration"}, session_id=pri))
        assert nd_h["ok"] is True
        pay_h, _ = board_state.payload_for(conn, viewer=pri, scope_id="sw-v23-ny")
        assert pay_h["overview"]["needs_you"] is True
    finally:
        bus.close_pooled(dbp)

    # SSE /events supports scope_id parameter and routes via _hub_event_matches_viewer without idle polling
    import inspect

    sig_ev = inspect.signature(plugin_api.events)
    assert "scope_id" in sig_ev.parameters
    assert plugin_api._hub_event_matches_viewer(
        {"scope_id": "sw-sub", "root_swarm_id": "sw-v23-ny"},
        last_room="sw-v23-ny",
        viewer_aliases={pri},
        req_scope_id="sw-sub",
    ) is True
    assert plugin_api._hub_event_matches_viewer(
        {"scope_id": "sw-other", "root_swarm_id": "sw-v23-ny"},
        last_room="sw-v23-ny",
        viewer_aliases={pri},
        req_scope_id="sw-sub",
    ) is False

    # plugin.yaml <-> runtime_state <-> policies enum & default parity
    manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    cfg_schema = manifest.get("config_schema") or {}
    assert str(manifest.get("version")) == canonical_version()
    for key, spec in cfg_schema.items():
        assert key in runtime_state._RUNTIME_CONFIG_DEFAULTS, f"missing runtime_state default: {key}"
        assert key in policies.CONFIG_DEFAULTS, f"missing policies default: {key}"
        assert runtime_state._RUNTIME_CONFIG_DEFAULTS[key] == spec["default"], f"runtime_state mismatch for {key}"
        assert policies.CONFIG_DEFAULTS[key] == spec["default"], f"policies mismatch for {key}"
        if "choices" in spec:
            assert key in policies.CONFIG_CHOICES, f"missing policies.CONFIG_CHOICES for {key}"
            for c in spec["choices"]:
                assert c in policies.CONFIG_CHOICES[key], f"choice {c!r} missing in policies.CONFIG_CHOICES[{key!r}]"

    # scripts/install.py --verify & scripts/uninstall.py on a clean temp dir with minimal config.yaml
    inst_tmp = Path(tempfile.mkdtemp(prefix="v23_inst_"))
    try:
        (inst_tmp / "config.yaml").write_text("plugins:\n  enabled: []\n", encoding="utf-8")
        subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "install.py"), "--verify", "--hermes-home", str(inst_tmp)],
            check=True,
            capture_output=True,
            text=True,
        )
        assert (inst_tmp / "plugins" / "hermes-swarm" / "plugin.yaml").is_file()
        assert (inst_tmp / "desktop-plugins" / "hermes-swarm" / "plugin.js").is_file()
        cfg1 = yaml.safe_load((inst_tmp / "config.yaml").read_text(encoding="utf-8"))
        assert "hermes-swarm" in ((cfg1.get("plugins") or {}).get("enabled") or [])

        subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "uninstall.py"), "--hermes-home", str(inst_tmp)],
            check=True,
            capture_output=True,
            text=True,
        )
        assert not (inst_tmp / "plugins" / "hermes-swarm").exists()
        assert not (inst_tmp / "desktop-plugins" / "hermes-swarm").exists()
        cfg2 = yaml.safe_load((inst_tmp / "config.yaml").read_text(encoding="utf-8"))
        assert "hermes-swarm" not in ((cfg2.get("plugins") or {}).get("enabled") or [])
    finally:
        shutil.rmtree(inst_tmp, ignore_errors=True)
