"""v8.1.0 Realtime Speed, Graph Cluster Synthesis, EventHub Non-Blocking, Warm Promotion & Zero-Brand Brownfield Suite."""

from __future__ import annotations

import json
import re
import sys
import threading
import time
from pathlib import Path

import pytest
from _kit import load

bus = load("bus")
event_hub = load("event_hub")
loop_driver = load("loop_driver")
tools = load("tools")
init = load("__init__")
board_state = load("board_state")
plugin_api = load("dashboard.plugin_api")

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent


class _FakeCtx:
    def __init__(self, config: dict | None = None):
        self.config = config or {}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.unload_callbacks: list[object] = []
        self.injected: list[tuple[str, str]] = []

    def register_tool(self, *, name, toolset, schema, handler):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def on_unload(self, fn):
        self.unload_callbacks.append(fn)

    def inject_message(self, content, *, session_key=""):
        self.injected.append((session_key, content))
        return True


@pytest.fixture
def v81_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx({"claims_enforce": "refuse", "max_members": 8})
    init.register(ctx)
    tools.set_ctx(ctx)
    conn = bus.connect(db)
    yield tmp_path, db, conn, ctx
    bus.close_pooled(db)
    event_hub.EVENT_HUB.shutdown()
    loop_driver.shutdown_runtime()


def test_v81_ws_bundle_speed_and_slim_payload(v81_env):
    _, _, conn, _ = v81_env
    sid = "sw-v81perf"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_p", tier="C", vision_anchor="Perf", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_p", role_name="coordinator", role_profile="coordinator", parent_session="prim_p")
    bus.roster_upsert(conn, sid, "m_core", role_name="core", role_profile="coder", parent_session="coord_p")
    bus.roster_upsert(conn, sid, "m_ui", role_name="ui", role_profile="designer", parent_session="coord_p")
    bus.roster_upsert(conn, sid, "m_ver", role_name="verifier", role_profile="verifier", parent_session="coord_p")
    st_c = bus.step_create(conn, sid, name="core", role_profile="coder", work_packet={"objective": "Build core", "workstream": "Core"})
    bus.step_claim_cas(conn, sid, "m_core", role_name="core", step_id=st_c)

    long_body = "X" * 3200
    conn.execute(
        "INSERT INTO artifacts (scope_id, step_id, attempt, name, type, body, meta_json, producer_session, created_ts) VALUES (?, ?, 1, 'ev1', 'evidence', ?, ?, 'm_core', ?)",
        (sid, st_c, long_body, json.dumps({"cmd": "pytest", "long": "Y" * 500}), time.time()),
    )
    conn.execute(
        "INSERT INTO artifacts (scope_id, step_id, attempt, name, type, body, meta_json, producer_session, created_ts) VALUES (?, ?, 1, 'del1', 'scope_digest', ?, ?, 'coord_p', ?)",
        (sid, st_c, long_body, json.dumps({"summary": "Z" * 500}), time.time()),
    )
    conn.commit()

    event_hub.stream_set_thinking("m_core", "Long thinking " * 250, root_swarm_id=sid, scope_id=sid)
    try:
        # Cold call warms O(1) sibling caches; warm call must stay well under 120ms.
        plugin_api._ws_compute_bundle(
            board_state,
            eff_viewer="prim_p",
            root_ref=sid,
            req_scope_id="all",
            watched_session="",
            last_tx_head=0,
            include_tools=True,
        )
        t0 = time.perf_counter()
        st, _, _, _ = plugin_api._ws_compute_bundle(
            board_state,
            eff_viewer="prim_p",
            root_ref=sid,
            req_scope_id="all",
            watched_session="",
            last_tx_head=0,
            include_tools=True,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert elapsed_ms < 120.0, f"Expected warm _ws_compute_bundle < 120ms, got {elapsed_ms:.2f}ms"
        assert st["ok"] is True

        arts = {a["name"]: a for a in st["artifacts"]}
        assert arts["ev1"]["truncated"] is True and len(arts["ev1"]["body"]) <= 200
        assert arts["del1"]["truncated"] is True and len(arts["del1"]["body"]) <= 400

        m_core = next(m for m in st["members"] if m["session"] == "m_core")
        ls = m_core["live_stream"]
        assert ls is not None
        assert "thinking_text" not in ls and "assistant_draft" not in ls
        assert int(ls["stream_gen"]) >= 1 and ls["phase"] == "thinking"
    finally:
        event_hub.stream_clear("m_core", root_swarm_id=sid, scope_id=sid)


def test_v81_graph_unclustered_workers_and_slice_revs(v81_env):
    _, _, conn, _ = v81_env
    sid = "sw-v81graph"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_g", tier="B", vision_anchor="Graph", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_g", role_name="coordinator", role_profile="coordinator", parent_session="prim_g")
    # Only a coordinator step exists; 3 active workers have zero worker steps yet (exact Volt Cascade startup state).
    st_coord = bus.step_create(conn, sid, name="coordinator", role_profile="coordinator", work_packet={"objective": "Lead"})
    bus.step_claim_cas(conn, sid, "coord_g", role_name="coordinator", step_id=st_coord)

    bus.roster_upsert(conn, sid, "w_core", role_name="core", role_profile="coder", parent_session="coord_g")
    bus.roster_upsert(conn, sid, "w_ui", role_name="ui", role_profile="designer", parent_session="coord_g")
    bus.roster_upsert(conn, sid, "w_ver", role_name="verifier", role_profile="verifier", parent_session="coord_g")

    p1, _ = board_state.payload_for(conn, swarm_ref=sid, viewer="prim_g", scope_id="all")
    clusters = p1["graph"]["clusters"]
    assert len(clusters) >= 1
    clustered_ids = {mid for c in clusters for mid in (c.get("member_ids") or [])}
    assert {"w_core", "w_ui", "w_ver"} <= clustered_ids

    rev_before = p1["slice_revs"]["graph"]
    bus.post_msg(conn, sid, "w_core", "core", "info", "@ui check button alignment")
    p2, _ = board_state.payload_for(conn, swarm_ref=sid, viewer="prim_g", scope_id="all")
    assert p2["slice_revs"]["graph"] != rev_before

    rev_edge1 = p2["slice_revs"]["graph"]
    bus.post_msg(conn, sid, "w_core", "core", "info", "@ui verified alignment")
    p3, _ = board_state.payload_for(conn, swarm_ref=sid, viewer="prim_g", scope_id="all")
    assert p3["slice_revs"]["graph"] != rev_edge1


