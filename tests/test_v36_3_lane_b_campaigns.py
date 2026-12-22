"""v0.36.3 Lane B — verifier label, clean deliverables, campaign rollover/breakers & dormant retire."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from _kit import load

bus = load("bus")
outer_loop = load("_runner.outer_loop")


def _make_conn(tmp_path: Path, name: str = "lane_b.db") -> tuple[str, sqlite3.Connection]:
    db_path = str(tmp_path / name)
    conn = bus.connect(db_path)
    return db_path, conn


def _open_scope(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    owner: str = "owner-1",
    tier: str = "B",
    goal: str = "Ship multi-epoch work",
    loop_spec: dict | None = None,
    max_members: int = 0,
) -> dict:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        tier=tier,
        vision_anchor=goal,
        scope_id=scope_id,
        loop_spec=loop_spec or {},
        max_members=max_members,
    )
    sc = bus.scope_get(conn, scope_id)
    assert sc is not None
    return sc


def _record_verdict(
    conn: sqlite3.Connection,
    scope_id: str,
    builder_step_id: int,
    judge_session: str,
    verdict: str,
    *,
    attempt: int = 1,
    body: str = "verified",
    verdict_data: dict | None = None,
) -> dict:
    meta = {"verdict": verdict}
    if verdict_data:
        meta["verdict_data"] = dict(verdict_data)
    return bus.artifact_add(
        conn,
        scope_id,
        judge_session,
        f"verdict-{builder_step_id}-a{attempt}",
        "verdict",
        body,
        step_id=builder_step_id,
        attempt=attempt,
        meta=meta,
    )


def _epoch_rows(conn: sqlite3.Connection, cid: str) -> dict[int, dict]:
    rows = conn.execute(
        "SELECT * FROM epochs WHERE campaign_id = ? ORDER BY epoch_num ASC",
        (cid,),
    ).fetchall()
    out: dict[int, dict] = {}
    for r in rows:
        d = dict(r)
        d["files_changed"] = json.loads(d.get("files_changed_json") or "[]")
        d["lessons"] = json.loads(d.get("lessons_json") or "[]")
        out[int(d["epoch_num"])] = d
    return out


def _set_scope_budget_cost(conn: sqlite3.Connection, scope_id: str, cost_usd: float) -> None:
    sc = bus.scope_get(conn, scope_id)
    assert sc is not None
    bud = json.loads(sc.get("budget_json") or "{}")
    if not isinstance(bud, dict):
        bud = {}
    usage = bud.get("usage") if isinstance(bud.get("usage"), dict) else {}
    usage["cost_usd"] = float(cost_usd)
    usage["cost_status"] = "priced"
    bud["usage"] = usage
    conn.execute(
        "UPDATE scopes SET budget_json = ? WHERE scope_id = ?",
        (json.dumps(bud), scope_id),
    )
    conn.commit()


# ── Item 1: Verifier step label ────────────────────────────────────────────


def test_b1_verifier_step_label_uses_real_verifier_id_not_builder_verdict_art(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "b1_label.db")
    try:
        sc = _open_scope(conn, "sw-b1", owner="owner-b1", tier="B", loop_spec={"project_root": str(tmp_path)})
        b1 = bus.step_create(conn, "sw-b1", name="build-1", role_profile="coder")
        b2 = bus.step_create(conn, "sw-b1", name="build-2", role_profile="coder")
        b3 = bus.step_create(conn, "sw-b1", name="build-3", role_profile="coder")
        b4 = bus.step_create(conn, "sw-b1", name="build-4", role_profile="coder")
        v5 = bus.step_create(conn, "sw-b1", name="verify-all", role_profile="verifier")
        for sid, cs in ((b1, "cs-1"), (b2, "cs-2"), (b3, "cs-3"), (b4, "cs-4"), (v5, "cs-v5")):
            conn.execute(
                "UPDATE steps SET status='done', child_session=? WHERE scope_id='sw-b1' AND step_id=?",
                (cs, sid),
            )
        conn.execute(
            "UPDATE steps SET work_packet_json=? WHERE scope_id='sw-b1' AND step_id=?",
            (json.dumps({"verify_of_step": b4, "verify_all_builders": [b1, b2, b3, b4]}), v5),
        )
        conn.commit()

        # Real DB shape: verdict artifact step_id is the verified BUILDER step (#4), NOT verifier (#5).
        verdict_art = _record_verdict(conn, "sw-b1", b4, "cs-v5", "PASS", body="All good.")
        assert int(verdict_art["step_id"]) == b4

        captured: dict = {}

        def _fake_notify(*args, **kwargs):
            captured["msg"] = str(args[4])
            return {"ok": True, "woke": True}

        with patch.object(outer_loop, "_baton_integrate_scope_worktrees", return_value={"ok": True}):
            with patch.object(outer_loop, "notify_owner_or_wake", side_effect=_fake_notify):
                with patch.object(outer_loop, "_sync_wait_active", return_value=False):
                    res = outer_loop._baton_verified_close(
                        None,
                        conn,
                        sc,
                        verified_step_id=b4,
                        verdict_text="All good.",
                        verdict_art=verdict_art,
                        verifier_step_id=v5,
                    )
        assert res is not None and res["closed"] is True
        assert int(res["verifier_step_id"]) == v5
        assert f"(verifier step #{v5})" in captured["msg"]
        assert f"(verifier step #{b4})" not in captured["msg"]
    finally:
        bus.close_pooled(db_path)


def test_b1_verifier_step_label_fallback_scans_can_judge_never_verdict_art(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "b1_fallback.db")
    try:
        sc = _open_scope(conn, "sw-b1f", owner="owner-b1f", tier="B", loop_spec={"project_root": str(tmp_path)})
        b4 = bus.step_create(conn, "sw-b1f", name="build-4", role_profile="coder")
        v9 = bus.step_create(conn, "sw-b1f", name="critic-final", role_profile="critic")
        conn.execute("UPDATE steps SET status='done', child_session='cs-4' WHERE scope_id='sw-b1f' AND step_id=?", (b4,))
        conn.execute("UPDATE steps SET status='done', child_session='cs-9' WHERE scope_id='sw-b1f' AND step_id=?", (v9,))
        conn.commit()

        verdict_art = {"step_id": b4, "meta_json": json.dumps({"verdict": "PASS"})}
        captured: dict = {}

        with patch.object(outer_loop, "_baton_integrate_scope_worktrees", return_value={"ok": True}):
            with patch.object(
                outer_loop,
                "notify_owner_or_wake",
                side_effect=lambda *a, **kw: captured.setdefault("msg", str(a[4])) and {"ok": True, "woke": True},
            ):
                with patch.object(outer_loop, "_sync_wait_active", return_value=False):
                    # Omit verifier_step_id -> must scan can_judge step (v9), NEVER verdict_art["step_id"] (b4).
                    res = outer_loop._baton_verified_close(
                        None, conn, sc, verified_step_id=b4, verdict_text="Clean.", verdict_art=verdict_art
                    )
        assert res is not None and res["verifier_step_id"] == v9
        assert f"(verifier step #{v9})" in captured["msg"]
        assert f"(verifier step #{b4})" not in captured["msg"]
    finally:
        bus.close_pooled(db_path)


def test_b1_on_step_completed_passes_verifier_step_id(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "b1_hook.db")
    try:
        _open_scope(conn, "sw-b1h", owner="owner-b1h", tier="B", loop_spec={"project_root": str(tmp_path)})
        b4 = bus.step_create(conn, "sw-b1h", name="build-4", role_profile="coder")
        v7 = bus.step_create(conn, "sw-b1h", name="verify-4", role_profile="verifier")
        conn.execute("UPDATE steps SET status='done', child_session='cs-4', attempt=1 WHERE scope_id='sw-b1h' AND step_id=?", (b4,))
        conn.execute(
            "UPDATE steps SET status='done', child_session='cs-7', attempt=1, work_packet_json=? "
            "WHERE scope_id='sw-b1h' AND step_id=?",
            (json.dumps({"verify_of_step": b4, "verify_of_attempt": 1}), v7),
        )
        conn.commit()
        _record_verdict(conn, "sw-b1h", b4, "cs-7", "PASS", body="Looks great.")

        captured: dict = {}

        def _fake_close(*args, **kwargs):
            captured.update(kwargs)
            return {"ok": True, "action": "baton_verified_close", "closed": True}

        with patch.object(outer_loop, "_baton_verified_close", side_effect=_fake_close):
            res = outer_loop.on_step_completed(None, conn, "sw-b1h", v7)
        assert res["closed"] is True
        assert captured.get("verifier_step_id") == v7
    finally:
        bus.close_pooled(db_path)


# ── Item 2: Clean Deliverables + anchored paths ────────────────────────────


def test_b2_collect_close_deliverables_filters_internal_scratch_and_allowed_paths(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "b2_deliv.db")
    try:
        _open_scope(conn, "sw-b2", owner="owner-b2", tier="B", loop_spec={"project_root": str(tmp_path)})
        b1 = bus.step_create(conn, "sw-b2", name="writer", role_profile="documenter")
        pkt = {
            "allowed_paths": ["should/not/leak/", "docs/allowed_only.md"],
            "deliverables": ["docs/summary.md", "tmp/scratch/probe.py", "completion-receipt.json"],
            "files_changed": ["src/app.py", r"C:\work\scratch\debug.txt", "structured-output-1"],
        }
        conn.execute(
            "UPDATE steps SET status='done', child_session='cs-1', work_packet_json=? WHERE scope_id='sw-b2' AND step_id=?",
            (json.dumps(pkt), b1),
        )
        conn.commit()
        bus.artifact_add(conn, "sw-b2", "cs-1", "structured-output-1", "report", "{}", meta={"kind": "structured_output"})
        bus.artifact_add(conn, "sw-b2", "cs-1", "custom-json-blob", "report", "{}", meta={"kind": "structured_output"})
        bus.artifact_add(conn, "sw-b2", "cs-1", "completion-receipt.json", "report", "{}", meta={"kind": "completion_receipt"})
        bus.artifact_add(conn, "sw-b2", "cs-1", "scope_digest:sw-b2", "report", "digest")
        bus.artifact_add(conn, "sw-b2", "cs-1", "docs/final_report.md", "report", "# Final")

        steps = outer_loop._steps_in_scope(conn, "sw-b2")
        got = outer_loop._collect_close_deliverables(conn, "sw-b2", steps, {"changed_files": ["src/core.py"]})

        assert "src/core.py" in got
        assert "docs/summary.md" in got
        assert "src/app.py" in got
        assert "docs/final_report.md" in got
        # Must exclude raw allowed_paths, scratch, structured-output, receipt, and digest.
        assert "should/not/leak/" not in got
        assert "docs/allowed_only.md" not in got
        assert not any("scratch" in p.lower() for p in got)
        assert "structured-output-1" not in got
        assert "custom-json-blob" not in got
        assert "completion-receipt.json" not in got
        assert not any(p.startswith("scope_digest:") for p in got)
    finally:
        bus.close_pooled(db_path)


def test_b2_scope_closed_message_anchors_relative_deliverable_paths(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "b2_anchor.db")
    space_dir = tmp_path / "my-space"
    space_dir.mkdir()
    try:
        sc = _open_scope(
            conn,
            "sw-b2a",
            owner="owner-b2a",
            tier="B",
            loop_spec={"project_root": str(tmp_path), "space_path": str(space_dir)},
        )
        b1 = bus.step_create(conn, "sw-b2a", name="doc", role_profile="documenter")
        v2 = bus.step_create(conn, "sw-b2a", name="critic", role_profile="critic")
        conn.execute(
            "UPDATE steps SET status='done', child_session='cs-1', work_packet_json=? WHERE scope_id='sw-b2a' AND step_id=?",
            (json.dumps({"allowed_paths": ["drafts/"], "deliverables": ["out/brief.md", "./out/notes.txt"]}), b1),
        )
        conn.execute("UPDATE steps SET status='done', child_session='cs-v' WHERE scope_id='sw-b2a' AND step_id=?", (v2,))
        conn.commit()
        bus.artifact_add(conn, "sw-b2a", "cs-1", "structured-output-1", "report", "{}", meta={"kind": "structured_output"})

        captured: dict = {}
        with patch.object(outer_loop, "_baton_integrate_scope_worktrees", return_value={"ok": True}):
            with patch.object(
                outer_loop,
                "notify_owner_or_wake",
                side_effect=lambda *a, **kw: captured.setdefault("msg", str(a[4])) and {"ok": True, "woke": True},
            ):
                with patch.object(outer_loop, "_sync_wait_active", return_value=False):
                    res = outer_loop._baton_verified_close(
                        None, conn, sc, verified_step_id=b1, verdict_text="Approved.", verifier_step_id=v2
                    )
        assert res is not None and res["closed"] is True
        msg = captured["msg"]
        base_posix = str(space_dir).replace("\\", "/").rstrip("/")
        assert f"{base_posix}/out/brief.md" in msg
        assert f"{base_posix}/out/notes.txt" in msg
        assert "drafts/" not in msg
        assert "structured-output-1" not in msg
    finally:
        bus.close_pooled(db_path)


# ── Item 3, 4 & 5: Campaign rollover via baton, real telemetry, breakers, pause_reason, backlog ──


def test_b4_campaign_update_persists_pause_reason(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "b4_pause.db")
    try:
        _open_scope(conn, "sw-pr", owner="owner-pr", tier="B")
        camp = bus.campaign_open(conn, scope_id="sw-pr", owner_session="owner-pr", goal="Test pause", max_epochs=3)
        cid = str(camp["campaign_id"])
        assert camp.get("pause_reason") == ""

        upd = bus.campaign_update(conn, cid, state="paused", pause_reason="cost_cap")
        assert upd["ok"] is True
        assert upd["state"] == "paused"
        assert upd["pause_reason"] == "cost_cap"

        fetched = bus.campaign_get(conn, cid)
        assert fetched is not None
        assert fetched["pause_reason"] == "cost_cap"

        resumed = bus.campaign_update(conn, cid, state="active")
        assert resumed["state"] == "active"
        assert resumed["pause_reason"] == ""
    finally:
        bus.close_pooled(db_path)


def test_b3_b4_b5_baton_verified_close_advances_campaign_pops_backlog_and_tracks_telemetry(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "b345_rollover.db")
    try:
        sc = _open_scope(conn, "sw-camp", owner="owner-c", tier="B", loop_spec={"project_root": str(tmp_path)})
        camp = bus.campaign_open(
            conn,
            scope_id="sw-camp",
            owner_session="owner-c",
            goal="Autonomous 3-epoch delivery",
            mode="bounded",
            max_epochs=3,
            max_cost_usd=5.0,
        )
        cid = str(camp["campaign_id"])
        assert bus.epoch_start(conn, cid, scope_id="sw-camp")["epoch_num"] == 1

        # Seed backlog out of priority order (priority ASC popped first).
        bl_low = bus.backlog_add(conn, cid, "Polish docs", priority=30, description="Third pass")["item"]
        bl_top = bus.backlog_add(conn, cid, "Implement parser", priority=10, description="First slice", files_hint=["src/parser.py"])["item"]
        bl_mid = bus.backlog_add(conn, cid, "Add benchmarks", priority=20, description="Second slice")["item"]

        # Live coordinator seat to receive rollover wake + rotated capsule.
        bus.roster_upsert(conn, "sw-camp", "cs-coord", role_name="coordinator", role_profile="coordinator", state="waiting")
        # Settled waiting builder seat (should auto-retire to dormant!).
        bus.roster_upsert(conn, "sw-camp", "cs-b1", role_name="builder-1", role_profile="coder", state="waiting")
        # Warm judge seat (should stay waiting!).
        bus.roster_upsert(conn, "sw-camp", "cs-v1", role_name="verifier-1", role_profile="verifier", state="waiting")

        b1 = bus.step_create(conn, "sw-camp", name="init-build", role_profile="coder")
        v1 = bus.step_create(conn, "sw-camp", name="verify-e1", role_profile="verifier")
        conn.execute(
            "UPDATE steps SET status='done', child_session='cs-b1', ended_ts=?, work_packet_json=? "
            "WHERE scope_id='sw-camp' AND step_id=?",
            (time.time(), json.dumps({"files_changed": ["src/init.py"]}), b1),
        )
        conn.execute(
            "UPDATE steps SET status='done', child_session='cs-v1', ended_ts=?, work_packet_json=? "
            "WHERE scope_id='sw-camp' AND step_id=?",
            (time.time(), json.dumps({"verify_of_step": b1}), v1),
        )
        conn.commit()
        _record_verdict(
            conn,
            "sw-camp",
            b1,
            "cs-v1",
            "PASS",
            body="Epoch 1 solid.",
            verdict_data={"metric_value": 0.80},
        )
        _set_scope_budget_cost(conn, "sw-camp", 0.75)

        wakes: list[dict] = []

        def _capture_wake(*args, **kwargs):
            wakes.append({"target": args[3], "msg": str(args[4]), "audience": kwargs.get("audience")})
            return {"ok": True, "woke": True}

        with patch.object(
            outer_loop,
            "_baton_integrate_scope_worktrees",
            return_value={"ok": True, "changed_files": ["src/init.py"], "landed_sha": "abc1234"},
        ):
            with patch.object(outer_loop, "notify_owner_or_wake", side_effect=_capture_wake):
                res1 = outer_loop._baton_verified_close(
                    None, conn, sc, verified_step_id=b1, verdict_text="Epoch 1 solid.", verifier_step_id=v1
                )

        assert res1 is not None
        assert res1["action"] == "campaign_round_advanced"
        assert res1["closed"] is False
        assert bus.scope_get(conn, "sw-camp")["state"] == "open"
        assert bus.scope_get(conn, "sw-camp")["closed_ts"] is None

        # Telemetry persisted on Epoch 1!
        ep1 = _epoch_rows(conn, cid)[1]
        assert ep1["state"] == "passed"
        assert ep1["cost_usd"] == pytest.approx(0.75, abs=1e-4)
        assert ep1["files_changed"] == ["src/init.py"]
        assert ep1["metric_value"] == pytest.approx(0.80, abs=1e-4)
        assert ep1["end_sha"] == "abc1234"

        camp_after_e1 = bus.campaign_get(conn, cid)
        assert camp_after_e1["state"] == "active"
        assert int(camp_after_e1["current_epoch"]) == 2
        assert camp_after_e1["total_cost_usd"] == pytest.approx(0.75, abs=1e-4)

        # Backlog popped top priority item -> active on epoch 2; others remain pending.
        bl_by_id = {b["id"]: b for b in bus.backlog_list(conn, cid)}
        assert bl_by_id[bl_top["id"]]["status"] == "active"
        assert int(bl_by_id[bl_top["id"]]["epoch_num"]) == 2
        assert bl_by_id[bl_mid["id"]]["status"] == "pending"
        assert bl_by_id[bl_low["id"]]["status"] == "pending"

        # Rotated capsule reflects Epoch 2 and woke coordinator with explicit slice.
        assert "Epoch 2/3" in camp_after_e1["capsule_text"]
        assert any(
            w["target"] == "cs-coord" and "Implement parser" in w["msg"] and "Epoch 2/3" in w["msg"]
            for w in wakes
        )
        # Settled builder auto-retired to dormant; coordinator & warm judge stayed waiting.
        assert bus.member_row(conn, "sw-camp", "cs-b1")["state"] == "dormant"
        assert bus.member_row(conn, "sw-camp", "cs-coord")["state"] == "waiting"
        assert bus.member_row(conn, "sw-camp", "cs-v1")["state"] == "waiting"

        # Epoch 2: cumulative scope cost increases to 1.25 -> incremental delta must be 0.50 (total 1.25, NOT 2.00!).
        b2 = bus.step_create(conn, "sw-camp", name="parser", role_profile="coder")
        v2 = bus.step_create(conn, "sw-camp", name="verify-e2", role_profile="verifier")
        conn.execute(
            "UPDATE steps SET status='done', child_session='cs-b1', ended_ts=?, work_packet_json=? "
            "WHERE scope_id='sw-camp' AND step_id=?",
            (time.time(), json.dumps({"files_changed": ["src/parser.py"]}), b2),
        )
        conn.execute(
            "UPDATE steps SET status='done', child_session='cs-v1', ended_ts=?, work_packet_json=? "
            "WHERE scope_id='sw-camp' AND step_id=?",
            (time.time(), json.dumps({"verify_of_step": b2}), v2),
        )
        conn.commit()
        _record_verdict(
            conn, "sw-camp", b2, "cs-v1", "PASS", body="Parser done.", verdict_data={"metric_value": 0.90}
        )
        _set_scope_budget_cost(conn, "sw-camp", 1.25)

        with patch.object(
            outer_loop,
            "_baton_integrate_scope_worktrees",
            return_value={"ok": True, "changed_files": ["src/parser.py"], "landed_sha": "def5678"},
        ):
            with patch.object(outer_loop, "notify_owner_or_wake", side_effect=_capture_wake):
                res2 = outer_loop._baton_verified_close(
                    None, conn, sc, verified_step_id=b2, verdict_text="Parser done.", verifier_step_id=v2
                )
        assert res2 is not None and res2["action"] == "campaign_round_advanced"
        assert res2["closed"] is False
        ep2 = _epoch_rows(conn, cid)[2]
        assert ep2["cost_usd"] == pytest.approx(0.50, abs=1e-4)
        assert ep2["metric_delta"] == pytest.approx(0.10, abs=1e-4)
        assert bus.campaign_get(conn, cid)["total_cost_usd"] == pytest.approx(1.25, abs=1e-4)

        # Prior epoch's active backlog item is marked done; next item pops to active on epoch 3!
        bl_by_id2 = {b["id"]: b for b in bus.backlog_list(conn, cid)}
        assert bl_by_id2[bl_top["id"]]["status"] == "done"
        assert bl_by_id2[bl_mid["id"]]["status"] == "active"
        assert int(bl_by_id2[bl_mid["id"]]["epoch_num"]) == 3
        assert bl_by_id2[bl_low["id"]]["status"] == "pending"

        # Epoch 3 hits epoch_cap=3 -> campaign completes AND scope closes cleanly!
        b3 = bus.step_create(conn, "sw-camp", name="bench", role_profile="coder")
        v3 = bus.step_create(conn, "sw-camp", name="verify-e3", role_profile="verifier")
        conn.execute(
            "UPDATE steps SET status='done', child_session='cs-b1', ended_ts=?, work_packet_json=? "
            "WHERE scope_id='sw-camp' AND step_id=?",
            (time.time(), json.dumps({"files_changed": ["bench.py"]}), b3),
        )
        conn.execute(
            "UPDATE steps SET status='done', child_session='cs-v1', ended_ts=?, work_packet_json=? "
            "WHERE scope_id='sw-camp' AND step_id=?",
            (time.time(), json.dumps({"verify_of_step": b3}), v3),
        )
        conn.commit()
        _record_verdict(
            conn, "sw-camp", b3, "cs-v1", "PASS", body="Bench done.", verdict_data={"metric_value": 0.95}
        )
        _set_scope_budget_cost(conn, "sw-camp", 1.50)

        with patch.object(outer_loop, "_baton_integrate_scope_worktrees", return_value={"ok": True, "changed_files": ["bench.py"]}):
            with patch.object(outer_loop, "notify_owner_or_wake", side_effect=_capture_wake):
                with patch.object(outer_loop, "_sync_wait_active", return_value=False):
                    res3 = outer_loop._baton_verified_close(
                        None, conn, sc, verified_step_id=b3, verdict_text="Bench done.", verifier_step_id=v3
                    )
        assert res3 is not None
        assert res3["action"] == "baton_verified_close"
        assert res3["closed"] is True
        assert res3["campaign"]["state"] == "completed"
        assert "epoch_cap" in res3["campaign"]["breakers"]
        assert bus.scope_get(conn, "sw-camp")["state"] == "closed"
        assert bus.campaign_get(conn, cid)["state"] == "completed"
    finally:
        bus.close_pooled(db_path)


def test_b4_cost_cap_from_real_budget_usage_pauses_with_reason_and_keeps_scope_open(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "b4_costcap.db")
    try:
        sc = _open_scope(conn, "sw-cc", owner="owner-cc", tier="B", loop_spec={"project_root": str(tmp_path)})
        camp = bus.campaign_open(conn, scope_id="sw-cc", owner_session="owner-cc", goal="Budgeted", max_epochs=5, max_cost_usd=1.0)
        cid = str(camp["campaign_id"])
        bus.epoch_start(conn, cid, scope_id="sw-cc")

        b1 = bus.step_create(conn, "sw-cc", name="lane-1", role_profile="coder")
        v1 = bus.step_create(conn, "sw-cc", name="ver-1", role_profile="verifier")
        conn.execute("UPDATE steps SET status='done', child_session='cs-1', ended_ts=? WHERE scope_id='sw-cc' AND step_id=?", (time.time(), b1))
        conn.execute("UPDATE steps SET status='done', child_session='cs-v', ended_ts=? WHERE scope_id='sw-cc' AND step_id=?", (time.time(), v1))
        conn.commit()
        _record_verdict(conn, "sw-cc", b1, "cs-v", "PASS")
        _set_scope_budget_cost(conn, "sw-cc", 1.40)

        with patch.object(outer_loop, "_baton_integrate_scope_worktrees", return_value={"ok": True}):
            with patch.object(outer_loop, "notify_owner_or_wake", return_value={"ok": True}):
                res = outer_loop._baton_verified_close(None, conn, sc, verified_step_id=b1, verdict_text="ok", verifier_step_id=v1)

        assert res is not None
        assert res["action"] == "campaign_round_stopped"
        assert res["closed"] is False
        assert res["paused"] is True
        assert "cost_cap" in res["pause_reason"]
        camp_after = bus.campaign_get(conn, cid)
        assert camp_after["state"] == "paused"
        assert "cost_cap" in camp_after["pause_reason"]
        assert camp_after["total_cost_usd"] == pytest.approx(1.40, abs=1e-4)
        assert bus.scope_get(conn, "sw-cc")["state"] == "open"
    finally:
        bus.close_pooled(db_path)


def test_b4_oscillation_breaker_triggers_from_real_round_telemetry(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "b4_osc.db")
    try:
        sc = _open_scope(conn, "sw-osc", owner="owner-o", tier="A")
        camp = bus.campaign_open(conn, scope_id="sw-osc", owner_session="owner-o", goal="No ping-pong", max_epochs=10)
        cid = str(camp["campaign_id"])
        bus.epoch_start(conn, cid, scope_id="sw-osc")

        rounds = [
            (["src/a.py"], "ERR_A"),
            (["src/b.py"], "ERR_B"),
            (["src/a.py"], "ERR_A"),
        ]
        last_res = None
        for idx, (files, err_sig) in enumerate(rounds, start=1):
            sid = bus.step_create(conn, "sw-osc", name=f"r{idx}", role_profile="coder")
            conn.execute(
                "UPDATE steps SET status='done', child_session='cs-o', ended_ts=?, work_packet_json=? "
                "WHERE scope_id='sw-osc' AND step_id=?",
                (time.time() + idx, json.dumps({"files_changed": files, "error_signature": err_sig}), sid),
            )
            conn.commit()
            steps = outer_loop._steps_in_scope(conn, "sw-osc")
            last_res = outer_loop._campaign_round_complete(None, conn, sc, steps)
            assert last_res is not None
            if idx < 3:
                assert last_res["action"] == "campaign_round_advanced"

        assert last_res is not None
        assert last_res["action"] == "campaign_round_stopped"
        assert "oscillation" in last_res["breakers"]
        assert last_res["state"] == "paused"
        camp_after = bus.campaign_get(conn, cid)
        assert camp_after["state"] == "paused"
        assert "oscillation" in camp_after["pause_reason"]
    finally:
        bus.close_pooled(db_path)


def test_b4_diminishing_returns_breaker_triggers_from_real_metric_value(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "b4_dim.db")
    try:
        sc = _open_scope(conn, "sw-dim", owner="owner-d", tier="A")
        camp = bus.campaign_open(conn, scope_id="sw-dim", owner_session="owner-d", goal="Optimize score", mode="metric", max_epochs=10)
        cid = str(camp["campaign_id"])
        bus.epoch_start(conn, cid, scope_id="sw-dim")

        # 4 epochs -> 3 consecutive deltas all < 0.005 epsilon.
        metrics = [0.900, 0.901, 0.902, 0.902]
        last_res = None
        for idx, mv in enumerate(metrics, start=1):
            sid = bus.step_create(conn, "sw-dim", name=f"m{idx}", role_profile="coder")
            conn.execute(
                "UPDATE steps SET status='done', child_session='cs-d', ended_ts=?, work_packet_json=? "
                "WHERE scope_id='sw-dim' AND step_id=?",
                (time.time() + idx, json.dumps({"metric_value": mv}), sid),
            )
            conn.commit()
            steps = outer_loop._steps_in_scope(conn, "sw-dim")
            last_res = outer_loop._campaign_round_complete(None, conn, sc, steps)
            assert last_res is not None
            if idx < 4:
                assert last_res["action"] == "campaign_round_advanced"

        assert last_res is not None
        assert last_res["action"] == "campaign_round_stopped"
        assert "diminishing_returns" in last_res["breakers"]
        assert last_res["state"] == "converged"
        assert bus.campaign_get(conn, cid)["state"] == "converged"
    finally:
        bus.close_pooled(db_path)


# ── Item 6: Unconditional dormant retirement & revival ─────────────────────


def test_b6_auto_retire_dormant_preserves_coord_warm_judge_and_unresolved_messages(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "b6_dormant.db")
    try:
        _open_scope(conn, "sw-dm", owner="owner-dm", max_members=10)
        now = time.time()

        def _seat(cs: str, name: str, role: str, step_status: str = "done", pw: int = 0, last_seen: float = 0.0) -> int:
            bus.roster_upsert(conn, "sw-dm", cs, role_name=name, role_profile=role, state="waiting")
            conn.execute(
                "UPDATE roster SET pending_wake=?, last_seen_ts=? WHERE scope_id='sw-dm' AND child_session=?",
                (pw, last_seen or now, cs),
            )
            conn.commit()
            sid = bus.step_create(conn, "sw-dm", name=name, role_profile=role)
            conn.execute(
                "UPDATE steps SET status=?, child_session=? WHERE scope_id='sw-dm' AND step_id=?",
                (step_status, cs, sid),
            )
            conn.commit()
            return sid

        # Should become dormant:
        _seat("cs-settled", "lane-1", "coder", last_seen=now - 50)
        bus.claim_acquire(conn, "sw-dm", "cs-settled", "src/old.py")
        # Older settled judge -> should become dormant while newest stays warm:
        _seat("cs-judge-old", "ver-old", "verifier", last_seen=now - 100)
        _seat("cs-judge-warm", "ver-warm", "verifier", last_seen=now)
        # Coordinator -> MUST stay waiting:
        bus.roster_upsert(conn, "sw-dm", "cs-coord", role_name="coordinator", role_profile="coordinator", state="waiting")
        # Pending wake -> MUST stay waiting:
        _seat("cs-pw", "lane-pw", "coder", pw=1)
        # Open step -> MUST stay waiting:
        _seat("cs-open", "lane-open", "coder", step_status="waiting")
        # Open escalation -> MUST stay waiting:
        s_esc = _seat("cs-esc", "lane-esc", "coder")
        conn.execute(
            "UPDATE steps SET escalation_json=? WHERE scope_id='sw-dm' AND step_id=?",
            (json.dumps({"state": "open", "question": "Which API?"}), s_esc),
        )
        conn.commit()
        # Unresolved need_decision/blocker message -> MUST stay waiting:
        _seat("cs-msg", "lane-msg", "coder")
        bus.post_msg(conn, "sw-dm", sender_session="cs-msg", sender_name="lane-msg", kind="need_decision", body="Need call")
        conn.commit()

        retired = outer_loop._auto_retire_settled_waiting_seats(
            conn, "sw-dm", target_state="dormant", preserve_warm_judges=True
        )
        assert set(retired) == {"cs-settled", "cs-judge-old"}
        assert bus.member_row(conn, "sw-dm", "cs-settled")["state"] == "dormant"
        assert bus.member_row(conn, "sw-dm", "cs-judge-old")["state"] == "dormant"
        # Claims released for dormant seat:
        assert conn.execute("SELECT COUNT(*) FROM claims WHERE scope_id='sw-dm' AND holder_session='cs-settled'").fetchone()[0] == 0
        # Protected seats remain waiting:
        for kept in ("cs-judge-warm", "cs-coord", "cs-pw", "cs-open", "cs-esc", "cs-msg"):
            assert bus.member_row(conn, "sw-dm", kept)["state"] == "waiting", kept

        # Dormant seats must not inflate tree_live!
        snap = bus.budget_check(conn, "sw-dm", "sw-dm")
        assert snap["tree_live"] == 6

        # roster_try_wake must cleanly revive a dormant seat!
        woke = bus.roster_try_wake(conn, "sw-dm", "cs-settled")
        assert woke is not None and woke["state"] == "active"
    finally:
        bus.close_pooled(db_path)


def test_b6_on_step_completed_auto_retires_settled_waiting_seat_without_budget_error(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "b6_hook.db")
    try:
        _open_scope(conn, "sw-dmh", owner="owner-dmh", tier="A", max_members=0)
        bus.roster_upsert(conn, "sw-dmh", "cs-1", role_name="lane-1", role_profile="coder", state="waiting")
        bus.roster_upsert(conn, "sw-dmh", "cs-2", role_name="lane-2", role_profile="coder", state="active")
        s1 = bus.step_create(conn, "sw-dmh", name="lane-1", role_profile="coder")
        s2 = bus.step_create(conn, "sw-dmh", name="lane-2", role_profile="coder")
        conn.execute("UPDATE steps SET status='done', child_session='cs-1', ended_ts=? WHERE scope_id='sw-dmh' AND step_id=?", (time.time(), s1))
        conn.execute("UPDATE steps SET status='active', child_session='cs-2' WHERE scope_id='sw-dmh' AND step_id=?", (s2,))
        conn.commit()

        # No member-budget error; unlimited scope. Settled waiting seat cs-1 must transition to dormant.
        outer_loop.on_step_completed(None, conn, "sw-dmh", s1)
        assert bus.member_row(conn, "sw-dmh", "cs-1")["state"] == "dormant"
        assert bus.member_row(conn, "sw-dmh", "cs-2")["state"] == "active"
    finally:
        bus.close_pooled(db_path)
