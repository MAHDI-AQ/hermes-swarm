"""Iteration 4B Lane D2 regression suite (``_hooks/*.py``).

Covers all 10 Lane D2 fixes hermetically (zero network/LLM calls):
- RACE-02: post_compaction skips closed/closing/cancelled/suspended/user_stopped,
           never sends worker edit/hive_submit prompt to Primary, dedups handover.
- RACE-03: on_session_delete halts active scopes/runners, clears live activity/coords/tip alias,
           and forwards bulk deleted_ids + conversation_id-only deletes through wrapper.
- RACE-05: set_session_context uses ContextVar strictly (no global _ACTIVE['session'] leak).
- RACE-10: post_compaction preserves RAM opt_out, _TURN_STATUS_ONLY, _REARM, and room binding.
- RT-08:   allow_scratch_write=False blocks all downstream judge write/scratch-route paths.
- MF-03:   armed unbound session fails closed; closed scope unlocks Primary writes.
- MF-06:   _host_advertised_tool_names reads live ToolRegistry through _import_plugin_module.
- MF-07:   "Resume swarm" triggers gateway_restart_replay on an open scope with pending_wake=1.
- LEAK-09: _BLOCK_SPIKE_TS, _SEAT_MAKER_REMINDED, _BUDGET_WRAPUP_NOTIFIED bounded;
           _BUDGET_RAM FIFO-evicts oldest entries instead of .clear() stampede.
- OS-04:   subprocess.run(..., text=True) in _hooks passes encoding='utf-8', errors='replace'.
"""

from __future__ import annotations

import ast
import concurrent.futures
import contextlib
import importlib
import json
import sys
import threading
import time
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bus  # noqa: E402
import runtime_state as rs  # noqa: E402
from _hooks import activity as hooks_activity  # noqa: E402
from _hooks import lifecycle as hooks_lifecycle  # noqa: E402
from _hooks import logs as hooks_logs  # noqa: E402
from _hooks import opt_in as hooks_opt_in  # noqa: E402
from _hooks import pre_llm as hooks_pre_llm  # noqa: E402
from _hooks import pre_tool as hooks_pre_tool  # noqa: E402
from _hooks import session_maps as hooks_session_maps  # noqa: E402
from _hooks import state as hooks_state  # noqa: E402
from _hooks import telemetry_budget as hooks_budget  # noqa: E402
from _hooks import tier3_oracle as hooks_tier3  # noqa: E402
import loop_driver  # noqa: E402

host_adapter_mod = importlib.import_module("_runner.host_adapter")


@pytest.fixture
def hooks_env(tmp_path, monkeypatch):
    hermes_home = tmp_path / "hermes_home"
    hermes_home.mkdir(parents=True, exist_ok=True)
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    db_path = hermes_home / "plugin-data" / "hermes-swarm" / "state" / "swarm_bus.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))
    monkeypatch.setattr(rs, "_DB_PATH_OVERRIDE", str(db_path), raising=False)
    conn = bus.connect(str(db_path))
    try:
        yield ws, db_path, conn
    finally:
        with contextlib.suppress(Exception):
            bus.close_pooled(str(db_path))


def test_race05_set_session_context_strictly_contextvar_isolated():
    hooks_logs.clear()
    try:
        hooks_logs.set_session_context("sess_main_ctx")
        assert hooks_logs.get_correlation().get("swarm_session") == "sess_main_ctx"
        assert "session" not in hooks_logs._ACTIVE  # noqa: SLF001

        seen_in_worker: dict[str, str] = {}

        def _worker():
            # Fresh thread has no ContextVar binding and must NOT inherit caller's session.
            seen_in_worker["before"] = hooks_logs.get_correlation().get("swarm_session", "")
            hooks_logs.set_session_context("sess_worker_only")
            seen_in_worker["after"] = hooks_logs.get_correlation().get("swarm_session", "")

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(_worker).result()

        assert seen_in_worker["before"] == ""
        assert seen_in_worker["after"] == "sess_worker_only"
        # Caller's ContextVar remains untouched.
        assert hooks_logs.get_correlation().get("swarm_session") == "sess_main_ctx"
    finally:
        hooks_logs.clear()