def test_v81_event_hub_nonblocking_worker_stream_settle_and_gen_gating(v81_env, monkeypatch):
    delivered: list[tuple[str, dict]] = []
    done_ev = threading.Event()

    def _slow_broadcast(evt: str, payload: dict) -> None:
        time.sleep(0.30)
        delivered.append((evt, dict(payload)))
        done_ev.set()

    monkeypatch.setattr(event_hub, "_broadcast_desktop", _slow_broadcast)
    hub_mod = sys.modules.get(type(event_hub.EVENT_HUB).__module__)
    if hub_mod is not None and hub_mod is not event_hub:
        monkeypatch.setattr(hub_mod, "_broadcast_desktop", _slow_broadcast)
    sid = "sw-v81hub"
    sess = "s_v81_hub"
    try:
        t0 = time.perf_counter()
        event_hub.EVENT_HUB.publish("board.post", root_swarm_id=sid, scope_id=sid, payload={"seq": 1})
        event_hub.stream_set_thinking(sess, "Analyzing runtime", root_swarm_id=sid, scope_id=sid)
        dt = time.perf_counter() - t0
        assert dt < 0.05, f"publish/stream_set_thinking blocked for {dt:.3f}s"

        settled = event_hub.stream_settle(sess, root_swarm_id=sid, scope_id=sid)
        assert settled is not None and settled["phase"] == "settled"
        snap1 = event_hub.stream_snapshot(sess)
        assert snap1 is not None and snap1["phase"] == "settled"
        gen1 = int(snap1["stream_gen"])
        assert gen1 >= 1

        # Wrong expected_gen MUST NOT clear active/settled stream; matching expected_gen DOES clear it.
        event_hub.stream_clear(sess, root_swarm_id=sid, scope_id=sid, expected_gen=gen1 + 99)
        assert event_hub.stream_snapshot(sess) is not None
        event_hub.stream_clear(sess, root_swarm_id=sid, scope_id=sid, expected_gen=gen1)
        assert event_hub.stream_snapshot(sess) is None

        # Turn 2 bumps stream_gen strictly monotonically.
        event_hub.stream_set_thinking(sess, "Turn 2 thought", root_swarm_id=sid, scope_id=sid)
        snap2 = event_hub.stream_snapshot(sess)
        assert snap2 is not None and int(snap2["stream_gen"]) > gen1

        assert done_ev.wait(timeout=2.0) is True
        assert len(delivered) >= 1
    finally:
        event_hub.stream_clear(sess, root_swarm_id=sid, scope_id=sid)
        event_hub.EVENT_HUB.shutdown()


