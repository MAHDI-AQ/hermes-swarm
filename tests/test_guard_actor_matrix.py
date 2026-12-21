"""Permanent Slop Radar #3: 4 Actors x 5 Exit Reasons guard & lifecycle invariant matrix.

Zero LLM calls, zero ``time.sleep``, real SQLite bus + real lifecycle hooks.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bus  # noqa: E402
import runtime_state as _rs_mod  # noqa: E402
from _hooks import lifecycle as _lc  # noqa: E402


def _setup_env(tmp_path: Path, monkeypatch):
    hermes_home = tmp_path / "hermes_home"
    db_path = hermes_home / "plugin-data" / "hermes-swarm" / "state" / "swarm_bus.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))
    monkeypatch.setattr(_rs_mod, "_DB_PATH_OVERRIDE", str(db_path), raising=False)
    conn = bus.connect(str(db_path), pooled=False)
    return db_path, conn


def _loop_spec(conn, scope_id: str) -> dict:
    row = bus.scope_get(conn, scope_id) or {}
    return json.loads(row.get("loop_spec_json") or "{}")


_ACTORS = ("primary", "rotated_primary", "sub_coordinator", "worker")
_EXIT_CASES = (
    ("interrupted_during_api_call", False),
    ("gateway_shutdown", False),
    ("oom", False),
    ("", False),
    ("session_deleted", True),
)


@pytest.mark.parametrize("actor", _ACTORS)
@pytest.mark.parametrize("reason,is_explicit_user_stop", _EXIT_CASES)
def test_four_actors_x_five_exits_matrix(tmp_path: Path, monkeypatch, actor: str, reason: str, is_explicit_user_stop: bool):
    """Every (actor, exit_reason) tuple enforces isolation, explicit allowlist, and non-silent pauses."""
    db_path, conn = _setup_env(tmp_path, monkeypatch)
    try:
        primary = "sess_p_mtx"
        rot_primary = "sess_p2_mtx"
        sub_coord = "sess_subc_mtx"
        worker = "sess_w_mtx"
        root_sc = "sw-mtx-root"
        sibling_sc = "sw-mtx-sib"
        child_sc = "sw-mtx-child"

        bus.scope_open(conn, root_swarm_id=root_sc, owner_session=primary, tier="B", scope_id=root_sc)
        bus.scope_open(conn, root_swarm_id=root_sc, owner_session=primary, parent_scope_id=root_sc, scope_id=sibling_sc)
        bus.scope_open(conn, root_swarm_id=root_sc, owner_session=sub_coord, parent_scope_id=root_sc, scope_id=child_sc)
        bus.roster_upsert(conn, root_sc, worker, role_profile="coder", role_name="worker-1")
        bus.lineage_register(rot_primary, primary, root_sc, root_sc, tip_session_id=rot_primary, db_path=str(db_path), base_db_path=str(db_path))
        bus.lineage_register(worker, primary, root_sc, root_sc, tip_session_id=worker, db_path=str(db_path), base_db_path=str(db_path))

        actor_sid = {
            "primary": primary,
            "rotated_primary": rot_primary,
            "sub_coordinator": sub_coord,
            "worker": worker,
        }[actor]

        # Test via the real hook entrypoints.
        if reason == "session_deleted":
            halted = _lc.halt_owner_scopes_on_user_stop(actor_sid, reason=reason)
        elif reason == "":
            _lc._on_session_end(session_id=actor_sid, interrupted=True, turn_exit_reason="")
            halted = [s for s in (root_sc, sibling_sc, child_sc) if _loop_spec(conn, s).get("user_stopped")]
        else:
            _lc._on_agent_loop_stopped(session_id=actor_sid, reason=reason)
            halted = [s for s in (root_sc, sibling_sc, child_sc) if _loop_spec(conn, s).get("user_stopped")]

        root_lp = _loop_spec(conn, root_sc)
        sib_lp = _loop_spec(conn, sibling_sc)
        child_lp = _loop_spec(conn, child_sc)

        if not is_explicit_user_stop:
            # Non-allowlisted / transient / empty reasons MUST NEVER stamp USER_PAUSE on any scope.
            assert not root_lp.get("user_stopped"), (actor, reason, root_lp)
            assert not sib_lp.get("user_stopped"), (actor, reason, sib_lp)
            assert not child_lp.get("user_stopped"), (actor, reason, child_lp)
            assert halted == []
        elif actor == "worker":
            # Worker MUST NEVER halt parent swarm even on session_deleted.
            assert halted == []
            assert not root_lp.get("user_stopped")
            assert not sib_lp.get("user_stopped")
            assert not child_lp.get("user_stopped")
        elif actor == "sub_coordinator":
            # Sub-swarm coordinator MUST halt ONLY its own child scope, never parent root or sibling.
            assert child_sc in halted
            assert root_sc not in halted
            assert sibling_sc not in halted
            assert child_lp.get("user_stopped") is True
            assert not root_lp.get("user_stopped")
            assert not sib_lp.get("user_stopped")
        else:
            # Primary and Rotated Primary (CI5-03) halt the root swarm and its descendants cleanly.
            assert root_sc in halted
            assert root_lp.get("user_stopped") is True
            assert root_lp.get("suspended_by") == "user"
    finally:
        _lc.clear_scope_user_stopped("sw-mtx-root")
        _lc.clear_scope_user_stopped("sw-mtx-sib")
        _lc.clear_scope_user_stopped("sw-mtx-child")
        conn.close()


def test_roster_lookup_error_fails_closed_for_child_seat(tmp_path: Path, monkeypatch):
    """If the roster child-seat check raises SQLite OperationalError, halt MUST fail closed ([])."""
    db_path, conn = _setup_env(tmp_path, monkeypatch)
    try:
        owner = "sess_fc_owner"
        worker = "sess_fc_worker"
        sc = "sw-fc-root"
        bus.scope_open(conn, root_swarm_id=sc, owner_session=owner, tier="B", scope_id=sc)
        bus.lineage_register(worker, owner, sc, sc, tip_session_id=worker, db_path=str(db_path), base_db_path=str(db_path))

        # Simulate transient SQLite OperationalError on the child-seat roster lookup.
        class _FailingRosterConn:
            def __init__(self, real_conn):
                self._c = real_conn

            def execute(self, sql: str, *args, **kwargs):
                if "FROM roster" in sql:
                    raise sqlite3.OperationalError("database is locked")
                return self._c.execute(sql, *args, **kwargs)

            def __getattr__(self, name: str):
                return getattr(self._c, name)

        proxy = _FailingRosterConn(conn)
        monkeypatch.setattr(_lc._rs, "_open_hook_conn", lambda _sid="": (proxy, False))

        halted = _lc.halt_owner_scopes_on_user_stop(worker, reason="session_deleted")
        assert halted == []
        assert not _loop_spec(conn, sc).get("user_stopped")
    finally:
        conn.close()


def test_scope_resume_reopen_clear_user_stopped_and_watchdog_mute_without_hooks(tmp_path: Path):
    conn = bus.connect(str(tmp_path / "swarm_bus.db"), pooled=False)
    try:
        sc = "sw-mtx-res"
        bus.scope_open(
            conn,
            root_swarm_id=sc,
            owner_session="owner-1",
            loop_spec={"suspended": True, "user_stopped": True, "user_stopped_reason": "/stop", "suspended_by": "user"},
        )
        bus.scope_watchdog_state_set(conn, sc, {"muted": True, "pause_state": {"state": "paused_stalled"}})
        conn.execute("UPDATE scopes SET watchdog_muted=1 WHERE scope_id=?", (sc,))
        conn.commit()

        r = bus.scope_resume(conn, sc, reason="go")
        assert r["ok"] is True
        lp = _loop_spec(conn, sc)
        assert lp["suspended"] is False and lp["user_stopped"] is False
        assert int(bus.scope_get(conn, sc)["watchdog_muted"] or 0) == 0
        wd = bus.scope_watchdog_state_get(conn, sc)
        assert wd["muted"] is False and wd["pause_state"] == {}

        conn.execute("UPDATE scopes SET state='closed', closed_ts=?, closed_by='verified', watchdog_muted=1 WHERE scope_id=?", (time.time(), sc))
        conn.commit()
        bus.scope_watchdog_state_set(conn, sc, {"muted": True, "pause_state": {"state": "paused_stalled"}})
        conn.commit()
        rr = bus.scope_reopen(conn, sc)
        assert rr["ok"] is True and rr["reopened"] is True
        assert bus.scope_watchdog_state_get(conn, sc) == {}
    finally:
        conn.close()


def test_scope_cancel_protects_verified_closed_state(tmp_path: Path):
    conn = bus.connect(str(tmp_path / "swarm_bus.db"), pooled=False)
    try:
        sc = "sw-mtx-closed"
        bus.scope_open(conn, root_swarm_id=sc, owner_session="owner-1")
        conn.execute("UPDATE scopes SET state='closed', closed_ts=?, closed_by='verified' WHERE scope_id=?", (time.time(), sc))
        conn.commit()
        out = bus.scope_cancel(conn, sc, reason="late cancel", force=True)
        assert out["ok"] is False and out["error_code"] == "already_closed"
        row = bus.scope_get(conn, sc)
        assert row["state"] == "closed" and row["closed_by"] == "verified"
    finally:
        conn.close()


def test_on_session_end_transient_parks_capacity_and_never_stamps_user_pause(tmp_path: Path, monkeypatch):
    _, conn = _setup_env(tmp_path, monkeypatch)
    try:
        owner = "sess_tr_park"
        sc = "sw-mtx-park"
        bus.scope_open(conn, root_swarm_id=sc, owner_session=owner, tier="B", scope_id=sc)
        events: list[str] = []
        fake_cap = SimpleNamespace(
            REGISTRY=SimpleNamespace(agent_for=lambda _s: (sc, "coder")),
            release_agent=lambda *_a, mode="", **_kw: events.append(mode),
        )
        monkeypatch.setattr(_lc, "_capacity_module", lambda: fake_cap)
        _lc._on_session_end(session_id=owner, interrupted=True, turn_exit_reason="interrupted_during_api_call")
        assert events == ["park"]
        assert not _loop_spec(conn, sc).get("user_stopped")
    finally:
        conn.close()
