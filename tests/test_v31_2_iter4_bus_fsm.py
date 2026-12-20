"""Iteration 4B Lane A regression tests: bus FSM, claims, workstreams, blobs, hygiene."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import threading
import time
import unicodedata
from pathlib import Path

import pytest

import bus
import store_schema
from _bus import audit_anchor, blobs, playbooks, workstreams
from _hygiene import ref_fsck


def _mem_conn() -> sqlite3.Connection:
    return bus.connect(":memory:", pooled=False)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")
    }
    env.update(
        {
            "GIT_AUTHOR_NAME": "test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
    )
    cflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0) if os.name == "nt" else 0
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=cflags,
    )


def test_fsm01_paused_step_blocks_close_and_refinery_and_is_cancelled_on_force() -> None:
    conn = _mem_conn()
    bus.scope_open(conn, root_swarm_id="s_fsm01", owner_session="owner1")
    sid = bus.step_create(conn, "s_fsm01", "lane-a", role_profile="coder")
    assert "paused" in bus.STEP_OPEN
    assert "paused" in bus.STEP_STATES
    assert bus.step_pause(conn, "s_fsm01", sid, reason="waiting")["ok"] is True

    mc = bus.scope_mark_closing(conn, "s_fsm01", force=False)
    assert mc["ok"] is False
    cl = bus.scope_close(conn, "s_fsm01", "owner1", force=False)
    assert cl["ok"] is False
    assert bus.scope_claim_refinery(conn, "s_fsm01", require_multi_mutator=False) is None

    bus.scope_cancel(conn, "s_fsm01", reason="abort")
    st = bus.step_get(conn, "s_fsm01", sid)
    assert st is not None and st["status"] == "skipped"
    assert json.loads(st["work_packet_json"]).get("cancelled") is True


def test_fsm02_scope_resume_refuses_closed_and_cancelled_scopes() -> None:
    conn = _mem_conn()
    bus.scope_open(conn, root_swarm_id="s_fsm02", owner_session="owner1")
    sid = bus.step_create(conn, "s_fsm02", "lane-a", role_profile="coder")
    bus.scope_pause(conn, "s_fsm02", reason="op pause")
    bus.scope_cancel(conn, "s_fsm02", reason="stop")

    res = bus.scope_resume(conn, "s_fsm02", reason="late resume")
    assert res["ok"] is False
    assert res.get("error_code") == "cannot_resume_closed_or_cancelled"
    assert bus.step_get(conn, "s_fsm02", sid)["status"] == "skipped"

    p_res = bus.scope_pause(conn, "s_fsm02", reason="again")
    assert p_res["ok"] is False


def test_fsm03_step_cancel_does_not_satisfy_downstream_deps() -> None:
    conn = _mem_conn()
    bus.scope_open(conn, root_swarm_id="s_fsm03", owner_session="owner1")
    a = bus.step_create(conn, "s_fsm03", "a", role_profile="coder")
    b = bus.step_create(conn, "s_fsm03", "b", role_profile="coder", depends_on=[a])
    c_skip = bus.step_create(conn, "s_fsm03", "c_skip", role_profile="coder")
    d_after_skip = bus.step_create(conn, "s_fsm03", "d", role_profile="coder", depends_on=[c_skip])

    bus.step_cancel(conn, "s_fsm03", a, reason="cancelled")
    bus.step_skip(conn, "s_fsm03", c_skip, reason="not needed")

    ready_ids = {r["step_id"] for r in bus.step_ready(conn, "s_fsm03")}
    assert b not in ready_ids
    assert d_after_skip in ready_ids
    assert bus.step_claim_ready(conn, "s_fsm03", "sess1", step_id=b)["claimed"] is False


def test_fsm04_step_retry_or_freeze_survives_post_msg_error_and_holds_paused(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _mem_conn()
    bus.scope_open(conn, root_swarm_id="s_fsm04", owner_session="owner1")
    st_id = bus.step_create(conn, "s_fsm04", "lane", role_profile="coder", max_attempts=1)
    st_paused = bus.step_create(conn, "s_fsm04", "parked", role_profile="coder", max_attempts=1)
    bus.step_pause(conn, "s_fsm04", st_paused, reason="hold")

    def _boom(*_a, **_kw):
        raise RuntimeError("simulated post_msg error")

    monkeypatch.setattr(bus, "post_msg", _boom)
    res = bus.step_retry_or_freeze(conn, "s_fsm04", st_id, "failed")
    assert res["ok"] is True and res["action"] == "freeze"
    st = bus.step_get(conn, "s_fsm04", st_id)
    assert st["status"] == "waiting"
    assert json.loads(st["escalation_json"]).get("frozen") is True

    hold = bus.step_retry_or_freeze(conn, "s_fsm04", st_paused, "should hold")
    assert hold["action"] == "hold"
    assert bus.step_get(conn, "s_fsm04", st_paused)["status"] == "paused"

    # A 'done' step MUST remain retryable when post-submit tests or a verifier FAIL.
    st_done_retry = bus.step_create(conn, "s_fsm04", "retryable-done", role_profile="coder", max_attempts=2)
    bus.step_mark_done(conn, "s_fsm04", st_done_retry, "done")
    rr = bus.step_retry_or_freeze(conn, "s_fsm04", st_done_retry, "verifier_fail")
    assert rr["action"] == "retry"
    assert bus.step_get(conn, "s_fsm04", st_done_retry)["status"] == "pending"
    assert int(bus.step_get(conn, "s_fsm04", st_done_retry)["attempt"]) == 2


def test_fsm05_step_split_validates_deps_rewires_paused_and_preserves_quorum() -> None:
    conn = _mem_conn()
    bus.scope_open(conn, root_swarm_id="s_fsm05", owner_session="owner1")
    sa = bus.step_create(conn, "s_fsm05", "a", role_profile="coder")
    sc = bus.step_create(conn, "s_fsm05", "c", role_profile="coder")
    sd = bus.step_create(conn, "s_fsm05", "d", role_profile="coder", depends_on={"quorum": {"k": 2, "of": [sa, sc]}})
    sp = bus.step_create(conn, "s_fsm05", "p", role_profile="coder", depends_on=[sa])
    bus.step_pause(conn, "s_fsm05", sp, reason="parked")

    bad = bus.step_split(conn, "s_fsm05", sa, [{"name": "a1", "depends_on": [999999]}])
    assert bad["ok"] is False

    ok = bus.step_split(conn, "s_fsm05", sa, [{"name": "a1"}, {"name": "a2"}])
    assert ok["ok"] is True
    a1, a2 = ok["created_step_ids"]

    sp_deps = json.loads(bus.step_get(conn, "s_fsm05", sp)["depends_on_json"])
    assert set(sp_deps) == {a1, a2}

    sd_row = bus.step_get(conn, "s_fsm05", sd)
    assert bus._deps_satisfied(sd_row, {a1: "done", a2: "done", sc: "pending"}) is False
    assert bus._deps_satisfied(sd_row, {a1: "done", a2: "done", sc: "done"}) is True


def test_fsm06_paused_lane_blocks_dual_active_and_retire_never_resumes_to_retired() -> None:
    conn = _mem_conn()
    bus.scope_open(conn, root_swarm_id="s_fsm06", owner_session="owner1")
    bus.roster_upsert(conn, "s_fsm06", "w1", role_name="alice", role_profile="coder", state="waiting")
    st1 = bus.step_create(conn, "s_fsm06", "alice", role_profile="coder", lane_key="alice")
    conn.execute("UPDATE steps SET status='active', child_session='w1' WHERE scope_id='s_fsm06' AND step_id=?", (st1,))
    conn.commit()
    bus.step_pause(conn, "s_fsm06", st1, reason="hold")
    assert bus.step_reassign_warm(conn, "s_fsm06", "alice", "new task")["ok"] is False

    bus.roster_retire(conn, "s_fsm06", "w1", summary="gone")
    assert bus.step_get(conn, "s_fsm06", st1)["status"] == "failed"

    # Even if a paused step still points at a retired member in legacy DB state, resume clears it safely.
    conn.execute("UPDATE steps SET status='paused', child_session='w1' WHERE scope_id='s_fsm06' AND step_id=?", (st1,))
    conn.commit()
    bus.step_resume(conn, "s_fsm06", st1, reason="unpark")
    st_after = bus.step_get(conn, "s_fsm06", st1)
    assert st_after["status"] == "pending"
    assert not st_after["child_session"]


def test_fsm08_09_reopen_clears_user_stopped_and_cancel_refuses_verified_closed() -> None:
    conn = _mem_conn()
    bus.scope_open(conn, root_swarm_id="s_fsm08", owner_session="owner1", loop_spec={"user_stopped": True, "suspended": True})
    bus.scope_close(conn, "s_fsm08", "owner1", force=True)
    reopen = bus.scope_reopen(conn, "s_fsm08", reopened_by="owner1", reason="resume")
    assert reopen["reopened"] is True
    lp = json.loads(bus.scope_get(conn, "s_fsm08")["loop_spec_json"])
    assert lp.get("user_stopped") is False
    assert lp.get("suspended") is False

    bus.scope_open(conn, root_swarm_id="s_fsm09", owner_session="owner1")
    bus.scope_close(conn, "s_fsm09", "owner1", summary="verified ok")
    late_cancel = bus.scope_cancel(conn, "s_fsm09", reason="accidental cancel")
    assert late_cancel["ok"] is False
    assert late_cancel.get("error_code") == "already_closed"
    assert bus.scope_get(conn, "s_fsm09")["closed_by"] == "owner1"


def test_fsm11_12_13_14_16_17_terminal_and_review_and_reparent_guards() -> None:
    conn = _mem_conn()
    bus.scope_open(conn, root_swarm_id="s_t", owner_session="owner1")
    bus.roster_upsert(conn, "s_t", "revA", role_name="revA", role_profile="verifier", state="active")
    bus.roster_upsert(conn, "s_t", "revB", role_name="revB", role_profile="verifier", state="active")
    rv = bus.review_open(conn, "s_t", artifact_ref="art:1", author_session="owner1", reviewers=["revA", "revB"], quorum={"approve": 2, "of": 2})
    bus.roster_retire(conn, "s_t", "revA", summary="crashed")
    assert bus.review_status(conn, "s_t", rv["review_id"])["state"] == "escalated"

    st_done = bus.step_create(conn, "s_t", "done-step", role_profile="coder")
    bus.step_mark_done(conn, "s_t", st_done, "done")
    assert bus.step_cancel(conn, "s_t", st_done, reason="late")["ok"] is False
    assert bus.step_get(conn, "s_t", st_done)["status"] == "done"

    st_hum = bus.step_create(conn, "s_t", "hum", role_profile="coder")
    conn.execute(
        "UPDATE steps SET status='blocked', child_session='revB', escalation_json=? WHERE scope_id='s_t' AND step_id=?",
        (json.dumps({"state": "open", "audience": "human", "question": "Approve?"}), st_hum),
    )
    conn.commit()
    assert bus.step_reactivate_blocked_for_member(conn, "s_t", "revB") == 0
    assert bus.step_get(conn, "s_t", st_hum)["status"] == "blocked"

    # step_reparent refuses retired target
    st_rp = bus.step_create(conn, "s_t", "rp", role_profile="coder")
    assert bus.step_reparent(conn, "s_t", st_rp, child_session="revA")["ok"] is False

    # user_stop close preserves closed_by and cancelled=True
    bus.scope_open(conn, root_swarm_id="s_us", owner_session="owner1")
    st_us = bus.step_create(conn, "s_us", "lane", role_profile="coder")
    bus.roster_upsert(conn, "s_us", "m1", role_name="m1", role_profile="coder", state="active")
    bus.scope_cancel(conn, "s_us", reason="stopped")
    assert bus.scope_mark_closing(conn, "s_us").get("cancelled") is True
    assert bus.scope_close(conn, "s_us", "owner1").get("cancelled") is True
    assert bus.claim_upsert(conn, "s_us", "a.py", "m1")["ok"] is False
    assert bus.roster_revive(conn, "s_us", "m1")["ok"] is False
    assert bus.step_submit(conn, "s_us", st_us, "m1", status="done")["ok"] is False
    assert bus.claim_wait_register(conn, "s_us", "m1", ["a.py"], holder_session="other")["ok"] is False


def test_fsm21_boot_reconcile_closed_scope_and_fsm22_claim_wait_cycle() -> None:
    conn = _mem_conn()
    bus.scope_open(conn, root_swarm_id="s_boot", owner_session="owner1")
    bus.roster_upsert(conn, "s_boot", "old_act", role_name="old_act", role_profile="coder", state="active")
    conn.execute("UPDATE scopes SET state='closed', closed_ts=1.0, closed_by='owner1' WHERE scope_id='s_boot'")
    conn.execute("UPDATE roster SET boot_epoch_id='old-epoch', last_seen_ts=1.0 WHERE scope_id='s_boot' AND child_session='old_act'")
    conn.commit()
    bus.reconcile_stale_active_on_boot(conn, boot_ts=time.time() + 100)
    m = bus.member_row(conn, "s_boot", "old_act")
    assert m["state"] == "dormant"
    assert int(m["orphaned"] or 0) == 0

    bus.scope_open(conn, root_swarm_id="s_cyc", owner_session="owner1")
    r1 = bus.claim_wait_register(conn, "s_cyc", "A", ["y"], holder_session="B")
    assert r1["ok"] is True
    r2 = bus.claim_wait_register(conn, "s_cyc", "B", ["x"], holder_session="A")
    assert r2["ok"] is False
    assert r2.get("error_code") == "claim_wait_cycle"


def test_crash01_os02_claim_transfer_and_path_normalization() -> None:
    # store_schema.normalize_claim_item preserves case and uses POSIX slashes + NFC
    assert store_schema.normalize_claim_item("src/App.js") == "src/App.js"
    assert store_schema.normalize_claim_item("src\\App.js") == "src/App.js"
    nfd = unicodedata.normalize("NFD", "docs/café.md")
    assert store_schema.normalize_claim_item(nfd) == unicodedata.normalize("NFC", "docs/café.md")

    conn = _mem_conn()
    bus.scope_open(conn, root_swarm_id="s_cl", owner_session="owner1")
    assert bus.claim_upsert(conn, "s_cl", "src/App.js", "sessA")["ok"] is True
    tr = bus.claim_transfer(conn, "s_cl", "sessA", "sessB", ["src/app.js"])
    assert tr["ok"] is True
    rows = conn.execute("SELECT item, holder_session FROM claims WHERE scope_id='s_cl'").fetchall()
    assert len(rows) == 1
    assert rows[0]["holder_session"] == "sessB"


def test_crash02_idle_snapshot_and_begin_immediate_rollback_dirty_writes(tmp_path: Path) -> None:
    db = tmp_path / "dirty.db"
    c1 = bus.connect(db, pooled=True)
    c1.execute("INSERT INTO scopes(scope_id, root_swarm_id, owner_session, state, created_ts) VALUES('dirty1','dirty1','o','open',1.0)")
    assert c1.in_transaction
    # Reusing pooled connection rolls back dirty write instead of committing it!
    bus.connect(db, pooled=True)
    ro = bus.connect(db, read_only=True, pooled=False)
    try:
        assert ro.execute("SELECT 1 FROM scopes WHERE scope_id='dirty1'").fetchone() is None
    finally:
        ro.close()

    c2 = bus.connect(db, pooled=False)
    try:
        c2.execute("INSERT INTO scopes(scope_id, root_swarm_id, owner_session, state, created_ts) VALUES('dirty2','dirty2','o','open',1.0)")
        store_schema._begin_immediate(c2)
        c2.rollback()
    finally:
        c2.close()
    ro2 = bus.connect(db, read_only=True, pooled=False)
    try:
        assert ro2.execute("SELECT 1 FROM scopes WHERE scope_id='dirty2'").fetchone() is None
    finally:
        ro2.close()


def test_crash03_04_08_leak03_blobs_audit_and_retention(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # CRASH-13: _to_json preserves plain prose strings (vision_anchor) while rejecting malformed JSON objects/arrays
    assert bus._to_json("Parent Goal", "{}") == "Parent Goal"
    assert bus._to_json("{not json", "{}") == "{}"
    assert bus._to_json("[bad", "[]") == "[]"

    # CRASH-04: 0-byte corrupt CAS blob is healed on re-store
    db = tmp_path / "bus.db"
    payload = b"hello crash recovery world"
    rec1 = blobs.blob_store_bytes(payload, "s_blob", db_path=db)
    blob_path = Path(rec1["path"])
    assert blob_path.read_bytes() == payload
    blob_path.write_bytes(b"")
    blobs.blob_store_bytes(payload, "s_blob", db_path=db)
    assert blob_path.read_bytes() == payload
    assert hashlib.sha256(blob_path.read_bytes()).hexdigest() == rec1["sha256"]

    # CRASH-03: _vacuum_db skips when a live pooled handle exists on this thread
    live_conn = bus.connect(db, pooled=True)
    assert blobs._vacuum_db(db) is False
    assert live_conn.execute("SELECT 1").fetchone()[0] == 1

    # CRASH-08: rotate_receipt never overwrites same-second archived receipts
    rfile = tmp_path / "audit_receipts.jsonl"
    monkeypatch.setattr(audit_anchor.time, "time", lambda: 1700000000.0)
    rfile.write_text('{"seq":1}\n', encoding="utf-8")
    t1 = audit_anchor.rotate_receipt(rfile, 1)
    rfile.write_text('{"seq":2}\n', encoding="utf-8")
    t2 = audit_anchor.rotate_receipt(rfile, 1)
    assert t1 is not None and t2 is not None and t1 != t2
    assert json.loads(t1.read_text(encoding="utf-8"))["seq"] == 1
    assert json.loads(t2.read_text(encoding="utf-8"))["seq"] == 2

    # LEAK-03: retention_pass prunes >400 closed+cancelled scopes without SQL variable overflow
    old_ts = time.time() - 365 * 86400
    for i in range(420):
        sid = f"old_{i}"
        st = "cancelled" if i % 2 == 0 else "closed"
        live_conn.execute(
            "INSERT INTO scopes(scope_id, root_swarm_id, owner_session, state, created_ts, closed_ts) VALUES(?,?,?,?,?,?)",
            (sid, sid, "o", st, old_ts, old_ts),
        )
        live_conn.execute(
            "INSERT INTO events(scope_id, ts, event_type, payload_json) VALUES(?,?,?,?)",
            (sid, old_ts, "test", "{}"),
        )
    live_conn.commit()
    ret = blobs.retention_pass(live_conn, bus_root=tmp_path, force=True, max_budget_ms=5000.0)
    assert ret["events_pruned"] >= 420


def test_git01_workstream_land_refuses_cancelled_branch_and_dirty_overlap(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")

    # Create cancelled branch
    _git(repo, "checkout", "-b", "swarm/s_ws/cancelled-lane")
    (repo / "a.txt").write_text("cancelled change\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "cancelled")
    _git(repo, "checkout", "main")

    conn = _mem_conn()
    bus.scope_open(conn, root_swarm_id="s_ws", owner_session="owner1", loop_spec={"project_root": str(repo)})
    ws = workstreams.workstream_create(conn, "s_ws", "ws1", title="WS1")
    st_id = bus.step_create(conn, "s_ws", "cancelled-step", work_packet={"workstream": ws["slug"], "cancelled": True})
    conn.execute("UPDATE steps SET status='skipped' WHERE scope_id='s_ws' AND step_id=?", (st_id,))
    conn.execute(
        "INSERT INTO merge_queue(scope_id, step_id, lane_name, branch_name, state, created_ts, updated_ts)"
        " VALUES('s_ws', ?, 'c', 'swarm/s_ws/cancelled-lane', 'cancelled', 1.0, 1.0)",
        (st_id,),
    )
    conn.commit()

    res = workstreams.workstream_land(
        conn, "s_ws", ws["slug"], project_root=str(repo), branch="swarm/s_ws/cancelled-lane"
    )
    assert res["ok"] is False or len(res.get("conflicts") or []) > 0
    assert (repo / "a.txt").read_text(encoding="utf-8") == "base\n"


def test_crash09_playbooks_pragmas_and_crash11_ref_fsck(tmp_path: Path) -> None:
    pb = tmp_path / "playbooks.db"
    c = playbooks.connect(pb)
    try:
        assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert c.execute("PRAGMA busy_timeout").fetchone()[0] == 15000
        assert c.execute("PRAGMA journal_size_limit").fetchone()[0] == 33554432
    finally:
        c.close()

    proj = tmp_path / "proj"
    (proj / "docs").mkdir(parents=True)
    (proj / "docs" / "c#notes.md").write_text("ok", encoding="utf-8")
    (proj / "docs" / "100%-ready.md").write_text("ok", encoding="utf-8")
    assert ref_fsck.check_reference("docs/c#notes.md", proj)["status"] == "alive"
    assert ref_fsck.check_reference("docs/100%-ready.md", proj)["status"] == "alive"