def test_v81_warm_discovery_to_execution_cross_role_promotion(v81_env, monkeypatch):
    _, _, conn, ctx = v81_env
    sid = "sw-v81promo"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_pr", tier="B", vision_anchor="Promo", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_pr", role_name="coordinator", role_profile="coordinator", parent_session="prim_pr")
    bus.roster_upsert(conn, sid, "br_1", role_name="scout-1", role_profile="briefer", parent_session="coord_pr", allowed_paths=[])
    bus.roster_park(conn, sid, "br_1", next_state="waiting")

    st_exec = bus.step_create(
        conn,
        sid,
        name="scout-1",
        role_profile="coder",
        work_packet={
            "objective": "Implement core module after discovery approval",
            "allowed_paths": ["src/core/**"],
            "acceptance_cmd": "pytest -q",
            "workstream": "Core",
        },
    )

    wakes: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        loop_driver,
        "wake_teammate",
        lambda *args, **kwargs: wakes.append((args, kwargs)) or {"ok": True, "woke": True, "mode": "mock"},
    )
    res = loop_driver.spawn_step(
        ctx,
        conn,
        sid,
        st_exec,
        caller_session="coord_pr",
        role_profile="coder",
        allowed_paths=["src/core/**"],
        read_only=False,
        acceptance_cmd="pytest -q",
        workstream="Core",
    )
    assert res["ok"] is True and res["reused"] is True and res["role_profile"] == "coder"

    m_after = bus.member_row(conn, sid, "br_1")
    assert m_after is not None
    assert m_after["role_profile"] == "coder"
    assert "src/core/**" in json.loads(m_after["allowed_paths_json"])
    assert wakes, "Expected wake_teammate call during cross-role promotion"
    wake_prompt = str(wakes[0][0][3])
    assert "Updated assignment (@scout-1, coder | workstream: Core):" in wake_prompt
    assert "Editable paths: src/core/**" in wake_prompt
    assert "Checks: pytest -q" in wake_prompt
    assert "write permissions: read-only" not in wake_prompt.lower()


def test_v81_zero_brand_and_adaptive_brownfield_skills(v81_env):
    _, _, conn, _ = v81_env
    swarm_skill = (REPO_ROOT / "packages" / "plugin" / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")
    coop_skill = (REPO_ROOT / "packages" / "plugin" / "skills" / "swarm-cooperation" / "SKILL.md").read_text(encoding="utf-8")
    loop_src = (REPO_ROOT / "packages" / "plugin" / "loop_driver.py").read_text(encoding="utf-8")
    init_src = (REPO_ROOT / "packages" / "plugin" / "__init__.py").read_text(encoding="utf-8")

    brand_re = re.compile(r"obsidian", re.IGNORECASE)
    slop_re = re.compile(r"\b(?:CEO|CTO)\b")
    leak_re = re.compile(r"(?:Path\s+[1-4]\b|Archetype\s+0\b|Primary Iron Wall|Golden Loop|OPT-IN GUARD|STRICT OPT-IN LAW|NON-NEGOTIABLE|HARD PROHIBITIONS|\$0 tokens|WORK PACKET|PLAYBOOK ROUTER|\bTier\s+[ABC]\b)")
    for label, text in (
        ("skills/swarm/SKILL.md", swarm_skill),
        ("skills/swarm-cooperation/SKILL.md", coop_skill),
        ("loop_driver.py", loop_src),
        ("__init__.py", init_src),
    ):
        assert not brand_re.search(text), f"Hardcoded brand reference found in {label}"
        assert not slop_re.search(text), f"Corporate slop CEO/CTO found in {label}"
        assert not leak_re.search(text), f"Leaked v8 framework token found in {label}"

    for marker in (
        "Open-ended idea in an empty workspace",
        "Open-ended request on an existing codebase",
        "Clear, concrete goal",
        "read_only=True",
        "Keep plumbing invisible",
    ):
        assert marker in swarm_skill, f"Missing {marker!r} in skills/swarm/SKILL.md"

    for marker in (
        "Write self-contained briefs",
        "Keep file paths disjoint",
        "Verify independently and clean up",
    ):
        assert marker in coop_skill, f"Missing {marker!r} in skills/swarm-cooperation/SKILL.md"

    sid = "sw-v81pkt"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_pk", tier="B", vision_anchor="Discovery", scope_id=sid)
    st_c = bus.step_create(conn, sid, name="coordinator", role_profile="coordinator", work_packet={"objective": "Coordinate"})
    pkt = loop_driver.compile_work_packet(conn, sid, st_c)
    assert not brand_re.search(pkt)
    assert not leak_re.search(pkt)
    for marker in ("coordinating this team", "hive_spawn", "Ending your turn cleanly parks your session automatically"):
        assert marker in pkt, f"Missing {marker!r} in coordinator compile_work_packet"
