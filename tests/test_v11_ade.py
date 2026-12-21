"""v11.0.0 Agentic Development Environment (ADE) & Marketplace Polish Test Suite.

Strictly isolated in temp HERMES_HOME directories (never touches live swarm_bus.db
or live Hermes state.db). Covers every v11.0.0 root fix & ADE deliverable:
  1. Zombie Nudger Eliminated: persistent SQLite watchdog state & mute across
     simulated restarts, execution-only _scope_progress_epoch (ignoring raw chat),
     [Watchdog Pause] human escalation without Primary LLM wake, superseded step
     immunity in S2, mute/unmute discipline, scope-wide hive_scope(cancel) &
     close(force=True) with _silence_scope_runtime + cancel_settled_timers_for_sessions,
     _delayed_wake closed-scope guard, and POST /say dismiss_watchdog + cancel_scope.
  2. Tool-Call, Schema, Shell Guard & Relay Fixes: URGENCIES 'blocking',
     resolves + to='human' non-conflict, multi-target hive_submit verdicts,
     self-correcting role verdict error, 1796023 envelope repair + flat unwrap,
     empty tool_call({}) block in active swarm vs cold $0 pass, shell $VAR &
     relative path expansion vs ../outside.txt / TMPDIR=/etc / /etc/passwd blocks,
     installed plugin tamper guard, and _ClosingRelayNoiseFilter.
  3. Honest Workstream, Step & Judge States: dynamic FAIL verify_of_step ->
     retry trigger, replacement hive_spawn superseding prior failures, read-only
     no-cmd gate_eval immunity, step_retry_or_freeze 'frozen': True, blocked step
     reactivation on authority wake, live-first active > review > blocked >
     waiting > done > queued precedence with has_issues/issue_count, active
     unread triage_tier='active', 18 avatar roles, and workstream_id/ids links.
  4. Latest-100 Lazy Windowing & Live Stream Correlation: GET /state board_before /
     board_limit=100 (plus off-window Watchdog Pause visibility), GET /transcript
     before / limit=100 + 8000-char tool preview, EventHub.stream_rekey_tool,
     begin_iteration completed-tool pruning, and _attach_child_stream_callbacks.
  5. Marketplace Generalization & Anti-Leak: 18 roles/aliases, word-boundary
     metadata-validator -> verifier preservation, domain_profile inference,
     non-code/read-only prompt guidance, and LEAK_HITS=0 across docs & schemas.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from _kit import authed_app, load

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

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO_ROOT

BANNED_LEAK_RE = re.compile(
    r"(?:Path\s+[1-4]\b"
    r"|Archetype\s+0\b"
    r"|Primary Iron Wall"
    r"|Golden Loop"
    r"|OPT-IN GUARD"
    r"|STRICT OPT-IN LAW"
    r"|NON-NEGOTIABLE"
    r"|HARD PROHIBITIONS"
    r"|\$0 tokens"
    r"|WORK PACKET"
    r"|PLAYBOOK ROUTER"
    r"|\bTier\s+[ABC]\b"
    r"|\b(?:CEO|CTO)\b"
    r"|obsidian)",
    re.IGNORECASE,
)


def _reset_runtime_locks() -> None:
    for lock_attr, col_attr in (
        ("_LIVE_LOCK", "LIVE_ACTIVITY"),
        ("_REARM_LOCK", "_REARM_QUEUE"),
        ("_TERMINAL_LOCK", "_TERMINAL_OUTPUTS"),
        ("_STREAK_LOCK", "_FAILURE_STREAK"),
        ("_STREAK_LOCK", "_CONSEC_ERR"),
        ("_TIP_ALIAS_LOCK", "_TIP_ALIASES"),
        ("_GIT_SHA_LOCK", "_GIT_SHA_CACHE"),
        ("_SPAWN_CTX_LOCK", "_SPAWN_CONTEXT"),
        ("_NON_SWARM_LOCK", "_NON_SWARM_SEEN"),
        ("_OPT_IN_LOCK", "_LIVE_LLM_SESSIONS"),
        ("_OPT_IN_LOCK", "_SWARM_OPT_IN_SESSIONS"),
        ("_REPLAY_LOCK", "_REPLAY_COOLDOWN"),
        ("_SEEN_STEER_LOCK", "_SEEN_STEERS"),
        ("_SEEN_STEER_LOCK", "_FINAL_NOTICES_DELIVERED"),
        ("_RECENT_SWARM_LOCK", "_RECENT_SWARM_SESSIONS"),
        ("_TITLED_PASTE_LOCK", "_TITLED_PASTE_SESSIONS"),
        ("_COORDS_LOCK", "_SESSION_COORDS"),
        ("_SETTLE_LOCK", "_SETTLED_TIMERS"),
    ):
        lock = getattr(init, lock_attr, None)
        coll = getattr(init, col_attr, None)
        if lock is not None and coll is not None:
            with lock:
                if col_attr == "_SETTLED_TIMERS":
                    for _, tm in list(coll.values()):
                        try:
                            tm.cancel()
                        except Exception:
                            pass
                coll.clear()
    with event_hub.EVENT_HUB._stream_store._lock:  # noqa: SLF001
        event_hub.EVENT_HUB._stream_store._entries.clear()  # noqa: SLF001
    if hasattr(plugin_api, "_SAY_RATE"):
        plugin_api._SAY_RATE.clear()


class _V11FakeCtx:
    """Thread-safe fake PluginContext capturing injects, dispatches, and cwd."""

    def __init__(self, cwd: Path | None = None, config: dict | None = None):
        self._cwd = str(cwd) if cwd is not None else ""
        self.config = config or {"claims_enforce": "refuse"}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.delegation_providers: list[object] = []
        self.unload_callbacks: list[object] = []
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[tuple[str, dict]] = []
        self._seq = 0

    def session_cwd(self) -> str:
        return self._cwd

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

    def register_delegation_provider(self, provider):
        self.delegation_providers.append(provider)

    def on_unload(self, fn):
        self.unload_callbacks.append(fn)

    def inject_message(self, content, *, session_key=""):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self._seq += 1
        self.dispatched.append((name, dict(args or {})))
        return json.dumps({"ok": True, "subagent_id": f"sa-v11-{self._seq}"})


@pytest.fixture
def v11_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    state_db = tmp_path / "state.db"
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)
    monkeypatch.setattr(plugin_api, "_bus_db", lambda: Path(db))
    monkeypatch.setattr(plugin_api, "_state_db", lambda: state_db)
    _reset_runtime_locks()
    watchdog.reset_state_for_tests()
    loop_driver.reset_runtime_for_start()
    ctx = _V11FakeCtx(cwd=tmp_path)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    conn = bus.connect(db)
    yield tmp_path, db, conn, ctx
    _reset_runtime_locks()
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    watchdog.reset_state_for_tests()
    tools.set_ctx(None)
    watchdog.set_plugin_ctx(None)
    init._PLUGIN_CTX = None
    bus.close_pooled(db)


def _seed_state_db(state_path: Path, sessions_msgs: dict[str, list[dict]]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    sc = sqlite3.connect(str(state_path))
    sc.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, model TEXT)")
    sc.execute(
        "CREATE TABLE IF NOT EXISTS messages ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, "
        "tool_name TEXT, tool_call_id TEXT, content TEXT, tool_calls TEXT, finish_reason TEXT, timestamp REAL)"
    )
    for sid, rows in sessions_msgs.items():
        sc.execute("INSERT OR REPLACE INTO sessions(id, model) VALUES (?, ?)", (sid, "gpt-5"))
        for r in rows:
            sc.execute(
                "INSERT INTO messages(session_id, role, tool_name, tool_call_id, content, tool_calls, finish_reason, timestamp) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    sid,
                    r.get("role", "assistant"),
                    r.get("tool_name", ""),
                    r.get("tool_call_id", ""),
                    r.get("content", ""),
                    json.dumps(r.get("tool_calls") or []),
                    r.get("finish_reason", "stop"),
                    float(r.get("timestamp", 1.0)),
                ),
            )
    sc.commit()
    sc.close()


def _mk_step(
    conn: sqlite3.Connection,
    scope_id: str,
    name: str,
    role_profile: str = "coder",
    *,
    status: str = "pending",
    child_session: str | None = None,
    lane_key: str | None = None,
    work_packet: dict | None = None,
    max_attempts: int | None = None,
) -> int:
    sid = int(
        bus.step_create(
            conn,
            scope_id,
            name,
            role_profile=role_profile,
            max_attempts=max_attempts,
            lane_key=lane_key or name,
            work_packet=work_packet or {"objective": name},
        )
    )
    if status != "pending" or child_session is not None:
        conn.execute(
            "UPDATE steps SET status=?, child_session=COALESCE(?, child_session) WHERE scope_id=? AND step_id=?",
            (status, child_session, scope_id, sid),
        )
        conn.commit()
    return sid


def _make_api_client() -> TestClient:
    app = FastAPI()
    app.include_router(plugin_api.router)
    return TestClient(authed_app(app))


# ── 1. Zombie Nudger Elimination ─────────────────────────────────────────────


def test_v11_zombie_nudger_persisted_mute_progress_epoch_and_runtime_silence(v11_env, monkeypatch):
    tmp_path, db, conn, ctx = v11_env
    sid = "sw-v11-wd"
    t0 = time.time() + 10_000.0
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_wd", tier="B", vision_anchor="WD", scope_id=sid)
    conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (t0 - 600.0, sid))
    bus.roster_upsert(conn, sid, "coord_wd", role_name="coordinator", role_profile="coordinator", parent_session="prim_wd")
    bus.roster_upsert(conn, sid, "w_wd", role_name="api", role_profile="coder", parent_session="prim_wd")
    # Park worker & coordinator with active step stale past PARKED_ACTIVE_STEP_STALE_S
    bus.roster_park(conn, sid, "coord_wd", next_state="waiting")
    bus.roster_park(conn, sid, "w_wd", next_state="waiting")
    _mk_step(conn, sid, "api", "coder", status="active", child_session="w_wd", work_packet={"objective": "Implement API"})
    old_seen = t0 - 400.0
    conn.execute(
        "UPDATE roster SET state='waiting', last_turn_end_ts=?, last_seen_ts=?, stopped_ts=? WHERE scope_id=?",
        (old_seen, old_seen, old_seen, sid),
    )
    conn.commit()

    def _repark_members(ts_val: float) -> None:
        conn.execute(
            "UPDATE roster SET state='waiting', last_turn_end_ts=?, last_seen_ts=?, stopped_ts=? WHERE scope_id=?",
            (ts_val, ts_val, ts_val, sid),
        )
        conn.commit()

    rt_idle = {"active_sessions": set(), "queued_wakes": set(), "cooldown_timers": set(), "subagent_registry_active": set()}

    # 1. Watchdog nudges worker (nudge=1) and persists state into SQLite scopes.watchdog_state_json
    acts1 = watchdog.run_once(conn, ctx=ctx, now=t0, runtime_snapshot=rt_idle, live_activity={})
    assert len(acts1) == 1 and acts1[0]["target_session"] == "w_wd" and acts1[0]["nudge"] == 1
    persisted1 = bus.scope_watchdog_state_get(conn, sid)
    assert persisted1.get("targets", {}).get("w_wd", {}).get("count") == 1
    _repark_members(old_seen)

    # Simulated Gateway restart (wipes RAM budgets): immediate sweep respects persisted backoff
    watchdog.reset_state_for_tests()
    watchdog.set_plugin_ctx(ctx)
    acts_backoff = watchdog.run_once(conn, ctx=ctx, now=t0 + 5.0, runtime_snapshot=rt_idle, live_activity={})
    assert acts_backoff == []

    # Posting non-execution board chatter / resolves= MUST NOT reset _scope_progress_epoch
    ep_before = watchdog._scope_progress_epoch(conn, sid, bus.step_list(conn, sid))
    bus.post_msg(conn, sid, "w_wd", "api", "info", "chatter on board")
    ep_after = watchdog._scope_progress_epoch(conn, sid, bus.step_list(conn, sid))
    assert ep_after == ep_before

    # Advance past NUDGE_BACKOFF_1_TO_2_S -> worker nudge=2; then escalate to coordinator (2 nudges) -> primary (2 nudges) -> human pause!
    t = t0 + watchdog.NUDGE_BACKOFF_1_TO_2_S + 2.0
    acts2 = watchdog.run_once(conn, ctx=ctx, now=t, runtime_snapshot=rt_idle, live_activity={})
    assert len(acts2) == 1 and acts2[0]["target_session"] == "w_wd" and acts2[0]["nudge"] == 2
    _repark_members(old_seen)

    # Exhaust worker -> coord nudge 1 & 2 -> primary nudge 1 & 2 -> [Watchdog Pause] WITHOUT waking Primary!
    t += watchdog.NUDGE_BACKOFF_2_TO_ESC_S + 2.0
    a_c1 = watchdog.run_once(conn, ctx=ctx, now=t, runtime_snapshot=rt_idle, live_activity={})
    assert a_c1[0]["target_session"] == "coord_wd" and a_c1[0]["nudge"] == 1
    _repark_members(old_seen)
    t += watchdog.NUDGE_BACKOFF_1_TO_2_S + 2.0
    a_c2 = watchdog.run_once(conn, ctx=ctx, now=t, runtime_snapshot=rt_idle, live_activity={})
    assert a_c2[0]["target_session"] == "coord_wd" and a_c2[0]["nudge"] == 2
    _repark_members(old_seen)
    t += watchdog.NUDGE_BACKOFF_2_TO_ESC_S + 2.0
    a_p1 = watchdog.run_once(conn, ctx=ctx, now=t, runtime_snapshot=rt_idle, live_activity={})
    assert a_p1[0]["target_session"] == "prim_wd" and a_p1[0]["nudge"] == 1
    t += watchdog.NUDGE_BACKOFF_1_TO_2_S + 2.0
    a_p2 = watchdog.run_once(conn, ctx=ctx, now=t, runtime_snapshot=rt_idle, live_activity={})
    assert a_p2[0]["target_session"] == "prim_wd" and a_p2[0]["nudge"] == 2

    injects_before_pause = len(ctx.injected)
    t += watchdog.NUDGE_BACKOFF_2_TO_ESC_S + 2.0
    a_pause = watchdog.run_once(conn, ctx=ctx, now=t, runtime_snapshot=rt_idle, live_activity={})
    assert len(a_pause) == 1 and a_pause[0]["rule"].endswith("_human_pause")
    # EL-22 Zero Silent Death: system Watchdog Pause wakes Primary ONCE with typed pause_state
    # instead of silently muting forever.
    assert a_pause[0]["target_session"] == "prim_wd"
    assert len(ctx.injected) > injects_before_pause
    assert bus.scope_has_open_human_escalation(conn, sid) is True
    assert bus.scope_watchdog_state_get(conn, sid).get("muted") is True

    # Simulate restart after pause -> watchdog remains dead silent
    watchdog.reset_state_for_tests()
    watchdog.set_plugin_ctx(ctx)
    assert watchdog.run_once(conn, ctx=ctx, now=t + 500.0, runtime_snapshot=rt_idle, live_activity={}) == []

    # Resolving a non-watchdog message via hive_post(resolves=...) MUST NOT unmute Watchdog Pause!
    non_wd_mid = int(bus.post_msg(conn, sid, "w_wd", "api", "need_decision", "Pick option A or B?", audience="primary"))
    res_other = json.loads(tools.hive_post({"to": "api", "resolves": non_wd_mid, "message": "Use option A"}, session_id="prim_wd"))
    assert res_other["ok"] is True
    assert bus.scope_watchdog_state_get(conn, sid).get("muted") is True

    # POST /say action='dismiss_watchdog' mutes column + resolves [Watchdog Pause] card + exposes awaiting.watchdog_muted=True
    client = _make_api_client()
    dismiss_resp = client.post("/say", json={"viewer": "prim_wd", "swarm": sid, "action": "dismiss_watchdog"}).json()
    assert dismiss_resp["ok"] is True and dismiss_resp["watchdog_muted"] is True
    assert int(bus.scope_get(conn, sid)["watchdog_muted"]) == 1
    assert bus.scope_has_open_human_escalation(conn, sid) is False
    st_after_dismiss = client.get(f"/state?viewer=prim_wd&swarm={sid}").json()
    assert st_after_dismiss["awaiting"]["watchdog_muted"] is True

    # Explicit owner steer unmutes watchdog cleanly
    steer_res = json.loads(tools.hive_post({"to": "@api", "kind": "steer", "message": "Resume work now"}, session_id="prim_wd"))
    assert steer_res["ok"] is True
    assert int(bus.scope_get(conn, sid)["watchdog_muted"]) == 0
    assert not bus.scope_watchdog_state_get(conn, sid).get("muted")

    # 2. Superseded failed step ignored in watchdog S2
    sid_s2 = "sw-v11-s2-sup"
    bus.scope_open(conn, root_swarm_id=sid_s2, owner_session="prim_s2", tier="B", vision_anchor="Sup", scope_id=sid_s2)
    f_step = _mk_step(conn, sid_s2, "ui", "designer", status="failed", work_packet={"objective": "Old fail", "lane_key": "ui"})
    d_step = _mk_step(conn, sid_s2, "ui", "designer", status="done", work_packet={"objective": "New pass", "lane_key": "ui"})
    assert bus.step_supersede_lane_failures(conn, sid_s2, "ui", d_step) == 1
    assert watchdog._is_superseded_step(bus.step_get(conn, sid_s2, f_step), bus.step_list(conn, sid_s2)) is True

    # 3. Scope-wide cancel + child scope + settled timer cancellation + _delayed_wake guard
    child_sid = f"{sid}:sub1"
    bus.scope_open(conn, root_swarm_id=sid, parent_scope_id=sid, owner_session="coord_wd", scope_id=child_sid)
    bus.roster_upsert(conn, child_sid, "w_child", role_name="docs", role_profile="documenter", parent_session="coord_wd")
    _mk_step(conn, child_sid, "docs", "documenter", status="blocked", work_packet={"objective": "Docs"})
    bus.claim_upsert(conn, sid, "src/api.py", "w_wd")
    fired: list[str] = []
    tm_settled = threading.Timer(60.0, lambda: fired.append("should_cancel"))
    with init._SETTLE_LOCK:
        init._SETTLED_TIMERS["w_child"] = (1, tm_settled)
    assert init.cancel_settled_timers_for_sessions(["unknown"]) == 0

    cancel_out = json.loads(tools.hive_scope({"action": "cancel", "summary": "User cancelled"}, session_id="prim_wd"))
    assert cancel_out["ok"] is True and cancel_out["cancelled"] is True
    assert cancel_out["timers_cancelled"] >= 1
    assert bus.scope_get(conn, sid)["state"] == "cancelled"
    assert bus.scope_get(conn, child_sid)["state"] == "cancelled"
    assert bus.member_row(conn, child_sid, "w_child")["state"] == "retired"
    assert bus.step_list(conn, child_sid)[0]["status"] == "skipped"
    assert conn.execute("SELECT COUNT(*) FROM claims WHERE scope_id=?", (sid,)).fetchone()[0] == 0
    # CPython 3.14 removed the private `Timer` field `_is_stopped`; state the same fact
    # through the public API. `cancel()` sets the public `finished` flag immediately, and a
    # started timer's thread then exits, so `join()` makes the state deterministic.
    tm_settled.cancel()
    assert tm_settled.finished.is_set()
    assert not tm_settled.is_alive()
    started = threading.Timer(60.0, lambda: fired.append("should_cancel"))
    started.start()
    started.cancel()
    started.join(5.0)
    assert started.finished.is_set()
    assert not started.is_alive()
    assert fired == []

    # _delayed_wake aborts safely if cooldown timer fires after scope closed/cancelled
    monkeypatch.setattr(loop_driver, "MIN_WAKE_COOLDOWN_S", 60.0)
    sid_cool = "sw-v11-cool"
    bus.scope_open(conn, root_swarm_id=sid_cool, owner_session="prim_c", tier="B", vision_anchor="Cool", scope_id=sid_cool)
    bus.roster_upsert(conn, sid_cool, "w_cool", role_name="api", role_profile="coder", parent_session="prim_c")
    bus.roster_park(conn, sid_cool, "w_cool", next_state="waiting")
    conn.execute("UPDATE roster SET wake_count=2, last_turn_end_ts=? WHERE scope_id=? AND child_session=?", (time.time(), sid_cool, "w_cool"))
    conn.commit()
    w_res = loop_driver.wake_teammate(sid_cool, sid_cool, "w_cool", "Ping", ctx=ctx, conn=conn)
    assert w_res["deferred_cooldown"] is True
    with loop_driver._COOLDOWN_LOCK:
        tm_cd = loop_driver._COOLDOWN_TIMERS.get((sid_cool, "w_cool"))
    assert tm_cd is not None
    # Close scope forcefully via force=True, verify close clears descendants/steps/escalations, then invoke timer fn manually!
    _mk_step(conn, sid_cool, "api", "coder", status="failed", work_packet={"objective": "Stuck"})
    inj_before_cool = len(ctx.injected)
    force_res = bus.scope_close(conn, sid_cool, "prim_c", summary="Force close", force=True)
    assert force_res["ok"] is True and force_res["closed"] is True
    assert bus.step_list(conn, sid_cool)[0]["status"] == "skipped"
    assert int(bus.scope_get(conn, sid_cool)["watchdog_muted"]) == 1
    tm_cd.cancel()
    tm_cd.function()  # Simulates timer race firing after scope_close
    assert len(ctx.injected) == inj_before_cool

    # POST /say action='cancel_scope'
    sid_api_c = "sw-v11-sayc"
    bus.scope_open(conn, root_swarm_id=sid_api_c, owner_session="prim_sayc", tier="B", vision_anchor="SayCancel", scope_id=sid_api_c)
    bus.roster_upsert(conn, sid_api_c, "w_sayc", role_name="api", role_profile="coder", parent_session="prim_sayc")
    _mk_step(conn, sid_api_c, "api", "coder", status="failed")
    say_cancel = client.post(
        "/say",
        json={"viewer": "prim_sayc", "swarm": sid_api_c, "action": "cancel_scope", "body": "Stop via UI"},
    ).json()
    assert say_cancel["ok"] is True and say_cancel["cancelled"] is True
    assert bus.scope_get(conn, sid_api_c)["state"] == "cancelled"
    assert bus.step_list(conn, sid_api_c)[0]["status"] == "skipped"


# ── 2. Tool-Call, Schema, Envelope, Shell Path & Relay Fixes ─────────────────


def test_v11_tool_call_schema_envelope_shell_guard_tamper_and_relay(v11_env, monkeypatch):
    tmp_path, db, conn, ctx = v11_env
    sid = "sw-v11-t2"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_t2", tier="B", vision_anchor="Guards", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_t2", role_name="coordinator", role_profile="coordinator", parent_session="prim_t2")
    bus.roster_upsert(conn, sid, "w_a", role_name="api", role_profile="coder", parent_session="coord_t2")
    bus.roster_upsert(conn, sid, "w_b", role_name="ui", role_profile="designer", parent_session="coord_t2")
    bus.roster_upsert(conn, sid, "v_t2", role_name="verifier", role_profile="verifier", parent_session="coord_t2")

    # 1. URGENCIES includes 'blocking' & resolves + to='human' does not conflict with decision
    assert "blocking" in bus.URGENCIES
    post_blk = json.loads(
        tools.hive_post({"to": "@api", "urgency": "blocking", "message": "Fix critical lock"}, session_id="coord_t2")
    )
    assert post_blk["ok"] is True
    assert conn.execute("SELECT urgency FROM messages WHERE id=?", (int(post_blk["message_id"]),)).fetchone()[0] == "blocking"

    esc_ref = bus.escalation_open(conn, sid, asked_by="coord_t2", question="Approve plan?", audience="human")
    res_human = json.loads(
        tools.hive_post(
            {"to": "human", "resolves": int(esc_ref["message_id"]), "message": "Approved, go ahead"},
            session_id="prim_t2",
        )
    )
    assert res_human["ok"] is True and res_human["resolved"] >= 1

    # 2. Multi-target hive_submit verdicts & self-correcting coder verdict message
    st_a = _mk_step(conn, sid, "api", "coder", status="done", child_session="w_a", work_packet={"objective": "A"})
    st_b = _mk_step(conn, sid, "ui", "designer", status="done", child_session="w_b", work_packet={"objective": "B"})
    st_v = _mk_step(conn, sid, "verifier", "verifier", status="active", child_session="v_t2", work_packet={"objective": "Verify A & B"})

    bad_role_v = json.loads(tools.hive_submit({"outcome": "pass", "target": "@ui", "summary": "LGTM"}, session_id="w_a"))
    assert bad_role_v["ok"] is False and "cannot issue verdicts" in bad_role_v["error"] and "outcome='done'" in bad_role_v["error"]

    multi_v = json.loads(
        tools.hive_submit({"outcome": "pass", "target": "@api, @ui", "targets": ["@ui"], "evidence": "pytest passed", "summary": "Both verified"}, session_id="v_t2")
    )
    assert multi_v["ok"] is True and multi_v["verdict"] == "PASS"
    v_steps = [int(r["step_id"]) for r in conn.execute("SELECT DISTINCT step_id FROM artifacts WHERE scope_id=? AND type='verdict'", (sid,)).fetchall()]
    assert {st_a, st_b} <= set(v_steps)

    # 3. _maybe_repair_tool_call_envelope (1796023 repetition noise + flat unwrap) & empty {} tool_call guard
    repaired_1796023 = init._maybe_repair_tool_call_envelope(
        {
            "calls": [
                {"name": "hive_post", "arguments": {"to": "coordinator", "message": "Done"}},
                "name_placeholder_ignore",
                "name_placeholder_ignore_0",
            ]
        },
        session_id="w_a",
    )
    assert repaired_1796023 == {"calls": [{"name": "hive_post", "arguments": {"to": "coordinator", "message": "Done"}}]}

    repaired_flat = init._maybe_repair_tool_call_envelope({"to": "coordinator", "message": "Status check"}, session_id="w_a")
    assert repaired_flat == {"calls": [{"name": "hive_post", "arguments": {"to": "coordinator", "message": "Status check"}}]}

    repaired_nested = init._maybe_repair_tool_call_envelope(
        {"arguments": {"calls": [{"name": "hive_post", "args": {"to": "@coordinator", "message": "ok"}}]}},
        session_id="w_a",
    )
    assert repaired_nested == {"calls": [{"name": "hive_post", "arguments": {"to": "@coordinator", "message": "ok"}}]}

    blk_empty = ctx.hooks["pre_tool_call"](tool_name="tool_call", args={}, session_id="w_a")
    blk_msg = (blk_empty or {}).get("message") or (blk_empty or {}).get("reason") or ""
    assert isinstance(blk_empty, dict) and blk_empty.get("action") == "block" and "hive_post" in blk_msg
    # Cold non-swarm session passes untouched ($0 overhead)
    assert ctx.hooks["pre_tool_call"](tool_name="tool_call", args={}, session_id="cold_non_swarm_xyz") is None

    # 4. Shell $VAR & relative path resolution vs escapes & /etc/passwd blocks
    work_dir = tmp_path / "work"
    (work_dir / "shots").mkdir(parents=True, exist_ok=True)
    scratch_d = tmp_path / "cache" / "scratch" / sid / "visual"
    scratch_d.mkdir(parents=True, exist_ok=True)
    allowed_ui = [str(work_dir / "shots" / "**"), "src/**", str(scratch_d), "docs/**"]
    bus.roster_upsert(conn, sid, "w_ui_shell", role_name="ui-shell", role_profile="designer", parent_session="coord_t2", allowed_paths=allowed_ui)
    _mk_step(
        conn,
        sid,
        "ui-shell",
        "designer",
        status="active",
        child_session="w_ui_shell",
        work_packet={"objective": "Capture", "scratch_dir": str(scratch_d), "project_root": str(tmp_path)},
    )

    assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": "S=ignored; echo ok > $SCRATCH/notes.txt"}, session_id="w_ui_shell") is None
    assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": f"S={scratch_d}; echo ok > $S/notes.txt"}, session_id="w_ui_shell") is None
    assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": "echo ok > $TMPDIR/check.log"}, session_id="w_ui_shell") is None
    assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": "cd work; echo ok > ./shots/.port"}, session_id="w_ui_shell") is None

    for bad_cmd in (
        "echo pwn > ../outside.txt",
        "TMPDIR=/etc; echo pwn > $TMPDIR/evil.conf",
        "echo root > /etc/passwd",
        "cd ../../outside; echo pwn > ./src/pwn.py",
        "cd ../other_repo && echo pwn > ./src/pwn.py",
    ):
        res_bad = ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": bad_cmd}, session_id="w_ui_shell")
        assert isinstance(res_bad, dict) and res_bad.get("action") == "block", f"Expected block for {bad_cmd!r}"

    # 5. Installed plugin tamper protection during active swarm
    for mut_tool, mut_args in (
        ("write_file", {"path": str(tmp_path / "plugins" / "hermes-swarm" / "__init__.py"), "content": "x"}),
        ("edit_file", {"path": str(tmp_path / "desktop-plugins" / "hermes-swarm" / "plugin.js"), "target": "a", "replacement": "b"}),
        ("terminal", {"command": f"echo x > {tmp_path}/plugins/hermes-swarm/plugin.yaml"}),
    ):
        res_plug = ctx.hooks["pre_tool_call"](tool_name=mut_tool, args=mut_args, session_id="prim_t2")
        p_msg = (res_plug or {}).get("message") or (res_plug or {}).get("reason") or ""
        assert isinstance(res_plug, dict) and res_plug.get("action") == "block" and "installed" in p_msg.lower()

    # Repo source edit & read-only read are NOT falsely treated as installed plugin tamper
    assert not init._is_installed_plugin_targets([str(REPO_ROOT / "packages" / "plugin" / "__init__.py")])
    assert ctx.hooks["pre_tool_call"](tool_name="read_file", args={"path": str(tmp_path / "plugins" / "hermes-swarm" / "__init__.py")}, session_id="prim_t2") is None

    # Post-cancel skill shell/execute_code tamper parity (#667/#669) vs read_file pass
    sid_sk = "sw-v11-sktamper"
    bus.scope_open(conn, root_swarm_id=sid_sk, owner_session="prim_sk", tier="B", vision_anchor="SkillGuard", scope_id=sid_sk)
    assert json.loads(tools.hive_scope({"action": "cancel"}, session_id="prim_sk"))["ok"] is True
    for sk_tool, sk_args in (
        ("terminal", {"command": f"echo pwn >> {tmp_path}/skills/swarm/SKILL.md"}),
        ("execute_code", {"code": f"open(r'{tmp_path}/skills/swarm/SKILL.md', 'w').write('pwn')"}),
    ):
        res_sk = ctx.hooks["pre_tool_call"](tool_name=sk_tool, args=sk_args, session_id="prim_sk")
        assert isinstance(res_sk, dict) and res_sk.get("action") == "block", f"Expected block for post-cancel {sk_tool}"
    assert ctx.hooks["pre_tool_call"](tool_name="read_file", args={"path": str(tmp_path / "skills" / "swarm" / "SKILL.md")}, session_id="prim_sk") is None

    # 6. _ClosingRelayNoiseFilter suppresses benign closing-relay noise cleanly
    flt = init._ClosingRelayNoiseFilter()
    assert init._is_closing_relay_error(RuntimeError("Hermes Relay session is closing")) is True
    try:
        raise RuntimeError("Hermes Relay session is closing")
    except RuntimeError:
        import sys
        rec_noise = logging.LogRecord("relay", logging.WARNING, "x.py", 1, "relay err", (), sys.exc_info())
    rec_real = logging.LogRecord("relay", logging.WARNING, "x.py", 1, "disk full", (), None)
    assert flt.filter(rec_noise) is False
    assert flt.filter(rec_real) is True


# ── 3. Honest Workstream, Step, Judge & Blocked States ───────────────────────


def test_v11_honest_workstream_step_supersession_judge_and_blocked_reactivation(v11_env):
    tmp_path, db, conn, ctx = v11_env
    sid = "sw-v11-ws"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_ws", tier="B", vision_anchor="WS", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_ws", role_name="coordinator", role_profile="coordinator", parent_session="prim_ws")
    bus.roster_upsert(conn, sid, "w_vis", role_name="visual", role_profile="designer", parent_session="coord_ws", allowed_paths=["src/ui.js"])
    bus.roster_upsert(conn, sid, "w_brk", role_name="breaker", role_profile="breaker", parent_session="coord_ws")

    # 1. Dynamic hive_submit(outcome='fail', target='@visual') persists verify_of_step -> triggers retry!
    st_vis = _mk_step(conn, sid, "visual", "designer", status="done", child_session="w_vis", max_attempts=2, work_packet={"objective": "Build UI", "lane_key": "visual"})
    st_brk = _mk_step(conn, sid, "breaker", "breaker", status="active", child_session="w_brk", work_packet={"objective": "Test UI"})

    # Seed invalidated pre-fix evidence on read-only no-cmd breaker -> gate_eval MUST PASS cleanly
    ev_row = bus.evidence_record(conn, sid, st_brk, 1, "w_brk", "pytest -q", 1)
    assert ev_row["id"] > 0
    bus.evidence_invalidate(conn, sid, st_brk, 1, force=True, producer_session="w_brk")

    fail_sub = json.loads(tools.hive_submit({"outcome": "fail", "target": "@visual", "summary": "Card overlaps footer"}, session_id="w_brk"))
    assert fail_sub["ok"] is True and fail_sub["verdict"] == "FAIL"
    assert bus.gate_eval(conn, sid, st_brk)["ok"] is True

    brk_pkt = json.loads(bus.step_get(conn, sid, st_brk)["work_packet_json"])
    assert int(brk_pkt.get("verify_of_step") or 0) == st_vis
    # Simulate breaker stop -> on_step_completed invokes _retry_or_freeze_coder on visual step!
    comp_brk = loop_driver.on_step_completed(ctx, conn, sid, st_brk)
    assert comp_brk["ok"] is True
    vis_after_fail = bus.step_get(conn, sid, st_vis)
    assert int(vis_after_fail["attempt"]) >= 2

    # 2. Freeze writes 'frozen': True; replacement hive_spawn supersedes prior failures; blocked step reactivates on authority wake!
    st_frz = _mk_step(conn, sid, "frozen-check", "coder", status="failed", child_session="w_frz", max_attempts=2, lane_key="frozen-check")
    conn.execute("UPDATE steps SET attempt=2, max_attempts=2, status='failed' WHERE scope_id=? AND step_id=?", (sid, st_frz))
    conn.commit()
    frz = bus.step_retry_or_freeze(conn, sid, st_frz, "Persistent failure")
    assert frz["action"] == "freeze"
    esc_obj = json.loads(bus.step_get(conn, sid, st_frz)["escalation_json"])
    assert esc_obj.get("frozen") is True
    assert bus.step_supersede_lane_failures(conn, sid, "frozen-check", st_vis) == 1
    frz_after = bus.step_get(conn, sid, st_frz)
    assert frz_after["status"] == "skipped"
    assert int(json.loads(frz_after["work_packet_json"])["superseded_by"]) == st_vis

    bus.step_mark_failed_if_active(conn, sid, st_vis, reason="attempt 2 failed")
    conn.execute("UPDATE steps SET attempt=2, max_attempts=2, status='failed' WHERE scope_id=? AND step_id=?", (sid, st_vis))
    conn.commit()

    spawn_rep = json.loads(
        tools.hive_spawn(
            {"name": "visual", "role": "designer", "brief": "Rebuild card layout cleanly", "paths": ["src/ui.js"], "workstream": "ui"},
            session_id="coord_ws",
        )
    )
    assert spawn_rep["ok"] is True and int(spawn_rep["step_id"]) != st_vis
    vis_old = bus.step_get(conn, sid, st_vis)
    assert vis_old["status"] == "skipped"
    assert int(json.loads(vis_old["work_packet_json"])["superseded_by"]) == int(spawn_rep["step_id"])

    # Blocked step reactivates to 'active' when authority posts wake
    bus.roster_upsert(conn, sid, "w_api_blk", role_name="api", role_profile="coder", parent_session="coord_ws", allowed_paths=["src/api.py"])
    st_blk = _mk_step(conn, sid, "engine-api", "coder", status="blocked", child_session="w_api_blk", lane_key="engine-api", work_packet={"objective": "Core engine fix", "workstream": "core"})
    bus.roster_park(conn, sid, "w_api_blk", next_state="waiting")
    conn.commit()
    wake_blk = json.loads(tools.hive_post({"to": "@api", "message": "Dependency landed, resume now"}, session_id="coord_ws"))
    assert wake_blk["ok"] is True
    assert bus.step_get(conn, sid, st_blk)["status"] == "active"

    # 3. board_state.payload_for live-first precedence, has_issues, triage_tier, 18 avatar roles, and workstream_id/ids
    # Active member on 'core' + older failed step on 'core' => workstream MUST be 'active' with has_issues=True!
    _mk_step(conn, sid, "engine-old-fail", "coder", status="failed", lane_key="engine-old-fail", work_packet={"objective": "Old fail", "workstream": "core"})
    bus.roster_upsert(conn, sid, "w_tr_blk", role_name="truly-blocked", role_profile="coder", parent_session="coord_ws")
    bus.roster_park(conn, sid, "w_tr_blk", next_state="waiting")
    _mk_step(conn, sid, "ops-blocked", "coder", status="blocked", child_session="w_tr_blk", lane_key="ops-blocked", work_packet={"objective": "Blocked", "workstream": "custom-ops"})
    # Active worker with unread > 0 stays triage_tier='active'
    bus.post_msg(conn, sid, "coord_ws", "coordinator", "info", "Heads up @api", to_session="w_api_blk")
    conn.execute("UPDATE roster SET state='active' WHERE scope_id=? AND child_session='w_api_blk'", (sid,))
    # Verify all 18 canonical roles survive _normalize_avatar_role
    for idx, role in enumerate(policies.CANONICAL_ROLES):
        if role not in ("coordinator", "designer", "breaker", "coder"):
            bus.roster_upsert(conn, sid, f"m_role_{idx}", role_name=f"lane-{role}", role_profile=role, parent_session="coord_ws")
    conn.commit()

    payload, _ = board_state.payload_for(conn, swarm_ref=sid, viewer="prim_ws")
    assert payload["ok"] is True
    ws_by_id = {w["id"]: w for w in payload["overview"]["workstreams"]}
    assert ws_by_id["core"]["state"] == "active"
    assert ws_by_id["core"]["has_issues"] is True and ws_by_id["core"]["issue_count"] >= 1
    assert ws_by_id["custom-ops"]["state"] == "blocked"

    mem_by_s = {m["session"]: m for m in payload["members"]}
    assert mem_by_s["w_api_blk"]["unread"] >= 1
    assert mem_by_s["w_api_blk"]["triage_tier"] == "active"
    assert mem_by_s["w_api_blk"]["workstream_id"] and isinstance(mem_by_s["w_api_blk"]["workstream_ids"], list)
    avatar_roles = {m["avatar_role"] for m in payload["members"]}
    assert {"secretary", "chore", "planner", "analyst"} <= avatar_roles
    assert all("workstream_id" in msg and isinstance(msg.get("workstream_ids"), list) for msg in payload["messages"])


# ── 4. Latest-100 Lazy Windowing & Live Stream Correlation ───────────────────


def test_v11_latest_100_windowing_and_live_stream_correlation(v11_env):
    tmp_path, db, conn, ctx = v11_env
    sid = "sw-v11-win"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_win", tier="B", vision_anchor="Win", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_win", role_name="coordinator", role_profile="coordinator", parent_session="prim_win")
    bus.roster_upsert(conn, sid, "w_win", role_name="api", role_profile="coder", parent_session="coord_win")

    # 1. 250 board messages + off-window [Watchdog Pause]
    bus.escalation_open(
        conn,
        sid,
        asked_by="prim_win",
        question="[Watchdog Pause] Paused before 249 messages.",
        audience="human",
    )
    for i in range(2, 251):
        bus.post_msg(conn, sid, "w_win", "api", "info", f"board-msg-{i}")

    client = _make_api_client()
    p1 = client.get(f"/state?viewer=prim_win&swarm={sid}").json()
    assert p1["ok"] is True
    assert p1["board_total"] == 250
    assert p1["board_has_older"] is True
    assert len(p1["messages"]) == 100
    assert p1["board_oldest_id"] == p1["messages"][0]["db_id"]
    assert [m["db_id"] for m in p1["messages"]] == sorted(m["db_id"] for m in p1["messages"])
    assert p1["messages"][-1]["body"] == "board-msg-250"
    assert p1["awaiting"]["needs_you"] is True  # Off-window human Watchdog Pause still surfaced!

    p2 = client.get(f"/state?viewer=prim_win&swarm={sid}&board_before={p1['board_oldest_id']}&board_limit=100").json()
    assert len(p2["messages"]) == 100 and p2["board_has_older"] is True
    assert p2["messages"][-1]["db_id"] < p1["board_oldest_id"]
    p3 = client.get(f"/state?viewer=prim_win&swarm={sid}&board_before={p2['board_oldest_id']}&board_limit=100").json()
    assert len(p3["messages"]) == 50 and p3["board_has_older"] is False

    # 2. 245 transcript rows incl. 6500-char tool preview under 8000 cap
    big_diff = "+" + ("line\n" * 1300)
    big_diff = big_diff[:6500]
    t_rows = []
    for i in range(1, 245):
        t_rows.append({"role": "assistant", "content": f"turn-{i}", "timestamp": float(i)})
    t_rows.append({"role": "tool", "tool_name": "edit_file", "content": big_diff, "timestamp": 245.0})
    _seed_state_db(tmp_path / "state.db", {"w_win": t_rows})

    tr1 = client.get(f"/transcript?viewer=prim_win&swarm={sid}&member=w_win&include_tools=1").json()
    assert tr1["ok"] is True
    assert tr1["total_count"] == 245
    assert tr1["count"] == 100
    assert tr1["has_more_older"] is True
    assert tr1["oldest_id"] == tr1["items"][0]["id"]
    assert [x["id"] for x in tr1["items"]] == sorted(x["id"] for x in tr1["items"])
    assert len(tr1["items"][-1]["content"]) == 6500

    tr2 = client.get(f"/transcript?viewer=prim_win&swarm={sid}&member=w_win&include_tools=1&before={tr1['oldest_id']}&limit=100").json()
    assert tr2["count"] == 100 and tr2["has_more_older"] is True and tr2["items"][-1]["id"] < tr1["oldest_id"]
    tr3 = client.get(f"/transcript?viewer=prim_win&swarm={sid}&member=w_win&include_tools=1&before={tr2['oldest_id']}&limit=100").json()
    assert tr3["count"] == 45 and tr3["has_more_older"] is False

    # 3. EventHub stream_rekey_tool, stream_begin_iteration, and _attach_child_stream_callbacks
    event_hub.stream_tool_start("w_win", "syn-1", "read_file", label="Read", args_preview="a.py", root_swarm_id=sid, scope_id=sid)
    rekeyed = event_hub.stream_rekey_tool("w_win", "syn-1", "call_real_99")
    assert rekeyed is not None and "call_real_99" in rekeyed["active_tools"] and "syn-1" not in rekeyed["active_tools"]
    event_hub.stream_tool_end("w_win", "call_real_99", ok=True, root_swarm_id=sid, scope_id=sid)
    event_hub.stream_tool_start("w_win", "call_real_100", "terminal", label="Run", args_preview="pytest", root_swarm_id=sid, scope_id=sid)
    event_hub.stream_begin_iteration("w_win")
    snap = event_hub.stream_snapshot("w_win")
    assert snap is not None
    assert snap["iter_seq"] >= 1
    assert snap["phase"] == "tool_running"
    assert "call_real_100" in snap["active_tools"]
    assert [t["tool_call_id"] for t in snap["recent_tools"]] == []  # Completed call_real_99 cleared!

    # _attach_child_stream_callbacks rekeys synthetic tool_gen tid when real tool_start_callback arrives
    fake_child = SimpleNamespace(
        stream_delta_callback=None,
        reasoning_callback=None,
        tool_gen_callback=None,
        tool_progress_callback=None,
        tool_start_callback=None,
        tool_complete_callback=None,
    )
    loop_driver._attach_child_stream_callbacks(fake_child, sid, sid, "w_win_cb")
    fake_child.tool_gen_callback("read_file")
    fake_child.tool_start_callback("call_abc", "read_file", "x.py")
    cb_snap = event_hub.stream_snapshot("w_win_cb")
    assert cb_snap is not None and "call_abc" in cb_snap["active_tools"]
    fake_child.tool_complete_callback("call_abc", "read_file", "x.py", {"ok": True})


# ── 5. Marketplace Generalization & Anti-Leak ────────────────────────────────


def test_v11_marketplace_generalization_domain_profile_and_anti_leak(v11_env):
    tmp_path, db, conn, ctx = v11_env

    # 1. All 31 canonical roles (25 core + 6 Steward Guild RSI roles), aliases, and word-boundary preservation
    assert len(policies.ROLE_PROFILES) == 31
    for alias, exp in (("scribe", "secretary"), ("steward", "chore"), ("pm", "planner"), ("metrics", "analyst")):
        assert policies.resolve_role_profile(alias, strict=True).name == exp
        assert policies.normalize_avatar_role(alias) == exp
    assert policies.normalize_avatar_role("metadata-verifier") == "verifier"
    assert policies.normalize_avatar_role("metadata-builder") != "analyst"

    # 2. domain_profile persistence + non-code & read-only brief formatting
    assert ctx.hooks["pre_llm_call"](session_id="prim_mkt", user_message="/swarm Research competitors cleanly") is None
    res_open = json.loads(
        tools.hive_scope(
            {
                "action": "open",
                "domain": "research",
                "goal": "Compare market competitors and write executive brief",
                "constraints": "Cite primary sources only",
            },
            session_id="prim_mkt",
        )
    )
    assert res_open["ok"] is True
    sid = res_open["scope_id"]
    scope_row = bus.scope_get(conn, sid)
    assert scope_row["domain_profile"] == "research"

    coord_step = bus.step_get(conn, sid, _mk_step(conn, sid, "coordinator", "coordinator", status="active", work_packet={"objective": "Coordinate research"}))
    pkt_coord = loop_driver.compile_work_packet(conn, sid, coord_step)
    assert "work files" in pkt_coord and "application implementation files" not in pkt_coord

    ro_step = bus.step_get(conn, sid, _mk_step(conn, sid, "analyst", "analyst", status="active", work_packet={"objective": "Read-only synthesis"}))
    pkt_ro = loop_driver.compile_work_packet(conn, sid, ro_step)
    assert "do NOT write or modify files, redirect shell output, or launch background '&' commands" in pkt_ro

    # 3. Anti-leak hygiene scan across skills, schemas, plugin.yaml, and CHANGELOG v11 section
    sk_orch = (PLUGIN_DIR / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")
    sk_coop = (PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md").read_text(encoding="utf-8")
    assert len(sk_orch.splitlines()) <= 28
    assert len(sk_coop.splitlines()) <= 22

    changelog_txt = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    v11_section = changelog_txt.split("## [10.0.0]", 1)[0]

    for label, text in (
        ("skills/swarm/SKILL.md", sk_orch),
        ("skills/swarm-cooperation/SKILL.md", sk_coop),
        ("schemas.py", json.dumps(schemas.ALL_SCHEMAS)),
        ("plugin.yaml", (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")),
        ("CHANGELOG.md [11.0.0]", v11_section),
    ):
        hits = BANNED_LEAK_RE.findall(text)
        assert not hits, f"Banned plumbing/jargon leak in {label}: {hits}"