def test_race03_on_session_delete_halts_scopes_and_forwards_bulk_and_conv(monkeypatch):
    halted: list[tuple[str, str]] = []
    purged: list[tuple[str, str]] = []
    cleared_act: list[str] = []
    popped_coords: list[str] = []

    monkeypatch.setattr(
        hooks_lifecycle,
        "halt_owner_scopes_on_user_stop",
        lambda sid, reason="": halted.append((sid, reason)),
    )
    monkeypatch.setattr(
        hooks_lifecycle,
        "purge_ephemeral_spaces_on_session_delete",
        lambda *, session_id="", conversation_id="": purged.append((session_id, conversation_id)),
    )
    monkeypatch.setattr(
        hooks_activity,
        "_clear_live_activity",
        lambda sid, reason="": cleared_act.append(sid),
    )
    monkeypatch.setattr(
        hooks_activity,
        "_session_coords_pop",
        lambda sid: popped_coords.append(sid),
    )

    hooks_session_maps._bind_conversation_room("sid_bulk_1", "conv_bulk_room")  # noqa: SLF001
    hooks_session_maps._bind_conversation_room("sid_bulk_2", "conv_bulk_room")  # noqa: SLF001
    with hooks_state._TIP_ALIAS_LOCK:  # noqa: SLF001
        hooks_state._TIP_ALIAS_MAP["sid_bulk_1"] = "canon_bulk_1"  # noqa: SLF001
        hooks_state._TIP_ALIAS_MAP["sid_bulk_2"] = "canon_bulk_2"  # noqa: SLF001

    # Bulk delete with empty primary session_id.
    hooks_session_maps._on_session_delete(  # noqa: SLF001
        session_id="",
        conversation_id="",
        deleted_ids=["sid_bulk_1", "sid_bulk_2"],
    )
    assert [s for s, _ in halted] == ["sid_bulk_1", "sid_bulk_2"]
    assert all(r == "session_deleted" for _, r in halted)
    assert cleared_act == ["sid_bulk_1", "sid_bulk_2"]
    assert popped_coords == ["sid_bulk_1", "sid_bulk_2"]
    assert "sid_bulk_1" not in hooks_state._TIP_ALIAS_MAP  # noqa: SLF001
    assert "sid_bulk_2" not in hooks_state._TIP_ALIAS_MAP  # noqa: SLF001
    assert ("sid_bulk_1", "conv_bulk_room") in purged
    assert ("sid_bulk_2", "conv_bulk_room") in purged

    # Conversation-id-only delete.
    purged.clear()
    hooks_session_maps._on_session_delete(  # noqa: SLF001
        session_id="",
        conversation_id="conv_only_99",
    )
    assert purged == [("", "conv_only_99")]


def test_race10_post_compaction_preserves_ram_flags_and_room(hooks_env):
    _, _, conn = hooks_env
    old_sid = "sess_r10_old"
    new_sid = "sess_r10_new"

    hooks_session_maps.mark_swarm_opt_out(old_sid, persist=False)
    hooks_session_maps._mark_turn_status_only(old_sid, True)  # noqa: SLF001
    hooks_opt_in._rearm_put(old_sid, "preserve-me-rearm")  # noqa: SLF001
    hooks_session_maps._bind_conversation_room(old_sid, "room_r10")  # noqa: SLF001

    try:
        hooks_pre_llm._on_post_compaction(  # noqa: SLF001
            session_id=new_sid,
            old_session_id=old_sid,
            kind="auto",
            reason="limit",
        )
        assert hooks_session_maps._is_opted_out_ram(new_sid) is True  # noqa: SLF001
        assert hooks_session_maps._is_turn_status_only(new_sid) is True  # noqa: SLF001
        with rs._REARM_LOCK:  # noqa: SLF001
            entry = rs._REARM.get(new_sid)  # noqa: SLF001
            assert entry is not None and entry[1] == "preserve-me-rearm"
        assert hooks_session_maps._room_key_for_session(new_sid) == "room_r10"  # noqa: SLF001
    finally:
        hooks_session_maps._clear_opt_in(old_sid, new_sid)  # noqa: SLF001
        hooks_session_maps._clear_rearm(old_sid, new_sid)  # noqa: SLF001


