"""v15.0.0 Reliability, Deferred-Schema Parity, Wake Tickets, Live Telemetry & Mission HUD Suite.

Exercises every v15 invariant inside isolated temporary HERMES_HOME sandboxes with zero
mutations to live Hermes stores:
  1. All 11 deferred-tool hive_* call shapes pass Hermes tools.deferral.validate_deferred_call_args
     (zero top-level additionalProperties:False, broadened hive_memory enums, optional scope_id,
     hive_post(body=...), hive_submit(action='submit'), hive_spawn(workers=[...])).
  2. Native batch hive_spawn(workers=[...]): Vision-Only Primary mixed-batch rejection creating
     zero scopes/steps, @coordinator topological depends_on wave launch order, and pre-insert
     idempotent dedup via bus.find_existing_open_step_for_lane (+ role conflict rejection).
  3. Synthetic negative wake tickets (allocate_wake_ticket), turn-exit withdraw_steer redelivery
     without advancing message cursors, and durable pending_wake=1 persistence on child.steer=False.
  4. Live guard fixes: 2>/dev/null & NUL allowed vs real '>' blocked; third-party LocalAppData
     ms-playwright allowed vs HERMES_HOME/plugin-data blocked; coordinator mutating-shell copy
     never mentions 'ask @coordinator'; doc-only .md edits skip evidence_invalidate while code
     edits tag invalidating file; NEEDS_INFO opens escalation_open; hive_task normalized claim
     paths; hive_artifact slice pagination hint; idempotent hive_scope(open) reuse.
  5. 11-state classify_tool_activity, touch_live_activity (since_ts preservation & coalesce),
     event_hub 0.12s activity coalesce & LIVE_MEMBER_STREAM.set_generating, parked @coordinator
     waiting_tool monitoring vs standby, anti-45s & anti-120s false-stall prevention.
  6. SQLite-derived mission_phase (phase+current+checks_total), proven swarm/member badges (empty
     on zero activity), Files category='note'/'Report', word-boundary truncation, scrubbed sw-
     scratch locks, single unread query, _STATE_MODEL_LRU, and _extract_patch_data overview key.
  7. 15.0.0 lockstep, live PluginManager Turn-1 58/57-char skills, and zero-leak hygiene.
"""

from __future__ import annotations

from collections import OrderedDict
import contextlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from _kit import load

init = load("__init__")
bus = load("bus")
tools = load("tools")
schemas = load("schemas")
loop_driver = load("loop_driver")
policies = load("policies")
watchdog = load("watchdog")
board_state = load("board_state")
event_hub = load("event_hub")
plugin_api = load("dashboard.plugin_api")

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
PLUGIN_DIR = REPO_ROOT / "packages" / "plugin"
DESKTOP_DIR = REPO_ROOT / "packages" / "desktop"


def _find_hermes_agent_dir() -> Path | None:
    env_dir = (os.environ.get("HERMES_AGENT_DIR") or "").strip()
    local_app = (os.environ.get("LOCALAPPDATA") or "").strip()
    hermes_home = (os.environ.get("HERMES_HOME") or "").strip()
    candidates = [
        Path(env_dir) if env_dir else None,
        (Path(hermes_home).parent / "hermes-agent") if hermes_home else None,
        (Path(local_app) / "hermes" / "hermes-agent") if local_app else None,
        Path.home() / "AppData" / "Local" / "hermes" / "hermes-agent",
        Path.home() / ".local" / "share" / "hermes" / "hermes-agent",
        Path.home() / ".hermes" / "hermes-agent",
        REPO_ROOT.parent / "hermes-agent",
        REPO_ROOT.parent.parent / "hermes-agent",
    ]
    for cand in candidates:
        if cand is not None and (cand / "tools" / "deferral.py").is_file():
            return cand
    return None


HERMES_AGENT_DIR = _find_hermes_agent_dir()


def _clear_runtime_state() -> None:
    for lock_attr, col_attr in (
        ("LIVE_ACTIVITY_LOCK", "LIVE_ACTIVITY"),
        ("_LIVE_LOCK", "LIVE_ACTIVITY"),
        ("_REARM_LOCK", "_REARM_QUEUE"),
        ("_REARM_LOCK", "_REARM"),
        ("_TERMINAL_LOCK", "_TERMINAL_OUTPUTS"),
        ("_STREAK_LOCK", "_FAILURE_STREAK"),
        ("_STREAK_LOCK", "_CONSEC_ERR"),
        ("_TIP_ALIAS_LOCK", "_TIP_ALIAS_MAP"),
        ("_TIP_ALIAS_LOCK", "_TIP_ALIASES"),
        ("_GIT_SHA_LOCK", "_GIT_SHA_CACHE"),
        ("_SPAWN_CTX_LOCK", "_SPAWN_CONTEXT"),
        ("_NON_SWARM_LOCK", "_NON_SWARM_SEEN"),
        ("_OPT_IN_LOCK", "_LIVE_LLM_SESSIONS"),
        ("_OPT_IN_LOCK", "_SWARM_OPT_IN_SESSIONS"),
        ("_OPT_IN_LOCK", "_SLASH_OPT_IN_SESSIONS"),
        ("_OPT_IN_LOCK", "_OPT_OUT_SESSIONS"),
        ("_OPT_IN_LOCK", "_SWARM_DISCOVERY_SESSIONS"),
        ("_OPT_IN_LOCK", "_TURN_STATUS_ONLY_SESSIONS"),
        ("_OPT_IN_LOCK", "_STICKY_PROMPT_MODE"),
        ("_ROLE_HINT_LOCK", "_ROLE_HINT_QUEUE"),
        ("_REPLAY_LOCK", "_REPLAY_COOLDOWN"),
        ("_SEEN_STEER_LOCK", "_SEEN_STEERS"),
        ("_SEEN_STEER_LOCK", "_FINAL_NOTICES_DELIVERED"),
        ("_RECENT_SWARM_LOCK", "_RECENT_SWARM_SESSIONS"),
        ("_TITLED_PASTE_LOCK", "_TITLED_PASTE_SESSIONS"),
        ("_SESSION_COORDS_LOCK", "_SESSION_COORDS"),
        ("_SESSION_COORDS_LOCK", "_SESSION_KEY_TO_IDS"),
        ("_SETTLE_LOCK", "_SETTLED_TIMERS"),
        ("_TURN_MUT_LOCK", "_TURN_MUTATED"),
    ):
        lock = getattr(init, lock_attr, None)
        coll = getattr(init, col_attr, None)
        if lock is not None and coll is not None:
            with lock:
                if col_attr == "_SETTLED_TIMERS":
                    for _, tm in list(coll.values()):
                        with contextlib.suppress(Exception):
                            tm.cancel()
                coll.clear()
    with contextlib.suppress(Exception):
        with event_hub.EVENT_HUB._stream_store._lock:  # noqa: SLF001
            event_hub.EVENT_HUB._stream_store._entries.clear()  # noqa: SLF001
    with contextlib.suppress(Exception):
        with loop_driver._RUNNERS_LOCK:  # noqa: SLF001
            for tm in list(loop_driver._REDELIVERY_TIMERS.values()):  # noqa: SLF001
                with contextlib.suppress(Exception):
                    tm.cancel()
            loop_driver._REDELIVERY_TIMERS.clear()  # noqa: SLF001
            loop_driver._IN_FLIGHT_STEERS.clear()  # noqa: SLF001
            loop_driver._IN_FLIGHT_STEER_TEXTS.clear()  # noqa: SLF001
            loop_driver._STEER_REDELIVERY_CTX.clear()  # noqa: SLF001
            loop_driver._ACTIVE_RUNNERS.clear()  # noqa: SLF001
    with board_state._STATE_MODEL_LRU_LOCK:  # noqa: SLF001
        board_state._STATE_MODEL_LRU.clear()  # noqa: SLF001
    watchdog.reset_state_for_tests()


