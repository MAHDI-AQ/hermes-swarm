"""v24 Wave 0.2 Security & Lifecycle regression suite.

Verifies:
- NC-16: _on_subagent_stop preserves active teammates as 'dormant' on clean scope close
  (and 'waiting' on park_close while scope is still open) instead of clobbering to 'retired'.
- NC-17: _on_subagent_stop preserves active file claims via release_claims=False when a
  worker parks mid-task owning an open ('active'/'waiting') step, and releases claims on
  done / crash / cancel.
- NC-18: bus.roster_revive atomically revives retired members to 'waiting' with audit/event
  entries and optional worktree reset; bus.scope_reopen preserves explicitly 'retired'
  members and supports include_children=True.
- NC-19: bus.step_reassign_warm leaves roster.state='waiting' (never prematurely 'active').
- NC-22: bus.evaluate_step_edges returns canonical target/target_member/target_step_id keys
  (resolving numeric step_id and step name), and step_reassign_warm preserves edges_json +
  edge_loops across multi-hop cycles until max_loops exhausts.
- NC-25: bus.blob_resolve and bus.blob_store_file use is_symlink_or_reparse() so Windows
  NTFS reparse points/junctions cannot bypass CAS path safety.
- NC-26: bus.verdict_record resolves can_judge roles dynamically from policies.ROLE_PROFILES
  (including 'critic' and 'security') and surfaces same_model_family in verdict payload,
  artifact metadata, and scope_verification_summary.same_model_family_warnings.
- NC-27: tree-wide scope_verification_summary (include_descendants=True/False), cross-pod
  claim overlap in bus.claim_upsert, and standardized latest-active coordinator DESC queries.
- B-04 + B-10: bus.post_msg >64KB CAS spill resolves root_owner and writes outside
  BEGIN IMMEDIATE into the owner partition's blobs/ dir; retention_days fallback is 14.
"""

from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path
from types import SimpleNamespace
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
def wave0_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hh = tmp_path / "hermes_home"
    hh.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.delenv("HERMES_SWARM_BUS_DB", raising=False)
    monkeypatch.delenv("HERMES_SWARM_BUS_ROOT", raising=False)

    init = _kit_load("__init__")
    bus = _kit_load("bus")
    hooks = _kit_load("hooks")
    policies = _kit_load("policies")
    path_utils = _kit_load("path_utils")
    loop_driver = _kit_load("loop_driver")

    ctx = _DummyCtx()
    init.register(ctx)
    return {
        "hh": hh,
        "tmp_path": tmp_path,
        "ctx": ctx,
        "init": init,
        "bus": bus,
        "hooks": hooks,
        "policies": policies,
        "path_utils": path_utils,
        "loop_driver": loop_driver,
    }


def _open_db_scope(bus, owner: str, scope_id: str, **kw: Any):
    dbp = bus.db_path_for_owner(owner)
    conn = bus.connect(dbp)
    bus.scope_open(conn, root_swarm_id=kw.pop("root_swarm_id", scope_id), scope_id=scope_id, owner_session=owner, **kw)
    return dbp, conn