def test_race02_post_compaction_skips_stopped_excludes_primary_worker_lines_and_dedups(hooks_env, monkeypatch):
    ws, _, conn = hooks_env
    owner_old = "sess_r02_owner_old"
    owner_new = "sess_r02_owner_new"

    # 1. Cancelled / user_stopped scope must never be re-armed.
    cancelled_sid = "sw-r02-cancelled"
    bus.scope_open(conn, root_swarm_id=cancelled_sid, owner_session=owner_old, tier="B", vision_anchor="Stop me", scope_id=cancelled_sid)
    conn.execute(
        "UPDATE scopes SET state='cancelled', closed_by='user_stop', closed_ts=? WHERE scope_id=?",
        (time.time(), cancelled_sid),
    )
    conn.commit()
    hooks_opt_in._rearm_put(owner_old, "")  # noqa: SLF001
    hooks_session_maps._clear_rearm(owner_old, owner_new)  # noqa: SLF001

    hooks_pre_llm._on_post_compaction(session_id=owner_new, old_session_id=owner_old, kind="auto")  # noqa: SLF001
    with rs._REARM_LOCK:  # noqa: SLF001
        assert owner_new not in rs._REARM  # noqa: SLF001
        assert owner_old not in rs._REARM  # noqa: SLF001

    # MF5-07: open scope with user_stopped=True or suspended=True must also never be re-armed.
    for flag in ("user_stopped", "suspended"):
        flag_sid = f"sw-r02-{flag}"
        f_old, f_new = f"sess_r02_{flag}_old", f"sess_r02_{flag}_new"
        bus.scope_open(conn, root_swarm_id=flag_sid, owner_session=f_old, tier="B", vision_anchor=flag, scope_id=flag_sid, loop_spec={flag: True})
        hooks_opt_in._rearm_put(f_old, "")  # noqa: SLF001
        hooks_session_maps._clear_rearm(f_old, f_new)  # noqa: SLF001
        hooks_pre_llm._on_post_compaction(session_id=f_new, old_session_id=f_old, kind="auto")  # noqa: SLF001
        with rs._REARM_LOCK:  # noqa: SLF001
            assert f_new not in rs._REARM and f_old not in rs._REARM, flag  # noqa: SLF001

    # 2. Open scope owned by Primary (member is None) must NOT receive worker edit/hive_submit lines
    #    and must write at most ONE handover entry across [session_id, old_session_id].
    open_sid = "sw-r02-open"
    owner2_old = "sess_r02_open_old"
    owner2_new = "sess_r02_open_new"
    bus.scope_open(
        conn,
        root_swarm_id=open_sid,
        owner_session=owner2_old,
        tier="B",
        vision_anchor="Primary only",
        scope_id=open_sid,
        loop_spec={"project_root": str(ws)},
    )
    bus.lineage_register(owner2_new, owner2_old, open_sid, open_sid, tip_session_id=owner2_new)

    handovers: list[str] = []
    fake_shift = SimpleNamespace(
        resolve_project_root=lambda *_a, **_kw: str(ws),
        write_handover_entry=lambda **kw: handovers.append(str(kw.get("scope_id") or "")),
    )
    monkeypatch.setattr(
        hooks_pre_llm,
        "_brain_focus_module",
        lambda name: fake_shift if name == "shift_ritual" else None,
    )
    hooks_session_maps._clear_rearm(owner2_old, owner2_new)  # noqa: SLF001

    hooks_pre_llm._on_post_compaction(session_id=owner2_new, old_session_id=owner2_old, kind="auto")  # noqa: SLF001
    with rs._REARM_LOCK:  # noqa: SLF001
        digest_new = str(rs._REARM.get(owner2_new) or "")  # noqa: SLF001
    assert digest_new
    assert "worker re-arm:" not in digest_new
    assert "before `hive_submit`" not in digest_new
    assert handovers.count(open_sid) == 1