class _V15FakeCtx:
    """Thread-safe PluginContext capturing hooks, dispatches, skills, and injections."""

    def __init__(self, cwd: Path, config: dict | None = None):
        self._cwd = str(cwd)
        self.config = dict(config or {"claims_enforce": "refuse", "activation_mode": "dynamic"})
        self._lock = threading.Lock()
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, dict] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[tuple[str, dict]] = []
        self._seq = 0

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return self._cwd

    def register_tool(self, *, name, toolset, schema, handler):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path, description="", frontmatter=None):
        self.skills[name] = {"path": path, "description": description, "frontmatter": frontmatter}

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def register_delegation_provider(self, provider):
        pass

    def on_unload(self, fn):
        pass

    def inject_message(self, content, *, session_key=""):
        with self._lock:
            self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        payload = dict(args or {})
        with self._lock:
            self._seq += 1
            seq = self._seq
            self.dispatched.append((name, payload))
        if name == "delegate_task":
            tasks = payload.get("tasks") or []
            if len(tasks) > 1:
                return json.dumps([{"ok": True, "subagent_id": f"v15-sa-{seq}-{k}"} for k in range(len(tasks))])
            return json.dumps({"ok": True, "subagent_id": f"v15-sa-{seq}"})
        if name in tools.TOOL_HANDLERS:
            return tools.TOOL_HANDLERS[name](payload, session_id=session_id)
        return json.dumps({"ok": False, "error": f"unknown tool {name}"})


@pytest.fixture
def v15_env(tmp_path, monkeypatch):
    local_app = tmp_path / "LocalAppData"
    hh_dir = local_app / "hermes"
    hh_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("HERMES_HOME", str(hh_dir))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SESSION_KEY", raising=False)
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(ws_dir)

    _clear_runtime_state()
    loop_driver.reset_runtime_for_start()
    ctx = _V15FakeCtx(cwd=ws_dir)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)

    yield hh_dir, ws_dir, ctx

    with contextlib.suppress(Exception):
        watchdog.stop(timeout_s=1.0)
    _clear_runtime_state()
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    watchdog.set_plugin_ctx(None)
    init._PLUGIN_CTX = None  # noqa: SLF001
    bus.close_and_checkpoint()


def _bootstrap_root_with_coord(
    ctx: _V15FakeCtx,
    monkeypatch: pytest.MonkeyPatch,
    *,
    owner_sess: str = "sess_v15_pri",
    coord_sess: str = "sess_v15_coord",
    goal: str = "Deliver v15 feature wave",
) -> tuple[str, Path]:
    ctx.hooks["pre_llm_call"](
        session_id=owner_sess,
        user_message=f"/swarm {goal}",
        system_prompt="",
    )
    opened = json.loads(tools.hive_scope({"action": "open", "goal": goal}, session_id=owner_sess))
    assert opened["ok"] is True
    scope_id = opened["scope_id"]
    db_file = bus.db_path_for_owner(owner_sess)

    orig_spawn_step = loop_driver.spawn_step
    seq_i = [0]

    def _fake_coord_spawn(c, conn, sc_id, step_id, **kw):
        seq_i[0] += 1
        st = loop_driver._step_fetch(conn, sc_id, step_id) or {}  # noqa: SLF001
        ln = str(st.get("lane_key") or st.get("name") or "coordinator")
        role_p = str(kw.get("role_profile") or st.get("role_profile") or "coordinator")
        cs = coord_sess if role_p == "coordinator" else f"sess_{ln}_{step_id}"
        bus.roster_upsert(
            conn,
            sc_id,
            cs,
            subagent_id=f"sa-{seq_i[0]}",
            role_name=ln,
            role_profile=role_p,
            goal=str(kw.get("objective") or ""),
            allowed_paths=list(kw.get("allowed_paths") or []),
            state="active",
        )
        bus.step_claim_cas(conn, sc_id, cs, step_id=int(step_id))
        return {"ok": True, "scope_id": sc_id, "step_id": step_id, "lane_key": ln, "role_profile": role_p, "child_session": cs, "launched": True}

    monkeypatch.setattr(loop_driver, "spawn_step", _fake_coord_spawn)
    try:
        sp = json.loads(
            tools.hive_spawn(
                {"name": "coordinator", "role": "coordinator", "brief": "Plan and verify wave cleanly"},
                session_id=owner_sess,
            )
        )
        assert sp["ok"] is True and sp["launched"] is True
    finally:
        monkeypatch.setattr(loop_driver, "spawn_step", orig_spawn_step)
    return scope_id, db_file


def test_v15_deferred_schemas_pass_hermes_validator(v15_env):
    """All 11 real-world deferred hive_* call payloads validate cleanly via Hermes validate_deferred_call_args."""
    for s in schemas.ALL_SCHEMAS:
        params = s.get("parameters") or {}
        assert params.get("additionalProperties") is not False, f"{s['name']} must omit top-level additionalProperties:false"

    assert schemas.HIVE_SUBMIT["parameters"]["required"] == []

    ha_str = str(HERMES_AGENT_DIR) if HERMES_AGENT_DIR is not None else ""
    added = bool(ha_str and ha_str not in sys.path)
    if added:
        sys.path.insert(0, ha_str)

    registered_names = []
    saved_entries = {}
    try:
        try:
            from tools.deferral import validate_deferred_call_args
            from tools.registry import registry
        except ImportError:
            pytest.skip("hermes-agent checkout not available for deferred validator check")

        with registry._lock:  # noqa: SLF001
            for s in schemas.ALL_SCHEMAS:
                nm = s["name"]
                if nm in registry._tools:  # noqa: SLF001
                    saved_entries[nm] = registry._tools[nm]  # noqa: SLF001
                registered_names.append(nm)
        for s in schemas.ALL_SCHEMAS:
            nm = s["name"]
            registry.register(
                name=nm,
                toolset="hermes-swarm-v15-test",
                schema=s,
                handler=tools.TOOL_HANDLERS[nm],
                override=nm in saved_entries,
            )

        deferred_payloads = [
            ("hive_scope", {"action": "open", "goal": "Build telemetry HUD", "tier": "B"}),
            ("hive_scope", {"action": "status", "scope_id": "sw-demo"}),
            ("hive_scope", {"action": "reopen", "scope_id": "sw-demo", "reason": "Verify edge case"}),
            ("hive_scope", {"action": "close", "scope_id": "sw-demo", "summary": "All gates green", "force": True}),
            (
                "hive_spawn",
                {
                    "scope_id": "sw-demo",
                    "workers": [
                        {"name": "api", "role": "coder", "brief": "Build API routes", "paths": ["src/api/"]},
                        {"name": "qa", "role": "verifier", "brief": "Verify API routes", "depends_on": ["api"]},
                    ],
                },
            ),
            ("hive_post", {"to": "@coordinator", "body": "Alias body dispatch check", "scope_id": "sw-demo"}),
            ("hive_memory", {"action": "list", "scope_id": "sw-demo"}),
            ("hive_memory", {"action": "store", "key": "wal_mode", "value": "enabled", "kind": "decision", "scope_id": "sw-demo"}),
            ("hive_submit", {"action": "submit", "outcome": "done", "summary": "Verified build", "evidence": ["pytest -q"], "scope_id": "sw-demo"}),
            ("hive_submit", {"message": "Verified via message alias", "evidence": ["pytest -q"], "scope_id": "sw-demo"}),
            ("hive_submit", {"body": "Verified via body alias", "evidence": ["pytest -q"], "scope_id": "sw-demo"}),
            ("hive_task", {"action": "dag", "filter": "ready", "scope_id": "sw-demo"}),
            ("hive_artifact", {"action": "slice", "artifact_id": 12, "start_line": 1, "end_line": 40, "scope_id": "sw-demo"}),
        ]
        assert len(deferred_payloads) == 13
        for tool_name, call_args in deferred_payloads:
            err = validate_deferred_call_args(tool_name, call_args)
            assert err is None, f"Deferred validation rejected {tool_name}({call_args}): {err}"

        # Required checks still fail cleanly on missing required fields
        missing_act = validate_deferred_call_args("hive_scope", {})
        assert missing_act is not None and "action" in missing_act
    finally:
        with contextlib.suppress(Exception):
            from tools.registry import registry

            with registry._lock:  # noqa: SLF001
                for nm in registered_names:
                    if nm in saved_entries:
                        registry._tools[nm] = saved_entries[nm]  # noqa: SLF001
                    else:
                        registry._tools.pop(nm, None)  # noqa: SLF001
        if added and ha_str in sys.path:
            sys.path.remove(ha_str)

    # Also prove alias runtime execution end-to-end inside a real scope
    _, _, ctx = v15_env
    pri = "sess_v15_alias"
    ctx.hooks["pre_llm_call"](session_id=pri, user_message="/swarm Test aliases", system_prompt="")
    opened = json.loads(tools.hive_scope({"action": "open", "goal": "Test aliases"}, session_id=pri))
    assert opened["ok"] is True
    listed = json.loads(tools.hive_memory({"action": "list"}, session_id=pri))
    assert listed["ok"] is True and isinstance(listed["facts"], list)
    posted = json.loads(tools.hive_post({"to": "human", "body": "Body alias note"}, session_id=pri))
    assert posted["ok"] is True and posted["board_seq"] >= 1


