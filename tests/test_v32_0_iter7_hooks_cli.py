"""Iteration 7 Lane 7B-D2 regression suite (``plugin.yaml``, ``_hooks/*``, ``commands.py``).

Covers every live-autopsy fix from sw-9667757589 hermetically (zero network/LLM calls):
- HSW-01 / CFG-01: launch_tokens_per_seat=0 default stamps NO silent token cap (0 = unlimited).
- HSW-02 / LCK-01: terminal/suspended check runs FIRST; budget_freeze_action='pause_workers'
                   never locks out Primary (tool_describe, tool_search, terminal, hive_*);
                   workers keep safe settlement tools; clear_scope_budget_freeze_ram clears all RAM.
- HSW-03 / LCK-03: _on_pre_api_request skips budget freeze on cancelled/suspended scopes.
- HSW-04 / AUD7-01/02/03: real args_sha256 (never sha256('{}')); distinct event types
                          ('budget_freeze', 'outbox_staged', 'polling_lock'); budget blocks
                          never trigger possible_prompt_injection false alarms.
- HSW-05: _check_primary_polling_lock exempts sovereign hive_scope control actions.
- HSW-09 / LCK-06: single shared 'hermes-swarm-stewards' idle task at interval_hours=1.0.
- INT-SKIP: 'interrupted_during_api_call' removed from _USER_STOP_EXIT_REASONS.
- CONCIERGE: hard-suppressed on open/suspended/frozen scopes; _ROOT_PROMPT_PREFIX < 1200c.
- CFG-OVERRIDE: get/set/reset_runtime_config_override validates & persists under plugin-data/.
- HSW-14 / HSW-15: /swarm close separated from cancel/stop; budget/limits/unfreeze/config/skip work.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bus  # noqa: E402
import commands  # noqa: E402
import runtime_state as rs  # noqa: E402
from _hooks import activity as hooks_activity  # noqa: E402
from _hooks import config as hooks_config  # noqa: E402
from _hooks import db_conn as hooks_db_conn  # noqa: E402
from _hooks import lifecycle as hooks_lifecycle  # noqa: E402
from _hooks import live_wiring  # noqa: E402
from _hooks import pre_llm as hooks_pre_llm  # noqa: E402
from _hooks import pre_tool as hooks_pre_tool  # noqa: E402
from _hooks import telemetry_budget as hooks_budget  # noqa: E402
from _hooks import tier3_oracle as hooks_tier3  # noqa: E402


@pytest.fixture
def iter7_env(tmp_path, monkeypatch):
    hermes_home = tmp_path / "hermes_home"
    hermes_home.mkdir(parents=True, exist_ok=True)
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    db_path = hermes_home / "plugin-data" / "hermes-swarm" / "state" / "swarm_bus.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))
    monkeypatch.setattr(rs, "_DB_PATH_OVERRIDE", str(db_path), raising=False)
    conn = bus.connect(str(db_path))
    try:
        yield hermes_home, ws, db_path, conn
    finally:
        with contextlib.suppress(Exception):
            bus.close_pooled(str(db_path))


def test_plugin_yaml_defaults_unlimited_and_no_provides_middleware():
    manifest = yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["provides_middleware"] == ["tool_request"]
    cfg = manifest["config_schema"]
    assert cfg["launch_tokens_per_seat"]["default"] == 0
    assert cfg["launch_min_token_envelope"]["default"] == 0
    assert cfg["launch_seat_ceiling"]["default"] == 0
    assert cfg["max_scope_tokens_default"]["default"] == 0
    assert cfg["scope_max_uncached_tokens_default"]["default"] == 0
    assert cfg["confirm_above_usd"]["default"] == 0
    assert cfg["budget_freeze_action"]["default"] == "pause_workers"
    assert cfg["proactive_suggestions"]["default"] == "off"
    assert hooks_budget.DEFAULT_CONFIRM_ABOVE_USD == 0.0
    assert live_wiring.LAUNCH_TOKENS_PER_SEAT == 0


def test_sw9667_no_silent_token_cap_stamped_when_unlimited(iter7_env):
    _, ws, _, conn = iter7_env
    owner = "sess_i7_unlimited_owner"
    sc = "sw-i7-unlimited"
    live_wiring.reset_launch_envelopes_for_tests()
    env = live_wiring.estimate_launch_envelope(
        {"goal": "Build Orbital Drift game", "profile": "P5", "project_root": str(ws), "owner_session": owner},
        runtime_cfg={"launch_tokens_per_seat": 0, "max_cost_usd_default": 0},
    )
    assert env["token_envelope"] == 0
    shield = live_wiring.launch_spend_shield(owner, {"goal": "Build Orbital Drift", "profile": "P5"})
    assert shield["ok"] is True and shield["allowed"] is True
    bus.scope_open(conn, root_swarm_id=sc, owner_session=owner, tier="B", vision_anchor="Orbital Drift", scope_id=sc)
    res = live_wiring.apply_launch_envelope_to_scope(conn, bus.scope_get(conn, sc))
    assert res["applied"] is False
    bud = json.loads(bus.scope_get(conn, sc)["budget_json"] or "{}")
    assert not bud.get("limits", {}).get("max_tokens")
    assert not bud.get("limits", {}).get("max_uncached_tokens")
    assert bud.get("launch_envelope", {}).get("enforced") is False


def test_primary_never_locked_out_and_freeze_clears_synchronously(iter7_env, monkeypatch):
    _, ws, _, conn = iter7_env
    owner = "sess_i7_owner"
    worker = "sess_i7_worker"
    sc = "sw-i7-freeze"
    bus.scope_open(
        conn,
        root_swarm_id=sc,
        owner_session=owner,
        tier="B",
        vision_anchor="Freeze test",
        scope_id=sc,
        loop_spec={"project_root": str(ws)},
    )
    bus.roster_upsert(conn, sc, worker, role_name="ui-dev", role_profile="coder", parent_session=owner)
    bud = {
        "status": "freeze_100",
        "limits": {"max_uncached_tokens": 1000},
        "usage": {"uncached_tokens": 1500},
    }
    conn.execute("UPDATE scopes SET budget_json=? WHERE scope_id=?", (json.dumps(bud), sc))
    conn.commit()
    hooks_activity._session_coords_set(owner, sc, sc)  # noqa: SLF001
    hooks_activity._session_coords_set(worker, sc, sc)  # noqa: SLF001

    monkeypatch.setitem(rs._RUNTIME_CONFIG, "budget_freeze_action", "pause_workers")  # noqa: SLF001
    hooks_db_conn.clear_scope_budget_freeze_ram(sc)

    # Primary MUST retain tool_describe, tool_search, and hive_scope even under freeze_100!
    assert hooks_pre_tool._on_pre_tool_call(tool_name="tool_describe", args={"name": "hive_scope"}, session_id=owner) is None  # noqa: SLF001
    assert hooks_pre_tool._on_pre_tool_call(tool_name="tool_search", args={"query": "scope"}, session_id=owner) is None  # noqa: SLF001
    assert hooks_pre_tool._on_pre_tool_call(tool_name="hive_scope", args={"action": "status", "scope_id": sc}, session_id=owner) is None  # noqa: SLF001

    # Worker keeps safe settlement tools, while write_file is blocked with actionable override message.
    assert hooks_pre_tool._on_pre_tool_call(tool_name="hive_submit", args={"scope_id": sc, "status": "done", "summary": "ok"}, session_id=worker) is None  # noqa: SLF001
    assert hooks_pre_tool._on_pre_tool_call(tool_name="hive_inbox", args={"scope_id": sc}, session_id=worker) is None  # noqa: SLF001
    blocked = hooks_pre_tool._on_pre_tool_call(  # noqa: SLF001
        tool_name="write_file",
        args={"path": str(ws / "ui.js"), "content": "x = 1\n"},
        session_id=worker,
    )
    assert isinstance(blocked, dict) and blocked.get("action") == "block"
    msg = str(blocked.get("message") or "")
    assert "max_uncached_tokens" in msg
    assert "unfreeze" in msg

    # Verify audit_chain logged real args_sha256 (NOT sha256('{}')) and event_type='budget_freeze'.
    empty_sha = hashlib.sha256(b"{}").hexdigest()
    rows = conn.execute("SELECT event_type, args_sha256 FROM audit_chain WHERE scope_id=?", (sc,)).fetchall()
    assert any(r["event_type"] == "budget_freeze" and r["args_sha256"] != empty_sha for r in rows)

    # Even 6 consecutive budget_freeze blocks must NEVER raise a false possible_prompt_injection flag!
    for i in range(6):
        hooks_pre_tool._on_pre_tool_call(  # noqa: SLF001
            tool_name="write_file",
            args={"path": str(ws / f"f{i}.js"), "content": "x\n"},
            session_id=worker,
        )
    pi_rows = conn.execute(
        "SELECT 1 FROM audit_chain WHERE scope_id=? AND event_type='possible_prompt_injection'",
        (sc,),
    ).fetchall()
    assert pi_rows == []

    # Cancel scope -> clear RAM freeze -> pre_api_request stays silent and unlocked.
    conn.execute("UPDATE scopes SET state='cancelled', closed_by='cancelled', closed_ts=? WHERE scope_id=?", (time.time(), sc))
    conn.commit()
    hooks_db_conn.clear_scope_budget_freeze_ram(sc)
    assert hooks_db_conn._SCOPE_USAGE_BUFFER.check_budget(worker, sc) is None  # noqa: SLF001
    assert rs._get_scope_budget_frozen(sc) == ""  # noqa: SLF001
    # Owner unlocks early on cancelled scope (no stale block), while non-owner judge stays guarded!
    assert hooks_pre_tool._on_pre_tool_call(tool_name="terminal", args={"command": "echo ok"}, session_id=owner) is None  # noqa: SLF001
    judge = "sess_i7_judge"
    bus.roster_upsert(conn, sc, judge, role_name="verifier-1", role_profile="verifier", parent_session=owner)
    hooks_activity._session_coords_set(judge, sc, sc)  # noqa: SLF001
    j_blk = hooks_pre_tool._on_pre_tool_call(  # noqa: SLF001
        tool_name="write_file",
        args={"path": str(ws / "src.py"), "content": "evil = 1\n"},
        session_id=judge,
    )
    assert isinstance(j_blk, dict) and j_blk.get("action") == "block"


def test_single_shared_steward_idle_task_at_one_hour(iter7_env):
    _, ws, _, conn = iter7_env
    registered: list[tuple[str, float]] = []

    class _FakeCtx:
        def register_idle_task(self, name, fn, interval_hours=1.0):
            registered.append((name, float(interval_hours)))

    fake_ctx = _FakeCtx()
    with live_wiring._STEWARD_IDLE_LOCK:  # noqa: SLF001
        live_wiring._STEWARD_IDLE_REGISTERED = False  # noqa: SLF001
        live_wiring._STEWARD_IDLE_QUEUE.clear()  # noqa: SLF001

    for i in range(3):
        sc = f"sw-i7-idle-{i}"
        bus.scope_open(conn, root_swarm_id=sc, owner_session=f"own_{i}", tier="B", vision_anchor="Idle", scope_id=sc)
        res = live_wiring.steward_post_close_dispatch(conn, bus.scope_get(conn, sc), sc, str(ws), ctx=fake_ctx)
        assert res["scheduled"] == "idle_task"
        assert res["idle_task_name"] == "hermes-swarm-stewards"

    assert registered == [("hermes-swarm-stewards", 1.0)]


def test_interrupted_during_api_call_not_permanent_stop():
    assert "interrupted_during_api_call" not in hooks_lifecycle._USER_STOP_EXIT_REASONS  # noqa: SLF001


def test_root_prompt_budget_and_concierge_suppressed_on_open_scope(iter7_env):
    assert len(hooks_pre_llm._ROOT_PROMPT_PREFIX) < 1200  # noqa: SLF001
    assert "unfreeze" in hooks_pre_llm._ROOT_PROMPT_PREFIX  # noqa: SLF001
    assert "set_limits" in hooks_pre_llm._ROOT_PROMPT_PREFIX  # noqa: SLF001

    _, ws, _, conn = iter7_env
    owner = "sess_i7_concierge"
    sc = "sw-i7-concierge"
    bus.scope_open(
        conn,
        root_swarm_id=sc,
        owner_session=owner,
        tier="B",
        vision_anchor="Game",
        scope_id=sc,
        loop_spec={"project_root": str(ws), "proactive_suggestions": "smart"},
    )
    hooks_activity._session_coords_set(owner, sc, sc)  # noqa: SLF001
    res = hooks_pre_llm._on_pre_llm_call(  # noqa: SLF001
        session_id=owner,
        platform="cli",
        user_message="What happened to the budget?",
    )
    ctx_txt = str((res or {}).get("context") or "")
    assert "Concierge options:" not in ctx_txt
    assert "PYRAMID (default)" not in ctx_txt


def test_runtime_config_override_roundtrip_under_plugin_data(iter7_env):
    hermes_home, _, _, _ = iter7_env
    try:
        bad = hooks_config.set_runtime_config_override("does_not_exist_key", 1)
        assert bad["ok"] is False

        ok = hooks_config.set_runtime_config_override("launch_tokens_per_seat", 250000)
        assert ok["ok"] is True and ok["value"] == 250000
        ov_path = Path(ok["override_path"])
        assert str(hermes_home) in str(ov_path)
        assert "plugin-data" in str(ov_path)

        snap = hooks_config.get_runtime_config_snapshot()
        assert snap["values"]["launch_tokens_per_seat"] == 250000
        assert snap["sources"]["launch_tokens_per_seat"] == "override"

        rst = hooks_config.reset_runtime_config_override("launch_tokens_per_seat")
        assert rst["ok"] is True
        snap2 = hooks_config.get_runtime_config_snapshot()
        assert snap2["values"]["launch_tokens_per_seat"] == 0
    finally:
        hooks_config.reset_runtime_config_override(None)


def test_commands_close_vs_cancel_and_control_verbs(iter7_env, monkeypatch):
    # close must be separate from stop/cancel/kill.
    assert commands._split_verb("close")[0] == "close"  # noqa: SLF001
    assert commands._split_verb("cancel")[0] == "stop"  # noqa: SLF001
    assert commands._split_verb("stop")[0] == "stop"  # noqa: SLF001

    calls: list[dict] = []
    monkeypatch.setattr(
        commands,
        "_dispatch_scope",
        lambda _ctx, payload, _sess: (calls.append(dict(payload)) or {"ok": True, "scope_id": "sw-cli", "budget_summary": {"unlimited": True, "usage": {"tokens": 1200, "uncached_tokens": 300}}}),
    )
    out_bud = commands._control_text(None, "s1", "budget", "")  # noqa: SLF001
    assert "Unlimited" in out_bud
    out_unf = commands._control_text(None, "s1", "unfreeze", "2x")  # noqa: SLF001
    assert "unfrozen" in out_unf.lower()
    out_skp = commands._control_text(None, "s1", "skip", "3")  # noqa: SLF001
    assert "Skipped step #3" in out_skp
    assert any(c.get("action") == "unfreeze" and c.get("raise_multiplier") == 2.0 for c in calls)
    assert any(c.get("action") == "step_control" and c.get("step_id") == 3 and c.get("op") == "skip" for c in calls)


def test_polling_lock_exempts_sovereign_control_actions():
    for act in ("budget", "limits", "set_limits", "unfreeze", "config", "inspect", "step_control", "member_control"):
        assert hooks_pre_tool._is_primary_poll_call([("hive_scope", {"action": act})]) is False  # noqa: SLF001
    assert hooks_pre_tool._is_primary_poll_call([("hive_scope", {"action": "status"})]) is True  # noqa: SLF001