def test_mf03_armed_unbound_blocks_and_closed_scope_unlocks(hooks_env):
    ws, _, conn = hooks_env
    sid = "sess_mf03_prim"
    hooks_session_maps.mark_swarm_opt_in(sid, user_armed=True)
    try:
        # Armed with NO scope at all -> fail-closed block.
        blocked = hooks_pre_tool._on_pre_tool_call(  # noqa: SLF001
            tool_name="write_file",
            args={"path": str(ws / "a.py"), "content": "x = 1\n"},
            session_id=sid,
        )
        assert isinstance(blocked, dict) and blocked.get("action") == "block"
        assert "fail-closed" in str(blocked.get("message") or "")

        # Open then close scope -> real post_tool_call unlocks Primary writes without manual RAM clearing (MF5-04).
        sc = "sw-mf03-ended"
        bus.scope_open(conn, root_swarm_id=sc, owner_session=sid, tier="B", vision_anchor="End", scope_id=sc)
        bus.scope_close(conn, sc, summary="done", force=True)
        from _hooks import post_tool as hooks_post_tool

        hooks_post_tool._on_post_tool_call(  # noqa: SLF001
            tool_name="hive_scope",
            args={"action": "close", "scope_id": sc},
            result=json.dumps({"ok": True, "scope_id": sc, "closed": True}),
            status="ok",
            session_id=sid,
        )

        allowed = hooks_pre_tool._on_pre_tool_call(  # noqa: SLF001
            tool_name="write_file",
            args={"path": str(ws / "after.py"), "content": "ok = 1\n"},
            session_id=sid,
        )
        assert allowed is None
    finally:
        hooks_session_maps._clear_opt_in(sid)  # noqa: SLF001


def test_mf06_host_advertised_tool_names_reads_live_registry(monkeypatch):
    fake_mod = types.ModuleType("tools.registry")

    class _Entry:
        def __init__(self, name: str):
            self.name = name
            self.annotations = {}

    fake_mod.registry = SimpleNamespace(
        get_all_entries=lambda: [_Entry("read_file"), _Entry("custom_mcp_tool")]
    )
    monkeypatch.setitem(sys.modules, "tools.registry", fake_mod)
    host_adapter_mod.reset_for_tests()
    try:
        names = hooks_pre_tool._host_advertised_tool_names()  # noqa: SLF001
        assert names == {"read_file", "custom_mcp_tool"}
    finally:
        sys.modules.pop("tools.registry", None)
        host_adapter_mod.reset_for_tests()


def test_mf07_resume_swarm_triggers_replay_for_open_scope_with_pending_wake(hooks_env, monkeypatch):
    _, _, conn = hooks_env
    owner = "sess_mf07_owner"
    sc = "sw-mf07-replay"
    bus.scope_open(conn, root_swarm_id=sc, owner_session=owner, tier="B", vision_anchor="Replay", scope_id=sc)
    bus.roster_upsert(conn, sc, "c_mf07", role_name="coder-1", role_profile="coder", parent_session=owner, state="waiting")
    conn.execute("UPDATE roster SET pending_wake=1 WHERE scope_id=? AND child_session='c_mf07'", (sc,))
    conn.commit()
    # Simulate fresh process after restart: owner is NOT armed in RAM.
    hooks_session_maps._clear_opt_in(owner)  # noqa: SLF001
    with rs._REPLAY_LOCK:  # noqa: SLF001
        rs._REPLAY_COOLDOWN.pop(sc, None)  # noqa: SLF001

    replayed: list[str] = []
    monkeypatch.setattr(loop_driver, "replay_pending_wakes", lambda _c, root_id, **_kw: replayed.append(root_id))
    hooks_pre_llm._on_pre_llm_call(session_id=owner, platform="cli", user_message="Resume swarm")  # noqa: SLF001
    assert sc in replayed