# ---------------------------------------------------------------------------
# 1. NC-16: subagent_stop close-race preserves dormant / waiting vs retired
# ---------------------------------------------------------------------------
def test_nc16_subagent_stop_preserves_dormant_on_clean_close(wave0_env):
    bus = wave0_env["bus"]
    ctx = wave0_env["ctx"]
    ld = wave0_env["loop_driver"]

    owner = "sess_nc16_owner"
    scope_id = "sw-nc16-clean"
    dbp, conn = _open_db_scope(bus, owner, scope_id)
    try:
        # Cleanly closed scope with active, already-retired, and park_close teammates
        bus.roster_upsert(conn, scope_id, "cs_worker_clean", role_name="coder-a", role_profile="coder", parent_session=owner, state="active")
        bus.roster_upsert(conn, scope_id, "cs_worker_park", role_name="coder-b", role_profile="coder", parent_session=owner, state="active")
        bus.roster_upsert(conn, scope_id, "cs_worker_ret", role_name="coder-ret", role_profile="coder", parent_session=owner, state="retired")
        bus.scope_close(conn, scope_id, closed_by=owner, summary="Clean finish", force=True)
        # Simulate in-flight runners still showing state='active' when subagent_stop races after scope_close
        conn.execute(
            "UPDATE roster SET state='active' WHERE scope_id=? AND child_session IN ('cs_worker_clean', 'cs_worker_park')",
            (scope_id,),
        )
        conn.commit()

        # Simulate late subagent_stop callbacks racing after clean close
        with ld._RUNNERS_LOCK:  # noqa: SLF001
            ld._INTENTIONAL_CANCELS[(scope_id, "cs_worker_park")] = "park_close"  # noqa: SLF001
        ctx.hooks["subagent_stop"](child_session_id="cs_worker_clean", parent_session_id=owner, child_status="completed", child_summary="done")
        ctx.hooks["subagent_stop"](child_session_id="cs_worker_park", parent_session_id=owner, child_status="completed", child_summary="parked")
        ctx.hooks["subagent_stop"](child_session_id="cs_worker_ret", parent_session_id=owner, child_status="completed", child_summary="already retired")

        assert bus.member_row(conn, scope_id, "cs_worker_clean")["state"] == "dormant"
        assert bus.member_row(conn, scope_id, "cs_worker_park")["state"] == "dormant"
        assert bus.member_row(conn, scope_id, "cs_worker_ret")["state"] == "retired"

        # Open scope + cancel_kind='park_close' preserves 'waiting' (never overwrites to 'retired')
        scope_open_id = "sw-nc16-open"
        bus.scope_open(conn, root_swarm_id=scope_open_id, scope_id=scope_open_id, owner_session=owner)
        bus.roster_upsert(conn, scope_open_id, "cs_open_park", role_name="coder-open", role_profile="coder", parent_session=owner, state="active")
        bus.roster_upsert(conn, scope_open_id, "cs_open_ret", role_name="coder-exret", role_profile="coder", parent_session=owner, state="active")
        with ld._RUNNERS_LOCK:  # noqa: SLF001
            ld._INTENTIONAL_CANCELS[(scope_open_id, "cs_open_park")] = "park_close"  # noqa: SLF001
            ld._INTENTIONAL_CANCELS[(scope_open_id, "cs_open_ret")] = "retire"  # noqa: SLF001
        ctx.hooks["subagent_stop"](child_session_id="cs_open_park", parent_session_id=owner, child_status="completed", child_summary="closing soon")
        ctx.hooks["subagent_stop"](child_session_id="cs_open_ret", parent_session_id=owner, child_status="completed", child_summary="retiring")

        assert bus.member_row(conn, scope_open_id, "cs_open_park")["state"] == "waiting"
        assert bus.member_row(conn, scope_open_id, "cs_open_ret")["state"] == "retired"

        # Cancelled scope transitions active teammate to 'retired'
        scope_canc_id = "sw-nc16-cancel"
        bus.scope_open(conn, root_swarm_id=scope_canc_id, scope_id=scope_canc_id, owner_session=owner)
        bus.roster_upsert(conn, scope_canc_id, "cs_canc_w", role_name="coder-c", role_profile="coder", parent_session=owner, state="active")
        conn.execute(
            "UPDATE scopes SET state='closed', closed_ts=?, closed_by='cancelled' WHERE scope_id=?",
            (time.time(), scope_canc_id),
        )
        conn.commit()
        ctx.hooks["subagent_stop"](child_session_id="cs_canc_w", parent_session_id=owner, child_status="completed", child_summary="aborted")
        assert bus.member_row(conn, scope_canc_id, "cs_canc_w")["state"] == "retired"
    finally:
        bus.close_pooled(dbp)


