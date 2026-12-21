"""v0.35.2 Lane F9 reality tests: wake_steer, EL-08 S0, EVENT_HUB/claims_version, Win32 consolidation."""
from __future__ import annotations

import importlib
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bus  # noqa: E402
import event_hub  # noqa: E402
import path_utils  # noqa: E402
from _host import sdk_compat  # noqa: E402
from _runner import runtime_kv, wake_steer, work_packet  # noqa: E402


def _make_bus(tmp_path: Path):
    db_file = tmp_path / "swarm_bus.db"
    conn = bus.connect(str(db_file))
    bus.scope_open(
        conn,
        root_swarm_id="sw-f9",
        scope_id="sw-f9",
        owner_session="owner-1",
        vision_anchor="Verify F9 reality invariants",
        loop_spec={"project_root": str(tmp_path / "proj")},
    )
    (tmp_path / "proj").mkdir(parents=True, exist_ok=True)
    return conn


def _capture_events():
    seen: list[tuple[str, str, str, dict]] = []
    orig_pub = event_hub.EVENT_HUB.publish

    def _spy(event_type, *, root_swarm_id="", scope_id="", session_id="", payload=None, **kw):
        seen.append((str(event_type), str(root_swarm_id), str(scope_id), dict(payload or {})))
        return orig_pub(
            event_type,
            root_swarm_id=root_swarm_id,
            scope_id=scope_id,
            session_id=session_id,
            payload=payload,
            **kw,
        )

    return seen, _spy


def test_wake_steer_delegate_continue_failure_preserves_cursor_and_pending_wake(tmp_path: Path) -> None:
    conn = _make_bus(tmp_path)
    try:
        bus.roster_upsert(
            conn,
            "sw-f9",
            "worker-1",
            role_name="coder",
            role_profile="coder",
            state="waiting",
            subagent_id="sub-123",
        )
        m_ref = bus.post_msg(conn, "sw-f9", "owner-1", "primary", "steer", "Do the fix", to_session="worker-1")
        msg_seq = int(m_ref.board_seq)
        assert msg_seq > 0

        for fail_ret in (False, {"ok": False, "error": "subagent exited"}, json.dumps({"ok": False, "error": "gone"})):
            ctx = SimpleNamespace(dispatch_tool=lambda tool, args, _r=fail_ret: _r)
            conn.execute(
                "UPDATE roster SET state='waiting', pending_wake=0, last_wake_seq=0 WHERE scope_id='sw-f9' AND child_session='worker-1'"
            )
            conn.commit()
            res = wake_steer._wake_teammate_impl(
                "sw-f9",
                "sw-f9",
                "worker-1",
                "Check inbox",
                ctx=ctx,
                conn=conn,
                by_session="owner-1",
                reason="test_fail",
                allow_stand_in=False,
                bypass_breaker=True,
            )
            assert res["ok"] is False, f"Expected failure for dispatch return {fail_ret!r}, got {res}"
            assert res["woke"] is False
            assert res.get("queued_durable") is True
            row = conn.execute(
                "SELECT last_wake_seq, pending_wake FROM roster WHERE scope_id='sw-f9' AND child_session='worker-1'"
            ).fetchone()
            assert int(row["last_wake_seq"]) < msg_seq
            assert int(row["pending_wake"]) == 1
    finally:
        conn.close()


def test_work_packet_omits_inline_schemas_for_byte_identical_s0(tmp_path: Path) -> None:
    conn = _make_bus(tmp_path)
    try:
        sid = bus.step_create(
            conn,
            "sw-f9",
            "Implement helper",
            role_profile="coder",
            work_packet={"objective": "Implement helper module", "allowed_paths": ["helper.py"]},
        )
        pkt = work_packet.compile_work_packet(conn, "sw-f9", sid, include_schemas=False)
        assert "Canonical hive_* tool schemas" not in pkt
    finally:
        conn.close()


def test_claims_bump_claims_version_and_publish_events(tmp_path: Path) -> None:
    conn = _make_bus(tmp_path)
    seen, spy = _capture_events()
    try:
        bus.post_msg(conn, "sw-f9", "owner-1", "primary", "info", "init")
        before = conn.execute(
            "SELECT claims_version FROM scope_counters WHERE root_swarm_id='sw-f9'"
        ).fetchone()
        v0 = int(before[0] or 0) if before else 0

        with patch.object(event_hub.EVENT_HUB, "publish", side_effect=spy):
            r_acq = bus.claim_upsert(conn, "sw-f9", "src/a.py", "w1")
            assert r_acq["ok"] is True
            r_ren = bus.claim_renew(conn, "sw-f9", "src/a.py", "w1")
            assert r_ren["ok"] is True
            r_rel = bus.claim_release(conn, "sw-f9", "src/a.py", "w1")
            assert r_rel["ok"] is True

        after = conn.execute(
            "SELECT claims_version FROM scope_counters WHERE root_swarm_id='sw-f9'"
        ).fetchone()
        assert int(after[0]) >= v0 + 3
        ev_types = [e[0] for e in seen]
        assert "claim.updated" in ev_types
        assert "claim.released" in ev_types
    finally:
        conn.close()


