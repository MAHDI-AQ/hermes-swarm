"""v0.36.3 Lane A failing-first tests: baton wake ordering & copy, deliverable filtering/anchoring,
watchdog module-clobber resilience, lineage verified sync, and settled-seat dormant retirement.

Hermetic tests using ``tmp_path`` only (EL-15 / EL-20 safe).
"""
from __future__ import annotations

import json
import logging
import os
import types
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from _kit import load

bus = load("bus")
runtime_state = load("runtime_state")
db_queries = load("_hooks.db_queries")
lifecycle = load("_hooks.lifecycle")
lineage = load("_bus.lineage")
scope_lifecycle = load("_tools.scope_lifecycle")
wake_steer = load("_runner.wake_steer")


def _open_scope(
    conn: Any,
    scope_id: str,
    owner: str = "owner-a",
    *,
    tier: str = "B",
    loop_spec: dict[str, Any] | None = None,
    goal: str = "Deliver verified work",
) -> dict[str, Any]:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        tier=tier,
        vision_anchor={"goal": goal},
        loop_spec=loop_spec or {},
        scope_id=scope_id,
    )
    return bus.scope_get(conn, scope_id)


def _attach_db(monkeypatch: pytest.MonkeyPatch, conn: Any) -> None:
    monkeypatch.setattr(lifecycle._rs, "_is_default_open", lambda: False)
    monkeypatch.setattr(lifecycle._rs, "_resolve_hook_db_path", lambda *a, **kw: "memory.db")
    monkeypatch.setattr(lifecycle._rs, "_open_hook_conn", lambda *a, **kw: (conn, False))
    monkeypatch.setattr(lifecycle._rs, "_close_conn", lambda *a, **kw: None)
    monkeypatch.setattr(lifecycle._rs, "_bus_mod", lambda: bus)
    monkeypatch.setattr(lifecycle._rs, "_flush_pending_evidence", lambda *a, **kw: None, raising=False)
    monkeypatch.setattr(lifecycle._rs, "get_plugin_ctx", lambda: object())


# ── 1a. lifecycle.py: on_step_completed before resume_coordinator_after_seat ──


@pytest.mark.parametrize(
    "action,close_scope,expect_resume",
    [
        ("baton_dispatched_downstream", False, False),
        ("baton_verified_close", True, False),
        ("p3_verified_close", True, False),
        ("baton_spawned_verifier", False, False),
        ("retried_coder", False, False),
        ("scope_digest_ready", False, False),
        ("step_completed", False, True),
        ("step_completed", True, False),
    ],
)
def test_stop_orders_on_step_completed_before_resume_and_skips_when_handled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    close_scope: bool,
    expect_resume: bool,
) -> None:
    db_path = tmp_path / "swarm.db"
    conn = bus.connect(db_path)
    try:
        sid = f"sw-ord-{action}-{int(close_scope)}"
        _open_scope(conn, sid, owner="owner-1")
        bus.roster_upsert(conn, sid, "w-1", role_name="builder", role_profile="coder", parent_session="owner-1", state="active")
        st = bus.step_create(conn, sid, "build", role_profile="coder")
        conn.execute("UPDATE steps SET child_session='w-1', status='done' WHERE scope_id=? AND step_id=?", (sid, st))
        conn.commit()
        _attach_db(monkeypatch, conn)

        order: list[str] = []

        def _fake_on_done(ctx: Any, c: Any, sc_id: str, step_id: int) -> dict[str, Any]:
            order.append("on_step_completed")
            if close_scope:
                c.execute("UPDATE scopes SET state='closed', closed_ts=1234.0 WHERE scope_id=?", (sc_id,))
                c.commit()
            res: dict[str, Any] = {"ok": True, "action": action, "baton_engine": True}
            if close_scope:
                res["closed"] = True
            return res

        def _fake_resume(*args: Any, **kwargs: Any) -> dict[str, Any]:
            order.append("resume_coordinator_after_seat")
            return {"ok": True, "woke": True}

        fake_ld = types.SimpleNamespace(
            on_step_completed=_fake_on_done,
            resume_coordinator_after_seat=_fake_resume,
            mark_seat_stop_notified=lambda *a, **kw: None,
        )
        monkeypatch.setattr(lifecycle._rs, "_loop_driver", lambda: fake_ld)
        monkeypatch.setattr(lifecycle, "_capacity_on_stop", lambda **kw: None)
        monkeypatch.setattr(lifecycle, "_sweep_lane_orphans", lambda *a, **kw: None)
        monkeypatch.setattr(lifecycle, "_brain_fold_member_on_stop", lambda *a, **kw: None)

        lifecycle._on_subagent_stop(
            child_session_id="w-1",
            parent_session_id="owner-1",
            child_status="completed",
            child_summary="done building",
            child_role="coder",
        )

        assert order and order[0] == "on_step_completed", f"expected on_step_completed first, got {order}"
        if expect_resume:
            assert order == ["on_step_completed", "resume_coordinator_after_seat"], order
        else:
            assert "resume_coordinator_after_seat" not in order, f"unexpected resume for action={action}, close={close_scope}: {order}"
    finally:
        conn.close()


