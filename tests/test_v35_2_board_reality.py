"""v0.35.2 Lane F1 reality tests: end-to-end board projection, waiting_reason, receipts, verdicts, replay."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import board_state
import bus
from _board import artifacts_board, graph_timeline, projection
from _bus import replay


def _open_room(tmp_path: Path, *, scope_id: str = "sw-f1", owner: str = "owner-1", project_root: str = "") -> tuple[object, str]:
    db_path = tmp_path / "swarm_bus.db"
    conn = bus.connect(db_path)
    ls = {"project_root": project_root} if project_root else {}
    bus.scope_open(conn, root_swarm_id=scope_id, scope_id=scope_id, owner_session=owner, loop_spec=ls, vision_anchor={"goal": "Verify F1 reality fixes"})
    return conn, scope_id


def test_completion_receipt_hydrated_on_state_and_review_receipt(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    conn, sid = _open_room(tmp_path, project_root=str(proj))
    receipt_obj = {
        "scope_id": sid,
        "verified": True,
        "summary": "Shipped clean API service",
        "run_cmd": "pytest -q",
        "deliverables_count": 3,
        "proof_count": 2,
        "total_tokens": 12345,
        "proof_artifacts": [
            {"id": 10, "name": "after.png", "kind": "image"},
            {"id": 11, "name": "qa-log.txt", "kind": "proof_log"},
        ],
        "git_landed_sha": "abc123def456",
        "cost": {"cost_usd": 0.12, "tokens": 12345, "calls": 9},
    }
    conn.execute(
        "INSERT INTO artifacts(scope_id, step_id, attempt, name, type, body, meta_json, producer_session, created_ts) "
        "VALUES(?, 0, 1, 'completion-receipt.json', 'report', ?, ?, 'owner-1', ?)",
        (sid, json.dumps(receipt_obj), json.dumps({"verified": True}), time.time()),
    )
    conn.commit()
    try:
        payload = board_state.state_payload(conn, sid, viewer="owner-1")
        cr = payload["completion_receipt"]
        assert isinstance(cr, dict)
        assert cr["verified"] is True
        assert cr["summary"] == "Shipped clean API service"
        assert cr["run_cmd"] == "pytest -q"
        assert cr["deliverables_count"] == 3
        assert cr["proof_count"] == 2
        assert cr["total_tokens"] == 12345
        assert len(cr["proof_artifacts"]) == 2
        assert cr["git_landed_sha"] == "abc123def456"
        assert payload["review_receipt"] == cr
        assert payload["active_scope"]["completion_receipt"] == cr
    finally:
        conn.close()


def test_waiting_reason_codes_fire_in_live_state_payload(tmp_path: Path) -> None:
    conn, sid = _open_room(tmp_path)
    try:
        now = time.time()
        # 1. awaiting_verdict_on_step when a step is waiting and no human escalation/paused pod
        st_id = bus.step_create(conn, sid, "api", role_profile="coder", kind="code")
        conn.execute("UPDATE steps SET status='waiting', started_ts=? WHERE step_id=?", (now - 10, st_id))
        conn.commit()
        p_verdict = board_state.state_payload(conn, sid, viewer="owner-1")
        wr = p_verdict["status"]["waiting_reason"]
        assert wr is not None
        assert wr["code"] == "awaiting_verdict_on_step"
        assert st_id in wr["detail"]["step_ids"]

        # 2. pod_paused takes precedence over awaiting_verdict_on_step
        conn.execute("UPDATE scopes SET paused_pods_json=? WHERE scope_id=?", (json.dumps(["core"]), sid))
        conn.commit()
        p_pod = board_state.state_payload(conn, sid, viewer="owner-1")
        assert p_pod["status"]["waiting_reason"]["code"] == "pod_paused"

        # 3. awaiting_human_decision takes precedence over pod_paused
        bus.post_msg(conn, sid, "owner-1", "primary", "need_decision", "Need approval to proceed", audience="human")
        conn.commit()
        p_human = board_state.state_payload(conn, sid, viewer="owner-1")
        assert p_human["status"]["waiting_reason"]["code"] == "awaiting_human_decision"
        assert p_human["awaiting"]["needs_you"] is True
    finally:
        conn.close()


def test_projection_auto_indexes_workspace_deliverables_and_emits_outbox_count(tmp_path: Path, monkeypatch) -> None:
    proj = tmp_path / "project"
    proj.mkdir()
    app_js = proj / "app.js"
    app_bytes = b"export const ok = true;\n"
    app_js.write_bytes(app_bytes)
    bus_home = tmp_path / "hermes_home"
    monkeypatch.setenv("HERMES_HOME", str(bus_home))
    conn, sid = _open_room(tmp_path, project_root=str(proj))
    try:
        # Scratch proof dir inside state_root/scratch/<sid>
        sc_dir = bus_home / "plugin-data" / "hermes-swarm" / "state" / "scratch" / sid
        sc_dir.mkdir(parents=True, exist_ok=True)
        shot = sc_dir / "render-after.png"
        shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x02" * 24)

        bus.claim_acquire(conn, sid, "app.js", "owner-1", ttl=120)
        conn.execute(
            "INSERT INTO pending_external_actions(scope_id, epoch_num, actor_session, tool_name, args_json, args_sha256, tier, reason, status, created_ts) "
            "VALUES(?, 1, 'w1', 'terminal', '{}', 'deadbeef', 3, 'demo', 'pending', ?)",
            (sid, time.time()),
        )
        conn.commit()

        payload = board_state.state_payload(conn, sid, viewer="owner-1")
        deliv_names = {it["name"] for it in payload["files"]["deliverables"]}
        proof_names = {it["name"] for it in payload["files"]["proof_gallery"]}
        assert "app.js" in deliv_names
        assert "render-after.png" in proof_names
        app_item = next(it for it in payload["files"]["deliverables"] if it["name"] == "app.js")
        assert app_item["sha256"] == hashlib.sha256(app_bytes).hexdigest()
        assert payload["outbox_pending_count"] == 1
        assert "outbox" in payload["slice_revs"]
    finally:
        conn.close()


def test_deduped_artifacts_keep_msg_links_exact_verdicts_and_distinct_steps(tmp_path: Path) -> None:
    conn, sid = _open_room(tmp_path)
    try:
        now = time.time()
        m1 = int(bus.post_msg(conn, sid, "w1", "worker", "info", "first msg")["id"])
        m2 = int(bus.post_msg(conn, sid, "w1", "worker", "info", "second msg")["id"])
        # Same sha + stem attached to two distinct messages
        conn.execute(
            "INSERT INTO artifacts(scope_id, step_id, attempt, name, type, body, meta_json, sha256, message_id, producer_session, created_ts) "
            "VALUES(?, 1, 1, 'report.md', 'file', 'same', '{}', 'aaa111', ?, 'w1', ?)",
            (sid, m1, now),
        )
        conn.execute(
            "INSERT INTO artifacts(scope_id, step_id, attempt, version, name, type, body, meta_json, sha256, message_id, producer_session, created_ts) "
            "VALUES(?, 1, 1, 2, 'report.md', 'file', 'same', '{}', 'aaa111', ?, 'w1', ?)",
            (sid, m2, now + 1),
        )
        # EL-12: FAIL meta with body starting with "PASS ..." must stay failed
        conn.execute(
            "INSERT INTO artifacts(scope_id, step_id, attempt, name, type, body, meta_json, producer_session, created_ts) "
            "VALUES(?, 2, 1, 'verdict', 'verdict', 'PASS 1 of 3 checks; 2 failed', ?, 'j1', ?)",
            (sid, json.dumps({"verdict": "FAIL"}), now + 2),
        )
        # Same-name verdict on a different step must NOT collapse
        conn.execute(
            "INSERT INTO artifacts(scope_id, step_id, attempt, name, type, body, meta_json, producer_session, created_ts) "
            "VALUES(?, 3, 1, 'verdict', 'verdict', 'all checks green', ?, 'j1', ?)",
            (sid, json.dumps({"verdict": "PASS"}), now + 3),
        )
        conn.commit()

        payload = board_state.state_payload(conn, sid, viewer="owner-1")
        msg_by_id = {int(m["db_id"]): m for m in payload["messages"]}
        assert len(msg_by_id[m1]["attachments"]) >= 1
        assert len(msg_by_id[m2]["attachments"]) >= 1

        verdicts = {int(v["step_id"]): v for v in payload["verdicts"]}
        assert set(verdicts.keys()) == {2, 3}
        assert verdicts[2]["status"] == "failed"
        assert verdicts[3]["status"] == "passed"
    finally:
        conn.close()


def test_graph_timeline_verdict_enum_and_playbooks_resolver(monkeypatch) -> None:
    res = graph_timeline._build_graph_timeline_slice(
        now=100.0,
        closed=False,
        root_closed=False,
        scope_cancelled=False,
        root_cancelled=False,
        root_owner="owner-1",
        root_label="primary",
        root_scope={"scope_id": "sw-1", "root_swarm_id": "sw-1", "state": "open", "created_ts": 1.0},
        active_row={"scope_id": "sw-1", "state": "open"},
        coord_member=None,
        workstreams=[],
        members=[],
        steps=[],
        overview_tasks=[],
        summary_progress={"done": 0, "total": 0},
        cancelled_cnt=0,
        needs_you=False,
        last_msg_by_sender={},
        session_tele={},
        tip_to_canonical={},
        step_names_by_id={},
        timeline_messages=[
            {"seq": 1, "ts": 10.0, "sender_session": "j1", "sender_label": "judge", "kind": "verdict", "verdict": "FAIL", "body": "PASS 1 of 2 then broke"},
            {"seq": 2, "ts": 20.0, "sender_session": "j1", "sender_label": "judge", "kind": "verdict", "body": "VERDICT: PASS"},
            {"seq": 3, "ts": 30.0, "sender_session": "j1", "sender_label": "judge", "kind": "verdict", "body": "PASS 1 failed horribly"},
        ],
        resolve_label=lambda s: s,
    )
    evs = {e["seq"]: e["kind"] for e in res["graph_payload"]["timeline"]["events"]}
    assert evs[1] == "verdict_fail"
    assert evs[2] == "verdict_pass"
    assert evs[3] == "verdict_fail"


def test_domain_pack_selected_and_watermarked_and_paused_member_and_cancelled_needs_you(tmp_path: Path) -> None:
    conn, sid = _open_room(tmp_path)
    try:
        conn.execute("UPDATE scopes SET domain_pack='science.lit' WHERE scope_id=?", (sid,))
        conn.commit()
        bus.roster_upsert(conn, sid, "w-paused", role_name="writer", role_profile="coder", state="active")
        conn.execute("UPDATE roster SET state='paused' WHERE scope_id=? AND child_session='w-paused'", (sid,))
        conn.commit()
        payload = board_state.state_payload(conn, sid, viewer="owner-1")
        assert payload["active_scope"]["domain_pack"] == "science.lit"
        assert payload["domain_pack"]["id"] == "science.lit"
        paused_mem = next(m for m in payload["members"] if m["session"] == "w-paused")
        assert paused_mem["display_state"] == "paused"

        # Update domain_pack -> cache must invalidate via scopes watermark
        conn.execute("UPDATE scopes SET domain_pack='legal.compliance' WHERE scope_id=?", (sid,))
        conn.commit()
        payload2 = board_state.state_payload(conn, sid, viewer="owner-1")
        assert payload2["active_scope"]["domain_pack"] == "legal.compliance"
        assert payload2["domain_pack"]["id"] == "legal.compliance"

        # Cancelled scope with closed_ts IS NULL must still report needs_you=False
        bus.post_msg(conn, sid, "owner-1", "primary", "need_decision", "Need input", audience="human")
        conn.execute("UPDATE scopes SET state='cancelled', closed_ts=NULL WHERE scope_id=?", (sid,))
        conn.commit()
        payload3 = board_state.state_payload(conn, sid, viewer="owner-1")
        assert payload3["awaiting"]["needs_you"] is False
    finally:
        conn.close()


def test_replay_state_at_seq_emits_members(tmp_path: Path) -> None:
    conn, sid = _open_room(tmp_path)
    try:
        t0 = time.time()
        conn.execute(
            "INSERT INTO roster(scope_id, child_session, role_name, role_profile, state, started_ts, last_seen_ts, stopped_ts) "
            "VALUES(?, 'm-early', 'early', 'coder', 'retired', ?, ?, ?)",
            (sid, t0, t0 + 10, t0 + 20),
        )
        conn.execute(
            "INSERT INTO roster(scope_id, child_session, role_name, role_profile, state, started_ts, last_seen_ts) "
            "VALUES(?, 'm-late', 'late', 'verifier', 'active', ?, ?)",
            (sid, t0 + 50, t0 + 55),
        )
        conn.commit()
        m1 = int(bus.post_msg(conn, sid, "m-early", "early", "info", "early update")["id"])
        conn.execute("UPDATE messages SET ts=? WHERE id=?", (t0 + 5, m1))
        m2 = int(bus.post_msg(conn, sid, "m-late", "late", "info", "late update")["id"])
        conn.execute("UPDATE messages SET ts=? WHERE id=?", (t0 + 55, m2))
        conn.commit()

        rep1 = replay.replay_state_at_seq(conn, sid, 1)
        assert rep1["ok"] is True
        m_early = [m for m in rep1["members"] if m["child_session"] == "m-early"]
        m_late = [m for m in rep1["members"] if m["child_session"] == "m-late"]
        assert len(m_early) == 1
        assert m_early[0]["state"] == "active"
        assert m_early[0]["stopped_ts"] is None
        assert m_late == []

        rep2 = replay.replay_state_at_seq(conn, sid, 2)
        assert {m["child_session"] for m in rep2["members"]} == {"m-early", "m-late"}
    finally:
        conn.close()
