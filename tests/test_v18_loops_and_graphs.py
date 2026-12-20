"""v18.0.0 Loops-Within-Loops Epoch Engine, Cyclic State Graphs, FTS5 Memory & Hermes SDK Suite.

Exercises every v18.0.0 invariant inside isolated temporary HERMES_HOME sandboxes.
"""
from __future__ import annotations

import json
import pathlib
import sys
import types

import pytest
from starlette.testclient import TestClient

PLUGIN_DIR = pathlib.Path(__file__).resolve().parents[1]
DESKTOP_DIR = PLUGIN_DIR / "desktop"
HERMES_AGENT_DIR = next(
    (p for p in [PLUGIN_DIR.parent / "hermes-agent", pathlib.Path.home() / "AppData/Local/hermes/hermes-agent"] if (p / "hermes_cli").is_dir()),
    None,
)


class _DummyCtx:
    def __init__(self, session_id: str = "sess_v18_pri", cwd: pathlib.Path | None = None) -> None:
        self.session_id = session_id
        self.cwd = str(cwd or pathlib.Path.cwd())
        self.tools: list[dict] = []
        self.hooks: dict[str, list] = {}
        self.commands: dict[str, dict] = {}
        self.middlewares: dict[str, list] = {}
        self.cards: list[dict] = []

    def register_tool(self, *, name, description="", parameters=None, handler=None, schema=None, **_kw):
        self.tools.append({"name": name, "description": description, "parameters": parameters, "schema": schema, "handler": handler})

    def register_hook(self, event, fn):
        self.hooks.setdefault(event, []).append(fn)

    def register_command(self, name, handler, description="", args_usage="", **_kw):
        self.commands[name] = {"handler": handler, "description": description, "args_usage": args_usage}

    def register_middleware(self, kind, fn, **_kw):
        self.middlewares.setdefault(kind, []).append(fn)

    def register_skill(self, *_a, **_kw):
        return None

    def post_card(self, card: dict, *, session_key=None, origin=None):
        self.cards.append({"card": card, "session_key": session_key, "origin": origin})
        return {"ok": True}


def _call_tool(ctx: _DummyCtx, name: str, args: dict) -> dict:
    for t in ctx.tools:
        if t["name"] == name:
            raw = t["handler"](args, session_id=ctx.session_id)
            return json.loads(raw) if isinstance(raw, str) else raw
    raise KeyError(f"Tool not registered: {name}")


@pytest.fixture()
def v18_env(tmp_path, monkeypatch):
    from _kit import load as _kit_load; init = _kit_load("__init__")
    from _kit import load as _kit_load; bus = _kit_load("bus"); loop_driver = _kit_load("loop_driver"); tools = _kit_load("tools"); watchdog = _kit_load("watchdog")

    local_app = tmp_path / "LocalAppData"
    hh_dir = local_app / "hermes"
    hh_dir.mkdir(parents=True, exist_ok=True)
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("HERMES_HOME", str(hh_dir))
    monkeypatch.setenv("HERMES_SESSION_ID", "sess_v18_pri")
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SESSION_KEY", raising=False)
    monkeypatch.chdir(ws_dir)
    loop_driver.reset_runtime_for_start()
    ctx = _DummyCtx("sess_v18_pri", cwd=ws_dir)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    yield hh_dir, ws_dir, ctx
    watchdog.stop(timeout_s=2.0)
    bus.close_pooled(bus.db_path_for_owner("sess_v18_pri"))


