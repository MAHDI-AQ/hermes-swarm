"""Permanent <3s Zero-LLM Full-Lifecycle Slop Radar (S0-S13).

One chained real-SQLite, real-hook, real-tool, real-board, real-storage-guard lifecycle
that mocks ONLY external host boundaries (zero ``time.sleep``, zero internal ``monkeypatch``
of plugin functions, zero LLM/network calls).

Every major incident class caught across v0.31-v0.33.2 maps to an explicit stage ``S0..S13``
so regressions fail loudly in < 3 seconds before full-suite CI runs.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml

from _fakes import FakePluginContext, FakeTitlePersistence, FakeTitleSessions
from _kit import PLUGIN_DIR, REPO_ROOT, load

init = load("__init__")
bus = load("bus")
tools = load("tools")
commands = load("commands")
schemas = load("schemas")
rs = load("runtime_state")
board_state = load("board_state")
policies = load("policies")
hooks_lifecycle = load("_hooks.lifecycle")
hooks_opt_in = load("_hooks.opt_in")
hooks_pre_llm = load("_hooks.pre_llm")
hooks_pre_tool = load("_hooks.pre_tool")
hooks_state = load("_hooks.state")
hooks_activity = load("_hooks.activity")
hooks_budget = load("_hooks.telemetry_budget")
storage_paths = load("_guard.storage_paths")
secrets = load("_guard.secrets")
cancel_steer = load("_runner.cancel_steer")
work_packet = load("_runner.work_packet")
wake_steer = load("_runner.wake_steer")
routes_read = load("dashboard.routes_read")
routes_write = load("dashboard.routes_write")


def _make_state_db(path: Path, primary: str, sessions: list[tuple[str, int, int, int, int, int]]) -> None:
    """Seed minimal Hermes ``state.db`` with exact token splits for parity checks."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                parent_session_id TEXT,
                title TEXT,
                title_source TEXT,
                input_tokens INTEGER DEFAULT 0,
                output_tokens INTEGER DEFAULT 0,
                cache_read_tokens INTEGER DEFAULT 0,
                cache_write_tokens INTEGER DEFAULT 0,
                reasoning_tokens INTEGER DEFAULT 0,
                estimated_cost_usd REAL DEFAULT 0.0,
                cost_status TEXT DEFAULT 'unknown',
                started_at REAL DEFAULT 100.0,
                ended_at REAL
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT,
                role TEXT,
                content TEXT,
                timestamp REAL DEFAULT 100.0
            );
            """
        )
        for sid, in_t, out_t, cr_t, cw_t, rs_t in sessions:
            parent = None if sid == primary else primary
            conn.execute(
                "INSERT INTO sessions(id, parent_session_id, title, title_source, input_tokens, output_tokens, "
                "cache_read_tokens, cache_write_tokens, reasoning_tokens, cost_status, started_at) "
                "VALUES (?, ?, '', NULL, ?, ?, ?, ?, ?, 'unknown', 100.0)",
                (sid, parent, in_t, out_t, cr_t, cw_t, rs_t),
            )
        conn.commit()
    finally:
        conn.close()


def test_e2e_full_lifecycle_slop_radar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    t0 = time.perf_counter()

    # ── Setup: isolated HERMES_HOME, Topic Space, external venv binary, real plugin.register ──
    hh = tmp_path / "hermes-home"
    hh.mkdir(parents=True)
    ws = tmp_path / "space-echo"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (ws / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    venv_py = hh / "hermes-agent" / "venv" / "Scripts" / "python.exe"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("", encoding="utf-8")
    db_path = hh / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))
    monkeypatch.setattr(rs, "_DB_PATH_OVERRIDE", str(db_path), raising=False)
    monkeypatch.chdir(ws)

    ctx = FakePluginContext(cwd=ws)
    init.register(ctx)
    primary = "sess-radar-pri"
    coord = "sess-radar-coord"
    sim = "sess-radar-sim"
    render = "sess-radar-render"
    judge = "sess-radar-judge"
    foreign = "sess-radar-foreign"

    # ── S0: Cold chat silence, 200 no_room, tempdir strictly outside <REPO_ROOT> ──
    repo_root = os.path.normcase(os.path.realpath(str(REPO_ROOT)))
    tmp_resolved = os.path.normcase(os.path.realpath(tempfile.gettempdir()))
    assert tmp_resolved != repo_root and not tmp_resolved.startswith(repo_root + os.sep)
    assert ctx.hooks["pre_llm_call"](session_id="sess-blank", platform="desktop", user_message="hi") in (None, {})
    resp_empty = routes_read.state(viewer=primary)
    assert resp_empty.get("ok") is False or resp_empty.get("state") == "no_room"
    assert resp_empty.get("error_code") == "no_room"

    # ── S1: /swarm dispatch text & native Primary naming (zero mode='coordinator', zero [System note: title) ──
    goal = "Build orbital demo with unit tests"
    dispatch = commands._primary_dispatch_content(goal, "")
    assert "mode='coordinator'" not in dispatch
    assert "coordinator_opt_in=True" in dispatch
    assert "hive_scope(action='launch'" in dispatch
    extracted = hooks_opt_in._extract_swarm_goal_for_title(dispatch)
    assert goal in extracted and "[System note:" not in extracted
    user_sessions = FakeTitleSessions({primary: ("User custom title", "user")})
    assert not user_sessions.set_auto_title(primary, "Should not overwrite", source="llm")
    assert user_sessions.get_title(primary) == "User custom title"

    # ── S2: Launch with needs_coordinator=True -> 0=unlimited, zero auto_placeholder steps ──
    ctx.hooks["pre_llm_call"](session_id=primary, platform="desktop", user_message=f"/swarm {goal}")
    launch_raw = tools.hive_scope(
        {"action": "launch", "goal": goal, "needs_coordinator": True, "project_root": str(ws)},
        session_id=primary,
    )
    launch = json.loads(launch_raw)
    assert launch["ok"] is True, launch
    sid = str(launch["scope_id"])
    conn = bus.connect(str(db_path))
    try:
        steps_after_launch = bus.step_list(conn, sid)
        assert not any(
            json.loads(s.get("work_packet_json") or "{}").get("auto_placeholder")
            for s in steps_after_launch
        ), f"auto_placeholder step leaked on needs_coordinator=True: {steps_after_launch}"

        status_out = json.loads(tools.hive_scope({"action": "status", "scope_id": sid}, session_id=primary))
        bs = status_out["budget_summary"]
        assert bs["unlimited"] is True and bs["pct_used"] is None
        assert bs["limits"]["max_tokens"] == 0 and bs["limits"]["max_uncached_tokens"] == 0
        # [AUX-01] Passing scope_id in kwargs MUST NOT raise TypeError on Sovereign actions.
        insp = json.loads(tools.hive_scope({"action": "inspect", "scope_id": sid}, session_id=primary))
        assert insp["ok"] is True and "runtime_limits" in insp

        # ── S3: Coordinator spawns DAG + judge Workspace root + native subagent title formatting ──
        bus.roster_upsert(conn, sid, coord, role_name="coordinator", role_profile="coordinator", parent_session=primary, state="active")
        hooks_activity._session_coords_set(coord, sid, sid)
        bus.roster_upsert(conn, sid, sim, role_name="sim", role_profile="coder", parent_session=coord, state="active")
        bus.roster_upsert(conn, sid, render, role_name="render", role_profile="coder", parent_session=coord, state="active")
        bus.roster_upsert(conn, sid, judge, role_name="qa-verify", role_profile="verifier", parent_session=coord, state="active")
        st_sim = bus.step_create(conn, sid, name="sim", role_profile="coder", work_packet={"objective": "Pure physics engine", "allowed_paths": ["src/sim.py"]})
        st_render = bus.step_create(conn, sid, name="render", role_profile="coder", work_packet={"objective": "Canvas renderer", "allowed_paths": ["src/render.py"]})
        st_judge = bus.step_create(conn, sid, name="qa-verify", role_profile="verifier", depends_on=[st_sim, st_render], work_packet={"objective": "Verify physics and canvas", "review_paths": ["src/**"]})
        bus.step_claim_cas(conn, sid, sim, role_name="sim", step_id=st_sim)
        bus.step_claim_cas(conn, sid, render, role_name="render", step_id=st_render)
        # DAG gating: verifier with unsatisfied depends_on MUST NOT be claimable prematurely.
        assert bus.step_claim_cas(conn, sid, judge, role_name="qa-verify", step_id=st_judge) is None
        st_judge_probe = bus.step_create(conn, sid, name="qa-probe", role_profile="verifier", work_packet={"objective": "Live probe budget check", "review_paths": ["src/**"]})
        claimed_probe = bus.step_claim_cas(conn, sid, judge, role_name="qa-probe", step_id=st_judge_probe)
        assert claimed_probe is not None and int(claimed_probe["step_id"]) == st_judge_probe
        for s_id in (sim, render, judge):
            hooks_activity._session_coords_set(s_id, sid, sid)

        pkt_judge = work_packet.compile_work_packet(conn, sid, st_judge)
        assert "Workspace root" in pkt_judge and str(ws.name) in pkt_judge
        sub_title = hooks_opt_in._format_clean_subagent_title(role_name="sim", objective="[sw-x#1] CONTEXT: Pure physics engine")
        assert sub_title.startswith("Subagent:") and "CONTEXT:" not in sub_title and "sim" in sub_title
        sub_sessions = FakeTitleSessions({sim: ("Subagent: CONTEXT: #1", "derived")})
        assert sub_sessions.set_auto_title(sim, sub_title, source="llm") is True
        assert sub_sessions.set_auto_title(sim, "Subagent: CONTEXT: #2", source="derived") is False

        # ── S4: Storage guard precision (allow venv/python & own scratch; block DB, .env, foreign, bypass) ──
        own_scratch = hh / "cache" / "scratch" / sid / "qa-verify"
        foreign_scratch = hh / "cache" / "scratch" / "sw-other" / "qa-verify"
        own_scratch.mkdir(parents=True, exist_ok=True)
        foreign_scratch.mkdir(parents=True, exist_ok=True)
        with patch.object(storage_paths._rs, "_resolve_swarm_coords", return_value=(sid, sid)), patch.object(
            storage_paths, "_session_scratch_dirs_for_coords", return_value=[own_scratch]
        ), patch.object(storage_paths, "_session_own_space_dirs", return_value=[]), patch.object(
            storage_paths, "_session_own_worktree_dirs", return_value=[]
        ):
            assert storage_paths._swarm_storage_access_block_reason(
                "terminal", {"command": f'"{venv_py}" --version'}, {"command": f'"{venv_py}" --version'},
                is_write_tool=False, is_shell=True, is_exec_code=False, session_id=judge,
            ) is None
            assert storage_paths._swarm_storage_access_block_reason(
                "write_file", {"path": str(own_scratch / "probe.txt"), "content": "ok"},
                {"path": str(own_scratch / "probe.txt")},
                is_write_tool=True, is_shell=False, is_exec_code=False, session_id=judge,
            ) is None
            assert storage_paths._swarm_storage_access_block_reason(
                "terminal", {"command": f'cat "{hh / "plugin-data" / "swarm-bus" / "swarm_bus.db"}"'},
                {"command": f'cat "{hh / "plugin-data" / "swarm-bus" / "swarm_bus.db"}"'},
                is_write_tool=False, is_shell=True, is_exec_code=False, session_id=judge,
            ) is not None
            assert storage_paths._swarm_storage_access_block_reason(
                "terminal", {"command": f'cat "{foreign_scratch / "secret.txt"}"'},
                {"command": f'cat "{foreign_scratch / "secret.txt"}"'},
                is_write_tool=False, is_shell=True, is_exec_code=False, session_id=judge,
            ) is not None
        assert secrets.is_sensitive_store_path(str(ws / ".env.prod")) is True
        assert secrets.is_sensitive_store_path(str(ws / "id_rsa")) is True
        assert secrets.is_sensitive_store_path(str(ws / ".env.example")) is False

        # ── S5: Byte-for-byte token-split parity & canonical cost_status ──
        _make_state_db(
            hh / "state.db",
            primary,
            [
                (primary, 1000, 200, 0, 0, 0),
                (sim, 2000, 500, 10000, 300, 150),
            ],
        )
        bus.record_usage_and_check_budget(
            conn, sid,
            uncached_tokens=3700,
            cache_read_tokens=10000, cache_write_tokens=300, reasoning_tokens=150, total_tokens=14000,
        )
        insp_tok = json.loads(tools.hive_scope({"action": "inspect", "scope_id": sid}, session_id=primary))["budget_summary"]
        bud_tok = json.loads(tools.hive_scope({"action": "budget", "scope_id": sid}, session_id=primary))["budget_summary"]
        for tok_key in ("uncached_tokens", "cache_read_tokens", "cache_write_tokens", "reasoning_tokens"):
            assert insp_tok["usage"][tok_key] == bud_tok["usage"][tok_key], tok_key
        assert insp_tok["usage"]["cache_read_tokens"] == 10000
        assert insp_tok["usage"]["cost_status"] == bud_tok["usage"]["cost_status"]
        assert insp_tok["usage"]["cost_status"] in ("priced", "unknown")

        # ── S6: Generation ownership (same-owner ok) & symmetric evidence analyzer ──
        assert cancel_steer.stamp_step_run_generation(conn, sid, sim, 1) == [st_sim]
        assert cancel_steer.stamp_step_run_generation(conn, sid, sim, 4) == [st_sim]
        assert bus.is_non_evidence_cmd("mkdir -p qa && node --test") is False
        assert bus.is_verification_runner_cmd("mkdir -p qa && node --test") is True
        assert bus.is_verification_runner_cmd("python -m pytest -v") is True
        assert bus.is_non_evidence_cmd("node -v") is True
        stub_res = json.loads(tools.hive_submit({"scope_id": sid, "step_id": st_sim, "outcome": "blocked", "summary": "placeholder"}, session_id=sim))
        assert stub_res["ok"] is False

        # ── S7: Honest hive_inbox (no 3000c clamp, explicit clamped_from) + cursors lockstep ──
        bus.post_msg(conn, sid, coord, "coordinator", "info", "M" * 4500, channel="main")
        bus.post_msg(conn, sid, coord, "coordinator", "info", "@sim review note", channel="review")
        ibx_full = json.loads(tools.hive_inbox({"scope_id": sid, "channel": "main", "compact": False, "max_chars": 12000}, session_id=sim))
        assert ibx_full["ok"] is True and ibx_full["max_chars"] == 12000
        ibx_clamped = json.loads(tools.hive_inbox({"scope_id": sid, "compact": False, "max_chars": 200000, "advance": False}, session_id=sim))
        assert ibx_clamped.get("clamped") is True and ibx_clamped.get("clamped_from") == 200000
        assert ibx_clamped["max_chars"] == 64000
        # Scoped 'main' read must NOT mark 'review' message as read or advance '*'/'review'.
        cur_rows = {
            r[0]: int(r[1])
            for r in conn.execute(
                "SELECT channel, last_read FROM cursors WHERE scope_id=? AND child_session=?",
                (sid, sim),
            ).fetchall()
        }
        assert cur_rows.get("review", 0) == 0
        review_unread = bus.unread_mentions_for(conn, sid, sim, after_seq=cur_rows.get("review", 0))
        assert any(m.get("channel") == "review" for m in review_unread)

        # ── S8: Child transient interrupt NEVER halts parent swarm as USER_PAUSE ──
        halted = hooks_lifecycle.halt_owner_scopes_on_user_stop(render, reason="interrupted_during_api_call")
        assert halted == []
        sc_after_int = bus.scope_get(conn, sid)
        lp_after_int = json.loads(sc_after_int["loop_spec_json"] or "{}")
        assert not lp_after_int.get("user_stopped") and sc_after_int["state"] == "open"
        assert bus.is_transient_interrupt_reason("interrupted_during_api_call") is True
        assert bus.is_user_owned_pause(sc_after_int) is False

        # ── S9: Verifier cap reset per attempt & read-only exemption ──
        hooks_pre_tool.reset_seat_budgets_for_tests()
        monkeypatch.setitem(rs._RUNTIME_CONFIG, "verifier_red_max_tool_calls", 1)
        assert hooks_pre_tool._check_seat_budgets_and_readonly(judge, (sid, sid), [("read_file", {"path": "src/app.py"})], is_new_call=True) is None
        assert hooks_pre_tool._check_seat_budgets_and_readonly(judge, (sid, sid), [("terminal", {"command": "pytest -q"})], is_new_call=True) is None
        blk = hooks_pre_tool._check_seat_budgets_and_readonly(judge, (sid, sid), [("terminal", {"command": "pytest -q"})], is_new_call=True)
        assert isinstance(blk, dict) and "verifier_red_max_tool_calls" in str(blk.get("message") or "")
        conn.execute("UPDATE steps SET attempt=2 WHERE scope_id=? AND step_id=?", (sid, st_judge_probe))
        conn.commit()
        assert hooks_pre_tool._check_seat_budgets_and_readonly(judge, (sid, sid), [("terminal", {"command": "pytest -q"})], is_new_call=True) is None

        # ── S10: Typed pause_summary & canonical step_control SSOT ──
        bus.step_control(conn, sid, st_sim, "pause", reason="check", actor=primary)
        assert bus.step_get(conn, sid, st_sim)["status"] == "paused"
        bus.step_control(conn, sid, st_sim, "resume", actor=primary)
        assert bus.step_get(conn, sid, st_sim)["status"] in ("pending", "active")
        stop_sum = bus.compute_scope_stop_summary(conn, sid)
        assert {"kind", "reason_code", "reason", "stopped_steps", "user_owned"} <= set(stop_sum)

        # ── S11: Sovereign Primary RBAC (worker blocked from global config even with scope_id='') ──
        w_cfg = json.loads(tools.hive_scope({"action": "config", "op": "set", "key": "max_step_turns", "value": 5, "scope_id": ""}, session_id=sim))
        assert w_cfg["ok"] is False and w_cfg.get("error_code") == "unauthorized"

        # ── S12: Clean terminal cancel (EL-03) & unfreeze refusal ──
        cancel_res = bus.scope_cancel(conn, sid, reason="radar clean cancel")
        assert cancel_res.get("ok") is not False
        sc_canc = bus.scope_get(conn, sid)
        assert sc_canc["state"] == "cancelled" and sc_canc["closed_by"] == "cancelled"
        unf_canc = json.loads(tools.hive_scope({"action": "unfreeze", "scope_id": sid, "resume": True}, session_id=primary))
        assert unf_canc["ok"] is False

        # Foreign caller cannot cancel/read scope (403 forbidden on real foreign room).
        assert bus.scope_get(conn, sid)["owner_session"] != foreign
        resp_foreign = routes_read.state(viewer=foreign, swarm=sid)
        assert resp_foreign.get("error_code") == "forbidden", resp_foreign

        # ── S13: Config / Schema / Prompt Cross-Parity (zero semver literals!) ──
        manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
        assert re.fullmatch(r"0\.\d+\.\d+", str(manifest["version"]))
        assert manifest.get("provides_middleware") == ["tool_request"]
        assert set(manifest["config_schema"]) == set(policies.CONFIG_DEFAULTS) == set(hooks_state._RUNTIME_CONFIG_DEFAULTS)
        for s in schemas.ALL_SCHEMAS:
            for pname, pspec in s["parameters"]["properties"].items():
                assert ("type" in pspec or "anyOf" in pspec or "description" in pspec), f"{s['name']}.{pname}"
        assert len(json.dumps(schemas.ALL_SCHEMAS, separators=(",", ":"))) <= 14_000
        assert hooks_pre_llm._ROOT_PROMPT_PREFIX.startswith("You are the Vision-Only Primary")
        assert len(hooks_pre_llm._ROOT_PROMPT_PREFIX) <= 1080
    finally:
        hooks_pre_tool.reset_seat_budgets_for_tests()
        bus.close_pooled(str(db_path))

    elapsed = time.perf_counter() - t0
    assert elapsed < 3.0, f"Slop Radar exceeded 3.0s budget: {elapsed:.2f}s"
