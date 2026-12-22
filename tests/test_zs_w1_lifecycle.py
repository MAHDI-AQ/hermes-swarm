"""Wave ZS-W1 regression tests for Lane W1-B (_hooks/lifecycle, live_wiring, state, _host/quota_bridge)."""

from __future__ import annotations

import logging
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bus  # noqa: E402
from _hooks import lifecycle, live_wiring, state as hooks_state  # noqa: E402
from _host import quota_bridge  # noqa: E402
from _policies import config as policies  # noqa: E402


# ── [GBA-01] Sub-scope owner halt stays strictly inside its own subtree ──


def test_gba01_subscope_owner_halt_never_kills_parent_or_sibling(tmp_path):
    db_path = tmp_path / "gba01.db"
    conn = bus.connect(str(db_path))
    try:
        root_sc = bus.scope_open(conn, owner_session="primary-1", root_swarm_id="root-1", scope_id="root-1", vision_anchor="root")
        sub_a = bus.scope_open(
            conn,
            owner_session="sub-owner-a",
            root_swarm_id="root-1",
            parent_scope_id="root-1",
            scope_id="sub-a",
            vision_anchor="sub A",
        )
        sub_a_kid = bus.scope_open(
            conn,
            owner_session="kid-owner",
            root_swarm_id="root-1",
            parent_scope_id="sub-a",
            scope_id="sub-a-kid",
            vision_anchor="kid of A",
        )
        sub_b = bus.scope_open(
            conn,
            owner_session="sub-owner-b",
            root_swarm_id="root-1",
            parent_scope_id="root-1",
            scope_id="sub-b",
            vision_anchor="sub B",
        )
        assert root_sc["scope_id"] == "root-1" and sub_a["scope_id"] == "sub-a" and sub_a_kid["scope_id"] == "sub-a-kid" and sub_b["scope_id"] == "sub-b"

        with patch.object(lifecycle._rs, "_resolve_hook_db_path", return_value=str(db_path)):
            with patch.object(lifecycle._rs, "_open_hook_conn", return_value=(conn, False)):
                with patch.object(lifecycle._rs, "_loop_driver", return_value=None):
                    halted = lifecycle.halt_owner_scopes_on_user_stop("sub-owner-a", reason="user_stop", actor="user")
        assert set(halted) == {"sub-a", "sub-a-kid"}
        assert "root-1" not in halted
        assert "sub-b" not in halted
    finally:
        conn.close()


# ── [GBA-03] Explicit allowlist on _on_agent_loop_stopped ──


def test_gba03_agent_loop_stopped_only_halts_on_explicit_user_stop_reasons():
    non_user_reasons = [
        "",
        "gateway_shutdown",
        "restart",
        "oom",
        "idle_timeout",
        "loop_stopped",
        "error",
        "interrupted_during_api_call",
        "api_error",
    ]
    for rsn in non_user_reasons:
        with patch.object(lifecycle, "halt_owner_scopes_on_user_stop") as mock_halt:
            with patch.object(lifecycle._rs, "_sessions_for_key_or_id", return_value=["owner-1"]):
                lifecycle._on_agent_loop_stopped(session_key="k1", session_id="owner-1", reason=rsn)
            mock_halt.assert_not_called()

    for rsn in ("user_stop", "/stop", "ctrl_c", "interrupted_by_user", "cancel", "aborted"):
        with patch.object(lifecycle, "halt_owner_scopes_on_user_stop") as mock_halt:
            with patch.object(lifecycle._rs, "_sessions_for_key_or_id", return_value=["owner-1"]):
                lifecycle._on_agent_loop_stopped(session_key="", session_id="owner-1", reason=rsn)
            mock_halt.assert_called_once_with("owner-1", reason=rsn, actor="user")


# ── [GBA-05] Fail CLOSED on roster lookup error ──


def test_gba05_halt_fails_closed_when_roster_query_errors():
    calls = []

    class _FailRosterConn:
        def execute(self, sql, params=()):
            calls.append(sql)
            if "FROM roster" in sql:
                raise sqlite3.OperationalError("database is locked")
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

    with patch.object(lifecycle._rs, "_resolve_hook_db_path", return_value="fake.db"):
        with patch.object(lifecycle._rs, "_is_default_open", return_value=False):
            with patch.object(lifecycle._rs, "_open_hook_conn", return_value=(_FailRosterConn(), False)):
                halted = lifecycle.halt_owner_scopes_on_user_stop("maybe-child", reason="user_stop")
    assert halted == []
    assert any("FROM roster" in q for q in calls)


