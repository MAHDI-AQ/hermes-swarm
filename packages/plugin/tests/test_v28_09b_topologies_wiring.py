"""Wave 28.9B topology wiring & CriticalSteps telemetry UI focused tests.

Covers:
  * runner outer-loop selects explicit/auto topology, builds the canonical plan, and
    persists ``critical_steps`` / ``total_steps`` / ``parallel_speedup_factor`` into
    ``runtime_kv`` + ``loop_spec`` and the step-completion result;
  * ``_board/graph_timeline.py`` exposes the same CriticalSteps telemetry on
    ``graph_payload.timeline`` (and top-level / return values);
  * ``/swarm --mode <mode>`` parses aliases, rejects unknown modes, carries the mode
    into the fused launch, persists it on the scope, and appears in ``/swarm status``
    and ``/swarm why``;
  * the bundled desktop overview chrome renders the topology/CriticalSteps badge.
"""

from __future__ import annotations

import contextlib
import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
outer_loop = load("_runner.outer_loop")
commands = load("commands")
board_state = load("board_state")
topo = load("_protocols.topologies")

PLUGIN_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = PLUGIN_DIR.parent.parent
DESKTOP_SRC = REPO_ROOT / "packages" / "desktop" / "src" / "07a-overview-chrome.js"
DESKTOP_BUNDLE = REPO_ROOT / "packages" / "desktop" / "plugin.js"