def test_rt08_allow_scratch_write_false_blocks_judge_write_and_scratch_route(hooks_env, monkeypatch):
    ws, _, conn = hooks_env
    owner = "sess_rt08_owner"
    judge = "sess_rt08_judge"
    sc = "sw-rt08-judge"
    bus.scope_open(
        conn,
        root_swarm_id=sc,
        owner_session=owner,
        tier="B",
        vision_anchor="Audit",
        scope_id=sc,
        loop_spec={"project_root": str(ws)},
    )
    bus.roster_upsert(
        conn,
        sc,
        judge,
        role_name="verifier-1",
        role_profile="verifier",
        parent_session=owner,
    )
    import policies

    orig_resolve = policies.resolve_role_profile

    def _no_scratch_profile(role_name: str):
        prof = orig_resolve(role_name)
        return SimpleNamespace(**{**prof.__dict__, "allow_scratch_write": False})

    monkeypatch.setattr(policies, "resolve_role_profile", _no_scratch_profile)
    # MF5-03: verify allow_scratch_write=False blocks BOTH project_root AND judge own_scratch_dir + scratch routing,
    # and positive control with allow_scratch_write=True allows/routes.
    own_scratch = Path(bus.scratch_root_for_owner(owner, sc, "verifier-1"))
    own_scratch.mkdir(parents=True, exist_ok=True)
    ctx_no_scratch = {
        "is_verifier": True,
        "is_readonly_judge": True,
        "is_spec_test_author": False,
        "allow_scratch_write": False,
        "project_root": str(ws),
        "scratch_dir": str(own_scratch),
        "role_profile": "verifier",
    }
    assert hooks_pre_tool._judge_report_write_eligible("write_file", {"path": str(own_scratch / "probe.py"), "content": "print(1)\n"}, ctx_no_scratch) is False  # noqa: SLF001
    assert hooks_pre_tool._judge_report_write_eligible("write_file", {"path": "qa-report.md", "content": "verdict: PASS\n"}, ctx_no_scratch) is False  # noqa: SLF001
    assert hooks_pre_tool._judge_report_write_eligible("write_file", {"path": str(own_scratch / "probe.py"), "content": "print(1)\n"}, {**ctx_no_scratch, "allow_scratch_write": True}) is True  # noqa: SLF001
    res = hooks_pre_tool._on_pre_tool_call(  # noqa: SLF001
        tool_name="write_file",
        args={"path": str(ws / "qa-report.md"), "content": "verdict: PASS\n"},
        session_id=judge,
    )
    assert isinstance(res, dict) and res.get("action") == "block"
    res_scratch = hooks_pre_tool._on_pre_tool_call(  # noqa: SLF001
        tool_name="write_file",
        args={"path": str(own_scratch / "probe.py"), "content": "print(1)\n"},
        session_id=judge,
    )
    assert isinstance(res_scratch, dict) and res_scratch.get("action") == "block"