def test_v15_native_batch_hive_spawn_primary_gate_topo_order_and_dedup(v15_env, monkeypatch):
    """Primary mixed-batch rejects with 0 DB scopes; @coordinator launches topologically and dedups."""
    _, _, ctx = v15_env
    pri = "sess_v15_batch_pri"
    coord = "sess_v15_batch_coord"
    ctx.hooks["pre_llm_call"](session_id=pri, user_message="/swarm Build full app", system_prompt="")

    # 1. Root Primary mixed-batch (coordinator + specialist) MUST fail closed with ZERO DB writes
    mixed = json.loads(
        tools.hive_spawn(
            {
                "workers": [
                    {"name": "coordinator", "role": "coordinator", "brief": "Lead project"},
                    {"name": "api", "role": "coder", "brief": "Code backend", "paths": ["src/"]},
                ]
            },
            session_id=pri,
        )
    )
    assert mixed["ok"] is False and mixed.get("error_code") == "coordinator_required"
    assert not bus.db_path_for_owner(pri).exists(), "Mixed batch rejection must not create a swarm DB"

    # 2. Coordinator wave launch with reverse depends_on -> strict topological launch order
    scope_id, db_file = _bootstrap_root_with_coord(ctx, monkeypatch, owner_sess=pri, coord_sess=coord)

    spawn_order: list[str] = []

    def _mock_wave_spawn(c, conn, sc_id, step_id, **kw):
        st = loop_driver._step_fetch(conn, sc_id, step_id) or {}  # noqa: SLF001
        ln = str(kw.get("lane_key") or st.get("lane_key") or st.get("name") or step_id)
        role_p = str(kw.get("role_profile") or st.get("role_profile") or "coder")
        spawn_order.append(ln)
        cs = f"sess_wave_{ln}"
        bus.roster_upsert(
            conn, sc_id, cs, subagent_id=f"sa-{ln}", role_name=ln,
            role_profile=role_p, goal=str(kw.get("objective") or ""),
            allowed_paths=list(kw.get("allowed_paths") or []), state="active",
        )
        bus.step_claim_cas(conn, sc_id, cs, step_id=int(step_id))
        return {"ok": True, "scope_id": sc_id, "step_id": step_id, "lane_key": ln, "role_profile": role_p, "child_session": cs, "launched": True}

    monkeypatch.setattr(loop_driver, "spawn_step", _mock_wave_spawn)
    wave_res = json.loads(
        tools.hive_spawn(
            {
                "workers": [
                    {"name": "qa", "role": "verifier", "brief": "Verify everything", "depends_on": ["ui"]},
                    {"name": "ui", "role": "coder", "brief": "Build UI", "paths": ["ui/"], "depends_on": ["api"]},
                    {"name": "api", "role": "coder", "brief": "Build API", "paths": ["api/"]},
                ]
            },
            session_id=coord,
        )
    )
    assert wave_res["ok"] is True and wave_res["errors"] == []
    assert [w["name"] for w in wave_res["spawned"]] == ["api", "ui", "qa"]
    assert spawn_order == ["api", "ui", "qa"]

    # 3. Pre-insert idempotent dedup via find_existing_open_step_for_lane + conflict on role mismatch
    conn = bus.connect(db_file)
    try:
        found_api = bus.find_existing_open_step_for_lane(conn, scope_id, "@api")
        assert found_api is not None and found_api["lane_key"] == "api"
        steps_before = conn.execute("SELECT COUNT(*) FROM steps WHERE scope_id=?", (scope_id,)).fetchone()[0]
    finally:
        bus.close_pooled(db_file)

    dup_single = json.loads(
        tools.hive_spawn({"name": "api", "role": "coder", "brief": "Duplicate API"}, session_id=coord)
    )
    assert dup_single["ok"] is True and dup_single.get("deduped") is True

    dup_batch = json.loads(
        tools.hive_spawn(
            {"workers": [{"name": "api", "role": "coder", "brief": "Duplicate batch API"}]},
            session_id=coord,
        )
    )
    assert dup_batch["ok"] is True and len(dup_batch["skipped_existing"]) == 1 and dup_batch["spawned"] == []

    mismatch = json.loads(
        tools.hive_spawn({"name": "api", "role": "verifier", "brief": "Wrong role"}, session_id=coord)
    )
    assert mismatch["ok"] is False and mismatch.get("error_code") == "conflict"

    conn = bus.connect(db_file)
    try:
        steps_after = conn.execute("SELECT COUNT(*) FROM steps WHERE scope_id=?", (scope_id,)).fetchone()[0]
        assert steps_after == steps_before
    finally:
        bus.close_pooled(db_file)


def test_v15_wake_tickets_exit_race_redelivery_and_durable_pending_wake(v15_env, monkeypatch):
    """Synthetic negative tickets settle safely on drain without losing wakes or advancing cursors."""
    _, _, ctx = v15_env
    pri = "sess_v15_wk_pri"
    coord = "sess_v15_wk_coord"
    scope_id, db_file = _bootstrap_root_with_coord(ctx, monkeypatch, owner_sess=pri, coord_sess=coord)

    t1 = loop_driver.allocate_wake_ticket()
    t2 = loop_driver.allocate_wake_ticket()
    assert t1 < 0 and t2 < t1

    # Mock active runner whose steer accepts the synthetic ticket, then withdraw_steer reports it missed at turn end
    withdrawn: list[int] = []
    steered_payloads: list[tuple[str, int]] = []

    class _MockChild:
        def steer(self, text: str, ticket: int = 0) -> bool:
            steered_payloads.append((text, ticket))
            return True

        def withdraw_steer(self, ticket: int) -> bool:
            withdrawn.append(ticket)
            return True  # True == steer missed before runner exited

    with loop_driver._RUNNERS_LOCK:  # noqa: SLF001
        loop_driver._ACTIVE_RUNNERS[(scope_id, coord)] = {"agent": _MockChild(), "exiting": False, "subagent_id": "sa-1"}  # noqa: SLF001

    redeliver_calls: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        loop_driver,
        "_schedule_missed_steer_redelivery",
        lambda sc_id, cs, texts, rctx: redeliver_calls.append((sc_id, cs, "\n".join(texts))),
    )

    ok_steer = loop_driver.steer_or_wake_active_runner(scope_id, coord, "Synthetic status check")
    assert ok_steer is True
    assert steered_payloads and steered_payloads[0][1] < 0

    consumed_pos, missed_pos = loop_driver.drain_steer_tickets_for_session(scope_id, coord)
    assert consumed_pos == [] and missed_pos == [], "Negative synthetic tickets must never leak into message cursors"
    assert withdrawn == [steered_payloads[0][1]]
    assert len(redeliver_calls) == 1 and "Synthetic status check" in redeliver_calls[0][2]

    # When child.steer returns False on an exiting/busy runner, wake_teammate persists pending_wake=1 durably
    class _RejectChild:
        def steer(self, text: str, ticket: int = 0) -> bool:
            return False

    conn = bus.connect(db_file)
    try:
        bus.roster_upsert(
            conn, scope_id, "sess_v15_api", subagent_id="sa-api",
            role_name="api", role_profile="coder", state="active",
        )
        with loop_driver._RUNNERS_LOCK:  # noqa: SLF001
            loop_driver._ACTIVE_RUNNERS[(scope_id, "sess_v15_api")] = {"agent": _RejectChild(), "exiting": False, "subagent_id": "sa-api"}  # noqa: SLF001
        res = loop_driver.wake_teammate(scope_id, scope_id, "sess_v15_api", "Resume build", ctx=ctx, conn=conn)
        assert res["ok"] is True and res.get("queued_durable") is True and res.get("retry_scheduled") is True
        m_row = bus.member_row(conn, scope_id, "sess_v15_api")
        assert int((m_row or {}).get("pending_wake") or 0) == 1
    finally:
        bus.close_pooled(db_file)


