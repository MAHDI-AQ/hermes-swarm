"""v0.33.1 Lane 9-A tests: interrupt vs USER_PAUSE, child-seat isolation, placeholders & cursor sync."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bus  # noqa: E402
import runtime_state as _rs_mod  # noqa: E402
from _hooks import lifecycle as _lc  # noqa: E402


def _setup_hooks_db(tmp_path: Path, monkeypatch):
    hermes_home = tmp_path / "hermes_home"
    db_path = hermes_home / "plugin-data" / "hermes-swarm" / "state" / "swarm_bus.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))
    monkeypatch.setattr(_rs_mod, "_DB_PATH_OVERRIDE", str(db_path), raising=False)
    conn = bus.connect(str(db_path), pooled=False)
    return db_path, conn


def test_child_seat_interrupt_never_halts_parent_swarm(tmp_path: Path, monkeypatch):
    db_path, conn = _setup_hooks_db(tmp_path, monkeypatch)
    try:
        owner = "sess_primary_9a"
        child = "sess_shell_9a"
        sc = "sw-9a-child"
        bus.scope_open(conn, root_swarm_id=sc, owner_session=owner, tier="B", scope_id=sc)
        bus.roster_upsert(conn, sc, child, role_profile="coder", role_name="shell")
        bus.lineage_register(child, owner, sc, sc, tip_session_id=child, db_path=str(db_path), base_db_path=str(db_path))

        # Child seat MUST return [] and leave parent scope completely untouched (even for session_deleted!).
        halted = _lc.halt_owner_scopes_on_user_stop(child, reason="session_deleted")
        assert halted == []
        sc_after = bus.scope_get(conn, sc)
        lp = json.loads(sc_after["loop_spec_json"] or "{}")
        assert not lp.get("user_stopped")
        assert not lp.get("suspended")
        assert _lc.is_scope_user_stopped(sc) is False
    finally:
        conn.close()


def test_rotated_primary_ci5_03_still_halts_scope(tmp_path: Path, monkeypatch):
    db_path, conn = _setup_hooks_db(tmp_path, monkeypatch)
    try:
        a1 = "sess_a1_9a"
        a2 = "sess_a2_9a"
        sc = "sw-9a-rot"
        bus.scope_open(conn, root_swarm_id=sc, owner_session=a1, tier="B", scope_id=sc)
        # Rotated primary a2 is NOT in roster, so CI5-03 lineage resolution still halts a1's scope.
        bus.lineage_register(a2, a1, sc, sc, tip_session_id=a2, db_path=str(db_path), base_db_path=str(db_path))
        halted = _lc.halt_owner_scopes_on_user_stop(a2, reason="session_deleted")
        assert sc in halted
        lp = json.loads(bus.scope_get(conn, sc)["loop_spec_json"] or "{}")
        assert lp.get("user_stopped") is True
        assert lp.get("suspended_by") == "user"
    finally:
        conn.close()


def test_on_session_end_transient_interrupt_does_not_halt_or_retire(tmp_path: Path, monkeypatch):
    _, conn = _setup_hooks_db(tmp_path, monkeypatch)
    try:
        owner = "sess_owner_tr"
        sc = "sw-9a-transient"
        bus.scope_open(conn, root_swarm_id=sc, owner_session=owner, tier="B", scope_id=sc)
        released: list[dict] = []
        fake_cap = SimpleNamespace(
            REGISTRY=SimpleNamespace(agent_for=lambda _s: (sc, "coder")),
            release_agent=lambda r, role, mode="", session_id="": released.append(
                {"root": r, "role": role, "mode": mode, "sid": session_id}
            ),
        )
        monkeypatch.setattr(_lc, "_capacity_module", lambda: fake_cap)

        _lc._on_session_end(
            session_id=owner,
            interrupted=True,
            turn_exit_reason="interrupted_during_api_call",
        )
        lp = json.loads(bus.scope_get(conn, sc)["loop_spec_json"] or "{}")
        assert not lp.get("user_stopped")
        assert not lp.get("suspended")
        assert _lc.is_scope_user_stopped(sc) is False
        assert released and released[0]["mode"] == "park"

        # Explicit user interrupt still halts cleanly with user_stopped=True.
        _lc._on_session_end(session_id=owner, interrupted=True, turn_exit_reason="interrupted")
        lp2 = json.loads(bus.scope_get(conn, sc)["loop_spec_json"] or "{}")
        assert lp2.get("user_stopped") is True
        assert lp2.get("suspended_by") == "user"
    finally:
        conn.close()


def test_on_agent_loop_stopped_transient_ignored_real_stop_halts(tmp_path: Path, monkeypatch):
    _, conn = _setup_hooks_db(tmp_path, monkeypatch)
    try:
        owner = "sess_owner_ls"
        sc = "sw-9a-loopstop"
        bus.scope_open(conn, root_swarm_id=sc, owner_session=owner, tier="B", scope_id=sc)

        for why in ("interrupted_during_api_call", "rate_limit", "timeout"):
            _lc._on_agent_loop_stopped(session_id=owner, reason=why)
            lp = json.loads(bus.scope_get(conn, sc)["loop_spec_json"] or "{}")
            assert not lp.get("user_stopped"), why
            assert not lp.get("suspended"), why

        _lc._on_agent_loop_stopped(session_id=owner, reason="/stop")
        lp2 = json.loads(bus.scope_get(conn, sc)["loop_spec_json"] or "{}")
        assert lp2.get("user_stopped") is True
        assert lp2.get("suspended_by") == "user"
    finally:
        conn.close()


def test_compute_scope_stop_summary_classifies_transient_and_skips_placeholders(tmp_path: Path):
    conn = bus.connect(str(tmp_path / "swarm_bus.db"), pooled=False)
    try:
        sc = "sw-9a-sum"
        bus.scope_open(
            conn,
            root_swarm_id=sc,
            owner_session="owner-1",
            loop_spec={
                "suspended": True,
                "user_stopped": True,
                "user_stopped_reason": "interrupted_during_api_call",
            },
        )
        # Superseded auto_placeholder + superseded_by_step_id + skipped coordinator MUST be excluded.
        s_auto = bus.step_create(conn, sc, "coder-1", role_profile="coder", work_packet={"auto_placeholder": True})
        s_sup = bus.step_create(conn, sc, "old-step", role_profile="coder", work_packet={"superseded_by_step_id": 99})
        s_coord = bus.step_create(conn, sc, "coordinator", role_profile="coordinator")
        s_real = bus.step_create(
            conn, sc, "qa-real", role_profile="verifier",
            work_packet={"stop_reason": "assertion failed in smoke test"},
        )
        conn.execute("UPDATE steps SET status='skipped' WHERE scope_id=? AND step_id IN (?, ?, ?)", (sc, s_auto, s_sup, s_coord))
        conn.execute("UPDATE steps SET status='blocked' WHERE scope_id=? AND step_id=?", (sc, s_real))
        conn.commit()

        summary = bus.compute_scope_stop_summary(conn, sc)
        assert summary["kind"] == "paused_provider"
        assert summary["reason_code"] == "transient_interrupt"
        assert summary["actor"] == "system"
        assert summary["user_owned"] is False
        names = [s["name"] for s in summary["stopped_steps"]]
        assert names == ["qa-real"]
        assert "assertion failed" in summary["stopped_steps"][0]["reason"]
    finally:
        conn.close()


def test_inbox_bounded_keeps_main_and_wildcard_cursors_in_lockstep(tmp_path: Path):
    conn = bus.connect(str(tmp_path / "swarm_bus.db"), pooled=False)
    try:
        sc = "sw-9a-cur"
        bus.scope_open(conn, root_swarm_id=sc, owner_session="owner-1")
        bus.roster_upsert(conn, sc, "coord-1", role_profile="coordinator", role_name="coordinator")
        bus.roster_upsert(conn, sc, "sim-1", role_profile="coder", role_name="sim")

        bus.post_msg(conn, sc, "sim-1", "sim", "info", "@coordinator update 1", channel="main")
        bus.post_msg(conn, sc, "sim-1", "sim", "info", "@coordinator update 2", channel="main")

        # Reading channel='main' advances BOTH 'main' and '*' when no other channel has unread mail.
        res = bus.inbox_bounded(conn, sc, "coord-1", channel="main", advance=True)
        assert res["count"] == 2
        curs = {
            str(r["channel"]): int(r["last_read"])
            for r in conn.execute(
                "SELECT channel, last_read FROM cursors WHERE scope_id=? AND child_session='coord-1'",
                (sc,),
            ).fetchall()
        }
        assert curs.get("main") == 2
        assert curs.get("*") == 2

        # Unread message on 'review' MUST prevent a later 'main' read from advancing '*' past it.
        bus.post_msg(conn, sc, "sim-1", "sim", "info", "@coordinator review item", channel="review")
        bus.post_msg(conn, sc, "sim-1", "sim", "info", "@coordinator update 4", channel="main")
        res2 = bus.inbox_bounded(conn, sc, "coord-1", channel="main", advance=True)
        assert res2["count"] == 1
        curs2 = {
            str(r["channel"]): int(r["last_read"])
            for r in conn.execute(
                "SELECT channel, last_read FROM cursors WHERE scope_id=? AND child_session='coord-1'",
                (sc,),
            ).fetchall()
        }
        assert curs2.get("main") == 4
        assert curs2.get("*") == 2  # Held at 2 so seq 3 on 'review' stays unread!

        # Unscoped read advances '*' and concrete channel 'review'.
        res3 = bus.inbox_bounded(conn, sc, "coord-1", channel="*", advance=True)
        assert [m["id"] for m in res3["messages"]] == [3]
        curs3 = {
            str(r["channel"]): int(r["last_read"])
            for r in conn.execute(
                "SELECT channel, last_read FROM cursors WHERE scope_id=? AND child_session='coord-1'",
                (sc,),
            ).fetchall()
        }
        assert curs3.get("*") == 3
        assert curs3.get("review") == 3
    finally:
        conn.close()


def test_watchdog_s4_prefetch_respects_wildcard_cursor_and_last_wake_seq(tmp_path: Path):
    from _watchdog import nudges as _nudges

    conn = bus.connect(str(tmp_path / "swarm_bus.db"), pooled=False)
    try:
        sc = "sw-9a-s4"
        bus.scope_open(conn, root_swarm_id=sc, owner_session="owner-1")
        bus.roster_upsert(conn, sc, "coord-1", role_profile="coordinator", role_name="coordinator")
        bus.roster_upsert(conn, sc, "render-1", role_profile="coder", role_name="render")
        bus.roster_upsert(conn, sc, "sim-1", role_profile="coder", role_name="sim")

        # Direct message to coord-1 (read via '*' only) and direct message to render-1 (woken via last_wake_seq only).
        r1 = bus.post_msg(conn, sc, "sim-1", "sim", "info", "old for coord", to_session="coord-1", channel="main")
        r2 = bus.post_msg(conn, sc, "sim-1", "sim", "info", "old for render", to_session="render-1", channel="main")
        r3 = bus.post_msg(conn, sc, "sim-1", "sim", "info", "new for coord", to_session="coord-1", channel="main")
        m1, m2, m3 = int(r1["id"]), int(r2["id"]), int(r3["id"])
        conn.execute("UPDATE messages SET ts = 100.0 WHERE scope_id = ?", (sc,))
        conn.execute(
            "INSERT INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, 'coord-1', '*', ?)"
            " ON CONFLICT(scope_id, child_session, channel) DO UPDATE SET last_read=excluded.last_read",
            (sc, m1),
        )
        conn.execute(
            "INSERT INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, 'coord-1', 'main', ?)"
            " ON CONFLICT(scope_id, child_session, channel) DO UPDATE SET last_read=excluded.last_read",
            (sc, 0),
        )
        conn.execute("UPDATE roster SET last_wake_seq = ? WHERE scope_id = ? AND child_session = 'render-1'", (m2, sc))
        conn.commit()

        got = _nudges._prefetch_stale_unread_direct(conn, sc, 200.0)
        assert got is not None
        # Only truly unread m3 remains for coord-1; neither m1 ('*' cursor) nor m2 (last_wake_seq) duplicates or loops!
        assert [int(x["id"]) for x in got.get("coord-1", [])] == [m3]
        assert got.get("render-1", []) == []
    finally:
        conn.close()
