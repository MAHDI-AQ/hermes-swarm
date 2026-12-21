"""v0.35.3 Gate R7 — Real-Transcript Replay Gate (EL-27).

Replays messy, realistic LLM launch payloads and live multi-tool trajectories observed in real
Hermes sessions to prevent silent collapse of parallel specialist swarms into a solo @maker and
prevent live step counters from dropping read/write/patch/terminal tool executions.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
schemas = load("schemas")
_hooks_facade = load("hooks")
tgate = load("_runner.topology_gate")
sync_baton = load("_runner.sync_baton")
post_tool = load("_hooks.post_tool")
telemetry_store = load("_hooks.telemetry_store")
telemetry_shared = load("_board.telemetry_shared")


def _paradox_pulse_primary_steps() -> list[dict]:
    """Sanitized replay of a real 7-step multi-specialist Primary launch payload where the LLM
    used custom specialist role slugs (engine-dev, audio-dev, ...) and stated owned paths in
    objective prose without explicit depends_on_indices.
    """
    return [
        {
            "name": "foundation",
            "role": "architect",
            "objective": (
                "Create the shared foundation under demo-game/. Own ONLY these paths: "
                "demo-game/index.html, demo-game/css/style.css, demo-game/js/config.js, demo-game/CONTRACT.md."
            ),
        },
        {
            "name": "engine",
            "role": "engine-dev",
            "objective": "Implement demo-game/js/engine.js ONLY (after reading demo-game/CONTRACT.md and js/config.js).",
        },
        {
            "name": "audio",
            "role": "audio-dev",
            "objective": "Implement demo-game/js/audio.js ONLY (after reading demo-game/CONTRACT.md and js/config.js).",
        },
        {
            "name": "render",
            "role": "render-dev",
            "objective": "Implement demo-game/js/render.js ONLY (after reading demo-game/CONTRACT.md and js/config.js).",
        },
        {
            "name": "ui",
            "role": "ui-dev",
            "objective": "Implement demo-game/js/ui.js ONLY (after reading demo-game/CONTRACT.md, js/config.js and index.html).",
        },
        {
            "name": "wiring",
            "role": "integrator",
            "objective": "Implement demo-game/js/main.js ONLY (after reading CONTRACT.md, config.js, engine.js, audio.js, render.js, ui.js).",
        },
        {
            "name": "qa",
            "role": "verifier",
            "objective": "Verify demo-game/ end-to-end against CONTRACT.md in headless Chromium and report PASS or FAIL.",
        },
    ]


def test_r7_real_7_step_specialist_launch_never_collapses_and_runs_wave1_in_parallel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "hermes_home"
    proj = tmp_path / "workspace"
    home.mkdir()
    proj.mkdir()
    db = home / "plugin-data" / "hermes-swarm" / "state" / "swarm.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db))
    monkeypatch.setenv("SWARM_WORKSPACE_ROOT", str(proj))
    monkeypatch.setattr(tools, "_db_path", lambda: str(db))

    steps = _paradox_pulse_primary_steps()

    # 1. Topology gate MUST infer disjoint paths from objective prose and admit tier_2 (NEVER collapse to maker).
    roots = tgate.disjoint_write_roots(steps)
    assert len(roots) == 6, f"expected 6 disjoint specialist roots, got {roots}"
    assert "demo-game/js/engine.js" in roots
    assert "demo-game/js/audio.js" in roots
    assert "demo-game/js/render.js" in roots
    assert "demo-game/js/ui.js" in roots
    assert "demo-game/js/main.js" in roots

    adm = tgate.admit_topology(project_root=proj, steps=steps)
    assert adm.tier == "tier_2", adm
    assert adm.collapse_to_pair is False, adm
    assert adm.max_workers >= 6, adm

    # 2. Full hive_scope(action='launch') preserves ALL 7 steps, wires waves cleanly, and dispatches Wave 0 first.
    spawned_ids: list[int] = []

    def _fake_spawn_step(ctx, conn, scope_id, step_id, **kw):
        spawned_ids.append(int(step_id))
        conn.execute(
            "UPDATE steps SET status='active', child_session=? WHERE scope_id=? AND step_id=?",
            (f"child-{step_id}", scope_id, int(step_id)),
        )
        conn.commit()
        return {"ok": True, "launched": True, "child_session": f"child-{step_id}"}

    outer = load("_runner.outer_loop")
    scope_mod = load("_tools.scope")
    monkeypatch.setattr(outer, "spawn_step", _fake_spawn_step)
    monkeypatch.setattr(scope_mod, "_spawn_runner_mod", lambda: SimpleNamespace(spawn_step=_fake_spawn_step))
    fake_ctx = SimpleNamespace(config={}, get_config=lambda k, d=None: d)

    out = json.loads(
        tools.hive_scope(
            {
                "action": "launch",
                "goal": "Build demo-game/ with 6 sectors and audio synth",
                "steps": steps,
                "wait": False,
                "project_root": str(proj),
            },
            session_id="primary-r7",
            ctx=fake_ctx,
        )
    )
    assert out["ok"] is True, out
    sid = out["scope_id"]
    assert "admission:collapsed_tier1_pair" not in (out.get("launch_contract") or {}).get("origins", [])
    assert len(out["plan"]["created_step_ids"]) == 7, out["plan"]

    conn = bus.connect(str(db))
    try:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT step_id, name, role_profile, status, depends_on_json, work_packet_json FROM steps WHERE scope_id=? ORDER BY step_id",
                (sid,),
            ).fetchall()
        ]
        assert [r["name"] for r in rows] == ["foundation", "engine", "audio", "render", "ui", "wiring", "qa"]
        # Custom specialist roles normalize cleanly to writable coder while keeping qa read-only verifier.
        for r in rows[1:6]:
            assert r["role_profile"] == "coder", r
        assert rows[6]["role_profile"] == "verifier"
        qa_pkt = json.loads(rows[6]["work_packet_json"])
        assert qa_pkt.get("read_only") is True and qa_pkt.get("allowed_paths") == []

        # Wave 0 (foundation) launched first; Wave 1 specialists wait on foundation.
        foundation_id = rows[0]["step_id"]
        assert spawned_ids == [foundation_id], spawned_ids
        for r in rows[1:5]:
            assert json.loads(r["depends_on_json"]) == [foundation_id], r
        # Wave 2 (wiring) waits on Wave 0 + Wave 1; Wave 3 (qa) waits on all 6 builders.
        assert set(json.loads(rows[5]["depends_on_json"])) == {r["step_id"] for r in rows[:5]}
        assert set(json.loads(rows[6]["depends_on_json"])) == {r["step_id"] for r in rows[:6]}

        # 3. Complete Wave 0 -> Python baton MUST spawn ALL 4 Wave-1 specialists IN PARALLEL!
        conn.execute("UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?", (sid, foundation_id))
        conn.commit()
        spawned_ids.clear()
        all_rows = [dict(r) for r in conn.execute("SELECT * FROM steps WHERE scope_id=? ORDER BY step_id", (sid,)).fetchall()]
        sc_row = dict(bus.scope_get(conn, sid))
        dispatched = sync_baton._drive_ready_pending(fake_ctx, conn, sc_row, sid, all_rows)
        assert len(dispatched) == 4, f"Expected all 4 Wave-1 specialists in parallel, got {dispatched}"
        assert set(dispatched) == {r["step_id"] for r in rows[1:5]}
    finally:
        conn.close()
        bus.close_pooled(str(db))


def test_r7_wave_dependent_shared_file_does_not_trigger_overlap_collapse(tmp_path: Path) -> None:
    """Sequential Wave-0 -> Wave-2 steps editing the same file are NOT a concurrent write race."""
    proj = tmp_path / "seq"
    proj.mkdir()
    wave_steps = [
        {"name": "foundation", "role": "architect", "paths": ["app/index.html", "app/config.js"], "objective": "shell"},
        {"name": "engine", "role": "coder", "paths": ["app/engine.js"], "depends_on_indices": [0], "objective": "sim"},
        {"name": "audio", "role": "coder", "paths": ["app/audio.js"], "depends_on_indices": [0], "objective": "sfx"},
        {"name": "wiring", "role": "coder", "paths": ["app/index.html", "app/main.js"], "depends_on_indices": [0, 1, 2], "objective": "wire"},
    ]
    roots = tgate.disjoint_write_roots(wave_steps)
    assert len(roots) >= 3, roots
    adm = tgate.admit_topology(project_root=proj, steps=wave_steps)
    assert adm.tier == "tier_2" and adm.collapse_to_pair is False


def test_r7_hive_scope_schema_declares_step_properties_within_cold_budget() -> None:
    props = schemas.HIVE_SCOPE["parameters"]["properties"]["steps"]["items"]["properties"]
    for key in ("name", "role", "objective", "paths", "review_paths", "depends_on_indices", "depends_on"):
        assert key in props, f"steps.items.properties missing {key!r}"
    full_len = len(json.dumps(schemas.ALL_SCHEMAS, separators=(",", ":")))
    assert full_len <= 14_000, f"cold schema budget exceeded: {full_len}"


def test_r7_steps_counter_tracks_every_read_write_tool_call_and_wrapped_batch() -> None:
    """Replay a real multi-tool trajectory: 7 LLM turns + 10 read/write/patch/terminal calls
    in state.db + a live 3-call wrapped batch -> steps MUST reflect every tool execution (13).
    """
    sid = "sess-r7-steps"
    root = "sw-r7-steps"
    with telemetry_store.LIVE_TELEMETRY_LOCK:
        telemetry_store.LIVE_TELEMETRY.clear()
    try:
        # 1. Live single tool calls tick tool_calls AND steps immediately.
        ent = telemetry_store._telemetry_entry(root, root, 1, sid)
        ent["calls"] = 1
        ent["steps"] = 1
        telemetry_store._telemetry_bump_tool_call(sid, tool_kind="read_file")
        telemetry_store._telemetry_bump_tool_call(sid, tool_kind="write_file")
        telemetry_store._telemetry_bump_tool_call(sid, tool_kind="patch")
        live_snap = telemetry_store.get_live_telemetry(root)
        assert live_snap["sessions"][sid]["tool_calls"] == 3
        assert live_snap["sessions"][sid]["steps"] == 3

        # 2. Wrapped 3-call batch via post_tool adds all 3 inner steps (not just +1).
        post_tool._record_live_tool_call_after_tool(
            sid, (root, root), "write_file", "tc-batch-1", saw_pre_tool=False, tool_count=3
        )
        live_snap2 = telemetry_store.get_live_telemetry(root)
        assert live_snap2["sessions"][sid]["tool_calls"] == 6
        assert live_snap2["sessions"][sid]["steps"] == 6

        # 3. Replay real state.db (7 assistant msgs, 10 tool msgs, tool_call_count=10) + higher live (13).
        state_conn = sqlite3.connect(":memory:")
        state_conn.execute(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, model TEXT, tool_call_count INTEGER, input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER, reasoning_tokens INTEGER, estimated_cost_usd REAL)"
        )
        state_conn.execute(
            "CREATE TABLE session_model_usage (session_id TEXT, model TEXT, input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER, reasoning_tokens INTEGER, api_call_count INTEGER, estimated_cost_usd REAL, first_seen REAL, last_seen REAL)"
        )
        state_conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT)")
        state_conn.execute("INSERT INTO sessions VALUES (?, 'deepseek-v4.1-flash', 10, 1000, 2000, 5000, 0, 0, 0.0)", (sid,))
        state_conn.execute("INSERT INTO session_model_usage VALUES (?, 'deepseek-v4.1-flash', 1000, 2000, 5000, 0, 0, 7, 0.0, 1.0, 2.0)", (sid,))
        for _ in range(7):
            state_conn.execute("INSERT INTO messages (session_id, role) VALUES (?, 'assistant')", (sid,))
        for _ in range(10):
            state_conn.execute("INSERT INTO messages (session_id, role) VALUES (?, 'tool')", (sid,))
        state_conn.commit()

        bus_conn = sqlite3.connect(":memory:")
        bus_conn.execute("CREATE TABLE scopes (scope_id TEXT PRIMARY KEY, root_swarm_id TEXT)")
        bus_conn.execute("INSERT INTO scopes VALUES (?, ?)", (root, root))
        bus_conn.commit()

        res = telemetry_shared.collect_room_telemetry(
            bus_conn,
            state_conn,
            root,
            [root],
            roster_rows=[{"scope_id": root, "child_session": sid, "tip_session_id": sid}],
            extra_live_payloads=[{"sessions": {sid: {"calls": 7, "tool_calls": 13, "steps": 13}}}],
        )
        state_conn.close()
        bus_conn.close()

        canon = res["by_canonical"][sid]
        assert canon["calls"] == 7
        assert canon["tool_calls"] == 13
        assert canon["steps"] == 13
    finally:
        with telemetry_store.LIVE_TELEMETRY_LOCK:
            telemetry_store.LIVE_TELEMETRY.clear()
        post_tool._cancel_trailing_delta_timers()