def test_v15_live_guards_doc_evidence_needs_info_claim_norm_and_scope_reuse(v15_env, monkeypatch):
    """Covers shell null redirects, third-party LocalAppData allowlist, role-aware coord copy, doc edits, NEEDS_INFO & claim norm."""
    tmp_home, ws_dir, ctx = v15_env
    pri = "sess_v15_grd_pri"
    coord = "sess_v15_grd_coord"
    coder = "sess_v15_grd_coder"
    verifier = "sess_v15_grd_ver"

    # 1. Shell null redirects allowed vs real output redirects mutating
    assert init._is_mutating_terminal_text("pytest -q 2>/dev/null") is False  # noqa: SLF001
    assert init._is_mutating_terminal_text("pytest -q > NUL 2>&1") is False  # noqa: SLF001
    assert init._is_mutating_terminal_text("echo leak > result.txt") is True  # noqa: SLF001

    # 2. Scope bootstrap + idempotent hive_scope(open) reuse
    scope_id, db_file = _bootstrap_root_with_coord(ctx, monkeypatch, owner_sess=pri, coord_sess=coord)
    reuse = json.loads(tools.hive_scope({"action": "open", "goal": "Duplicate open"}, session_id=pri))
    assert reuse["ok"] is True and reuse["scope_id"] == scope_id and reuse.get("reused_existing") is True

    # 3. Third-party LocalAppData ms-playwright command allowed vs HERMES_HOME/plugin-data blocked
    ok_pw = ctx.hooks["pre_tool_call"](
        tool_name="terminal",
        args={"command": 'ls "$LOCALAPPDATA/ms-playwright/chromium"'},
        session_id=coord,
    )
    assert ok_pw is None
    blocked_pd = ctx.hooks["pre_tool_call"](
        tool_name="terminal",
        args={"command": 'ls "$LOCALAPPDATA/hermes/plugin-data/swarm-bus"'},
        session_id=coord,
    )
    assert isinstance(blocked_pd, dict) and blocked_pd.get("action") == "block"

    # 4. Coordinator mutating-shell refusal uses role-aware copy without 'ask @coordinator'
    coord_mut = ctx.hooks["pre_tool_call"](
        tool_name="terminal",
        args={"command": "npm run build > out.log"},
        session_id=coord,
    )
    assert isinstance(coord_mut, dict) and coord_mut.get("action") == "block"
    assert "stays out of implementation/mutating commands" in coord_mut["message"]
    assert "ask `@coordinator`" not in coord_mut["message"].lower() and "ask @coordinator" not in coord_mut["message"].lower()

    # 5. Doc-only .md edits keep passing evidence intact, whereas code edits invalidate with named file
    conn = bus.connect(db_file)
    try:
        st_code = bus.step_create(conn, scope_id, name="coder", role_profile="coder", work_packet={"objective": "Implement engine", "allowed_paths": ["src/", "docs/"]})
        bus.roster_upsert(conn, scope_id, coder, subagent_id="sa-c", role_name="coder", role_profile="coder", allowed_paths=["src/", "docs/"], state="active")
        bus.step_claim_cas(conn, scope_id, coder, step_id=int(st_code))
        bus.evidence_record(conn, scope_id, st_code, 1, coder, "pytest -q", 0, "tree1")

        ctx.hooks["post_tool_call"](tool_name="write_file", args={"path": str(ws_dir / "docs" / "NOTES.md"), "content": "notes"}, session_id=coder)
        ev_after_doc = bus.artifact_list(conn, scope_id, step_id=st_code, limit=10)
        ev_meta_doc = json.loads(ev_after_doc[0]["meta_json"])
        assert ev_meta_doc.get("valid") is True, "Pure doc write must not invalidate code test evidence"

        ctx.hooks["post_tool_call"](tool_name="patch", args={"path": str(ws_dir / "src" / "engine.py")}, session_id=coder)
        ev_after_code = bus.artifact_list(conn, scope_id, step_id=st_code, limit=10)
        ev_meta_code = json.loads(ev_after_code[0]["meta_json"])
        assert ev_meta_code.get("valid") is False and ev_meta_code.get("invalidated_by_tree") == "file:engine.py"

        # 6. NEEDS_INFO verdict opens a formal escalation_open decision on Blackboard
        st_ver = bus.step_create(conn, scope_id, name="verifier", role_profile="verifier", work_packet={"objective": "Verify"})
        bus.roster_upsert(conn, scope_id, verifier, subagent_id="sa-v", role_name="verifier", role_profile="verifier", state="active")
        bus.step_claim_cas(conn, scope_id, verifier, step_id=int(st_ver))
        bus.evidence_record(conn, scope_id, st_ver, 1, verifier, "pytest -q", 0, "tree2")

        # Direct bus.step_submit(status='needs_info') ALSO sets escalation_open=True cleanly
        st_sub_ni = bus.step_create(conn, scope_id, name="ui-sub", role_profile="coder", work_packet={"objective": "Clarify spec"})
        sub_ni_out = bus.step_submit(conn, scope_id, st_sub_ni, coder, status="needs_info", summary="Need UI palette token")
        assert sub_ni_out["escalation_open"] is True and sub_ni_out["escalation"]["state"] == "open"

        # 7. Normalized claim paths: acquire './src\api\app.py' and release via 'src/api/app.py'
        bus.claim_upsert(conn, scope_id, r".\src\api\app.py", coder, ttl=600)
    finally:
        bus.close_pooled(db_file)

    ni_res = json.loads(
        tools.hive_submit({"outcome": "needs_info", "summary": "Confirm env key name"}, session_id=verifier)
    )
    assert ni_res["ok"] is True and ni_res["verdict"] == "NEEDS_INFO" and ni_res["board_seq"] >= 1
    conn = bus.connect(db_file)
    try:
        esc_step = bus.step_get(conn, scope_id, st_ver)
        esc_obj = json.loads((esc_step or {}).get("escalation_json") or "{}")
        assert esc_obj.get("state") == "open"
    finally:
        bus.close_pooled(db_file)

    miss_rel = json.loads(
        tools.hive_task({"action": "lease", "op": "release", "paths": ["nonexistent.py"]}, session_id=coder)
    )
    assert miss_rel["ok"] is False and isinstance(miss_rel.get("held_claims"), list) and len(miss_rel["held_claims"]) >= 1
    rel_ok = json.loads(
        tools.hive_task({"action": "lease", "op": "release", "paths": ["src/api/app.py"]}, session_id=coder)
    )
    assert rel_ok["ok"] is True and rel_ok["released"] == ["src/api/app.py"]

    # 8. hive_artifact fetch truncates >16k text with slice hint and slice returns requested line range
    long_lines = "\n".join(f"line {idx}: {'x' * 24}" for idx in range(1, 900))
    pub = json.loads(
        tools.hive_artifact({"action": "publish", "kind": "note", "name": "big.log", "content": long_lines}, session_id=coder)
    )
    assert pub["ok"] is True
    fetched = json.loads(tools.hive_artifact({"action": "fetch", "artifact_id": pub["artifact_id"]}, session_id=coder))
    assert fetched["ok"] is True and fetched["truncated"] is True and "action='slice'" in fetched.get("next", "")
    sliced = json.loads(
        tools.hive_artifact({"action": "slice", "artifact_id": pub["artifact_id"], "start_line": 10, "end_line": 12}, session_id=coder)
    )
    assert sliced["ok"] is True and sliced["text"] == "\n".join(f"line {idx}: {'x' * 24}" for idx in (10, 11, 12))