# ── 1b. wake_steer.py: passive baton copy on normal wakes, loud on blockers ──


def test_resume_coordinator_passive_baton_copy_vs_loud_blocker(tmp_path: Path) -> None:
    conn = bus.connect(tmp_path / "swarm.db")
    try:
        sid = "sw-baton-copy"
        _open_scope(conn, sid, owner="primary-1", tier="B", loop_spec={})
        bus.roster_upsert(conn, sid, "worker-1", role_name="builder", role_profile="coder", parent_session="primary-1", state="waiting")
        with wake_steer._SEAT_RESUME_LOCK:
            wake_steer._RECENT_SEAT_RESUMES.pop((sid, "worker-1"), None)

        captured_done: list[str] = []
        with patch.object(
            wake_steer,
            "notify_owner_or_wake",
            side_effect=lambda *a, **kw: (captured_done.append(str(a[4])), {"ok": True, "woke": True})[1],
        ):
            wake_steer.resume_coordinator_after_seat(
                conn, sid, sid, seat_session="worker-1", seat_name="builder",
                step_id=1, status="done", summary="finished slice", reason="seat_stop",
            )
        assert captured_done, "expected wake message"
        assert "dispatch the next ready step" not in captured_done[0].lower()
        assert "automatic handoff" in captured_done[0].lower()

        with wake_steer._SEAT_RESUME_LOCK:
            wake_steer._RECENT_SEAT_RESUMES.pop((sid, "worker-1"), None)
        captured_blk: list[str] = []
        with patch.object(
            wake_steer,
            "notify_owner_or_wake",
            side_effect=lambda *a, **kw: (captured_blk.append(str(a[4])), {"ok": True, "woke": True})[1],
        ):
            wake_steer.resume_coordinator_after_seat(
                conn, sid, sid, seat_session="worker-1", seat_name="builder",
                step_id=1, status="blocked", summary="missing dep", reason="seat_stop",
            )
        assert captured_blk and "inspect the failure/blocker evidence" in captured_blk[0].lower()

        # Non-baton coordinator-managed scope keeps coordinator dispatch wording.
        sid_c = "sw-coord-copy"
        _open_scope(conn, sid_c, owner="primary-1", tier="B", loop_spec={})
        bus.roster_upsert(conn, sid_c, "coord-1", role_name="coordinator", role_profile="coordinator", parent_session="primary-1", state="waiting")
        bus.roster_upsert(conn, sid_c, "worker-2", role_name="builder", role_profile="coder", parent_session="coord-1", state="waiting")
        with wake_steer._SEAT_RESUME_LOCK:
            wake_steer._RECENT_SEAT_RESUMES.pop((sid_c, "worker-2"), None)
        captured_coord: list[str] = []
        with patch.object(
            wake_steer,
            "wake_teammate",
            side_effect=lambda *a, **kw: (captured_coord.append(str(a[3])), {"ok": True, "woke": True})[1],
        ):
            wake_steer.resume_coordinator_after_seat(
                conn, sid_c, sid_c, seat_session="worker-2", seat_name="builder",
                step_id=2, status="done", summary="done", reason="seat_stop",
            )
        assert captured_coord and "dispatch the next ready step" in captured_coord[0].lower()
    finally:
        conn.close()