# ---------------------------------------------------------------------------
# 2. NC-17: mid-task park preserves active file claims until done/crash
# ---------------------------------------------------------------------------
def test_nc17_mid_task_park_preserves_claims_and_releases_on_done_or_crash(wave0_env):
    bus = wave0_env["bus"]
    ctx = wave0_env["ctx"]

    owner = "sess_nc17_owner"
    scope_id = "sw-nc17-claims"
    dbp, conn = _open_db_scope(bus, owner, scope_id)
    try:
        # Worker A awaits a decision (step status='waiting') -> claims MUST be preserved on subagent_stop
        bus.roster_upsert(conn, scope_id, "cs_waiter", role_name="coder-wait", role_profile="coder", parent_session=owner, state="active")
        st_wait = bus.step_create(conn, scope_id, "coder-wait", role_profile="coder")
        bus.step_claim_cas(conn, scope_id, "cs_waiter", step_id=st_wait)
        conn.execute("UPDATE steps SET status='waiting' WHERE scope_id=? AND step_id=?", (scope_id, st_wait))
        conn.commit()
        assert bus.claim_upsert(conn, scope_id, "src/auth.py", "cs_waiter")["ok"] is True

        ctx.hooks["subagent_stop"](child_session_id="cs_waiter", parent_session_id=owner, child_status="completed", child_summary="Awaiting decision")
        assert bus.member_row(conn, scope_id, "cs_waiter")["state"] == "waiting"
        held_after_wait = bus.claim_list(conn, scope_id, holder_session="cs_waiter")
        assert [c["item"] for c in held_after_wait] == ["src/auth.py"]

        # Direct bus.roster_park(release_claims=False) also keeps claims intact
        bus.roster_try_wake(conn, scope_id, "cs_waiter")
        bus.roster_park(conn, scope_id, "cs_waiter", release_claims=False, next_state="waiting")
        assert [c["item"] for c in bus.claim_list(conn, scope_id, holder_session="cs_waiter")] == ["src/auth.py"]

        # Once step finishes ('done'), subagent_stop releases claims
        bus.roster_try_wake(conn, scope_id, "cs_waiter")
        bus.step_mark_done(conn, scope_id, st_wait, status="done")
        ctx.hooks["subagent_stop"](child_session_id="cs_waiter", parent_session_id=owner, child_status="completed", child_summary="Finished auth")
        assert bus.claim_list(conn, scope_id, holder_session="cs_waiter") == []

        # Crashed worker with active step MUST release claims
        bus.roster_upsert(conn, scope_id, "cs_crasher", role_name="coder-crash", role_profile="coder", parent_session=owner, state="active")
        st_crash = bus.step_create(conn, scope_id, "coder-crash", role_profile="coder", max_attempts=1)
        bus.step_claim_cas(conn, scope_id, "cs_crasher", step_id=st_crash)
        assert bus.claim_upsert(conn, scope_id, "src/billing.py", "cs_crasher")["ok"] is True
        ctx.hooks["subagent_stop"](child_session_id="cs_crasher", parent_session_id=owner, child_status="error", child_summary="boom")
        assert bus.member_row(conn, scope_id, "cs_crasher")["state"] == "error"
        assert bus.claim_list(conn, scope_id, holder_session="cs_crasher") == []
    finally:
        bus.close_pooled(dbp)


# ---------------------------------------------------------------------------
# 3. NC-18: bus.roster_revive + guarded scope_reopen(include_children=...)
# ---------------------------------------------------------------------------
def test_nc18_roster_revive_and_guarded_scope_reopen(wave0_env):
    bus = wave0_env["bus"]
    owner = "sess_nc18_owner"
    root_id = "sw-nc18-root"
    child_ok = "sw-nc18-child-ok"
    child_canc = "sw-nc18-child-canc"
    dbp, conn = _open_db_scope(bus, owner, root_id)
    try:
        # Setup root with coordinator, dormant worker, and explicitly retired worker
        bus.roster_upsert(conn, root_id, "cs_coord", role_name="coordinator", role_profile="coordinator", parent_session=owner, state="active")
        bus.roster_upsert(conn, root_id, "cs_warm", role_name="backend", role_profile="coder", parent_session="cs_coord", state="active")
        bus.roster_upsert(
            conn, root_id, "cs_ret", role_name="frontend", role_profile="coder",
            parent_session="cs_coord", worktree_path="/tmp/wt-fe", state="active",
        )
        bus.roster_retire(conn, root_id, "cs_ret", summary="done early", fail_waiting=False)
        assert bus.member_row(conn, root_id, "cs_ret")["state"] == "retired"

        # Setup two child scopes: one closed cleanly, one cancelled
        bus.scope_open(conn, root_swarm_id=root_id, parent_scope_id=root_id, scope_id=child_ok, owner_session="cs_coord")
        bus.roster_upsert(conn, child_ok, "cs_lead_ok", role_name="lead-ok", role_profile="lead", parent_session="cs_coord", state="active")
        bus.roster_upsert(conn, child_ok, "cs_ch_dorm", role_name="sub-warm", role_profile="coder", parent_session="cs_lead_ok", state="active")
        bus.roster_upsert(conn, child_ok, "cs_ch_ret", role_name="sub-ret", role_profile="coder", parent_session="cs_lead_ok", state="active")
        bus.roster_retire(conn, child_ok, "cs_ch_ret", fail_waiting=False)
        bus.scope_close(conn, child_ok, closed_by="cs_lead_ok", summary="child ok done", force=True)

        bus.scope_open(conn, root_swarm_id=root_id, parent_scope_id=root_id, scope_id=child_canc, owner_session="cs_coord")
        bus.roster_upsert(conn, child_canc, "cs_ch_canc", role_name="sub-canc", role_profile="coder", parent_session="cs_coord", state="active")
        bus.scope_cancel(conn, child_canc, reason="aborted pod")

        bus.scope_close(conn, root_id, closed_by=owner, summary="root wave 1", force=True)
        assert bus.member_row(conn, root_id, "cs_warm")["state"] == "dormant"
        assert bus.member_row(conn, root_id, "cs_ret")["state"] == "retired"

        # Reopen root WITHOUT include_children -> root wakes dormant, keeps retired retired, child stays closed
        re1 = bus.scope_reopen(conn, root_id, reopened_by=owner, reason="wave 2", include_children=False)
        assert re1["ok"] is True and re1["reopened"] is True
        assert bus.member_row(conn, root_id, "cs_coord")["state"] == "waiting"
        assert bus.member_row(conn, root_id, "cs_warm")["state"] == "waiting"
        assert bus.member_row(conn, root_id, "cs_ret")["state"] == "retired"
        assert bus.scope_get(conn, child_ok)["state"] == "closed"

        # Close root again, reopen WITH include_children=True -> child_ok reopens (dormant->waiting, retired stays retired), child_canc stays closed
        bus.scope_close(conn, root_id, closed_by=owner, summary="root wave 2", force=True)
        re2 = bus.scope_reopen(conn, root_id, reopened_by=owner, reason="wave 3", include_children=True)
        assert re2["ok"] is True and child_ok in re2.get("reopened_children", [])
        assert child_canc not in re2.get("reopened_children", [])
        assert bus.scope_get(conn, child_ok)["state"] == "open"
        assert bus.scope_get(conn, child_canc)["state"] == "cancelled"
        assert bus.member_row(conn, child_ok, "cs_lead_ok")["state"] == "waiting"
        assert bus.member_row(conn, child_ok, "cs_ch_dorm")["state"] == "waiting"
        assert bus.member_row(conn, child_ok, "cs_ch_ret")["state"] == "retired"

        # Test bus.roster_revive on non-retired member fails cleanly
        bad_rev = bus.roster_revive(conn, root_id, "cs_warm")
        assert bad_rev["ok"] is False and "not retired" in bad_rev["error"].lower()
        assert bus.roster_revive(conn, root_id, "cs_missing")["ok"] is False

        # Test bus.roster_revive on retired member with reset_worktree=True
        rev = bus.roster_revive(conn, root_id, "cs_ret", reset_worktree=True)
        assert rev["ok"] is True and rev["state"] == "waiting"
        assert rev["stopped_ts"] is None
        assert rev["worktree_path"] == ""
        m_after = bus.member_row(conn, root_id, "cs_ret")
        assert m_after["state"] == "waiting" and m_after["worktree_path"] == ""

        # Verify audit + event entries recorded 'roster_revived'
        evs = bus.events_since(conn, scope_id=root_id, event_type="roster_revived")
        assert len(evs) == 1 and evs[0]["actor"] == "cs_ret"
        aud = conn.execute(
            "SELECT event_type, actor_session FROM audit_chain WHERE scope_id=? AND event_type='roster_revived'",
            (root_id,),
        ).fetchall()
        assert len(aud) == 1 and aud[0]["actor_session"] == "cs_ret"
    finally:
        bus.close_pooled(dbp)