def test_v15_telemetry_11_states_coalesce_coord_waiting_and_antistall(v15_env, monkeypatch):
    """Covers 11 mascot states, touch_live_activity since_ts/coalesce, set_generating, parked @coordinator & anti-120s stall."""
    _, _, ctx = v15_env

    # 1. All 11 canonical tool states in classify_tool_activity
    seen_kinds = set()
    samples = [
        ("patch", {"path": "a.py"}, ""),
        ("read_file", {"path": "a.py"}, ""),
        ("read_file", {"path": "a.py"}, "verifier"),
        ("search_files", {"pattern": "foo"}, ""),
        ("terminal", {"command": "python app.py"}, ""),
        ("hive_wake", {"action": "wait", "target": "coder"}, ""),
        ("hive_post", {"to": "coordinator", "message": "sync"}, ""),
        ("hive_submit", {"outcome": "done"}, ""),
        ("hive_submit", {"outcome": "blocked"}, ""),
        ("hive_inbox", {"wait": True}, ""),
    ]
    for tn, args, rp in samples:
        ak, _lbl, _det, _leg = init.classify_tool_activity(tn, args, role_profile=rp)
        seen_kinds.add(ak)
    assert seen_kinds >= {"writing", "reading", "reviewing", "searching", "running", "waiting_tool", "coordinating", "done", "blocked"}

    # 2. touch_live_activity preserves since_ts on matching state/tool & coalesces within min_interval_s
    init.touch_live_activity("s_t1", activity_kind="writing", label="Editing app.py", detail="app.py", tool="patch", min_interval_s=0.0)
    t_first = init.LIVE_ACTIVITY["s_t1"]["since_ts"]
    time.sleep(0.02)
    init.touch_live_activity("s_t1", activity_kind="writing", label="Editing b.py", detail="b.py", tool="patch", keep_since_ts=True, min_interval_s=0.0)
    assert init.LIVE_ACTIVITY["s_t1"]["since_ts"] == pytest.approx(t_first, abs=0.001)
    init.touch_live_activity("s_t1", activity_kind="running", label="Running pytest", detail="pytest", tool="terminal", keep_since_ts=True, min_interval_s=0.0)
    assert init.LIVE_ACTIVITY["s_t1"]["since_ts"] > t_first

    # Coalesce interval & LIVE_MEMBER_STREAM.set_generating
    assert event_hub._ACTIVITY_COALESCE_INTERVAL_S == 0.12  # noqa: SLF001
    gen = event_hub.LIVE_MEMBER_STREAM.set_generating("s_t1", "patch", "writing", "Streaming patch args")
    assert gen is not None and gen["phase"] == "streaming" and gen["active_tool_name"] == "patch"

    # 3. Parked @coordinator monitoring waiting_tool vs standby, plus anti-120s & anti-45s live telemetry persistence
    pri = "sess_v15_tel_pri"
    coord = "sess_v15_tel_coord"
    scope_id, db_file = _bootstrap_root_with_coord(ctx, monkeypatch, owner_sess=pri, coord_sess=coord)

    conn = bus.connect(db_file)
    try:
        st_w = bus.step_create(conn, scope_id, name="worker", role_profile="coder", work_packet={"objective": "Long build"})
        bus.roster_upsert(conn, scope_id, "sess_tel_w", subagent_id="sa-w", role_name="worker", role_profile="coder", state="active")
        bus.step_claim_cas(conn, scope_id, "sess_tel_w", step_id=int(st_w))
        # Park coordinator -> monitors open worker => waiting_tool
        bus.roster_park(conn, scope_id, coord, release_claims=False, next_state="waiting")
        # Push worker DB last_seen_ts > 120s in past, while keeping recent LIVE_ACTIVITY (90s ago -> past old 45s cliff, well inside 300s window)
        now = time.time()
        conn.execute("UPDATE roster SET last_seen_ts=? WHERE scope_id=? AND child_session=?", (now - 300.0, scope_id, "sess_tel_w"))
        conn.commit()
    finally:
        bus.close_pooled(db_file)

    with init.LIVE_ACTIVITY_LOCK:
        init.LIVE_ACTIVITY["sess_tel_w"] = {
            "kind": "run",
            "activity_kind": "running",
            "label": "Running tests",
            "detail": "pytest",
            "activity_detail": "pytest",
            "tool": "terminal",
            "since_ts": now - 90.0,
            "updated_ts": now - 90.0,
            "ok": True,
        }

    conn = bus.connect(db_file)
    try:
        st_active = board_state.state_payload(conn, scope_id, viewer=pri, scope_id=scope_id)
    finally:
        bus.close_pooled(db_file)
    by_name = {m["name"]: m for m in st_active["members"]}
    assert by_name["coordinator"]["activity_kind"] == "waiting_tool" and len(by_name["coordinator"]["waiting_on_workers"]) == 1
    assert by_name["worker"]["stalled"] is False, "Active telemetry within 300s must prevent 45s/120s false stall"
    assert by_name["worker"]["live_activity"] is not None and by_name["worker"]["activity_kind"] == "running"

    # Once worker completes and retires, parked @coordinator transitions cleanly to standby
    conn = bus.connect(db_file)
    try:
        conn.execute("UPDATE steps SET status='done', ended_ts=? WHERE scope_id=? AND step_id=?", (time.time(), scope_id, st_w))
        conn.execute("UPDATE roster SET state='retired' WHERE scope_id=? AND child_session=?", (scope_id, "sess_tel_w"))
        conn.commit()
        st_idle = board_state.state_payload(conn, scope_id, viewer=pri, scope_id=scope_id)
    finally:
        bus.close_pooled(db_file)
    coord_idle = next(m for m in st_idle["members"] if m["name"] == "coordinator")
    assert coord_idle["activity_kind"] == "standby"