# ── [GBA-08/10] Transient interrupt parks capacity & settles stream ──


def test_gba08_10_session_end_transient_interrupt_parks_and_settles():
    cap = SimpleNamespace(
        REGISTRY=SimpleNamespace(agent_for=lambda sid: ("root-1", "w1")),
        release_agent=MagicMock(),
    )
    with patch.object(lifecycle, "halt_owner_scopes_on_user_stop") as mock_halt:
        with patch.object(lifecycle, "_capacity_module", return_value=cap):
            with patch.object(lifecycle._rs, "_clear_live_activity"):
                with patch.object(lifecycle._rs, "_clear_member_stream_immediate") as mock_clr:
                    with patch.object(lifecycle._rs, "_settle_member_stream") as mock_settle:
                        with patch.object(lifecycle._rs, "_session_coords_get", return_value=("root-1", "sw-1")):
                            lifecycle._on_session_end(
                                session_id="w1",
                                interrupted=True,
                                turn_exit_reason="interrupted_during_api_call",
                            )
    mock_halt.assert_not_called()
    cap.release_agent.assert_called_once_with("root-1", "w1", mode="park", session_id="w1")
    mock_clr.assert_not_called()

    # GBA-03: ambiguous interrupted=True with empty turn_exit_reason MUST NOT stamp USER_PAUSE.
    with patch.object(lifecycle, "halt_owner_scopes_on_user_stop") as mock_halt2:
        with patch.object(lifecycle._rs, "_clear_live_activity"):
            lifecycle._on_session_end(session_id="owner-1", interrupted=True, turn_exit_reason="")
    mock_halt2.assert_not_called()


# ── [AC-03] live_wiring never lies applied=True when commit() fails ──


def test_ac03_live_wiring_returns_applied_false_on_commit_failure():
    class _CommitFailConn:
        def execute(self, sql, params=()):
            if "SELECT budget_json" in sql:
                return SimpleNamespace(fetchone=lambda: {"budget_json": "{}"})
            return SimpleNamespace(fetchone=lambda: None)

        def commit(self):
            raise sqlite3.OperationalError("disk full")

    env = {"profile": "P5", "spawn_envelope": 5, "token_envelope": 100000, "route": "default", "action": "allow", "workflow_id": "wf-1"}
    with patch.object(live_wiring, "consume_launch_envelope", return_value=env):
        res = live_wiring.apply_launch_envelope_to_scope(_CommitFailConn(), {"scope_id": "sw-ac03", "owner_session": "owner-1"})
    assert res["applied"] is False
    assert "commit_failed" in str(res.get("reason") or "")


# ── [AC-03] quota_bridge logs warning & returns False on fallback failure ──


def test_ac03_quota_bridge_reports_fallback_failures(caplog):
    class _BoomConn:
        def execute(self, sql, params=()):
            return SimpleNamespace()

        def commit(self):
            raise sqlite3.OperationalError("read-only")

    with caplog.at_level(logging.WARNING):
        ok_ws = quota_bridge._write_watchdog_state(_BoomConn(), None, "sw-qb", {"muted": True})
        ok_m = quota_bridge._set_watchdog_muted(_BoomConn(), None, "sw-qb", True)
    assert ok_ws is False
    assert ok_m is False
    assert any("refusing raw SQL fallback" in r.getMessage() for r in caplog.records)


# ── [AC-04] _hooks/state.py keeps 'auto' profile and derives defaults from _policies.config ──


def test_ac04_hooks_state_profile_auto_and_dynamic_policy_defaults():
    assert "auto" in hooks_state._PROFILE_CHOICES
    for k, v in policies.CONFIG_DEFAULTS.items():
        assert k in hooks_state._RUNTIME_CONFIG_DEFAULTS
        assert hooks_state._RUNTIME_CONFIG_DEFAULTS[k] == v