# ── 2. scope_lifecycle.py: clean Deliverables + anchored paths ────────────────


def test_deliverable_rows_filters_internal_and_scratch(tmp_path: Path) -> None:
    conn = bus.connect(tmp_path / "swarm.db")
    try:
        sid = "sw-deliv-filter"
        _open_scope(conn, sid, owner="owner-1")
        bus.artifact_add(conn, sid, "w-1", "docs/report.md", type_value="report", body="ok", meta={"path": "docs/report.md"})
        bus.artifact_add(conn, sid, "w-1", "structured-output-1.json", type_value="data", body="{}", meta={})
        bus.artifact_add(conn, sid, "w-1", "step-out.json", type_value="data", body="{}", meta={"kind": "structured_output"})
        bus.artifact_add(conn, sid, "w-1", "completion-receipt.json", type_value="report", body="{}", meta={})
        bus.artifact_add(conn, sid, "w-1", f"scope_digest:{sid}", type_value="report", body="dig", meta={})
        bus.artifact_add(conn, sid, "w-1", "probe.py", type_value="file", body="x", meta={"path": str(tmp_path / "scratch" / "probe.py")})
        bus.artifact_add(conn, sid, "w-1", "allowed.json", type_value="data", body="[]", meta={"kind": "allowed_paths"})
        bus.artifact_add(conn, sid, "w-1", "scratch/tmp.txt", type_value="file", body="x", meta={})
        rows = scope_lifecycle._deliverable_rows(conn, sid)
        names = [r["name"] for r in rows]
        assert names == ["docs/report.md"], f"unexpected deliverables: {names}"
    finally:
        conn.close()


def test_anchor_deliverable_path_and_scope_closed_packet(tmp_path: Path) -> None:
    anchor = str(tmp_path / "space")
    assert scope_lifecycle._anchor_deliverable_path("docs/report.md", anchor) == os.path.normpath(
        os.path.join(anchor, "docs/report.md")
    )
    abs_p = str(tmp_path / "other" / "file.txt")
    assert scope_lifecycle._anchor_deliverable_path(abs_p, anchor) == abs_p
    assert scope_lifecycle._anchor_deliverable_path("https://example.com/app", anchor) == "https://example.com/app"
    assert scope_lifecycle._anchor_deliverable_path("file:///tmp/demo.html", anchor) == "file:///tmp/demo.html"


# ── 3. db_queries.py: watchdog module-clobber resilience ─────────────────────


def test_ensure_watchdog_started_survives_clobbered_module(caplog: pytest.LogCaptureFixture) -> None:
    calls: list[tuple[str, Any]] = []
    stub_wd = types.SimpleNamespace(
        set_plugin_ctx=lambda c: calls.append(("set_plugin_ctx", c)),
        ensure_started=lambda c: calls.append(("ensure_started", c)),
        stop=lambda timeout_s=2.0: calls.append(("stop", timeout_s)),
    )
    fake_clobbered_mod = types.ModuleType("_watchdog")
    sentinel_ctx = object()
    with (
        patch.object(db_queries, "_loop_driver", return_value=types.SimpleNamespace(_SHUTTING_DOWN=False)),
        patch.object(db_queries, "_watchdog", fake_clobbered_mod),
        patch.object(db_queries, "_import_plugin_module", return_value=stub_wd),
        caplog.at_level(logging.WARNING),
    ):
        db_queries._ensure_watchdog_started(sentinel_ctx)
    assert ("set_plugin_ctx", sentinel_ctx) in calls
    assert ("ensure_started", sentinel_ctx) in calls
    assert not any("not callable" in r.message for r in caplog.records), caplog.records


# ── 4. _bus/lineage.py: catalog_sync_scope verified edge cases ───────────────