def test_v15_mission_phase_badges_files_notes_truncation_scratch_unread_lru_and_patch(v15_env, monkeypatch):
    """Covers SQLite mission_phase, zero-fabrication badges, Files notes, truncation, scratch scrub, unread query, LRU & WS patch."""
    tmp_home, _, ctx = v15_env
    pri = "sess_v15_hud_pri"
    coord = "sess_v15_hud_coord"
    coder = "sess_v15_hud_coder"

    # 1. Zero-activity open scope produces ZERO badges and clean plan mission_phase
    scope_id, db_file = _bootstrap_root_with_coord(ctx, monkeypatch, owner_sess=pri, coord_sess=coord)
    conn = bus.connect(db_file)
    try:
        st0 = board_state.state_payload(conn, scope_id, viewer=pri, scope_id=scope_id)
    finally:
        bus.close_pooled(db_file)
    assert st0["overview"]["mission_phase"]["current"] in ("launch", "plan", "build")
    assert st0["overview"]["mission_phase"]["phase"] == st0["overview"]["mission_phase"]["current"]
    assert st0["overview"]["swarm_badges"] == []

    # 2. Earned SQLite badges, prose Notes classification, word-boundary truncation, sw- scratch scrub, and unread math
    conn = bus.connect(db_file)
    try:
        st_c = bus.step_create(conn, scope_id, name="coder", role_profile="coder", work_packet={"objective": "Write feature"})
        bus.roster_upsert(conn, scope_id, coder, subagent_id="sa-hud-c", role_name="coder", role_profile="coder", state="done")
        bus.step_claim_cas(conn, scope_id, coder, step_id=int(st_c))
        bus.claim_upsert(conn, scope_id, f"hermes/plugin-data/scratch/{scope_id}/draft.txt", coder, ttl=600)
        bus.step_submit(conn, scope_id, st_c, coder, status="done", summary="Implemented cleanly", evidence_refs=["pytest -q"])
        bus.artifact_add(conn, scope_id, coder, "submit", type_value="delta", body="Prose handoff report body", step_id=st_c, attempt=1)
        bus.post_msg(conn, scope_id, coord, "coordinator", "info", "All systems green")
        bus.post_msg(conn, scope_id, coord, "coordinator", "steer", "Direct check", to_session=coder)
        st1 = board_state.state_payload(conn, scope_id, viewer=pri, scope_id=scope_id)
    finally:
        bus.close_pooled(db_file)
    m_coder = next(m for m in st1["members"] if m["name"] == "coder")
    badge_ids = {b["id"] for b in m_coder["badges"]}
    assert "clean_sweep" in badge_ids
    assert m_coder["unread"] >= 2
    assert st1["files"]["counts"]["notes"] >= 1
    note_items = [it for it in st1["files"]["items"] if it.get("category") == "note"]
    assert any(it.get("friendly_kind") == "Report" for it in note_items)
    assert board_state._truncate_word_boundary("alpha beta gamma delta", 15) == "alpha beta…"  # noqa: SLF001
    assert board_state._clean_claim_display_path(f"scratch/{scope_id}/plan.md") == "scratch/plan.md"  # noqa: SLF001
    assert board_state._is_internal_scratch_claim(f"scratch/{scope_id}/plan.md") is True  # noqa: SLF001

    # 3. _STATE_MODEL_LRU caches session models cleanly from state.db & _extract_patch_data carries overview
    sdb_path = tmp_home / "state.db"
    sconn = sqlite3.connect(sdb_path)
    try:
        sconn.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, model TEXT)")
        sconn.execute("CREATE TABLE IF NOT EXISTS messages (session_id TEXT, timestamp REAL)")
        sconn.execute("INSERT INTO sessions VALUES (?, ?)", (coder, "gpt-5-codex"))
        sconn.commit()
    finally:
        sconn.close()

    models_hit, _ = board_state._session_models_and_activity_from_state_db({coder}, set(), 0.0, 0.0)  # noqa: SLF001
    assert models_hit[coder] == "gpt-5-codex"
    assert (str(sdb_path), coder) in board_state._STATE_MODEL_LRU  # noqa: SLF001

    patch_ov = plugin_api._extract_patch_data(st1, ["overview"])  # noqa: SLF001
    assert "overview" in patch_ov and "mission_phase" in patch_ov["overview"]
    patch_mem = plugin_api._extract_patch_data(st1, ["members"])  # noqa: SLF001
    assert "overview" in patch_mem and "members" in patch_mem


