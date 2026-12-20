"""Wave 2D (v31) tests: Board API v3, WS transport, sharded sidecars, ui_placement, /fork & /flamegraph."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

_PLUGIN_DIR = Path(__file__).resolve().parent.parent


def _load_plugin_modules():
    """Import dashboard/plugin_api, board_state, and bus cleanly."""
    if str(_PLUGIN_DIR) not in sys.path:
        sys.path.insert(0, str(_PLUGIN_DIR))
    import board_state
    import bus
    from _board import projection, steps_overview
    from dashboard import plugin_api, ws_transport

    return bus, board_state, projection, steps_overview, plugin_api, ws_transport


def _seed_room(
    bus: Any,
    db_path: Path,
    *,
    scope_id: str = "sw-wave2d",
    owner: str = "sess_w2d_owner",
    closed: bool = False,
    with_approval: bool = False,
    with_steps: bool = True,
) -> None:
    conn = bus.connect(db_path)
    try:
        bus.scope_open(
            conn,
            root_swarm_id=scope_id,
            owner_session=owner,
            tier="B",
            vision_anchor="Wave 2D test mission",
            scope_id=scope_id,
        )
        now = time.time()
        if with_steps:
            conn.execute(
                "INSERT INTO steps (scope_id, name, kind, status, child_session, started_ts, ended_ts, depends_on_json) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (scope_id, "design", "lane", "done", "sess_w2d_a", now - 10.0, now - 6.0, "[]"),
            )
            step1_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO steps (scope_id, name, kind, status, child_session, started_ts, ended_ts, depends_on_json) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (scope_id, "verify", "lane", "done", "sess_w2d_b", now - 5.0, now - 1.0, json.dumps([step1_id])),
            )
            conn.execute(
                "INSERT INTO roster (scope_id, child_session, role_name, role_profile, state, started_ts, last_seen_ts) "
                "VALUES (?,?,?,?,?,?,?)",
                (scope_id, "sess_w2d_a", "builder", "coder", "done", now - 10.0, now - 6.0),
            )
            conn.execute(
                "INSERT INTO roster (scope_id, child_session, role_name, role_profile, state, started_ts, last_seen_ts) "
                "VALUES (?,?,?,?,?,?,?)",
                (scope_id, "sess_w2d_b", "verifier", "verifier", "done", now - 5.0, now - 1.0),
            )
            conn.commit()
        if with_approval:
            args = {"command": "echo deploy"}
            bus.pending_action_enqueue(
                conn,
                scope_id,
                actor_session="sess_w2d_a",
                tool_name="terminal",
                args_json=json.dumps(args),
                args_sha256="b" * 64,
                reason="needs human approval",
            )
            conn.commit()
        if closed:
            conn.execute(
                "UPDATE scopes SET state='closed', closed_ts=?, closed_by='primary' WHERE scope_id=?",
                (now, scope_id),
            )
            conn.commit()
    finally:
        conn.close()


# ── 1. ws_transport: _extract_patch_data reversibility & interaction_mode ────


def test_ws_extract_patch_data_reversibility_and_interaction_mode():
    _, _, _, _, _, ws_transport = _load_plugin_modules()
    st = {
        "git_landed_sha": "abc123def456",
        "review_receipt": {"scope_id": "sw-1", "verified": True},
        "attention_zones": {"red": [], "yellow": ["a"], "green": ["b"]},
        "interaction_mode": "room",
        "members": [{"session": "s1"}],
        "steps": [{"id": 1}],
    }
    rev_patch = ws_transport._extract_patch_data(st, ["reversibility"])
    assert rev_patch == {
        "git_landed_sha": "abc123def456",
        "review_receipt": {"scope_id": "sw-1", "verified": True},
        "attention_zones": {"red": [], "yellow": ["a"], "green": ["b"]},
    }
    mode_patch = ws_transport._extract_patch_data(st, ["interaction_mode"])
    assert mode_patch == {"interaction_mode": "room"}

    steps_patch = ws_transport._extract_patch_data(st, ["steps"])
    assert "git_landed_sha" not in steps_patch
    assert "interaction_mode" not in steps_patch


# ── 2. ws_transport & projection: sharded sidecar stat invalidation ──────────


def test_sidecar_dir_stat_sig_detects_shards_and_legacy(tmp_path: Path):
    _, board_state, projection, _, _, ws_transport = _load_plugin_modules()
    bus_path = tmp_path / "swarm_bus.db"
    bus_path.write_bytes(b"")

    sig0 = ws_transport._lightweight_rev_sig(bus_path, board_state, "sw-1")
    psig0 = projection._sidecar_dir_stat_sig(tmp_path)

    # Unrelated JSON file must not disturb shard signature
    (tmp_path / "other.json").write_text('{"x": 1}', encoding="utf-8")
    assert ws_transport._lightweight_rev_sig(bus_path, board_state, "sw-1") == sig0
    assert projection._sidecar_dir_stat_sig(tmp_path) == psig0

    # New shard file live_state.<pid>.<epoch>.json invalidates both WS & projection sigs
    shard = tmp_path / "live_state.4242.bootA.json"
    shard.write_text('{"rev": 1}', encoding="utf-8")
    sig1 = ws_transport._lightweight_rev_sig(bus_path, board_state, "sw-1")
    psig1 = projection._sidecar_dir_stat_sig(tmp_path)
    assert sig1 != sig0
    assert psig1 != psig0

    # Updating the shard invalidates again
    shard.write_text('{"rev": 2, "extra": true}', encoding="utf-8")
    sig2 = ws_transport._lightweight_rev_sig(bus_path, board_state, "sw-1")
    psig2 = projection._sidecar_dir_stat_sig(tmp_path)
    assert sig2 != sig1
    assert psig2 != psig1

    # Legacy live_state.json also invalidates
    (tmp_path / "live_state.json").write_text('{"rev": 3}', encoding="utf-8")
    sig3 = ws_transport._lightweight_rev_sig(bus_path, board_state, "sw-1")
    assert sig3 != sig2


# ── 3. ws_transport: patch omits telemetry when tele_changed is False ────────


def test_ws_events_omits_telemetry_when_unchanged(monkeypatch):
    _, board_state, _, _, plugin_api, ws_transport = _load_plugin_modules()

    class _FakeHub:
        def __init__(self):
            self.q = None

        def get_rev(self, room=""):
            return 0

        def subscribe(self, root_swarm_id=None, loop=None, queue_maxsize=512):
            self.q = asyncio.Queue()
            return "sub-1", self.q

        def unsubscribe(self, sub_id):
            pass

    fake_hub = _FakeHub()

    class _FakeWS:
        def __init__(self):
            self.headers = {"origin": "http://localhost:8787"}
            self.sent: list[dict[str, Any]] = []
            self._recv_count = 0

        async def accept(self):
            pass

        async def close(self, code=1000):
            pass

        async def send_json(self, data):
            self.sent.append(data)

        async def receive_json(self):
            await asyncio.sleep(0.05)
            self._recv_count += 1
            if self._recv_count == 1:
                fake_hub.q.put_nowait({"type": "step.updated", "root_swarm_id": "sw-ws", "scope_id": "sw-ws"})
                return {"type": "noop"}
            if self._recv_count == 2:
                fake_hub.q.put_nowait({"type": "step.updated", "root_swarm_id": "sw-ws", "scope_id": "sw-ws"})
                return {"type": "noop"}
            raise ws_transport.WebSocketDisconnect()

    bundles = [
        (
            {
                "ok": True,
                "rev": "1",
                "live_rev": 1,
                "slice_revs": {"steps": "a", "reversibility": "r1"},
                "root_swarm": {"id": "sw-ws"},
                "steps": [{"id": 1}],
                "git_landed_sha": "",
                "interaction_mode": "pyramid",
            },
            {"ok": True, "totals": {"calls": 1, "tool_calls": 0, "proc": 100, "cost": 0.01, "cacheHitRate": 0.0}, "members": []},
            None,
            set(),
        ),
        (
            {
                "ok": True,
                "rev": "2",
                "live_rev": 2,
                "slice_revs": {"steps": "b", "reversibility": "r2"},
                "root_swarm": {"id": "sw-ws"},
                "steps": [{"id": 1, "status": "done"}],
                "git_landed_sha": "deadbeef",
                "review_receipt": {"verified": True},
                "attention_zones": {"red": [], "yellow": [], "green": ["ok"]},
                "interaction_mode": "pyramid",
            },
            {"ok": True, "totals": {"calls": 1, "tool_calls": 0, "proc": 100, "cost": 0.01, "cacheHitRate": 0.0}, "members": []},
            None,
            set(),
        ),
        (
            {
                "ok": True,
                "rev": "3",
                "live_rev": 3,
                "slice_revs": {"steps": "b", "reversibility": "r2"},
                "root_swarm": {"id": "sw-ws"},
                "steps": [{"id": 1, "status": "done"}],
                "git_landed_sha": "deadbeef",
                "interaction_mode": "pyramid",
            },
            {"ok": True, "totals": {"calls": 2, "tool_calls": 1, "proc": 250, "cost": 0.02, "cacheHitRate": 0.5}, "members": []},
            None,
            set(),
        ),
    ]
    call_idx = {"i": 0}

    def _fake_bundle(*args, **kwargs):
        idx = min(call_idx["i"], len(bundles) - 1)
        call_idx["i"] += 1
        return bundles[idx]

    monkeypatch.setattr(ws_transport._auth, "_host_attested", lambda ws: True)
    monkeypatch.setattr(
        ws_transport._auth,
        "_resolve_viewer_and_aliases",
        lambda view, viewer, stored: ("sess_ws", ("sess_ws",), "", False),
    )
    monkeypatch.setattr(ws_transport._auth, "_board_state", lambda: board_state)
    monkeypatch.setattr(ws_transport._auth, "_event_hub", lambda b: (fake_hub, None))
    monkeypatch.setattr(ws_transport._auth, "_resolve_viewer_db", lambda aliases, swarm_ref="": (None, "", False))
    monkeypatch.setattr(ws_transport._auth, "WS_COALESCE_S", 0.0)
    monkeypatch.setattr(ws_transport, "_ws_compute_bundle", _fake_bundle)

    ws = _FakeWS()
    asyncio.run(ws_transport.ws_events(ws, viewer="sess_ws", swarm="sw-ws"))

    assert len(ws.sent) >= 3, ws.sent
    assert ws.sent[0]["type"] == "hello"
    patch1 = ws.sent[1]
    assert patch1["type"] == "patch"
    assert "telemetry" not in patch1, "unchanged telemetry must be omitted from patch"
    assert patch1["data"]["git_landed_sha"] == "deadbeef"
    assert patch1["data"]["review_receipt"] == {"verified": True}

    patch2 = ws.sent[2]
    assert patch2["type"] == "patch"
    assert "telemetry" in patch2, "changed telemetry must be pushed on patch"
    assert patch2["telemetry"]["totals"]["calls"] == 2

    # Ensure plugin_api re-export stays intact
    assert callable(plugin_api._extract_patch_data)


# ── 4. steps_overview: checks_total includes pending checks ──────────────────


def test_steps_overview_checks_total_includes_pending():
    _, _, _, steps_overview, _, _ = _load_plugin_modules()
    res = steps_overview._compute_mission_phase(
        now=100.0,
        run_status="running",
        scope_cancelled=False,
        steps=[],
        steps_done=0,
        steps_total=2,
        bb_checks={"summary": {"passed": 1, "failed": 1, "pending": 2, "total": 4}},
        bb_reviews=[],
        members=[],
        summary_progress={},
        active_row={"created_ts": 50.0},
        goal="test checks",
    )
    assert res["checks_passed"] == 1
    assert res["checks_failed"] == 1
    assert res["checks_pending"] == 2
    assert res["checks_total"] == 4

    # When total is omitted, derive passed + failed + pending
    res_no_total = steps_overview._compute_mission_phase(
        now=100.0,
        run_status="running",
        scope_cancelled=False,
        steps=[],
        steps_done=0,
        steps_total=2,
        bb_checks={"summary": {"passed": 1, "failed": 0, "pending": 3}},
        bb_reviews=[],
        members=[],
        summary_progress={},
        active_row={"created_ts": 50.0},
        goal="test checks",
    )
    assert res_no_total["checks_total"] == 4
    assert res_no_total["checks_pending"] == 3


# ── 5. projection: missions/all guard, pending_approvals & ui_placement ──────


def test_projection_never_passes_all_to_mission_root(tmp_path: Path, monkeypatch):
    bus, _, projection, _, _, _ = _load_plugin_modules()
    db_path = tmp_path / "swarm_bus.db"
    _seed_room(bus, db_path, scope_id="sw-real-root", owner="sess_w2d_owner")

    seen_mission_args: list[Any] = []
    seen_metrics_scopes: list[str] = []

    class _FakeBrain:
        @staticmethod
        def mission_root(bus_root, scope_id):
            seen_mission_args.append(scope_id)
            return tmp_path / "missions" / str(scope_id)

        @staticmethod
        def brain_dir(project_root, scope_id=None):
            return Path(project_root) / ".swarm" / "brain"

        @staticmethod
        def read_ledger(project_root):
            return []

    monkeypatch.setattr(projection, "_brain_modules", lambda: [_FakeBrain()])
    monkeypatch.setattr(
        projection,
        "_scope_metrics_payload",
        lambda conn, sid: (seen_metrics_scopes.append(sid) or {}),
    )

    # Direct _build_brain_slice("all") guard
    direct = projection._build_brain_slice(None, "all", {}, {}, [])
    assert direct["mission_root"] == ""
    assert "all" not in seen_mission_args

    # Full state_payload(..., scope_id="all") must pass concrete root_swarm_id
    conn = bus.connect(db_path)
    try:
        out = projection.state_payload(conn, "sw-real-root", viewer="sess_w2d_owner", scope_id="all")
    finally:
        conn.close()
    assert out["ok"] is True
    assert "all" not in seen_mission_args
    assert "all" not in seen_metrics_scopes
    assert "sw-real-root" in seen_metrics_scopes
    assert "missions" not in out["brain"]["mission_root"] or not out["brain"]["mission_root"].rstrip("/\\").endswith("all")


def test_projection_pending_approvals_closed_scope_filter(tmp_path: Path):
    bus, _, projection, _, _, _ = _load_plugin_modules()
    open_db = tmp_path / "open.db"
    closed_db = tmp_path / "closed.db"
    _seed_room(bus, open_db, scope_id="sw-open", owner="sess_open", closed=False, with_approval=True)
    _seed_room(bus, closed_db, scope_id="sw-closed", owner="sess_closed", closed=True, with_approval=True)

    c_open = bus.connect(open_db)
    try:
        st_open = projection.state_payload(c_open, "sw-open", viewer="sess_open")
    finally:
        c_open.close()
    assert len(st_open["pending_approvals"]) == 1
    assert len(st_open["awaiting"]["pending_approvals"]) == 1
    assert st_open["overview"]["needs_you"] is True

    c_closed = bus.connect(closed_db)
    try:
        st_closed = projection.state_payload(c_closed, "sw-closed", viewer="sess_closed")
    finally:
        c_closed.close()
    assert st_closed["pending_approvals"] == []
    assert st_closed["awaiting"]["pending_approvals"] == []
    assert st_closed["awaiting"]["total"] == 0
    assert st_closed["overview"]["needs_you"] is False


def test_projection_ui_prefs_ui_placement(monkeypatch):
    _, _, projection, _, _, _ = _load_plugin_modules()
    from _board import room_auth

    # Default is always 'sidecar' when no plugin config overrides it
    monkeypatch.setattr(room_auth, "_plugin_modules", lambda: [])
    assert projection._ensure_ui_placement_pref({})["ui_placement"] == "sidecar"
    assert projection._ensure_ui_placement_pref({"ui_placement": "bogus"})["ui_placement"] == "sidecar"

    # Valid explicit values pass through
    for valid in ("sidecar", "composer", "chat"):
        assert projection._ensure_ui_placement_pref({"ui_placement": valid})["ui_placement"] == valid

    # Reads from plugin context / config when missing from ui_prefs
    class _FakeCtx:
        def __init__(self, val):
            self._val = val

        def get_config(self, key, default=None):
            return self._val if key == "ui_placement" else default

    class _FakeMod:
        def __init__(self, val):
            self._PLUGIN_CTX = _FakeCtx(val)

    monkeypatch.setattr(room_auth, "_plugin_modules", lambda: [_FakeMod("chat")])
    assert projection._resolve_ui_placement_pref() == "chat"
    assert projection._ensure_ui_placement_pref({})["ui_placement"] == "chat"

    monkeypatch.setattr(room_auth, "_plugin_modules", lambda: [_FakeMod("invalid-val")])
    assert projection._resolve_ui_placement_pref() == "sidecar"


# ── 6. plugin_api: /fork and /flamegraph payload contract ────────────────────


def test_plugin_api_flamegraph_and_fork_normalizers():
    _, _, _, _, plugin_api, _ = _load_plugin_modules()

    fg_in = {
        "ok": True,
        "spans": [
            {"span_id": "step:1", "parent_id": None, "title": "build", "start_ms": 0, "dur_ms": 420, "tokens": 1200},
            {"span_id": "span:2", "parent_id": "step:1", "name": "terminal", "start_ms": 10.4, "dur_ms": 180.6, "tokens": 50},
        ],
    }
    fg_out = plugin_api._normalize_flamegraph_payload(fg_in)
    assert fg_out["spans"][0]["duration_ms"] == 420
    assert fg_out["spans"][0]["dur_ms"] == 420
    assert fg_out["spans"][1]["title"] == "terminal"
    assert fg_out["spans"][1]["parent_id"] == "step:1"
    assert fg_out["spans"][1]["start_ms"] == 10
    assert fg_out["spans"][1]["duration_ms"] == 181
    assert fg_out["spans"][1]["tokens"] == 50

    fg_err = {"ok": False, "error": "boom"}
    assert plugin_api._normalize_flamegraph_payload(fg_err) is fg_err

    fk_out = plugin_api._normalize_fork_payload({"ok": True, "forked_scope_id": "sw-fork-1"})
    assert fk_out["forked_scope_id"] == "sw-fork-1"
    assert fk_out["fork_scope_id"] == "sw-fork-1"

    fk_alias = plugin_api._normalize_fork_payload({"ok": True, "scope_id": "sw-fork-2"})
    assert fk_alias["forked_scope_id"] == "sw-fork-2"
    assert fk_alias["fork_scope_id"] == "sw-fork-2"

    fk_err = {"ok": False, "error": "forbidden"}
    assert plugin_api._normalize_fork_payload(fk_err) is fk_err


def test_plugin_api_http_flamegraph_and_fork_end_to_end(tmp_path: Path, monkeypatch):
    fastapi = pytest.importorskip("fastapi")
    testclient = pytest.importorskip("fastapi.testclient")

    bus, board_state, _, _, plugin_api, _ = _load_plugin_modules()
    db_path = tmp_path / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _seed_room(bus, db_path, scope_id="sw-api2d", owner="sess_api_owner")

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SWARM_BUS_DB", str(db_path))
    monkeypatch.setattr(plugin_api._auth, "_authenticated_session", lambda req: "sess_api_owner")
    monkeypatch.setattr(plugin_api._auth, "_host_attested", lambda req: True)
    monkeypatch.setattr(plugin_api._auth, "_bus_db", lambda: db_path)
    monkeypatch.setattr(plugin_api._auth, "_bus_module", lambda: bus)
    monkeypatch.setattr(plugin_api._auth, "_board_state", lambda: board_state)

    app = fastapi.FastAPI()

    @app.middleware("http")
    async def _attach_session(request, call_next):
        request.state.session = "sess_api_owner"
        return await call_next(request)

    app.include_router(plugin_api.router, prefix="/api/plugins/hermes-swarm")
    client = testclient.TestClient(app)

    fg_resp = client.get(
        "/api/plugins/hermes-swarm/flamegraph",
        params={"viewer": "sess_api_owner", "swarm": "sw-api2d", "scope_id": "sw-api2d"},
    )
    assert fg_resp.status_code == 200, fg_resp.text
    fg_data = fg_resp.json()
    assert fg_data["ok"] is True
    assert len(fg_data["spans"]) == 2
    for sp in fg_data["spans"]:
        for key in ("title", "parent_id", "start_ms", "dur_ms", "duration_ms", "tokens"):
            assert key in sp, sp
        assert sp["duration_ms"] == sp["dur_ms"]
    assert fg_data["spans"][1]["parent_id"] == fg_data["spans"][0]["span_id"]

    fk_resp = client.post(
        "/api/plugins/hermes-swarm/fork",
        json={
            "viewer": "sess_api_owner",
            "stored_session": "sess_api_owner",
            "swarm": "sw-api2d",
            "scope_id": "sw-api2d",
            "at_seq": 0,
            "steer_note": "try alt path",
        },
    )
    assert fk_resp.status_code == 200, fk_resp.text
    fk_data = fk_resp.json()
    assert fk_data["ok"] is True
    assert fk_data["forked_scope_id"]
    assert fk_data["fork_scope_id"] == fk_data["forked_scope_id"]