# ---------------------------------------------------------------------------
# 4. NC-19: step_reassign_warm leaves roster.state='waiting' until wake
# ---------------------------------------------------------------------------
def test_nc19_step_reassign_warm_leaves_roster_waiting(wave0_env):
    bus = wave0_env["bus"]
    owner = "sess_nc19_owner"
    scope_id = "sw-nc19-warm"
    dbp, conn = _open_db_scope(bus, owner, scope_id)
    try:
        bus.roster_upsert(conn, scope_id, "cs_be", role_name="backend", role_profile="coder", parent_session=owner, state="active")
        st1 = bus.step_create(conn, scope_id, "backend", role_profile="coder")
        bus.step_claim_cas(conn, scope_id, "cs_be", step_id=st1)
        bus.step_submit(conn, scope_id, st1, "cs_be", status="done", summary="Wave 1 done")
        bus.roster_park(conn, scope_id, "cs_be", next_state="waiting")

        res = bus.step_reassign_warm(conn, scope_id, "backend", "Wave 2: add pagination")
        assert res["ok"] is True and res["wave_num"] == 2
        # Must NOT prematurely set state='active' before roster_try_wake!
        m_now = bus.member_row(conn, scope_id, "cs_be")
        assert m_now["state"] == "waiting"
        assert res["roster"]["state"] == "waiting"

        # Single atomic CAS wake transitions waiting -> active cleanly
        woken = bus.roster_try_wake(conn, scope_id, "cs_be")
        assert woken is not None and woken["state"] == "active"
    finally:
        bus.close_pooled(dbp)


