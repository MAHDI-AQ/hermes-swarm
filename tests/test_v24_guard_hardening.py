"""v24 Guard & Cold-Session Hardening regression suite.

Verifies:
- B-01: _STALE_WRITE_LOCKOUT_RE never leaks to cold sessions or failed patch calls.
- B-03 + NC-4 + NC-24: Tier-3 single-use consumption, interactive approval persistence,
  segment-level parser hardening (comment/# swarm/, localhost, curl -d, execute_code AST),
  and strict human-only approval_resolve (blocking @coordinator / @lead self-approval).
- NC-3 + B-07: Real-schema oracle_amendment unlock (converged review / pending_external_actions /
  owner steer), dynamic builder role coverage (debugger/devops/perf/etc.), worktree oracle path,
  and scoped judge scratch writeability while staying read-only on project files.
- B-14 + HERMES_HOME cold purity: Zero DB opens on cold tool/API calls, cold invoking
  $HERMES_HOME/hermes-agent/venv/Scripts/python.exe allowed, while swarm-bus internals stay blocked.
- Cross-OS shell tokenizer (Windows backslashes), JS bracket access & piped-stdin hardening,
  hydrated worktree .venv/node_modules junction mutation guard, NC-5 zero-delta budget read-only
  & no TRUNCATE on session_end, and NC-7 mid-session arming hint + attachments paste path.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from _kit import load as _kit_load


class _DummyCtx:
    def __init__(self) -> None:
        self.tools: dict[str, Any] = {}
        self.hooks: dict[str, Any] = {}
        self.commands: dict[str, Any] = {}
        self.prompt_sections: dict[str, Any] = {}
        self._cfg: dict[str, Any] = {}

    def register_tool(self, name: str, toolset: str, schema: Any, handler: Any, **_: Any) -> None:
        self.tools[name] = handler

    def register_hook(self, name: str, handler: Any) -> None:
        self.hooks[name] = handler

    def register_command(self, name: str, handler: Any, **_: Any) -> None:
        self.commands[name] = handler

    def register_system_prompt_section(self, name: str, fn: Any, **_: Any) -> None:
        self.prompt_sections[name] = fn

    def register_middleware(self, *_: Any, **__: Any) -> None:
        pass

    def register_gateway_router(self, *_: Any, **__: Any) -> None:
        pass

    def register_skill(self, *_: Any, **__: Any) -> None:
        pass

    def register_cli_command(self, *_: Any, **__: Any) -> None:
        pass

    def get_config(self, key: str, default: Any = None) -> Any:
        return self._cfg.get(key, default)


@pytest.fixture()
def guard_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hh = tmp_path / "hermes_home"
    hh.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.delenv("HERMES_SWARM_BUS_DB", raising=False)
    monkeypatch.delenv("HERMES_SWARM_BUS_ROOT", raising=False)

    init = _kit_load("__init__")
    bus = _kit_load("bus")
    tools = _kit_load("tools")
    hooks = _kit_load("hooks")
    ig = _kit_load("intent_guard")
    policies = _kit_load("policies")
    rs = _kit_load("runtime_state")

    ctx = _DummyCtx()
    init.register(ctx)
    return {
        "hh": hh,
        "tmp_path": tmp_path,
        "ctx": ctx,
        "init": init,
        "bus": bus,
        "tools": tools,
        "hooks": hooks,
        "ig": ig,
        "policies": policies,
        "rs": rs,
    }


def test_b01_and_b14_cold_session_zero_db_and_safe_hermes_venv(guard_env, monkeypatch: pytest.MonkeyPatch):
    hh = guard_env["hh"]
    ctx = guard_env["ctx"]
    bus = guard_env["bus"]
    ig = guard_env["ig"]

    cold_sid = "sess_cold_pure_v24"
    # Cold Turn 1 marks known-cold
    assert ctx.hooks["pre_llm_call"](session_id=cold_sid, platform="desktop", user_message="Refactor utils.py please") is None

    # Count bus.connect calls across 15 cold tool calls + 4 cold API calls
    connect_calls: list[str] = []
    orig_connect = bus.connect

    def _counting_connect(*a: Any, **kw: Any):
        connect_calls.append(str(a[0] if a else ""))
        return orig_connect(*a, **kw)

    monkeypatch.setattr(bus, "connect", _counting_connect)

    # Benign cold tool calls must skip Gate 2b and never touch SQLite
    for i in range(5):
        assert ctx.hooks["pre_tool_call"](tool_name="read_file", args={"path": f"src/file_{i}.py"}, session_id=cold_sid) is None
        assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": "pytest tests/ -q"}, session_id=cold_sid) is None
        assert ctx.hooks["pre_tool_call"](tool_name="patch", args={"path": "src/a.py", "old_string": "a", "new_string": "b"}, session_id=cold_sid) is None

    # Cold API hooks must short-circuit with 0 DB opens
    ctx.hooks["post_api_request"](session_id=cold_sid, model="gpt-5", usage={"input_tokens": 100, "output_tokens": 50})
    ctx.hooks["api_request_error"](session_id=cold_sid, model="gpt-5", status_code=429, reason="rate_limit")
    assert connect_calls == [], f"Cold session opened SQLite unexpectedly: {connect_calls}"

    # B-01: Cold failed write_file must never inject [swarm] stale-write hint
    ctx.hooks["post_tool_call"](
        tool_name="write_file",
        args={"path": "C:/repo/notes.md"},
        result="Error (stale_write_blocked): Refusing to overwrite — was last read with offset/limit pagination (partial view).",
        status="error",
        session_id=cold_sid,
    )
    assert ctx.hooks["pre_llm_call"](session_id=cold_sid, platform="desktop", user_message="Next step") is None

    # Invoking Hermes venv python inside HERMES_HOME/hermes-agent/venv on a cold session MUST be allowed!
    venv_py = hh / "hermes-agent" / "venv" / "Scripts" / "python.exe"
    venv_py.parent.mkdir(parents=True, exist_ok=True)
    venv_py.write_text("", encoding="utf-8")
    res_venv = ctx.hooks["pre_tool_call"](
        tool_name="terminal",
        args={"command": f'"{venv_py.as_posix()}" -m pytest tests -q'},
        session_id=cold_sid,
    )
    assert res_venv is None, f"Cold session invoking HERMES_HOME venv python was wrongly blocked: {res_venv}"

    # Reading HERMES_HOME/attachments/pasted_content_*.txt in a cold session MUST be allowed!
    att_file = hh / "attachments" / "pasted_content_2026-12-10.txt"
    att_file.parent.mkdir(parents=True, exist_ok=True)
    att_file.write_text("hello", encoding="utf-8")
    assert ctx.hooks["pre_tool_call"](tool_name="read_file", args={"path": str(att_file)}, session_id=cold_sid) is None

    # Direct access to swarm_bus.db / plugin-data/swarm-bus MUST STILL be blocked even in cold sessions!
    res_bus = ctx.hooks["pre_tool_call"](
        tool_name="terminal",
        args={"command": f'sqlite3 "{(hh / "plugin-data" / "swarm-bus" / "session_lineage.db").as_posix()}" "SELECT * FROM session_lineage"'},
        session_id=cold_sid,
    )
    assert isinstance(res_bus, dict) and res_bus.get("action") == "block"
    assert ig._needs_cold_guard_scan("read_file", {"path": "src/app.py"}) is False
    assert ig._needs_cold_guard_scan("terminal", {"command": "cat ~/.hermes/plugin-data/swarm-bus/audit.log"}) is True


def test_nc7_mid_session_arming_hint_and_attachments_paste(guard_env):
    ctx = guard_env["ctx"]
    hooks = guard_env["hooks"]
    init = guard_env["init"]

    sid = "sess_mid_arm_v24"
    # Cold Turn 1 freezes _STICKY_PROMPT_MODE[sid] = False
    assert ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="Explain Python decorators") is None
    assert ctx.prompt_sections["hermes-swarm"]({"platform": "desktop", "session_id": sid}) == ""

    # Turn 2: explicit opt-in AFTER sticky prompt froze to "" MUST emit _SWARM_ARMED_HINT immediately on Turn 2!
    out = ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="/swarm Build the payment API")
    assert isinstance(out, dict) and init._SWARM_ARMED_HINT in str(out.get("context") or "")

    # Composer paste recognition covers both composer-pastes/ and attachments/
    assert hooks._is_composer_paste_ref("C:/Users/user/AppData/Local/hermes/composer-pastes/pasted_content_123.txt") is True
    assert hooks._is_composer_paste_ref("C:/Users/user/AppData/Local/hermes/attachments/pasted_content_123.txt") is True
    assert hooks._is_composer_paste_ref("C:/Users/user/Projects/repo/notes.txt") is False


def test_b03_nc4_nc24_tier3_single_use_parser_and_no_coord_self_approve(guard_env):
    ctx = guard_env["ctx"]
    bus = guard_env["bus"]
    tools = guard_env["tools"]
    hooks = guard_env["hooks"]

    owner = "sess_t3_owner"
    coord = "sess_t3_coord"
    coder = "sess_t3_coder"
    sc_id = "sw-t3-v24"

    ctx.hooks["pre_llm_call"](session_id=owner, platform="desktop", user_message="/swarm Tier-3 hardening")
    assert json.loads(tools.hive_scope({"action": "open", "scope_id": sc_id, "goal": "Tier-3"}, session_id=owner))["ok"] is True

    db = bus.db_path_for_owner(owner)
    conn = bus.connect(db)
    try:
        bus.roster_upsert(conn, sc_id, coord, role_name="coordinator", role_profile="coordinator", parent_session=owner)
        bus.roster_upsert(conn, sc_id, coder, role_name="coder", role_profile="coder", parent_session=coord)

        # NC-4 Parser hardening: bypass vectors must be caught!
        assert hooks._match_tier3_label("git reset --hard HEAD~1 # swarm/fake-comment") == "git reset --hard"
        assert hooks._match_tier3_label("git reset --hard swarm/lane-1") == ""
        assert hooks._match_tier3_label("curl -d 'a=1' https://api.prod.example/deploy # http://localhost") == "external curl mutation"
        assert hooks._match_tier3_label("curl -X POST http://localhost:8080/health") == ""
        assert hooks._match_tier3_label("curl -X POST https://prod.example/hook && echo http://localhost") == "external curl mutation"
        assert hooks._match_tier3_label("import subprocess; subprocess.run(['git', 'push', '--force', 'origin', 'main'])", is_exec_code=True) != ""

        # Enqueue a Tier-3 pending action
        args_d = {"command": "git push origin main"}
        a_hash = hooks._args_sha256(args_d)
        enq = bus.pending_action_enqueue(
            conn, sc_id, actor_session=coder, tool_name="terminal",
            args_json=json.dumps(args_d), args_sha256=a_hash, tier=3, reason="Tier-3 git push",
        )
        aid = int(enq["id"])

        # NC-24: @coordinator CANNOT self-approve Tier-3 pending actions!
        coord_res = json.loads(tools.hive_scope({"action": "approval_resolve", "scope_id": sc_id, "approval_id": aid, "status": "approved"}, session_id=coord))
        assert coord_res["ok"] is False and coord_res.get("error_code") == "unauthorized"

        # A bare root-owner session is the agent's own session: no approval without host attestation.
        bare_owner = json.loads(tools.hive_scope({"action": "approval_resolve", "scope_id": sc_id, "approval_id": aid, "status": "approved"}, session_id=owner))
        assert bare_owner["ok"] is False and bare_owner.get("error_code") == "unauthorized"
        assert bus.pending_action_list(conn, sc_id, status="pending"), "self-approval consumed the pending row"

        # Human/host-attested approval succeeds exactly once.
        bus.host_approval_attest(conn, aid, decision="approved", actor_session="host-human", role="owner")
        owner_res = json.loads(tools.hive_scope({"action": "approval_resolve", "scope_id": sc_id, "approval_id": aid, "status": "approved"}, session_id=owner))
        assert owner_res["ok"] is True
        replay = json.loads(tools.hive_scope({"action": "approval_resolve", "scope_id": sc_id, "approval_id": aid, "status": "approved"}, session_id=owner))
        assert replay["ok"] is False and replay.get("error_code") == "already_resolved"

        # B-03: Approval is consumed ONCE (no permanent replay!)
        entry = [{"name": "terminal", "args_dict": args_d, "cmd": "git push origin main", "is_shell": True, "is_exec": False}]
        first = hooks._check_tier3_gate(conn, coder, (sc_id, sc_id), sc_id, entry, role_profile="coder")
        assert first is None, f"First execution after human approval should be allowed, got: {first}"
        second = hooks._check_tier3_gate(conn, coder, (sc_id, sc_id), sc_id, entry, role_profile="coder")
        assert isinstance(second, dict) and second.get("action") == "approve", "Replayed Tier-3 action must require fresh approval!"

        # Interactive approval persistence via post_approval_response
        ctx.hooks["post_approval_response"](session_id=coder, choice="approve")
        assert bus.approval_has_valid(conn, sc_id, tool_name="terminal", args_sha256=a_hash, consume=True) is True
        assert bus.approval_has_valid(conn, sc_id, tool_name="terminal", args_sha256=a_hash, consume=True) is False
    finally:
        bus.close_and_checkpoint(db)


def test_nc3_b07_oracle_real_schema_roles_and_scoped_judge_scratch(guard_env):
    ctx = guard_env["ctx"]
    bus = guard_env["bus"]
    tools = guard_env["tools"]
    hooks = guard_env["hooks"]
    policies = guard_env["policies"]
    tmp_path = guard_env["tmp_path"]

    # RoleProfile properties & merged builder aliases
    for role_name in ("coder", "debugger", "devops", "perf", "designer", "refinery", "chore", "architect"):
        assert policies.resolve_role_profile(role_name).subject_to_oracle_guard is True
    for alias in ("refactor", "frontend", "backend", "fullstack", "mobile", "systems", "sub-coder"):
        assert policies.resolve_role_profile(alias).subject_to_oracle_guard is True
    assert policies.resolve_role_profile("verifier").subject_to_oracle_guard is False
    assert policies.resolve_role_profile("verifier").can_write_scratch is True
    assert policies.resolve_role_profile("security").can_write_scratch is True
    assert policies.resolve_role_profile("coordinator").can_write_scratch is False

    owner = "sess_ora_owner"
    sc_id = "sw-ora-v24"
    proj = tmp_path / "proj"
    (proj / "oracles").mkdir(parents=True, exist_ok=True)
    (proj / "oracles" / "test_spec.py").write_text("assert True\n", encoding="utf-8")

    ctx.hooks["pre_llm_call"](session_id=owner, platform="desktop", user_message="/swarm Oracle test")
    assert json.loads(tools.hive_scope({"action": "open", "scope_id": sc_id, "goal": "Oracle", "cwd": str(proj)}, session_id=owner))["ok"] is True

    db = bus.db_path_for_owner(owner)
    conn = bus.connect(db)
    try:
        sc = bus.scope_get(conn, sc_id)
        # Blocked before amendment
        assert hooks._has_approved_oracle_amendment(conn, sc_id) is False
        err = hooks._oracle_tamper_reason(
            conn, sc, sc_id, "write_file", {"path": str(proj / "oracles" / "test_spec.py")},
            [str(proj / "oracles" / "test_spec.py")], is_mut_shell=False, project_root=str(proj),
        )
        assert err and "oracle_amendment" in err

        # Unlocked cleanly via real schema converged review
        rev = bus.review_open(conn, sc_id, "oracle_amendment_v1.md", author_session="coder_1", reviewers=["ver_1"])
        bus.review_vote(conn, sc_id, int(rev["id"]), reviewer_session="ver_1", decision="approve", rationale="Approved")
        assert hooks._has_approved_oracle_amendment(conn, sc_id) is True
        err_after = hooks._oracle_tamper_reason(
            conn, sc, sc_id, "write_file", {"path": str(proj / "oracles" / "test_spec.py")},
            [str(proj / "oracles" / "test_spec.py")], is_mut_shell=False, project_root=str(proj),
        )
        assert err_after is None

        # B-07: Scoped verifier with review_paths can still write to its own scratch dir while blocked on project files
        ver_sid = "sess_scoped_verifier"
        scratch_d = tmp_path / "ver_scratch"
        scratch_d.mkdir(parents=True, exist_ok=True)
        bus.roster_upsert(conn, sc_id, ver_sid, role_name="verifier", role_profile="verifier", parent_session=owner)
        st_id = bus.step_create(
            conn, sc_id, name="verifier", role_profile="verifier",
            work_packet={"objective": "Verify", "review_paths": ["src/**"], "scratch_dir": str(scratch_d), "project_root": str(proj)},
        )
        bus.step_claim_cas(conn, sc_id, ver_sid, role_name="verifier", step_id=st_id)
        guard_env["init"]._session_coords_set(ver_sid, sc_id, sc_id)

        blk_scratch = ctx.hooks["pre_tool_call"](
            tool_name="write_file",
            args={"path": str(scratch_d / "repro.py"), "content": "print('ok')"},
            session_id=ver_sid,
        )
        # EL-02 (v0.31.1): verifier may write probes/reports inside its own scratch_dir
        # (never inside project_root, checked right below).
        assert blk_scratch is None or (isinstance(blk_scratch, dict) and blk_scratch.get("action") != "block"), blk_scratch
        blocked_proj = ctx.hooks["pre_tool_call"](
            tool_name="write_file",
            args={"path": str(proj / "src" / "app.py"), "content": "x = 1"},
            session_id=ver_sid,
        )
        # Wave 1.1: a read-only judge's project-root write is routed into its own scratch instead
        # of a role error, so the project file stays out of reach either way.
        assert isinstance(blocked_proj, dict)
        if blocked_proj.get("action") == "modify":
            routed = Path(str((blocked_proj.get("args") or {}).get("path")))
            assert routed.is_relative_to(scratch_d), f"judge write escaped its scratch: {routed}"
        else:
            assert blocked_proj.get("action") == "block"
        assert not (proj / "src" / "app.py").exists()
    finally:
        bus.close_and_checkpoint(db)


def test_cross_os_tokenizer_js_pipe_and_nc5_budget_readonly(guard_env, monkeypatch: pytest.MonkeyPatch):
    ig = guard_env["ig"]
    bus = guard_env["bus"]
    ctx = guard_env["ctx"]
    tools = guard_env["tools"]

    # Windows backslash path measurement shell must pass (not fail shlex.split)
    assert ig._is_measurement_shell(r"cat C:\Users\example\Projects\repo\README.md") is True
    assert ig._is_measurement_shell(r"rg TODO .\src\main.py") is True
    assert ig._tokenize_shell_segment('cat "unterminated') is None

    # JS bracket access & piped stdin mutation detection
    assert ig._is_mutating_terminal({"command": """node -e "const fs=require('fs'); fs['writeFileSync']('x.txt','hi')" """}) is True
    assert ig._is_mutating_terminal({"command": """echo "open('x.txt','w').write('bad')" | python3"""}) is True
    assert ig._is_mutating_terminal({"command": 'python3 -c "print(1 + 2)"'}) is False

    # NC-5: Zero-delta record_usage_and_check_budget must NOT call _run_immediate (0 SQLite writes!)
    owner = "sess_bud_owner"
    sc_id = "sw-bud-v24"
    ctx.hooks["pre_llm_call"](session_id=owner, platform="desktop", user_message="/swarm Budget test")
    assert json.loads(tools.hive_scope({"action": "open", "scope_id": sc_id, "goal": "Budget"}, session_id=owner))["ok"] is True

    db = bus.db_path_for_owner(owner)
    conn = bus.connect(db)
    try:
        writes: list[int] = []
        orig_imm = bus._run_immediate

        def _spy_imm(c: Any, fn: Any):
            writes.append(1)
            return orig_imm(c, fn)

        monkeypatch.setattr(bus, "_run_immediate", _spy_imm)
        res_ro = bus.record_usage_and_check_budget(conn, sc_id)
        assert res_ro["ok"] is True and res_ro["status"] == "ok"
        assert writes == [], "Zero-delta budget pre-check must not execute BEGIN IMMEDIATE!"

        # Mutating call still writes
        res_rw = bus.record_usage_and_check_budget(conn, sc_id, wall_seconds=1.5)
        assert res_rw["ok"] is True and len(writes) == 1

        # on_session_end must NOT call close_and_checkpoint(TRUNCATE) on live swarm DBs
        chk_calls: list[str] = []
        monkeypatch.setattr(bus, "close_and_checkpoint", lambda p=None: chk_calls.append(str(p)))
        guard_env["init"]._session_coords_set(owner, sc_id, sc_id)
        ctx.hooks["on_session_end"](session_id=owner, completed=True)
        assert chk_calls == [], "on_session_end must not run TRUNCATE checkpoint on live multi-agent DB!"
    finally:
        conn.close()


def test_nc29_nc30_nc31_opt_in_false_arming_and_disarm(guard_env):
    ctx = guard_env["ctx"]
    hooks = guard_env["hooks"]
    init = guard_env["init"]

    # NC-29: Synthetic Hermes role='user' frames must NEVER arm Vision-Only Primary
    synth_deleg = (
        "[ASYNC DELEGATION BATCH COMPLETE — deleg_123]\n"
        "Task summary: updated test asserting pre_llm(user_message='/swarm Build app') and start a swarm."
    )
    synth_compact = "[CONTEXT COMPACTION — REFERENCE ONLY]\nUser earlier said: /swarm build the widget"
    synth_notice = "[INTERNAL NOTIFICATION — generated by gateway]\n/swarm run"
    for msg in (synth_deleg, synth_compact, synth_notice):
        assert hooks._is_explicit_swarm_opt_in_message(msg) is False

    sid_h = "sess_nc29_history_replay"
    ctx.hooks["pre_llm_call"](
        session_id=sid_h,
        platform="desktop",
        user_message="begin normal subagent delegation",
        conversation_history=[
            {"role": "user", "content": synth_deleg},
            {"role": "user", "content": synth_compact},
        ],
    )
    assert init._is_user_armed(sid_h) is False
    assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": "pytest tests/ -q"}, session_id=sid_h) is None

    # NC-30: /swarm off and /swarm disarm MUST disarm (never re-arm!)
    sid_off = "sess_nc30_swarm_off"
    ctx.hooks["pre_llm_call"](session_id=sid_off, platform="desktop", user_message="/swarm Build payments")
    assert init._is_user_armed(sid_off) is True
    assert hooks._is_explicit_swarm_opt_in_message("/swarm off") is False
    assert hooks._classify_opt_out_message("/swarm off")[0] is True
    ctx.hooks["pre_llm_call"](session_id=sid_off, platform="desktop", user_message="/swarm off")
    assert init._is_user_armed(sid_off) is False
    assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": "pytest tests/ -q"}, session_id=sid_off) is None

    # NC-31: Casual bug reports, quoted code and natural-language prose must NOT arm; only
    # explicit `/swarm ...` or the exact host skill marker arms.
    for benign in (
        "There is a bug with hermes-swarm on Windows",
        "It breaks globally, not just when using swarm!",
        "I noticed a weird glitch when using swarm yesterday",
        "Let's check `use a swarm` in hooks.py",
        "Use a swarm to refactor the billing engine",
        "start a swarm for this task",
        "Start a persistent-teammate swarm for this goal: off",
        "Build the API with a swarm",
        "Feature Factory v5 (swarm edition)",
    ):
        assert hooks._is_explicit_swarm_opt_in_message(benign) is False, f"False opt-in on: {benign!r}"
    for real_launch in (
        "/swarm Build a React dashboard",
        "The user has invoked the 'swarm' skill\nBuild the API",
        '[IMPORTANT: The user has invoked the "swarm" skill]\nShip it',
    ):
        assert hooks._is_explicit_swarm_opt_in_message(real_launch) is True, f"Missed opt-in on: {real_launch!r}"