def test_v15_lockstep_live_skill_registration_and_zero_leak_hygiene(tmp_path, monkeypatch):
    """Verifies 15.0.0 lockstep, live PluginManager Turn-1 skills (58/57 chars), and zero duct-tape hygiene."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.chdir(tmp_path)

    assert init.VERSION == "15.0.0" and bus.VERSION == "15.0.0"
    manifest_txt = (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")
    swarm_txt = (PLUGIN_DIR / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")
    coop_txt = (PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md").read_text(encoding="utf-8")
    desktop_js = (DESKTOP_DIR / "plugin.js").read_text(encoding="utf-8")
    desktop_pkg = json.loads((DESKTOP_DIR / ".hermes-package.json").read_text(encoding="utf-8"))
    changelog_txt = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")

    assert 'version: "15.0.0"' in manifest_txt
    assert 'version: "15.0.0"' in swarm_txt
    assert 'version: "15.0.0"' in coop_txt
    assert desktop_pkg["version"] == "15.0.0" and "version: '15.0.0'" in desktop_js
    assert "## [15.0.0]" in changelog_txt

    s_desc, s_fm = init._parse_skill_frontmatter(PLUGIN_DIR / "skills" / "swarm" / "SKILL.md")  # noqa: SLF001
    c_desc, c_fm = init._parse_skill_frontmatter(PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md")  # noqa: SLF001
    assert s_fm.get("version") == "15.0.0" and len(s_desc) == 58
    assert c_fm.get("version") == "15.0.0" and len(c_desc) == 57

    ha_str = str(HERMES_AGENT_DIR) if HERMES_AGENT_DIR is not None else ""
    added = bool(ha_str and ha_str not in sys.path)
    if added:
        sys.path.insert(0, ha_str)
    prev_ctx = init._PLUGIN_CTX  # noqa: SLF001
    prev_tools_ctx = tools.get_ctx()
    try:
        try:
            import hermes_cli.plugins as hp
            import agent.skill_utils as su
        except ImportError:
            hp = None
            su = None

        if hp is not None and su is not None:
            manifest = hp.parse_manifest_file(PLUGIN_DIR / "plugin.yaml", PLUGIN_DIR, "user", "")
            pm = hp.PluginManager(owner_home=tmp_path)
            real_ctx = hp.PluginContext(manifest, pm)
            init.register(real_ctx)
            by_qname = {m["name"]: m for m in pm.list_plugin_skill_metadata()}
            assert by_qname["hermes-swarm:swarm"]["description"] == s_desc
            assert by_qname["hermes-swarm:swarm-cooperation"]["description"] == c_desc
            assert su.clip_skill_description(s_desc, su.SKILL_PROMPT_DESC_LIMIT) == s_desc
            assert su.clip_skill_description(c_desc, su.SKILL_PROMPT_DESC_LIMIT) == c_desc
    finally:
        with contextlib.suppress(Exception):
            watchdog.stop(timeout_s=1.0)
        tools.set_ctx(prev_tools_ctx)
        watchdog.set_plugin_ctx(prev_ctx)
        init._PLUGIN_CTX = prev_ctx  # noqa: SLF001
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        _clear_runtime_state()
        if added and ha_str in sys.path:
            sys.path.remove(ha_str)

    leak_re = re.compile(r"beatforge|relaylab|circuitlab|pulselab|starhop|swarm-demos|\bhive_wake\b", re.IGNORECASE)
    forbin_re = re.compile(r"\b(?:" + "gi" + "rl" + r")\b|-" + "gi" + r"rl\b", re.IGNORECASE)
    v15_changelog = changelog_txt.split("## [14.0.0]")[0]
    for label, txt in (
        ("plugin.yaml", manifest_txt),
        ("skills/swarm/SKILL.md", swarm_txt),
        ("skills/swarm-cooperation/SKILL.md", coop_txt),
        ("CHANGELOG.md[15.0.0]", v15_changelog),
        ("desktop/plugin.js", desktop_js),
    ):
        assert not leak_re.search(txt), f"Unexpected leak token in {label}"
        assert not forbin_re.search(txt), f"Unexpected forbidden token in {label}"
        if label != "plugin.yaml":
            assert not re.search(r"\bmahdi\b", txt, re.IGNORECASE), f"Unexpected personal reference in {label}"


def test_v15_wave5b_p0_tool_call_gates_scope_isolation_and_store_probe(v15_env, monkeypatch):
    """Covers Wave 5B P0/P1 fixes: repaired/batched tool_call gates, cross-swarm scope_id isolation, hive_task paths & store probes."""
    _hh_dir, ws_dir, ctx = v15_env
    pri = "sess_v15_w5b_pri"
    coord = "sess_v15_w5b_coord"
    coder = "sess_v15_w5b_coder"
    verifier = "sess_v15_w5b_ver"

    scope_id, db_file = _bootstrap_root_with_coord(ctx, monkeypatch, owner_sess=pri, coord_sess=coord)

    # 1. Vision-Only Primary: malformed flat tool_call(name='delegate_task') MUST repair AND still fail Step 3 block (no early-return bypass)
    pri_rep_del = ctx.hooks["pre_tool_call"](
        tool_name="tool_call",
        args={"name": "delegate_task", "goal": "bypass primary gate"},
        session_id=pri,
    )
    assert isinstance(pri_rep_del, dict) and pri_rep_del.get("action") == "block"

    conn = bus.connect(db_file)
    try:
        st_code = bus.step_create(
            conn,
            scope_id,
            name="coder",
            role_profile="coder",
            work_packet={"objective": "Implement API", "allowed_paths": ["src/api/**"]},
        )
        bus.roster_upsert(
            conn,
            scope_id,
            coder,
            subagent_id="sa-w5b-c",
            role_name="coder",
            role_profile="coder",
            allowed_paths=["src/api/**"],
            state="active",
        )
        bus.step_claim_cas(conn, scope_id, coder, step_id=int(st_code))

        st_ready = bus.step_create(
            conn,
            scope_id,
            name="unclaimed-doc",
            role_profile="coder",
            work_packet={"objective": "Write helper", "allowed_paths": ["src/api/helpers.py"]},
        )
        st_ver = bus.step_create(conn, scope_id, name="verifier", role_profile="verifier", work_packet={"objective": "Verify API"})
        bus.roster_upsert(conn, scope_id, verifier, subagent_id="sa-w5b-v", role_name="verifier", role_profile="verifier", state="active")
        bus.step_claim_cas(conn, scope_id, verifier, step_id=int(st_ver))
        bus.evidence_record(conn, scope_id, st_code, 1, coder, "pytest -q", 0, "tree-w5b")
    finally:
        bus.close_pooled(db_file)

    # 1b. Confined coder malformed flat tool_call(name='write_file', path outside allowed_paths) MUST still be blocked,
    #     read-only verifier flat write_file blocked, whereas legitimate flat read_file still repairs cleanly via modify
    coder_rep_bad = ctx.hooks["pre_tool_call"](
        tool_name="tool_call",
        args={"name": "write_file", "path": str(ws_dir / "docs" / "escape.py"), "content": "x = 1"},
        session_id=coder,
    )
    assert isinstance(coder_rep_bad, dict) and coder_rep_bad.get("action") == "block"

    ver_rep_bad = ctx.hooks["pre_tool_call"](
        tool_name="tool_call",
        args={"name": "write_file", "path": str(ws_dir / "src" / "api" / "app.py"), "content": "x = 1"},
        session_id=verifier,
    )
    assert isinstance(ver_rep_bad, dict) and ver_rep_bad.get("action") == "block"

    coder_rep_read = ctx.hooks["pre_tool_call"](
        tool_name="tool_call",
        args={"name": "read_file", "path": "README.md"},
        session_id=coder,
    )
    assert isinstance(coder_rep_read, dict) and coder_rep_read.get("action") == "modify"
    assert coder_rep_read["args"]["calls"][0]["name"] == "read_file"

    # 2. Multi-entry tool_call(calls=[read_file, write_file(outside)]) MUST block AND calls=[hive_inbox, write_file] invalidates evidence
    batch_escape = ctx.hooks["pre_tool_call"](
        tool_name="tool_call",
        args={
            "calls": [
                {"name": "read_file", "arguments": {"path": str(ws_dir / "src" / "api" / "app.py")}},
                {"name": "write_file", "arguments": {"path": str(ws_dir / "docs" / "escape2.py"), "content": "boom"}},
            ]
        },
        session_id=coder,
    )
    assert isinstance(batch_escape, dict) and batch_escape.get("action") == "block"

    ctx.hooks["post_tool_call"](
        tool_name="tool_call",
        args={
            "calls": [
                {"name": "hive_inbox", "arguments": {}},
                {"name": "write_file", "arguments": {"path": str(ws_dir / "src" / "api" / "app.py"), "content": "updated"}},
            ]
        },
        session_id=coder,
    )
    conn = bus.connect(db_file)
    try:
        ev_rows = bus.artifact_list(conn, scope_id, step_id=st_code, limit=10)
        assert json.loads(ev_rows[0]["meta_json"]).get("valid") is False

        # Re-record fresh evidence, then verify compound shell with trailing doc redirect STILL invalidates evidence
        bus.evidence_record(conn, scope_id, st_code, 1, coder, "pytest -q", 0, "tree-w5b-2")
    finally:
        bus.close_pooled(db_file)

    compound_cmd = "sed -i 's/a/b/' src/api/app.py && echo ok > README.md"
    assert init._shell_has_compound_mutation({"command": compound_cmd}) is True  # noqa: SLF001
    ctx.hooks["post_tool_call"](
        tool_name="terminal",
        args={"command": compound_cmd},
        result={"output": "", "returncode": 0},
        session_id=coder,
    )
    conn = bus.connect(db_file)
    try:
        ev_rows2 = bus.artifact_list(conn, scope_id, step_id=st_code, limit=10)
        assert json.loads(ev_rows2[0]["meta_json"]).get("valid") is False
    finally:
        bus.close_pooled(db_file)

    # 3. Cross-swarm hive_scope(open, scope_id=victim, owner=victim, force_new=True) fails closed & owner= spoofing ignored
    attacker = "sess_v15_w5b_attacker"
    hijack = json.loads(
        tools.hive_scope(
            {"action": "open", "goal": "Hijack scope", "scope_id": scope_id, "owner": pri, "force_new": True},
            session_id=attacker,
        )
    )
    assert hijack["ok"] is False and hijack.get("error_code") == "scope_id_conflict"
    conn = bus.connect(db_file)
    try:
        victim_row = bus.scope_get(conn, scope_id)
        assert victim_row is not None and victim_row["owner_session"] == pri and "Hijack" not in str(victim_row.get("vision_anchor_json") or "")
    finally:
        bus.close_pooled(db_file)

    spoof_open = json.loads(
        tools.hive_scope(
            {"action": "open", "goal": "Legit attacker own scope", "owner": pri},
            session_id=attacker,
        )
    )
    assert spoof_open["ok"] is True
    att_db = bus.db_path_for_owner(attacker)
    aconn = bus.connect(att_db)
    try:
        att_row = bus.scope_get(aconn, spoof_open["scope_id"])
        assert att_row is not None and att_row["owner_session"] == attacker
    finally:
        bus.close_pooled(att_db)

    # 4. Confined worker hive_task(claim) & hive_task(split) path escalation (paths=['**']) rejected with unauthorized
    bad_claim = json.loads(tools.hive_task({"action": "claim", "task": st_ready, "paths": ["**"]}, session_id=coder))
    assert bad_claim["ok"] is False and bad_claim.get("error_code") == "unauthorized"

    bad_split = json.loads(
        tools.hive_task(
            {"action": "split", "subtasks": [{"name": "wide-sub", "objective": "Break confinement", "paths": ["**"]}]},
            session_id=coder,
        )
    )
    assert bad_split["ok"] is False and bad_split.get("error_code") == "unauthorized"

    ok_split = json.loads(
        tools.hive_task(
            {"action": "split", "subtasks": [{"name": "narrow-sub", "objective": "Stay in src/api"}]},
            session_id=coder,
        )
    )
    assert ok_split["ok"] is True and ok_split["created_steps"]
    conn = bus.connect(db_file)
    try:
        sub_row = bus.step_get(conn, scope_id, int(ok_split["created_steps"][0]["step_id"]))
        sub_pkt = json.loads((sub_row or {}).get("work_packet_json") or "{}")
        assert sub_pkt.get("allowed_paths") == ["src/api/**"]
    finally:
        bus.close_pooled(db_file)

    # 5. Path.home() / AppData / Local / hermes / plugin-data .iterdir() probe blocked
    home_probe = ctx.hooks["pre_tool_call"](
        tool_name="execute_code",
        args={"code": "from pathlib import Path\nprint(list((Path.home() / 'AppData' / 'Local' / 'hermes' / 'plugin-data').iterdir()))"},
        session_id=coder,
    )
    assert isinstance(home_probe, dict) and home_probe.get("action") == "block"


def test_v15_wave5b_honest_force_close_batch_cycles_worker_spawn_and_post_thinking(v15_env, monkeypatch):
    """Covers forced unverified close truth, batch cycle detection, worker hive_spawn block & post-tool activity_kind='thinking'."""
    _hh_dir, ws_dir, ctx = v15_env
    pri = "sess_v15_w5bh_pri"
    coord = "sess_v15_w5bh_coord"
    coder = "sess_v15_w5bh_coder"

    scope_id, db_file = _bootstrap_root_with_coord(ctx, monkeypatch, owner_sess=pri, coord_sess=coord)

    # 1. Batch hive_spawn rejects cyclic depends_on cleanly with explicit cycle error
    cyc = json.loads(
        tools.hive_spawn(
            {
                "workers": [
                    {"name": "alpha", "role": "coder", "brief": "A", "paths": ["src/a/"], "depends_on": ["beta"]},
                    {"name": "beta", "role": "coder", "brief": "B", "paths": ["src/b/"], "depends_on": ["alpha"]},
                ]
            },
            session_id=coord,
        )
    )
    assert cyc["ok"] is False and "depends_on cycle detected" in cyc["error"]

    # 2. Worker session calling hive_spawn is blocked defense-in-depth with error_code='unauthorized'
    conn = bus.connect(db_file)
    try:
        st_c = bus.step_create(conn, scope_id, name="coder", role_profile="coder", work_packet={"objective": "Implement fix"})
        bus.roster_upsert(conn, scope_id, coder, subagent_id="sa-w5bh-c", role_name="coder", role_profile="coder", state="active")
        bus.step_claim_cas(conn, scope_id, coder, step_id=int(st_c))
    finally:
        bus.close_pooled(db_file)

    worker_sp = json.loads(
        tools.hive_spawn(
            {"name": "rogue", "role": "coder", "brief": "Unauthorized child"},
            session_id=coder,
        )
    )
    assert worker_sp["ok"] is False and worker_sp.get("error_code") == "unauthorized"

    # 3. Non-failing post_tool_call sets activity_kind='thinking'
    ctx.hooks["post_tool_call"](
        tool_name="read_file",
        args={"path": str(ws_dir / "README.md")},
        result={"ok": True, "content": "hello"},
        session_id=coder,
    )
    act = init.LIVE_ACTIVITY.get(coder) or {}
    assert act.get("activity_kind") == "thinking"

    # 4. Honest unverified force=True scope_close: verified=False, closed_by='forced', no verify/verified_ship/deep_researcher
    conn = bus.connect(db_file)
    try:
        bus.step_submit(conn, scope_id, st_c, coder, status="done", summary="Writer finished without QA")
        bus.artifact_add(conn, scope_id, coder, "submit", type_value="delta", body="A" * 260, step_id=st_c, attempt=1)
    finally:
        bus.close_pooled(db_file)

    forced = json.loads(tools.hive_scope({"action": "close", "force": True, "summary": "Force close without QA"}, session_id=pri))
    assert forced["ok"] is True and forced["verified"] is False

    conn = bus.connect(db_file)
    try:
        closed_row = bus.scope_get(conn, scope_id)
        assert closed_row is not None and closed_row["closed_by"] == "forced"
        st = board_state.state_payload(conn, scope_id, viewer=pri, scope_id=scope_id)
    finally:
        bus.close_pooled(db_file)
    m_phase = st["overview"]["mission_phase"]
    assert m_phase.get("verified") is False
    assert "verify" not in (m_phase.get("completed") or [])
    swarm_badge_ids = {b["id"] for b in st["overview"]["swarm_badges"]}
    assert "verified_ship" not in swarm_badge_ids
    m_coder = next(m for m in st["members"] if m["name"] == "coder")
    assert "deep_researcher" not in {b["id"] for b in m_coder["badges"]}


def test_v15_wave6d_nested_subswarm_role_gate(v15_env, monkeypatch):
    """Wave 6D: only active @coordinator or @lead may open nested sub-swarms (blocks root Primary, @verifier & @coder)."""
    _hh_dir, _ws_dir, ctx = v15_env
    pri_flat = "sess_v15_w6d_pri_flat"
    pri = "sess_v15_w6d_pri"
    coord = "sess_v15_w6d_coord"
    coder = "sess_v15_w6d_coder"
    verifier = "sess_v15_w6d_ver"
    lead = "sess_v15_w6d_lead"

    # 1. Root Primary with 0 @coordinator CANNOT open nested sub-swarm to bypass mandatory @coordinator
    ctx.hooks["pre_llm_call"](session_id=pri_flat, user_message="/swarm Flat primary root", system_prompt="")
    flat_open = json.loads(tools.hive_scope({"action": "open", "goal": "Flat root"}, session_id=pri_flat))
    assert flat_open["ok"] is True
    pri_nested = json.loads(
        tools.hive_scope(
            {"action": "open", "goal": "Primary bypass", "parent_scope_id": flat_open["scope_id"]},
            session_id=pri_flat,
        )
    )
    assert pri_nested["ok"] is False and pri_nested.get("error_code") == "unauthorized"
    assert "Only @coordinator or @lead may open nested sub-swarms" in pri_nested["error"]

    # 2. Root scope with @coordinator, confined @coder & read-only @verifier
    root_sc, db_file = _bootstrap_root_with_coord(ctx, monkeypatch, owner_sess=pri, coord_sess=coord)
    conn = bus.connect(db_file)
    try:
        st_c = bus.step_create(
            conn,
            root_sc,
            name="coder",
            role_profile="coder",
            work_packet={"objective": "Work inside src/api", "allowed_paths": ["src/api/**"]},
        )
        bus.roster_upsert(
            conn, root_sc, coder, subagent_id="sa-w6d-c", role_name="coder",
            role_profile="coder", allowed_paths=["src/api/**"], state="active",
        )
        bus.step_claim_cas(conn, root_sc, coder, step_id=int(st_c))

        st_v = bus.step_create(conn, root_sc, name="verifier", role_profile="verifier", work_packet={"objective": "Verify"})
        bus.roster_upsert(conn, root_sc, verifier, subagent_id="sa-w6d-v", role_name="verifier", role_profile="verifier", state="active")
        bus.step_claim_cas(conn, root_sc, verifier, step_id=int(st_v))
    finally:
        bus.close_pooled(db_file)

    for worker_sess in (verifier, coder, pri):
        blocked = json.loads(
            tools.hive_scope(
                {"action": "open", "goal": "Unauthorized sub-swarm", "parent_scope_id": root_sc},
                session_id=worker_sess,
            )
        )
        assert blocked["ok"] is False and blocked.get("error_code") == "unauthorized"
        assert "Only @coordinator or @lead may open nested sub-swarms" in blocked["error"]

    # 3. Active @coordinator CAN open a nested sub-swarm, and active child @lead CAN open level-2 sub-swarm
    coord_sub = json.loads(
        tools.hive_scope(
            {"action": "open", "goal": "Legit coordinator sub-swarm", "parent_scope_id": root_sc},
            session_id=coord,
        )
    )
    assert coord_sub["ok"] is True and coord_sub["scope_id"]
    sub1_id = coord_sub["scope_id"]

    conn = bus.connect(db_file)
    try:
        st_l = bus.step_create(conn, sub1_id, name="lead", role_profile="lead", work_packet={"objective": "Lead sub1"})
        bus.roster_upsert(conn, sub1_id, lead, subagent_id="sa-w6d-l", role_name="lead", role_profile="lead", state="active")
        bus.step_claim_cas(conn, sub1_id, lead, step_id=int(st_l))
    finally:
        bus.close_pooled(db_file)

    lead_sub = json.loads(
        tools.hive_scope(
            {"action": "open", "goal": "Legit lead level-2 sub-swarm", "parent_scope_id": sub1_id},
            session_id=lead,
        )
    )
    assert lead_sub["ok"] is True and lead_sub["scope_id"]