def test_leak09_bounded_caches_and_fifo_budget_eviction(monkeypatch):
    # 1. _BUDGET_RAM FIFO-evicts oldest 128 entries instead of clearing all 512.
    hooks_budget.reset_budget_state_for_tests()
    try:
        for i in range(512):
            hooks_budget.note_scope_budget_snapshot(f"sc_{i}", {"idx": i})
        hooks_budget.note_scope_budget_snapshot("sc_512", {"idx": 512})
        with hooks_budget._BUDGET_RAM_LOCK:  # noqa: SLF001
            assert "sc_0" not in hooks_budget._BUDGET_RAM  # noqa: SLF001
            assert "sc_512" in hooks_budget._BUDGET_RAM  # noqa: SLF001
            assert len(hooks_budget._BUDGET_RAM) == 385  # noqa: SLF001
        # _notify_budget_wrapup stays bounded at <= 1024 entries (no .clear() stampede).
        for i in range(1100):
            hooks_budget._notify_budget_wrapup(None, f"wn_{i}", f"wn_{i}", {})  # noqa: SLF001
        with hooks_budget._BUDGET_RAM_LOCK:  # noqa: SLF001
            assert len(hooks_budget._BUDGET_WRAPUP_NOTIFIED) <= 1024  # noqa: SLF001
    finally:
        hooks_budget.reset_budget_state_for_tests()

    # 2. _BLOCK_SPIKE_TS stays bounded at <= 512.
    with hooks_tier3._BLOCK_SPIKE_LOCK:  # noqa: SLF001
        hooks_tier3._BLOCK_SPIKE_TS.clear()  # noqa: SLF001
    try:
        for i in range(560):
            hooks_tier3._record_audit_event(  # noqa: SLF001
                f"s_{i}",
                (f"sc_{i}", f"sc_{i}"),
                event_type="pre_tool",
                tool_name="terminal",
                decision="block",
                reason="test",
            )
        with hooks_tier3._BLOCK_SPIKE_LOCK:  # noqa: SLF001
            assert len(hooks_tier3._BLOCK_SPIKE_TS) <= 512  # noqa: SLF001
    finally:
        with hooks_tier3._BLOCK_SPIKE_LOCK:  # noqa: SLF001
            hooks_tier3._BLOCK_SPIKE_TS.clear()  # noqa: SLF001

    # 3. MF5-02: drive the REAL _check_seat_budgets_and_readonly path past _SEAT_BUDGET_CAP.
    hooks_pre_tool.reset_seat_budgets_for_tests()
    monkeypatch.setitem(rs._RUNTIME_CONFIG, "maker_soft_tool_call_reminder", 25)  # noqa: SLF001
    try:
        cap = hooks_pre_tool._SEAT_BUDGET_CAP  # noqa: SLF001
        with hooks_pre_tool._SEAT_BUDGET_LOCK:  # noqa: SLF001
            for i in range(cap):
                hooks_pre_tool._SEAT_MAKER_REMINDED.add((f"sc_{i}", 0, 1, f"m_{i}"))  # noqa: SLF001
            hooks_pre_tool._SEAT_DOMAIN_CALLS[(f"sc_{cap + 1}", 0, 1, f"m_{cap + 1}")] = 25  # noqa: SLF001
        coords_cap = (f"sc_{cap + 1}", f"sc_{cap + 1}")
        orig_ctx = hooks_pre_tool._resolve_seat_gate_context  # noqa: SLF001
        hooks_pre_tool._resolve_seat_gate_context = lambda *_a, **_kw: {  # noqa: SLF001
            "is_maker": True,
            "is_tier1": True,
            "is_readonly_judge": False,
            "is_verifier": False,
            "is_spec_test_author": False,
            "role_profile": "coder",
            "step_id": 0,
            "attempt": 1,
        }
        try:
            hooks_pre_tool._check_seat_budgets_and_readonly(  # noqa: SLF001
                f"m_{cap + 1}",
                coords_cap,
                [("terminal", {"command": "echo hi"})],
                is_new_call=True,
            )
        finally:
            hooks_pre_tool._resolve_seat_gate_context = orig_ctx  # noqa: SLF001
        assert len(hooks_pre_tool._SEAT_MAKER_REMINDED) <= cap  # noqa: SLF001
        assert (f"sc_{cap + 1}", 0, 1, f"m_{cap + 1}") in hooks_pre_tool._SEAT_MAKER_REMINDED  # noqa: SLF001
    finally:
        hooks_pre_tool.reset_seat_budgets_for_tests()


def test_os04_hook_subprocess_calls_specify_utf8_replace():
    hooks_dir = REPO_ROOT / "_hooks"
    offenders: list[str] = []
    for py_file in sorted(hooks_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            is_subproc_run = (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == "subprocess"
                and func.attr == "run"
            )
            if not is_subproc_run:
                continue
            kw_map = {kw.arg: kw.value for kw in node.keywords if kw.arg}
            if kw_map.get("text") is not None and isinstance(kw_map["text"], ast.Constant) and kw_map["text"].value is True:
                enc = kw_map.get("encoding")
                err = kw_map.get("errors")
                if not (isinstance(enc, ast.Constant) and enc.value == "utf-8"):
                    offenders.append(f"{py_file.name}:{node.lineno} missing encoding='utf-8'")
                if not (isinstance(err, ast.Constant) and err.value == "replace"):
                    offenders.append(f"{py_file.name}:{node.lineno} missing errors='replace'")
        # Also verify dict literals carrying `"text": True` (passed via `**kw` to subprocess.run).
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            kv = {
                k.value: v
                for k, v in zip(node.keys, node.values)
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            }
            text_val = kv.get("text")
            if isinstance(text_val, ast.Constant) and text_val.value is True and "timeout" in kv:
                enc = kv.get("encoding")
                err = kv.get("errors")
                if not (isinstance(enc, ast.Constant) and enc.value == "utf-8"):
                    offenders.append(f"{py_file.name}:{node.lineno} kw dict missing encoding='utf-8'")
                if not (isinstance(err, ast.Constant) and err.value == "replace"):
                    offenders.append(f"{py_file.name}:{node.lineno} kw dict missing errors='replace'")
    assert not offenders, offenders