def test_v18_lockstep_settings_commands_middleware_and_skills(v18_env):
    from _kit import load as _kit_load; init = _kit_load("__init__")
    from _kit import load as _kit_load; bus = _kit_load("bus")

    hh_dir, _ws_dir, ctx = v18_env

    # 1. Version lockstep
    ver = init._read_plugin_yaml_version()
    assert init.VERSION == ver and bus.VERSION == ver
    manifest_txt = (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")
    swarm_txt = (PLUGIN_DIR / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")
    coop_txt = (PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md").read_text(encoding="utf-8")
    desktop_js = (DESKTOP_DIR / "plugin.js").read_text(encoding="utf-8")
    assert f'version: "{ver}"' in manifest_txt
    assert f'version: "{ver}"' in swarm_txt
    assert f'version: "{ver}"' in coop_txt
    assert f"PLUGIN_VERSION_FALLBACK = '{ver}'" in desktop_js

    # 2. Skills & references/campaigns-and-epochs.md + topologies.md hive_task fix
    topo_txt = (PLUGIN_DIR / "skills" / "swarm" / "references" / "topologies.md").read_text(encoding="utf-8")
    assert "hive_plan" not in topo_txt and "hive_claim" not in topo_txt and "hive_task" in topo_txt
    camp_ref = PLUGIN_DIR / "skills" / "swarm" / "references" / "campaigns-and-epochs.md"
    assert camp_ref.is_file() and camp_ref.stat().st_size > 200

    # 3. 12-key config_schema parses cleanly via hermes_cli.plugins_manifest & live get_runtime_config(refresh=True)
    expected_keys = {
        "max_concurrent_children", "tree_cap", "default_topology", "qa_gate_mode",
        "require_visual_qa", "mascot_motion", "default_members_density", "collapse_completed_threshold",
        "max_cost_usd_default", "default_epoch_cap", "auto_model_routing", "notify_on_complete",
    }
    if HERMES_AGENT_DIR is not None and str(HERMES_AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(HERMES_AGENT_DIR))
    try:
        from hermes_cli.plugins_manifest import parse_manifest_file
    except ImportError:
        parse_manifest_file = None
    if parse_manifest_file is not None:
        m = parse_manifest_file(PLUGIN_DIR / "plugin.yaml", PLUGIN_DIR, "user", "")
        assert expected_keys <= set((m.config_schema or {}).keys())
        assert set(m.config_schema.keys()) == set(init._RUNTIME_CONFIG_DEFAULTS.keys())

    (hh_dir / "config.yaml").write_text(
        "plugins:\n  hermes-swarm:\n    max_cost_usd_default: 25.5\n    default_epoch_cap: 15\n    auto_model_routing: true\n    notify_on_complete: false\n",
        encoding="utf-8",
    )
    live_cfg = init.get_runtime_config(refresh=True)
    assert float(live_cfg["max_cost_usd_default"]) == pytest.approx(25.5)
    assert int(live_cfg["default_epoch_cap"]) == 15
    assert live_cfg["auto_model_routing"] is True
    assert live_cfg["notify_on_complete"] is False

    # 4. Native commands (/swarm-goal, /swarm-pause, /swarm-resume) & API/tool hooks (CS-2)
    for cmd_name in ("swarm-goal", "swarm-pause", "swarm-resume"):
        assert cmd_name in ctx.commands
    for hook_name in ("pre_api_request", "post_api_request", "api_request_error", "pre_tool_call", "pre_llm_call"):
        assert hook_name in ctx.hooks


def test_v18_campaign_epochs_capsule_breakers_and_digest(v18_env):
    from _kit import load as _kit_load; bus = _kit_load("bus"); tools = _kit_load("tools")

    _hh, _ws, ctx = v18_env

    # 1. Open scope with max_members=64 clamp & campaign via hive_scope(action="campaign_open")
    res_sc = _call_tool(ctx, "hive_scope", {
        "action": "open",
        "scope_id": "sw-v18-camp",
        "vision_anchor": "Raise test coverage to 95%",
        "max_members": 64,
        "force": True,
    })
    assert res_sc["ok"] is True
    res_open = _call_tool(ctx, "hive_scope", {
        "action": "campaign_open",
        "scope_id": "sw-v18-camp",
        "goal": "Raise test coverage to 95%",
        "mode": "metric",
        "max_epochs": 6,
        "max_cost_usd": 10.0,
        "target_metric": {"cmd": "pytest", "target_value": 95.0, "direction": "up"},
        "backlog_items": [
            "Add auth unit tests",
            "Add auth unit tests",  # duplicate title dedup
        ],
    })
    assert res_open["ok"] is True, res_open
    camp_id = res_open["campaign"]["campaign_id"]

    # 2. Backlog deduplication & rejected tombstone
    items = _call_tool(ctx, "hive_scope", {"action": "backlog_list", "campaign_id": camp_id})["items"]
    assert len(items) == 1
    db = bus.db_path_for_owner("sess_v18_pri")
    conn = bus.connect(db)
    try:
        sc = bus.scope_get(conn, "sw-v18-camp")
        assert sc["max_members"] == 64

        bus.backlog_update(conn, items[0]["id"], status="rejected")
        dup_after_reject = bus.backlog_add(conn, camp_id, "Add auth unit tests", priority=95)
        assert dup_after_reject["deduplicated"] is True

        # 3. Epoch lifecycle + <=6KB Institutional Memory Capsule
        e1 = bus.epoch_start(conn, camp_id, scope_id="sw-v18-camp", branch_name="swarm/camp/e1")
        bus.epoch_close(conn, camp_id, e1["epoch_num"], state="passed", metric_value=70.0, cost_usd=1.0, files_changed=["a.py"], error_signature="err1", lessons=["Keep fixtures isolated"])
        capsule = bus.build_epoch_capsule(conn, camp_id)
        assert len(capsule.encode("utf-8")) <= 6144 and "Keep fixtures isolated" in capsule

        # 4. Circuit breakers: oscillation (A->B->A), diminishing returns, consecutive failures, cost cap
        e2 = bus.epoch_start(conn, camp_id, scope_id="sw-v18-camp")
        bus.epoch_close(conn, camp_id, e2["epoch_num"], state="passed", metric_value=70.001, cost_usd=1.0, files_changed=["b.py"], error_signature="err2")
        e3 = bus.epoch_start(conn, camp_id, scope_id="sw-v18-camp")
        bus.epoch_close(conn, camp_id, e3["epoch_num"], state="passed", metric_value=70.002, cost_usd=1.0, files_changed=["a.py"], error_signature="err1")
        e4 = bus.epoch_start(conn, camp_id, scope_id="sw-v18-camp")
        bus.epoch_close(conn, camp_id, e4["epoch_num"], state="passed", metric_value=70.003, cost_usd=1.0, files_changed=["b.py"], error_signature="err2")
        brk = bus.check_epoch_breakers(conn, camp_id)
        assert brk["tripped"] is True and {"oscillation", "diminishing_returns"} <= set(brk["breakers"])

        # Consecutive failures & cost cap on fresh campaign
        c2 = bus.campaign_open(conn, scope_id="sw-v18-brk2", owner_session="sess_v18_pri", goal="Cost test", mode="bounded", max_cost_usd=2.0)["campaign_id"]
        for _ in range(2):
            ep = bus.epoch_start(conn, c2, scope_id="sw-v18-brk2")
            bus.epoch_close(conn, c2, ep["epoch_num"], state="failed", cost_usd=1.5)
        brk2 = bus.check_epoch_breakers(conn, c2)
        assert brk2["tripped"] is True and {"consecutive_failures", "cost_cap"} <= set(brk2["breakers"])

        # 5. Morning digest + ctx.post_card
        dig = tools.generate_morning_digest(bus, camp_id, conn=conn, ctx=ctx)
        assert dig["ok"] is True and len(ctx.cards) >= 1
    finally:
        bus.close_pooled(db)

    # 6. Pause / Resume / Status tools
    assert _call_tool(ctx, "hive_scope", {"action": "campaign_pause", "campaign_id": camp_id})["campaign"]["state"] == "paused"
    assert _call_tool(ctx, "hive_scope", {"action": "campaign_resume", "campaign_id": camp_id})["campaign"]["state"] == "active"
    assert _call_tool(ctx, "hive_scope", {"action": "campaign_status", "campaign_id": camp_id})["campaign"]["campaign_id"] == camp_id


def test_v18_cyclic_edges_dag_cycle_fts5_facts_and_5d_budget(v18_env):
    from _kit import load as _kit_load; bus = _kit_load("bus"); loop_driver = _kit_load("loop_driver")

    _hh, _ws, ctx = v18_env
    _call_tool(ctx, "hive_scope", {"action": "open", "scope_id": "sw-v18-eng", "vision_anchor": "Graphs", "max_members": 64, "force": True})

    db = bus.db_path_for_owner("sess_v18_pri")
    conn = bus.connect(db)
    try:
        # 1. Declarative cyclic edges + max_loops exhaustion
        s_code = bus.step_create(
            conn, "sw-v18-eng", "Implement", role_profile="coder",
            edges=[{"when": "failed", "action": "warm_reassign", "target": "self", "max_loops": 1}],
        )
        s_qa = bus.step_create(
            conn, "sw-v18-eng", "Verify", role_profile="verifier",
            depends_on=[s_code],
            edges=[{"when": "failed", "action": "trigger_step", "to_step": str(s_code), "max_loops": 1}],
        )
        tr1 = bus.evaluate_step_edges(conn, "sw-v18-eng", s_code, "failed")
        assert tr1["action"] == "warm_reassign"
        tr2 = bus.evaluate_step_edges(conn, "sw-v18-eng", s_code, "failed")
        assert tr2["action"] == "escalate_coordinator"
        tr_qa = bus.evaluate_step_edges(conn, "sw-v18-eng", s_qa, "failed")
        assert tr_qa["action"] == "trigger_step" and tr_qa["target"] == str(s_code)

        # 2. DAG cycle rejection via hive_task(action="split")
        s_a = bus.step_create(conn, "sw-v18-eng", "A", role_profile="coder")
        s_b = bus.step_create(conn, "sw-v18-eng", "B", role_profile="coder", depends_on=[s_a])
        assert json.loads(bus.step_get(conn, "sw-v18-eng", s_b)["depends_on_json"]) == [s_a]
        from _kit import load as _kit_load; _tools = _kit_load("tools")
        assert _tools._has_dag_cycle(conn, "sw-v18-eng", s_a, [s_b]) is True

        # 3. Cascading terminal failure skip on downstream pending step
        s_up = bus.step_create(conn, "sw-v18-eng", "Up", role_profile="coder", max_attempts=1)
        conn.execute("UPDATE steps SET status='cancelled' WHERE scope_id=? AND step_id=?", ("sw-v18-eng", s_up))
        conn.commit()
        s_down = bus.step_create(conn, "sw-v18-eng", "Down", role_profile="coder", depends_on=[s_up])
        loop_driver.on_step_completed(ctx, conn, "sw-v18-eng", s_up)
        assert bus.step_get(conn, "sw-v18-eng", s_down)["status"] == "skipped"

        # 4. FTS5 hive_memory fact_search + subscribe_facts matching
        bus.fact_put(conn, "sw-v18-eng", "api.schema.v2", "OpenAPI 3.1 schema finalized for billing endpoints", kind="decision")
        bus.fact_put(conn, "sw-v18-eng", "ui.theme", "Dark palette tokens configured", kind="note")
        found = bus.fact_search(conn, "sw-v18-eng", "billing OpenAPI", max_tokens=200)
        assert found["facts"] and found["facts"][0]["key"] == "api.schema.v2"

        s_sub = bus.step_create(conn, "sw-v18-eng", "React to schema", role_profile="coder", subscribe_facts=["api.schema.*"])
        subs = bus.matching_fact_subscribers(conn, "sw-v18-eng", "api.schema.v2")
        assert any(int(r["step_id"]) == s_sub for r in subs)

        # 5. 5D Blast-Radius Budget + events_since
        limits = {"max_cost_usd": 10.0}
        assert bus.record_usage_and_check_budget(conn, "sw-v18-eng", cost_usd=4.0, limits=limits)["status"] == "ok"
        assert bus.record_usage_and_check_budget(conn, "sw-v18-eng", cost_usd=4.5, limits=limits)["status"] == "warn_80"
        assert bus.record_usage_and_check_budget(conn, "sw-v18-eng", cost_usd=2.0, limits=limits)["status"] == "freeze_100"

        seq1 = bus.event_append(conn, "sw-v18-eng", "epoch.verified", epoch_num=1, actor="verifier", payload={"ok": True})
        evs = bus.events_since(conn, "sw-v18-eng", since_seq=seq1 - 1)
        assert any(e["event_type"] == "epoch.verified" for e in evs)

        # 6. Quota / 429 error detection & model_tier resolution
        assert loop_driver._is_quota_or_rate_error(RuntimeError("HTTP 429 rate limit exceeded")) is True
        tier_spec = loop_driver._resolve_model_tier_spec(ctx, "fast")
        assert isinstance(tier_spec, dict)
    finally:
        bus.close_pooled(db)


def test_v18_board_state_and_plugin_api_brief_and_control(v18_env):
    from _kit import load as _kit_load; bus = _kit_load("bus"); board_state = _kit_load("board_state")
    from _kit import load as _kit_load; plugin_api = _kit_load("dashboard.plugin_api")

    _hh, _ws, ctx = v18_env
    _call_tool(ctx, "hive_scope", {"action": "open", "scope_id": "sw-v18-api", "vision_anchor": "Ship v18 brief", "force": True})
    res_open = _call_tool(ctx, "hive_scope", {
        "action": "campaign_open",
        "scope_id": "sw-v18-api",
        "goal": "Ship v18 brief",
        "mode": "overnight",
        "max_epochs": 4,
    })
    assert res_open["ok"] is True, res_open
    camp_id = res_open["campaign"]["campaign_id"]

    db = bus.db_path_for_owner("sess_v18_pri")
    conn = bus.connect(db)
    try:
        st = board_state.state_payload(conn, "sw-v18-api", viewer="sess_v18_pri", scope_id="sw-v18-api")
        assert st["ui_prefs"]["notify_on_complete"] is False or st["ui_prefs"]["notify_on_complete"] is True
        assert st["campaign"]["campaign_id"] == camp_id and st["campaign"]["mode"] == "overnight"
    finally:
        bus.close_pooled(db)

    from fastapi import FastAPI
    app = FastAPI()
    app.include_router(plugin_api.router)
    from _kit import authed_app

    # The gateway authenticates the caller and attaches request.state.session; a bare
    # TestClient has no such seam, so simulate it for authenticated mutations.
    client = TestClient(authed_app(app))

    # GET /brief
    r_brief = client.get("/brief", params={"swarm": "sw-v18-api", "viewer": "sess_v18_pri"})
    assert r_brief.status_code == 200 and r_brief.json()["campaign"]["campaign_id"] == camp_id

    # POST /campaign/control auth 403 for non-owner
    r_403 = client.post(
        "/campaign/control",
        json={"swarm": "sw-v18-api", "campaign_id": camp_id, "action": "pause", "viewer": "sess_intruder", "stored_session": "sess_v18_pri"},
        headers={"x-hermes-session": "sess_intruder"},
    )
    assert r_403.status_code == 403

    # POST /campaign/control pause -> resume -> inject_backlog
    r_pause = client.post("/campaign/control", json={"swarm": "sw-v18-api", "campaign_id": camp_id, "action": "pause", "viewer": "sess_v18_pri"}).json()
    assert r_pause["ok"] is True and r_pause["state"] == "paused"
    r_resume = client.post("/campaign/control", json={"swarm": "sw-v18-api", "campaign_id": camp_id, "action": "resume", "viewer": "sess_v18_pri"}).json()
    assert r_resume["ok"] is True and r_resume["state"] == "active"
    r_inj = client.post("/campaign/control", json={"swarm": "sw-v18-api", "campaign_id": camp_id, "action": "inject_backlog", "title": "Check accessibility", "viewer": "sess_v18_pri"})
    assert r_inj.status_code == 200 and r_inj.json()["ok"] is True