def test_catalog_sync_scope_verified_null_and_readonly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "swarm.db"
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))
    conn = bus.connect(db_path)
    try:
        # Case A: null verified in capsule must fall through to scope_verification_summary -> True
        sid_n = "sw-lin-null"
        _open_scope(conn, sid_n, owner="own-1")
        bus.roster_upsert(conn, sid_n, "c-1", role_name="coder", role_profile="coder")
        bus.roster_upsert(conn, sid_n, "v-1", role_name="verifier", role_profile="verifier")
        st = bus.step_create(conn, sid_n, "build", role_profile="coder", requires_verdict=True)
        conn.execute("UPDATE steps SET child_session='c-1', status='done' WHERE scope_id=? AND step_id=?", (sid_n, st))
        conn.commit()
        bus.artifact_add(conn, sid_n, "c-1", "delta", type_value="delta", body="ok", step_id=st, attempt=1)
        bus.verdict_record(conn, sid_n, st, 1, "v-1", "PASS", body="verified")
        bus.scope_close(conn, sid_n, "verifier", summary="ok")
        conn.execute("UPDATE scopes SET close_capsule_json=? WHERE scope_id=?", (json.dumps({"v": 1, "verified": None}), sid_n))
        conn.commit()
        row_n = lineage.catalog_sync_scope(conn, sid_n, state="closed")
        assert row_n is not None and row_n["verified"] is True, row_n

        # Case B: cleanly-closed read-only scope (zero writers) with empty capsule -> True
        sid_ro = "sw-lin-ro"
        _open_scope(conn, sid_ro, owner="own-1")
        bus.roster_upsert(conn, sid_ro, "r-1", role_name="researcher", role_profile="researcher")
        st_ro = bus.step_create(conn, sid_ro, "research", role_profile="researcher", requires_verdict=False)
        conn.execute("UPDATE steps SET child_session='r-1', status='done' WHERE scope_id=? AND step_id=?", (sid_ro, st_ro))
        conn.commit()
        bus.scope_close(conn, sid_ro, "own-1", summary="research done")
        conn.execute("UPDATE scopes SET close_capsule_json='{}' WHERE scope_id=?", (sid_ro,))
        conn.commit()
        row_ro = lineage.catalog_sync_scope(conn, sid_ro, state="closed")
        assert row_ro is not None and row_ro["verified"] is True, row_ro

        # Case C: explicit verified=false in capsule MUST remain False
        conn.execute("UPDATE scopes SET close_capsule_json=? WHERE scope_id=?", (json.dumps({"v": 1, "verified": False}), sid_n))
        conn.commit()
        row_f = lineage.catalog_sync_scope(conn, sid_n, state="closed")
        assert row_f is not None and row_f["verified"] is False, row_f

        # Case D: cancelled scope with PASS verdict MUST remain False (EL-03)
        sid_c = "sw-lin-canc"
        _open_scope(conn, sid_c, owner="own-1")
        bus.roster_upsert(conn, sid_c, "c-2", role_name="coder", role_profile="coder")
        bus.roster_upsert(conn, sid_c, "v-2", role_name="verifier", role_profile="verifier")
        st_c = bus.step_create(conn, sid_c, "build", role_profile="coder", requires_verdict=True)
        conn.execute("UPDATE steps SET child_session='c-2', status='done' WHERE scope_id=? AND step_id=?", (sid_c, st_c))
        conn.commit()
        bus.artifact_add(conn, sid_c, "c-2", "delta", type_value="delta", body="ok", step_id=st_c, attempt=1)
        bus.verdict_record(conn, sid_c, st_c, 1, "v-2", "PASS", body="ok")
        bus.scope_cancel(conn, sid_c, reason="user stop")
        row_c = lineage.catalog_sync_scope(conn, sid_c, state="cancelled")
        assert row_c is not None and row_c["verified"] is False, row_c
    finally:
        conn.close()


# ── 5. lifecycle.py: settled worker auto-retires to dormant & stays revivable ─