def test_memory_artifacts_campaigns_reviews_and_watchdog_emit_events(tmp_path: Path) -> None:
    conn = _make_bus(tmp_path)
    seen, spy = _capture_events()
    try:
        with patch.object(event_hub.EVENT_HUB, "publish", side_effect=spy):
            art = bus.artifact_add(conn, "sw-f9", "owner-1", "report.md", type_value="report", body="ok")
            bus.artifact_annotate(conn, "sw-f9", art["id"], body="looks good", author_session="owner-1")
            f = bus.fact_put(conn, "sw-f9", "api_port", 8080, author_session="owner-1")
            bus.fact_verify(conn, "sw-f9", f["id"], verdict="confirmed", author_session="owner-1")
            bus.fact_retract(conn, "sw-f9", f["id"], reason="superseded", author_session="owner-1")

            camp = bus.campaign_open(conn, scope_id="sw-f9", root_swarm_id="sw-f9", owner_session="owner-1", goal="ship")
            bus.campaign_update(conn, camp["campaign_id"], state="paused")
            bus.epoch_start(conn, camp["campaign_id"], scope_id="sw-f9")
            bus.budget_update_scope_limits(conn, "sw-f9", {"max_tokens": 50000})

            rev = bus.review_open(
                conn,
                "sw-f9",
                "art:report.md",
                author_session="owner-1",
                reviewers=["r1"],
                blind=True,
                blind_round=True,
            )
            bus.review_commit(conn, "sw-f9", rev["id"], reviewer_session="r1", summary="critique")
            bus.review_critique(conn, "sw-f9", rev["id"], reviewer_session="r1", summary="nit")
            bus.review_resolve(conn, "sw-f9", rev["id"], actor_session="owner-1", resolution="done")

            bus.post_msg(conn, "sw-f9", "sys", "watchdog", "need_decision", "[Watchdog Pause] stalled", audience="human")
            resolved_cnt = bus.resolve_watchdog_pause(conn, "sw-f9", "owner-1")
            assert resolved_cnt >= 1

        ev_types = {e[0] for e in seen}
        expected = {
            "artifact.added",
            "artifact.annotated",
            "fact.verified",
            "fact.retracted",
            "campaign.opened",
            "campaign.updated",
            "campaign.epoch_started",
            "budget.updated",
            "review.opened",
            "review.committed",
            "review.critiqued",
            "review.resolved",
            "escalation.resolved",
        }
        missing = expected - ev_types
        assert not missing, f"Missing EVENT_HUB events: {sorted(missing)}"
    finally:
        conn.close()


def test_win32_consolidation_no_raw_ctypes_or_mklink_clones() -> None:
    lineage_src = (REPO_ROOT / "_bus" / "lineage.py").read_text(encoding="utf-8")
    wt_git_src = (REPO_ROOT / "_runner" / "worktrees_git.py").read_text(encoding="utf-8")
    wt_hb_src = (REPO_ROOT / "_runner" / "worktrees_handback.py").read_text(encoding="utf-8")

    assert 'WinDLL("kernel32"' not in lineage_src
    assert 'WinDLL("kernel32"' not in wt_git_src
    assert "pid_is_alive" in lineage_src
    assert "pid_is_alive" in wt_git_src
    assert '"mklink"' not in wt_git_src
    assert '"mklink"' not in wt_hb_src
    assert "mklink_junction" in wt_git_src
    assert "mklink_junction" in wt_hb_src


def test_mklink_junction_escapes_curly_quotes_and_sets_timeout(tmp_path: Path) -> None:
    if os.name != "nt":
        pytest.skip("Windows junction command path test")
    dst = tmp_path / "link_a"
    src = tmp_path / "target_it\u2019s_$100"
    calls: list[tuple[list[str], dict]] = []

    def _fake_run(cmd, **kw):
        calls.append((list(cmd), dict(kw)))
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    with patch.object(subprocess, "run", side_effect=_fake_run):
        path_utils.mklink_junction(dst, src, timeout=7.5)

    assert len(calls) == 1
    cmd, kw = calls[0]
    assert cmd[0] == "powershell"
    assert kw.get("timeout") == 7.5
    assert "''" in cmd[-1] or "\u2019\u2019" in cmd[-1]


def test_sdk_compat_read_only_db_uri_escapes_special_chars(tmp_path: Path) -> None:
    weird = tmp_path / "dir with space #1" / "db%20test.sqlite"
    with patch.object(sdk_compat, "_fn", return_value=None):
        uri = sdk_compat.read_only_db_uri(weird)
    assert uri.startswith("file:")
    assert uri.endswith("?mode=ro")
    assert "%23" in uri
    assert "%2520" in uri
    assert "%20" in uri


def test_runtime_kv_ddl_cache_uses_lru_not_clear() -> None:
    src = inspect.getsource(runtime_kv._kv_ensure_fallback_table)
    assert "_KV_DDL_DONE_DBS.clear()" not in src
    assert "popitem(last=False)" in src