class _FakeCtx:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict, str]] = []
        self.injected: list[tuple[str, str]] = []
        self.status_payload: dict = {}

    def session_cwd(self) -> str:
        return str(Path.cwd())

    def get_config(self, key: str, default=None):
        return default

    def dispatch_tool(self, name: str, args: dict | None = None, *, session_id: str = "", **_kw) -> str:
        self.calls.append((name, dict(args or {}), session_id))
        if name == "hive_scope" and (args or {}).get("action") == "launch":
            return json.dumps(
                {
                    "ok": True,
                    "scope_id": "sw-launch-09b",
                    "profile": {"profile": "P5", "seats": 5},
                    "team": {"lanes": ["backend", "qa"], "judges": ["verifier"]},
                    "plan": {"created_step_ids": [1, 2]},
                    "preflight": {"has_git": True},
                    "dispatch": {"ok": True},
                }
            )
        if name == "hive_scope" and (args or {}).get("action") == "status":
            return json.dumps(self.status_payload or {"ok": False, "error": "no swarm"})
        return json.dumps({"ok": True})

    def inject_message(self, content: str, *, session_key: str = "", **_kw) -> bool:
        self.injected.append((session_key, content))
        return True


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(home / "plugin-data"))
    for var in (
        "HERMES_SWARM_PROJECT_STORAGE",
        "HERMES_CONVERSATION_ID",
        "HERMES_SESSION_CONVERSATION_ID",
        "SWARM_WORKSPACE_ROOT",
        "HERMES_SESSION_CWD",
        "HERMES_SWARM_DB",
        "HERMES_SWARM_BUS_DB",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    db = bus.db_path()
    conn = bus.connect(db)
    root = f"sw_28_09b_{uuid.uuid4().hex[:8]}"
    try:
        yield SimpleNamespace(home=home, tmp=tmp_path, db=db, conn=conn, root=root)
    finally:
        with contextlib.suppress(Exception):
            board_state.clear_slice_cache()
        with contextlib.suppress(Exception):
            bus.close_pooled(db)
        commands._RUN_INTERACTION_OVERRIDE.clear()


def _open_scope(env, *, loop_spec=None, goal="Wave 28.9B wiring") -> str:
    bus.scope_open(
        env.conn,
        root_swarm_id=env.root,
        owner_session="owner-09b",
        tier="B",
        vision_anchor=goal,
        scope_id=env.root,
        loop_spec=loop_spec or {},
    )
    bus.roster_upsert(env.conn, env.root, "owner-09b", role_name="coordinator", role_profile="coordinator", parent_session="owner-09b")
    return env.root


# ── outer_loop wiring ────────────────────────────────────────────────────────
def test_outer_loop_explicit_topology_plan_and_critical_metrics_persist(env):
    root = _open_scope(env, loop_spec={"topology": "parallel"})
    steps = [
        bus.step_create(env.conn, root, name="shard-a", role_profile="coder"),
        bus.step_create(env.conn, root, name="shard-b", role_profile="coder"),
        bus.step_create(env.conn, root, name="shard-c", role_profile="coder"),
    ]
    state = outer_loop.record_topology_telemetry(env.conn, bus.scope_get(env.conn, root), [
        bus.step_get(env.conn, root, sid) for sid in steps
    ])
    assert state["topology"] == "parallel"
    assert state["critical_steps"] == 1.0
    assert state["total_steps"] == 3.0
    assert state["parallel_speedup_factor"] == 3.0
    assert state["plan"]["topology"] == "parallel"

    metrics = bus.runtime_kv_get(env.conn, root, "scope_metrics", default={}) or {}
    assert metrics["critical_steps"] == 1.0
    assert metrics["total_steps"] == 3.0
    assert metrics["parallel_speedup_factor"] == 3.0
    assert metrics["topology"] == "parallel"
    assert (bus.runtime_kv_get(env.conn, root, "topology_plan", default={}) or {}).get("topology") == "parallel"
    loop_spec = json.loads((bus.scope_get(env.conn, root) or {}).get("loop_spec_json") or "{}")
    assert loop_spec["topology"] == "parallel"
    assert loop_spec["selected_topology"] == "parallel"


def test_outer_loop_auto_selection_uses_dag_shape_and_dependencies(env):
    root = _open_scope(env, loop_spec={"topology": "auto"})
    s1 = bus.step_create(env.conn, root, name="a", role_profile="coder")
    s2 = bus.step_create(env.conn, root, name="b", role_profile="coder")
    s3 = bus.step_create(env.conn, root, name="c", role_profile="coder")
    scope = bus.scope_get(env.conn, root)
    steps = [bus.step_get(env.conn, root, sid) for sid in (s1, s2, s3)]
    auto = outer_loop.select_scope_topology(env.conn, scope, steps)
    assert auto["mode"] == "parallel"
    assert auto["explicit"] in (False, "auto")
    # A linear chain (width 1) under auto becomes sequential with critical == total.
    seq_root = f"{root}_seq"
    bus.scope_open(
        env.conn, root_swarm_id=seq_root, owner_session="owner-09b", tier="B",
        vision_anchor="Linear chain", scope_id=seq_root, loop_spec={"topology": "auto"},
    )
    t1 = bus.step_create(env.conn, seq_root, name="a", role_profile="coder")
    t2 = bus.step_create(env.conn, seq_root, name="b", role_profile="coder", depends_on=[t1])
    t3 = bus.step_create(env.conn, seq_root, name="c", role_profile="coder", depends_on=[t2])
    seq_steps = [bus.step_get(env.conn, seq_root, sid) for sid in (t1, t2, t3)]
    seq_state = outer_loop.record_topology_telemetry(env.conn, bus.scope_get(env.conn, seq_root), seq_steps)
    assert seq_state["topology"] == "sequential"
    assert seq_state["critical_steps"] == 3.0
    assert seq_state["total_steps"] == 3.0
    assert seq_state["parallel_speedup_factor"] == 1.0


def test_on_step_completed_exposes_telemetry_in_result(env):
    root = _open_scope(env, loop_spec={"topology": "parallel"})
    s1 = bus.step_create(env.conn, root, name="lane-1", role_profile="coder")
    s2 = bus.step_create(env.conn, root, name="lane-2", role_profile="coder")
    bus.step_mark_done(env.conn, root, s1, status="done")
    res = outer_loop.on_step_completed(_FakeCtx(), env.conn, root, s1)
    assert res.get("ok") is True
    assert res.get("topology") == "parallel"
    assert res.get("critical_steps") == 1.0
    assert res.get("total_steps") == 2.0
    assert res.get("parallel_speedup_factor") == 2.0
    assert isinstance(res.get("topology_plan"), dict)
    assert res["topology_plan"]["topology"] == "parallel"


# ── board graph timeline telemetry ───────────────────────────────────────────
def test_graph_timeline_exposes_critical_steps_telemetry(env):
    root = _open_scope(env, loop_spec={"topology": "parallel"})
    a = bus.step_create(env.conn, root, name="fan-1", role_profile="coder")
    b = bus.step_create(env.conn, root, name="fan-2", role_profile="coder")
    c = bus.step_create(env.conn, root, name="fan-3", role_profile="coder")
    g = bus.step_create(env.conn, root, name="gather", role_profile="synthesizer", depends_on=[a, b, c])
    for sid in (a, b, c):
        bus.step_mark_done(env.conn, root, sid, status="done")
    board_state.clear_slice_cache()
    payload = board_state.state_payload(env.conn, root, viewer="owner-09b", scope_id=root)
    graph = payload["graph"]
    tl = graph["timeline"]
    assert tl["critical_steps"] == 2.0
    assert tl["total_steps"] == 4.0
    assert tl["parallel_speedup_factor"] == 2.0
    assert graph["critical_telemetry"]["critical_steps"] == 2.0
    assert graph["critical_telemetry"]["mode"] == "parallel"


# ── /swarm --mode + status/why exposure ─────────────────────────────────────
def test_swarm_mode_flag_parsing_alias_validation_and_launch_carry(env):
    ctx = _FakeCtx()
    handler = commands._make_swarm_launch_handler(ctx)
    confirm = handler("--mode parallel", session_id="sess-mode-09b")
    assert "parallel" in confirm and "add a goal" in confirm
    bad = handler("--mode quantum ship it", session_id="sess-mode-09b")
    assert "unknown topology" in bad and "parallel" in bad and "blackboard" in bad
    assert not ctx.calls

    out = handler("--mode pyramid build the settings page", session_id="sess-mode-09b")
    assert "Pinned CLI preference" in out and "hierarchical" in out
    # Wave 29.3: --mode is a pinned CLI preference carried into the Primary dispatch, not a
    # Python-decided launch/spawn.
    assert not ctx.calls
    assert ctx.injected and "hierarchical" in ctx.injected[-1][1]
    content = ctx.injected[-1][1]
    assert "<workspace_facts>" in content and "cli:--mode" in content
    assert "hive_scope(action='launch'" in content


def test_swarm_mode_persists_on_scope_and_status_why_show_telemetry(env):
    session = "sess-status-09b"
    db = bus.db_path_for_owner(session)
    conn = bus.connect(db)
    root = env.root
    try:
        bus.scope_open(
            conn, root_swarm_id=root, owner_session=session, tier="B",
            vision_anchor="Parallel sharding", scope_id=root, loop_spec={},
        )
        bus.roster_upsert(conn, root, "owner-09b", role_name="coordinator", role_profile="coordinator", parent_session=session)
        s1 = bus.step_create(conn, root, name="shard-1", role_profile="coder")
        s2 = bus.step_create(conn, root, name="shard-2", role_profile="coder")
        steps = [bus.step_get(conn, root, sid) for sid in (s1, s2)]
        assert commands._persist_scope_topology(session, root, "parallel") is True
        outer_loop.record_topology_telemetry(conn, bus.scope_get(conn, root), steps)
        conn.commit()

        ctx = _FakeCtx()
        ctx.status_payload = {
            "ok": True,
            "scope_id": root,
            "goal_preview": "Parallel sharding",
            "state": "open",
            "counts": {"pending": 2},
            "steps_total": 2,
            "members": [],
            "awaiting": {"needs_you": False, "total": 0},
        }
        handler = commands._make_swarm_launch_handler(ctx)
        status = handler("status", session_id=session)
        assert "Topology" in status and "parallel" in status
        assert "critical_steps" in status and "total_steps" in status
        assert "parallel_speedup_factor" in status

        why = handler("why", session_id=session)
        assert "topology" in why and "parallel" in why
        assert "critical_steps" in why and "parallel_speedup_factor" in why
    finally:
        with contextlib.suppress(Exception):
            bus.close_pooled(db)


# ── desktop chrome display ───────────────────────────────────────────────────
def test_desktop_overview_chrome_displays_critical_steps_telemetry():
    src = DESKTOP_SRC.read_text(encoding="utf-8")
    for key in ("critical_steps", "total_steps", "parallel_speedup_factor", "TopologyTelemetryBadge"):
        assert key in src, key
    bundle = DESKTOP_BUNDLE.read_text(encoding="utf-8")
    assert "hsw-topology-telemetry" in bundle
    assert "CriticalSteps speedup telemetry" in bundle