def test_settled_worker_auto_retires_to_dormant_and_stays_revivable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = bus.connect(tmp_path / "swarm.db")
    try:
        sid = "sw-dormant-retire"
        _open_scope(conn, sid, owner="owner-1")
        _attach_db(monkeypatch, conn)
        fake_ld = types.SimpleNamespace(
            on_step_completed=lambda *a, **kw: {"ok": True, "action": "step_completed"},
            resume_coordinator_after_seat=lambda *a, **kw: {"ok": True, "woke": False},
            mark_seat_stop_notified=lambda *a, **kw: None,
        )
        monkeypatch.setattr(lifecycle._rs, "_loop_driver", lambda: fake_ld)
        monkeypatch.setattr(lifecycle, "_capacity_on_stop", lambda **kw: None)
        monkeypatch.setattr(lifecycle, "_sweep_lane_orphans", lambda *a, **kw: None)
        monkeypatch.setattr(lifecycle, "_brain_fold_member_on_stop", lambda *a, **kw: None)

        # Settled worker -> dormant, revivable via roster_try_wake
        bus.roster_upsert(conn, sid, "w-settled", role_name="writer", role_profile="coder", parent_session="owner-1", state="active")
        st_done = bus.step_create(conn, sid, "slice-1", role_profile="coder")
        conn.execute("UPDATE steps SET child_session='w-settled', status='done' WHERE scope_id=? AND step_id=?", (sid, st_done))
        conn.commit()
        lifecycle._on_subagent_stop(child_session_id="w-settled", parent_session_id="owner-1", child_status="completed", child_summary="done", child_role="coder")
        assert bus.member_row(conn, sid, "w-settled")["state"] == "dormant"
        revived = bus.roster_try_wake(conn, sid, "w-settled")
        assert revived is not None and revived["state"] == "active"

        # Warm judge -> stays waiting
        bus.roster_upsert(conn, sid, "v-warm", role_name="verifier", role_profile="verifier", parent_session="owner-1", state="active")
        st_v = bus.step_create(conn, sid, "verify-1", role_profile="verifier")
        conn.execute("UPDATE steps SET child_session='v-warm', status='done' WHERE scope_id=? AND step_id=?", (sid, st_v))
        conn.commit()
        lifecycle._on_subagent_stop(child_session_id="v-warm", parent_session_id="owner-1", child_status="completed", child_summary="pass", child_role="verifier")
        assert bus.member_row(conn, sid, "v-warm")["state"] == "waiting"

        # Coordinator -> stays waiting
        bus.roster_upsert(conn, sid, "coord-1", role_name="coordinator", role_profile="coordinator", parent_session="owner-1", state="active")
        lifecycle._on_subagent_stop(child_session_id="coord-1", parent_session_id="owner-1", child_status="completed", child_summary="parked", child_role="coordinator")
        assert bus.member_row(conn, sid, "coord-1")["state"] == "waiting"

        # Worker with open escalation -> stays waiting
        bus.roster_upsert(conn, sid, "w-esc", role_name="writer-esc", role_profile="coder", parent_session="owner-1", state="active")
        st_esc = bus.step_create(conn, sid, "slice-esc", role_profile="coder")
        esc_json = json.dumps({"state": "open", "question": "Need API key"})
        conn.execute(
            "UPDATE steps SET child_session='w-esc', status='done', escalation_json=? WHERE scope_id=? AND step_id=?",
            (esc_json, sid, st_esc),
        )
        conn.commit()
        lifecycle._on_subagent_stop(child_session_id="w-esc", parent_session_id="owner-1", child_status="completed", child_summary="asked", child_role="coder")
        assert bus.member_row(conn, sid, "w-esc")["state"] == "waiting"

        # Worker with unresolved need_decision message -> stays waiting
        bus.roster_upsert(conn, sid, "w-msg", role_name="writer-msg", role_profile="coder", parent_session="owner-1", state="active")
        st_msg = bus.step_create(conn, sid, "slice-msg", role_profile="coder")
        conn.execute("UPDATE steps SET child_session='w-msg', status='done' WHERE scope_id=? AND step_id=?", (sid, st_msg))
        conn.execute(
            "INSERT INTO messages(scope_id, sender_session, sender_name, kind, body, to_session, channel, ts)"
            " VALUES(?, 'w-msg', 'writer-msg', 'need_decision', 'Pick A or B', 'owner-1', 'main', 100.0)",
            (sid,),
        )
        conn.commit()
        lifecycle._on_subagent_stop(child_session_id="w-msg", parent_session_id="owner-1", child_status="completed", child_summary="waiting", child_role="coder")
        assert bus.member_row(conn, sid, "w-msg")["state"] == "waiting"
    finally:
        conn.close()
