"""v0.33.1 Lane 9-C tests: no coordinator auto_placeholders, transient interrupt classification, cursor sync."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
t_scope = load("_tools.scope")
t_spawn = load("_tools.spawn")
loop_driver = load("loop_driver")


class _Ctx:
    def __init__(self, cwd: Path):
        self._cwd = str(cwd)
        self.config: dict[str, Any] = {}

    def get_config(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return self._cwd

    def dispatch_tool(self, name: str, args: Any = None, *, session_id: str = "") -> str:
        return json.dumps({"ok": True, "subagent_id": "sa-9c-1"})


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hh = tmp_path / "hermes-home"
    hh.mkdir(parents=True, exist_ok=True)
    proj = tmp_path / "proj"
    proj.mkdir(parents=True, exist_ok=True)
    db_path = hh / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))
    monkeypatch.setenv("SWARM_WORKSPACE_ROOT", str(proj))
    monkeypatch.delenv("HERMES_SWARM_OPT_IN", raising=False)
    monkeypatch.setattr(tools, "_db_path", lambda: str(db_path))
    conn = bus.connect(str(db_path))
    ctx = _Ctx(proj)
    old_ctx = tools.get_ctx() if hasattr(tools, "get_ctx") else None
    if hasattr(tools, "set_ctx"):
        tools.set_ctx(ctx)
    try:
        yield {"conn": conn, "db_path": db_path, "proj": proj, "ctx": ctx}
    finally:
        if hasattr(tools, "set_ctx"):
            tools.set_ctx(old_ctx)
        conn.close()
        bus.close_pooled(str(db_path))


def test_launch_needs_coordinator_skips_auto_placeholder_steps(env):
    res = json.loads(
        tools.hive_scope(
            {
                "action": "launch",
                "goal": "Build a small web app with tests",
                "needs_coordinator": True,
                "coordinator_opt_in": True,
                "wait": False,
                "project_root": str(env["proj"]),
            },
            session_id="owner_9c",
        )
    )
    assert res["ok"] is True, res
    sid = res["scope_id"]
    rows = env["conn"].execute(
        "SELECT step_id, name, role_profile, status, work_packet_json FROM steps WHERE scope_id = ?",
        (sid,),
    ).fetchall()
    for row in rows:
        pkt = json.loads(row["work_packet_json"] or "{}")
        assert not pkt.get("auto_placeholder"), f"Unexpected auto_placeholder step: {dict(row)}"
    plan_info = res.get("plan") or {}
    assert plan_info.get("auto_placeholders") is not True


def test_fallback_pause_summary_classifies_transient_interrupt_as_paused_provider(env, monkeypatch: pytest.MonkeyPatch):
    conn = env["conn"]
    sid = "sw-9c-trans"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="owner_9c", vision_anchor="test transient")
    bus.scope_patch_loop_spec(
        conn,
        sid,
        {
            "suspended": True,
            "user_stopped": True,
            "user_stopped_reason": "interrupted_during_api_call",
            "suspended_ts": 1700000000.0,
        },
    )
    # Add a superseded auto_placeholder step + a real blocked step.
    st_ph = bus.step_create(conn, sid, "coder-1", role_profile="coder", lane_key="coder-1")
    conn.execute(
        "UPDATE steps SET status='failed', work_packet_json=? WHERE scope_id=? AND step_id=?",
        (json.dumps({"auto_placeholder": True, "superseded_by_step_id": 99}), sid, int(st_ph)),
    )
    st_real = bus.step_create(conn, sid, "sim", role_profile="coder", lane_key="sim")
    conn.execute("UPDATE steps SET status='blocked' WHERE scope_id=? AND step_id=?", (sid, int(st_real)))
    conn.commit()

    # Force fallback path inside _compute_scope_pause_summary.
    monkeypatch.setattr(bus, "compute_scope_stop_summary", None)
    scope_row = bus.scope_get(conn, sid)
    ps = t_scope._compute_scope_pause_summary(conn, sid, scope_row)
    assert ps["kind"] == "paused_provider", ps
    assert ps["reason_code"] == "transient_interrupt", ps
    assert ps["actor"] == "system", ps
    assert ps["user_owned"] is False, ps
    assert [s["step_id"] for s in ps["stopped_steps"]] == [int(st_real)], ps

    # All canonical transient interrupt reasons match; genuine user stop does NOT.
    for r in (
        "interrupted_during_api_call",
        "interrupted_during_tool_call",
        "api_error",
        "timeout",
        "timed_out",
        "rate_limit",
        "connection_error",
        "stream_drop",
        "network_error",
        "overloaded",
    ):
        assert t_scope._is_transient_interrupt_reason(r) is True, r
    for r in ("user_stopped", "explicit_cancel", ""):
        assert t_scope._is_transient_interrupt_reason(r) is False, r


def test_hive_inbox_advances_channel_and_wildcard_cursors(env):
    conn = env["conn"]
    sid = "sw-9c-cur"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="owner_9c", vision_anchor="cursor test")
    bus.roster_upsert(conn, sid, "c_lead", role_name="coordinator", role_profile="coordinator", parent_session="owner_9c", state="waiting")
    bus.roster_upsert(conn, sid, "w_sim", role_name="sim", role_profile="coder", parent_session="c_lead", state="active")
    _posted = bus.post_msg(conn, sid, "w_sim", "sim", "info", "Status update from sim.", to_session="c_lead", channel="main")
    mid = int(_posted["id"]) if isinstance(_posted, dict) else int(_posted)
    conn.commit()
    # Seed a stale '*' cursor behind the new message (reproducing sw-43d8f389bf).
    conn.execute(
        "INSERT OR REPLACE INTO cursors (scope_id, child_session, channel, last_read) VALUES (?, ?, '*', 0)",
        (sid, "c_lead"),
    )
    conn.commit()

    res = json.loads(
        tools.hive_inbox({"scope_id": sid, "channel": "main", "advance": True}, session_id="c_lead")
    )
    assert res["ok"] is True and res["count"] == 1, res

    cur_rows = {
        r["channel"]: int(r["last_read"])
        for r in conn.execute(
            "SELECT channel, last_read FROM cursors WHERE scope_id=? AND child_session=?",
            (sid, "c_lead"),
        ).fetchall()
    }
    assert cur_rows.get("main", 0) >= int(mid), cur_rows
    assert cur_rows.get("*", 0) >= int(mid), cur_rows