# ---------------------------------------------------------------------------
# 5. NC-22: evaluate_step_edges canonical keys + edge_loops persistence
# ---------------------------------------------------------------------------
def test_nc22_evaluate_step_edges_keys_and_multihop_loop_persistence(wave0_env):
    bus = wave0_env["bus"]
    owner = "sess_nc22_owner"
    scope_id = "sw-nc22-edges"
    dbp, conn = _open_db_scope(bus, owner, scope_id)
    try:
        bus.roster_upsert(conn, scope_id, "cs_coder", role_name="coder", role_profile="coder", parent_session=owner, state="waiting")
        bus.roster_upsert(conn, scope_id, "cs_qa", role_name="qa", role_profile="verifier", parent_session=owner, state="waiting")

        # 1. trigger_step resolves both numeric step_id and step name
        s_impl = bus.step_create(
            conn, scope_id, "Implement", role_profile="coder",
            edges=[{"when": "failed", "action": "warm_reassign", "target": "self", "max_loops": 2}],
        )
        s_qa_num = bus.step_create(
            conn, scope_id, "VerifyNum", role_profile="verifier",
            edges=[{"when": "failed", "action": "trigger_step", "to_step": str(s_impl), "max_loops": 2}],
        )
        s_qa_name = bus.step_create(
            conn, scope_id, "VerifyName", role_profile="verifier",
            edges=[{"when": "failed", "action": "trigger_step", "to_step": "Implement", "max_loops": 2}],
        )
        s_qa_reassign = bus.step_create(
            conn, scope_id, "VerifyReassign", role_profile="verifier",
            edges=[{"when": "failed", "action": "warm_reassign", "target": "@coder", "max_loops": 2}],
        )

        tr_num = bus.evaluate_step_edges(conn, scope_id, s_qa_num, "failed")
        assert tr_num["matched"] is True and tr_num["action"] == "trigger_step"
        assert tr_num["target"] == str(s_impl)
        assert tr_num["target_step_id"] == s_impl
        assert "target_member" in tr_num

        tr_name = bus.evaluate_step_edges(conn, scope_id, s_qa_name, "failed")
        assert tr_name["matched"] is True and tr_name["action"] == "trigger_step"
        assert tr_name["target"] == "Implement"
        assert tr_name["target_step_id"] == s_impl

        tr_re = bus.evaluate_step_edges(conn, scope_id, s_qa_reassign, "failed")
        assert tr_re["matched"] is True and tr_re["action"] == "warm_reassign"
        assert tr_re["target"] == "@coder"
        assert tr_re["target_member"] == "coder"
        assert tr_re["target_step_id"] == 0

        # 2. Multi-hop QA <-> Fix cycle preserves edges_json and edge_loops across step_reassign_warm
        # Bind s_impl to cs_coder, finish/fail across hops, ensure max_loops=2 exhausts on hop 3!
        bus.step_claim_cas(conn, scope_id, "cs_coder", step_id=s_impl)
        bus.step_mark_done(conn, scope_id, s_impl, status="failed")

        hop1 = bus.evaluate_step_edges(conn, scope_id, s_impl, "failed")
        assert hop1["action"] == "warm_reassign" and hop1["loops_used"] == 1
        assert hop1["target"] == "self" and hop1["target_member"] == "coder"

        r_hop2 = bus.step_reassign_warm(conn, scope_id, hop1["target_member"], "Retry fix #1")
        assert r_hop2["ok"] is True
        s_hop2 = int(r_hop2["step_id"])
        st2_row = bus.step_get(conn, scope_id, s_hop2)
        assert json.loads(st2_row["edges_json"])  # edges_json preserved!
        assert json.loads(st2_row["work_packet_json"])["edge_loops"]["0"] == 1

        bus.step_mark_done(conn, scope_id, s_hop2, status="failed")
        hop2 = bus.evaluate_step_edges(conn, scope_id, s_hop2, "failed")
        assert hop2["action"] == "warm_reassign" and hop2["loops_used"] == 2

        r_hop3 = bus.step_reassign_warm(conn, scope_id, hop2["target_member"], "Retry fix #2")
        assert r_hop3["ok"] is True
        s_hop3 = int(r_hop3["step_id"])
        bus.step_mark_done(conn, scope_id, s_hop3, status="failed")

        # On hop 3, used == 2 >= max_loops (2) -> MUST escalate_coordinator instead of looping forever!
        hop3 = bus.evaluate_step_edges(conn, scope_id, s_hop3, "failed")
        assert hop3["action"] == "escalate_coordinator"
        assert hop3["reason"] == "max_loops_exhausted"
        assert hop3["loops_used"] == 2 and hop3["max_loops"] == 2
        assert hop3["target"] == "coordinator" and hop3["target_member"] == "coordinator" and hop3["target_step_id"] == 0
    finally:
        bus.close_pooled(dbp)


# ---------------------------------------------------------------------------
# 6. NC-25: CAS blob_resolve & blob_store_file reject NTFS reparse points
# ---------------------------------------------------------------------------
def test_nc25_blob_reparse_point_protection(wave0_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    bus = wave0_env["bus"]
    path_utils = wave0_env["path_utils"]
    dbp = bus.db_path_for_owner("sess_nc25_owner")

    # Create a normal file and simulate Windows FILE_ATTRIBUTE_REPARSE_POINT (junction) where Path.is_symlink() is False
    src_file = tmp_path / "junction_secret.txt"
    src_file.write_text("top-secret", encoding="utf-8")

    orig_lstat = os.lstat
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    target_paths: set[str] = {os.path.normcase(os.path.abspath(str(src_file)))}

    def _fake_lstat(p, *a, **kw):
        real_st = orig_lstat(p, *a, **kw)
        if os.path.normcase(os.path.abspath(os.fspath(p))) in target_paths:
            return SimpleNamespace(
                st_mode=real_st.st_mode,
                st_file_attributes=reparse_flag,
            )
        return real_st

    monkeypatch.setattr(os, "lstat", _fake_lstat)
    monkeypatch.setattr(Path, "is_symlink", lambda self: False)

    # Confirm path_utils detects the reparse point even when is_symlink() is False
    assert path_utils.is_symlink_or_reparse(src_file) is True

    # 1. blob_store_file must refuse the reparse point
    with pytest.raises(ValueError, match="symlink|reparse"):
        bus.blob_store_file(src_file, "sw-nc25", db_path=dbp, owner_session="sess_nc25_owner")

    # 2. Store a legitimate blob, then mark the stored vault entry as a reparse point -> blob_resolve must return None
    good = bus.blob_store_bytes(b"hello world", "sw-nc25", ext=".txt", db_path=dbp, owner_session="sess_nc25_owner")
    resolved_ok = bus.blob_resolve("sw-nc25", good["sha256"], db_path=dbp, owner_session="sess_nc25_owner")
    assert resolved_ok is not None and resolved_ok.is_file()

    target_paths.add(os.path.normcase(os.path.abspath(str(resolved_ok))))
    assert bus.blob_resolve("sw-nc25", good["sha256"], db_path=dbp, owner_session="sess_nc25_owner") is None


# ---------------------------------------------------------------------------
# 7. NC-26: verdict_record dynamic can_judge (critic) & same_model_family
# ---------------------------------------------------------------------------
def test_nc26_verdict_record_critic_and_same_model_family(wave0_env):
    bus = wave0_env["bus"]
    owner = "sess_nc26_owner"
    scope_id = "sw-nc26-qa"
    dbp, conn = _open_db_scope(bus, owner, scope_id)
    try:
        bus.roster_upsert(conn, scope_id, "cs_coder", role_name="coder", role_profile="coder", model="anthropic/claude-sonnet-4", parent_session=owner, state="active")
        bus.roster_upsert(conn, scope_id, "cs_critic", role_name="critic", role_profile="critic", model="anthropic/claude-opus-4", parent_session=owner, state="active")
        bus.roster_upsert(conn, scope_id, "cs_sec", role_name="sec", role_profile="security", model="google/gemini-2.5-pro", parent_session=owner, state="active")
        bus.roster_upsert(conn, scope_id, "cs_dbg", role_name="dbg", role_profile="debugger", model="openai/gpt-5", parent_session=owner, state="active")

        st_code = bus.step_create(conn, scope_id, "coder", role_profile="coder")
        bus.step_claim_cas(conn, scope_id, "cs_coder", step_id=st_code)
        conn.execute("UPDATE steps SET author_model_family='claude' WHERE scope_id=? AND step_id=?", (scope_id, st_code))
        conn.commit()
        bus.step_submit(conn, scope_id, st_code, "cs_coder", status="done", summary="Built feature")

        # Critic attaches a non-report delta artifact on its own critic step -> must STILL be allowed to judge!
        st_crit = bus.step_create(conn, scope_id, "critic", role_profile="critic")
        bus.step_claim_cas(conn, scope_id, "cs_critic", step_id=st_crit)
        bus.artifact_add(conn, scope_id, "cs_critic", "critic_diff.patch", type_value="delta", body="review patch note", step_id=st_crit, attempt=1)

        # Debugger (not can_judge) must be rejected
        with pytest.raises(ValueError, match="cannot judge"):
            bus.verdict_record(conn, scope_id, st_code, 1, "cs_dbg", "PASS", "unauthorized")

        # Critic judging coder with SAME model family (claude == claude) succeeds & surfaces same_model_family=True
        v_same = bus.verdict_record(conn, scope_id, st_code, 1, "cs_critic", "PASS", "Looks good")
        assert v_same["ok"] is True
        assert v_same["same_model_family"] is True
        assert v_same["author_model_family"] == "claude"
        assert v_same["judge_model_family"] == "claude"

        # Standalone critic verdict on its own critic step also succeeds
        v_self_crit = bus.verdict_record(conn, scope_id, st_crit, 1, "cs_critic", "PASS", "Audit clean", standalone=True)
        assert v_self_crit["ok"] is True

        # scope_verification_summary must include same_model_family_warnings
        vsum_same = bus.scope_verification_summary(conn, scope_id, include_descendants=True)
        assert vsum_same["has_judge_pass"] is True
        assert len(vsum_same["same_model_family_warnings"]) >= 1
        assert vsum_same["same_model_family_warnings"][0]["model_family"] == "claude"
        assert vsum_same["same_model_family_warnings"][0]["judge_session"] == "cs_critic"

        # Cross-family judge (security on gemini vs coder on claude) -> same_model_family=False and clears warning on latest verdict
        v_diff = bus.verdict_record(conn, scope_id, st_code, 2, "cs_sec", "PASS", "Cross-family verified")
        assert v_diff["ok"] is True
        assert v_diff["same_model_family"] is False
        assert v_diff["author_model_family"] == "claude"
        assert v_diff["judge_model_family"] == "gemini"

        vsum_diff = bus.scope_verification_summary(conn, scope_id, include_descendants=True)
        assert vsum_diff["same_model_family_warnings"] == []
    finally:
        bus.close_pooled(dbp)


# ---------------------------------------------------------------------------
# 8. NC-27: descendant QA summary, cross-pod claim overlap, latest coord DESC
# ---------------------------------------------------------------------------
def test_nc27_descendant_qa_cross_pod_claims_and_latest_coord_desc(wave0_env, tmp_path: Path):
    bus = wave0_env["bus"]
    owner = "sess_nc27_owner"
    root_id = "sw-nc27-root"
    pod_a = "sw-nc27-pod-a"
    pod_b = "sw-nc27-pod-b"
    pod_other_repo = "sw-nc27-pod-other"
    other_root = "sw-nc27-unrelated"

    repo1 = str(tmp_path / "repo1")
    repo2 = str(tmp_path / "repo2")
    dbp, conn = _open_db_scope(bus, owner, root_id, loop_spec={"project_root": repo1})
    try:
        # 1. Tree-wide scope_verification_summary with include_descendants=True vs False
        bus.scope_open(conn, root_swarm_id=root_id, parent_scope_id=root_id, scope_id=pod_a, owner_session=owner, loop_spec={"project_root": repo1})
        bus.roster_upsert(conn, pod_a, "cs_pod_a_coder", role_name="pod-a-coder", role_profile="coder", parent_session=owner, state="active")
        st_sub = bus.step_create(conn, pod_a, "pod-a-coder", role_profile="coder")
        bus.step_claim_cas(conn, pod_a, "cs_pod_a_coder", step_id=st_sub)
        bus.step_submit(conn, pod_a, st_sub, "cs_pod_a_coder", status="done", summary="Sub-pod feature built")

        v_root_only = bus.scope_verification_summary(conn, root_id, include_descendants=False)
        assert v_root_only["has_writer_steps"] is False

        v_tree = bus.scope_verification_summary(conn, root_id, include_descendants=True)
        assert v_tree["has_writer_steps"] is True
        assert "pod-a-coder" in v_tree["writer_steps"]
        assert v_tree["has_judge_pass"] is False

        # Independent verifier in root records PASS on child step -> tree summary now passes
        bus.roster_upsert(conn, pod_a, "cs_ver", role_name="verifier", role_profile="verifier", parent_session=owner, state="active")
        bus.verdict_record(conn, pod_a, st_sub, 1, "cs_ver", "PASS", "Sub-pod verified")
        v_tree_ok = bus.scope_verification_summary(conn, root_id, include_descendants=True)
        assert v_tree_ok["has_judge_pass"] is True

        # 2. Cross-pod active claim overlap across open scopes sharing root_swarm_id + matching project_root
        bus.scope_open(conn, root_swarm_id=root_id, parent_scope_id=root_id, scope_id=pod_b, owner_session=owner, loop_spec={"project_root": repo1})
        bus.scope_open(conn, root_swarm_id=root_id, parent_scope_id=root_id, scope_id=pod_other_repo, owner_session=owner, loop_spec={"project_root": repo2})
        bus.scope_open(conn, root_swarm_id=other_root, scope_id=other_root, owner_session=owner, loop_spec={"project_root": repo1})

        assert bus.claim_upsert(conn, pod_a, "src/shared/api.py", "cs_pod_a_coder", project_root=repo1)["ok"] is True

        # Sibling pod B in same root & repo MUST detect conflict
        clash = bus.claim_upsert(conn, pod_b, "src/shared/api.py", "cs_pod_b_coder", project_root=repo1)
        assert clash["ok"] is False
        assert clash["held_by"] == "cs_pod_a_coder"
        assert clash.get("conflict_scope_id") == pod_a

        # Sibling pod targeting a different explicit project_root does NOT clash
        diff_repo = bus.claim_upsert(conn, pod_other_repo, "src/shared/api.py", "cs_pod_other_coder", project_root=repo2)
        assert diff_repo["ok"] is True

        # Unrelated root_swarm_id does NOT clash
        diff_root = bus.claim_upsert(conn, other_root, "src/shared/api.py", "cs_other_root_coder", project_root=repo1)
        assert diff_root["ok"] is True

        # 3. Coordinator lookup queries standardize to active/standby/waiting first, then started_ts DESC
        now = time.time()
        bus.roster_upsert(conn, root_id, "cs_coord_old", role_name="coord-old", role_profile="coordinator", parent_session=owner, state="waiting")
        bus.roster_upsert(conn, root_id, "cs_coord_new", role_name="coord-new", role_profile="coordinator", parent_session=owner, state="active")
        bus.roster_upsert(conn, root_id, "cs_worker", role_name="worker-1", role_profile="coder", parent_session="cs_coord_old", state="active")
        conn.execute("UPDATE roster SET started_ts=? WHERE scope_id=? AND child_session=?", (now - 100.0, root_id, "cs_coord_old"))
        conn.execute("UPDATE roster SET started_ts=? WHERE scope_id=? AND child_session=?", (now, root_id, "cs_coord_new"))
        conn.commit()

        assert bus.escalation_target(conn, root_id, "cs_worker") == "cs_coord_new"
        esc = bus.escalation_open(conn, root_id, asked_by="cs_worker", question="Need API spec", to="coordinator")
        assert esc["holder"] == "cs_coord_new"

        # If newer coordinator is dormant while older is active, active takes precedence
        conn.execute("UPDATE roster SET state='dormant' WHERE scope_id=? AND child_session=?", (root_id, "cs_coord_new"))
        conn.execute("UPDATE roster SET state='active' WHERE scope_id=? AND child_session=?", (root_id, "cs_coord_old"))
        conn.commit()
        assert bus.escalation_target(conn, root_id, "cs_worker") == "cs_coord_old"
    finally:
        bus.close_pooled(dbp)


# ---------------------------------------------------------------------------
# 9. B-04 (post_msg >64KB spill owner_session outside tx) + B-10 (retention 14)
# ---------------------------------------------------------------------------
def test_b04_post_msg_spill_owner_partition_outside_tx_and_b10_retention_default(wave0_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    bus = wave0_env["bus"]
    policies = wave0_env["policies"]

    # B-10: retention_days default fallback is policies.CONFIG_DEFAULTS["retention_days"] (14), not 30
    assert bus.set_retention_days(None) == policies.CONFIG_DEFAULTS["retention_days"] == 14

    # B-04: >64KB post_msg spill on central DB resolves root_owner and writes outside BEGIN IMMEDIATE
    owner = "sess_b04_owner"
    scope_id = "sw-b04-spill"
    central_db = tmp_path / "hermes_home" / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    conn = bus.connect(central_db)
    try:
        bus.scope_open(conn, root_swarm_id=scope_id, scope_id=scope_id, owner_session=owner)
        bus.roster_upsert(conn, scope_id, "cs_w", role_name="writer", role_profile="coder", parent_session=owner, state="active")

        observed_calls: list[dict[str, Any]] = []
        orig_store = bus.blob_store_bytes

        def _spy_store(*a: Any, **kw: Any):
            observed_calls.append({
                "in_transaction": bool(conn.in_transaction),
                "owner_session": kw.get("owner_session", ""),
            })
            return orig_store(*a, **kw)

        monkeypatch.setattr(bus, "blob_store_bytes", _spy_store)

        huge_body = "A" * (bus.MAX_BODY + 5000)
        ref = bus.post_msg(conn, scope_id, "cs_w", "writer", "info", huge_body)
        assert int(ref) > 0
        assert len(observed_calls) == 1
        assert observed_calls[0]["in_transaction"] is False
        assert observed_calls[0]["owner_session"] == owner

        # Confirm spilled blob landed inside owner's partition blobs/ directory
        msg_row = conn.execute("SELECT attachments_json FROM messages WHERE id=?", (int(ref),)).fetchone()
        atts = json.loads(msg_row["attachments_json"])
        assert len(atts) == 1
        sha = atts[0]["sha256"]
        owner_dir = bus.session_dir_for_owner(owner, central_db)
        resolved = bus.blob_resolve(scope_id, sha, db_path=central_db, owner_session=owner)
        assert resolved is not None and resolved.is_file()
        assert resolved.is_relative_to(owner_dir / "blobs")
    finally:
        bus.close_pooled(central_db)
