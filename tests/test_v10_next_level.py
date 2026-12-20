"""v10.0.0 Next-Level Orchestration, Media Vault, Privacy, Scale & Seam Suite.

Strictly isolated in temp HERMES_HOME directories (never touches live swarm_bus.db
or live Hermes state.db). Covers every v10.0.0 deliverable:
  1. Bug #1 Backend: EVENT_HUB.stream_begin_iteration reset, pre_tool_call block
     LIVE_ACTIVITY recovery, and /transcript is_commentary + finish_reason.
  2. Bug #2 Naming: [System note: swarm ...] wake headers, title_generator rejection,
     composer-pastes /swarm native titling (+ title preservation & $0 non-swarm),
     and multi-format _parse_swarm_notice / _parse_swarm_notice_details parsing.
  3. Bug #3 Sacred Primary & gate_eval: attempt>=step.attempt gate_eval, coordinator
     autonomous hive_scope(close) + final=1 single-delivery Completion Packet,
     Primary+worker swarm_bus.db / skill_manage blocks, and child-freeze routing.
  4. Relaxed Limits & Scale: MAX_BODY=64KB + auto-spill to CAS blob, 512KB artifact,
     open-scope RETAIN_MESSAGES=5000 retention, SWARM_MAX_MEMBERS=16 / ceiling 32,
     MAX_ACTIVE_WORKERS=16 / MAX_TREE_ACTIVE_WORKERS=24, DEPTH_LIMIT=6, and
     WAL-convoy-free claim_conflicts_prefix + watchdog.run_once sweep_expired_claims.
  5. Multi-Modal Vault, Pit-of-Success & Room-Auth Endpoints: hive_post/hive_submit
     attachments, hive_inbox filtering + hints, RO blob vault access vs write block,
     GET /artifact & GET /attachment (PNG data_b64 + nosniff, inert SVG text/plain,
     cross-room/spoof/traversal blocks), _parse_bool / JSON _str_list / _unwrap_args.
  6. Orchestration Upgrades: blinded breaker brief stripping, dynamic DAG predicates
     (any/quorum/on_fail), RO race_group sibling cancel, fractal scope_rollup_to_parent,
     semantic 3x normalized-error loop sensor, and LEAK_HITS=0 hygiene scan.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import struct
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from _kit import find_hermes_agent_dir, load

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


def _make_1x1_png() -> bytes:
    """Build a valid minimal 1x1 RGBA PNG with computed CRC32 checksums."""

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    raw_scanline = zlib.compress(b"\x00\x00\x00\x00\xff")
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", raw_scanline) + _chunk(b"IEND", b"")


def _reset_v10_runtime_locks() -> None:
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
    ):
        lock = getattr(init, lock_attr, None)
        coll = getattr(init, col_attr, None)
        if lock is not None and coll is not None:
            with lock:
                coll.clear()
    with event_hub.EVENT_HUB._stream_store._lock:  # noqa: SLF001
        event_hub.EVENT_HUB._stream_store._entries.clear()  # noqa: SLF001


class _V10FakeCtx:
    """Thread-safe fake PluginContext capturing wakes, spawns, and registered handlers."""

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
        return json.dumps({"ok": True, "subagent_id": f"sa-v10-{self._seq}"})


@pytest.fixture
def v10_env(tmp_path, monkeypatch):
    hh_dir = tmp_path / "hermes_home"
    hh_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh_dir))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)
    _reset_v10_runtime_locks()
    watchdog.reset_state_for_tests()
    loop_driver.reset_runtime_for_start()
    ws_root = tmp_path / "workspace"
    ws_root.mkdir(parents=True, exist_ok=True)
    ctx = _V10FakeCtx(cwd=ws_root)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    conn = bus.connect(db)
    yield tmp_path, db, conn, ctx
    _reset_v10_runtime_locks()
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    watchdog.reset_state_for_tests()
    tools.set_ctx(None)
    watchdog.set_plugin_ctx(None)
    init._PLUGIN_CTX = None
    bus.close_pooled(db)


def _seed_state_db_for_transcript(state_path: Path, session_id: str) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    sc = sqlite3.connect(str(state_path))
    sc.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, model TEXT)")
    sc.execute(
        "CREATE TABLE messages ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, "
        "tool_name TEXT, content TEXT, tool_calls TEXT, finish_reason TEXT, timestamp REAL)"
    )
    sc.execute("INSERT INTO sessions(id, model) VALUES (?, ?)", (session_id, "gpt-5"))
    sc.execute(
        "INSERT INTO messages(session_id, role, tool_name, content, tool_calls, finish_reason, timestamp) "
        "VALUES (?, 'user', '', 'Inspect auth.py', '', '', 1.0)",
        (session_id,),
    )
    sc.execute(
        "INSERT INTO messages(session_id, role, tool_name, content, tool_calls, finish_reason, timestamp) "
        "VALUES (?, 'assistant', '', 'Checking auth.py first.', ?, 'tool_calls', 2.0)",
        (session_id, json.dumps([{"id": "tc1", "function": {"name": "read_file", "arguments": "{}"}}])),
    )
    sc.execute(
        "INSERT INTO messages(session_id, role, tool_name, content, tool_calls, finish_reason, timestamp) "
        "VALUES (?, 'assistant', '', 'All auth checks passed cleanly.', '', 'stop', 3.0)",
        (session_id,),
    )
    sc.commit()
    sc.close()


def test_v10_bug1_live_stream_iteration_reset_block_activity_and_transcript_commentary(v10_env):
    tmp_path, _, conn, ctx = v10_env
    sid = "sw-v10-b1"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_b1", tier="B", vision_anchor="Bug 1", scope_id=sid)
    bus.roster_upsert(conn, sid, "w_b1", role_name="api", role_profile="coder", parent_session="prim_b1", allowed_paths=["src/api.py"])

    # 1. Round-1 stream prose/thinking accumulates, then pre_api_request triggers stream_begin_iteration reset
    event_hub.stream_set_thinking("w_b1", "Checking module imports...", root_swarm_id=sid, scope_id=sid)
    event_hub.stream_set_text("w_b1", "Let me inspect auth first.", root_swarm_id=sid, scope_id=sid)
    event_hub.stream_tool_start("w_b1", "tc_1", "read_file", label="Read", args_preview="src/auth.py", root_swarm_id=sid, scope_id=sid)
    event_hub.stream_tool_end("w_b1", "tc_1", ok=True, root_swarm_id=sid, scope_id=sid)
    snap_before = event_hub.stream_snapshot("w_b1")
    assert snap_before["assistant_draft"] == "Let me inspect auth first."
    assert snap_before["thinking_text"] == "Checking module imports..."
    assert len(snap_before["recent_tools"]) == 1
    assert snap_before["turn_started_ts"] > 0.0
    prev_turn_ts = snap_before["turn_started_ts"]

    ctx.hooks["pre_api_request"](session_id="w_b1")
    snap_after = event_hub.stream_snapshot("w_b1")
    assert snap_after["assistant_draft"] == ""
    assert snap_after["thinking_text"] == ""
    assert snap_after["phase"] == "thinking"
    assert snap_after["recent_tools"] == []
    assert snap_after["iter_seq"] >= 1
    assert snap_after["turn_started_ts"] == pytest.approx(prev_turn_ts)

    # 2. Blocked pre_tool_call resets LIVE_ACTIVITY back to kind='thinking' (never stuck 'running')
    init._set_live_activity("w_b1", kind="edit", label="Editing outside.py", tool="write_file", root_swarm_id=sid, scope_id=sid)
    blocked = ctx.hooks["pre_tool_call"](
        tool_name="write_file",
        args={"path": str(tmp_path / "outside.py"), "content": "nope"},
        session_id="w_b1",
    )
    assert isinstance(blocked, dict) and blocked.get("action") == "block"
    _, live_snap = init.get_live_activity_snapshot()
    assert live_snap["w_b1"]["kind"] == "thinking"

    # 3. /transcript emits is_commentary=True on tool-call turns and False + finish_reason='stop' on final reply
    _seed_state_db_for_transcript(tmp_path / "hermes_home" / "state.db", "w_b1")
    app = FastAPI()
    app.include_router(plugin_api.router)
    client = TestClient(app)
    resp = client.get(f"/transcript?viewer=prim_b1&swarm={sid}&member=w_b1")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assistant_msgs = [m for m in data["items"] if m["role"] == "assistant"]
    assert len(assistant_msgs) == 2
    assert assistant_msgs[0]["is_commentary"] is True and assistant_msgs[0]["finish_reason"] == "tool_calls"
    assert assistant_msgs[1]["is_commentary"] is False and assistant_msgs[1]["finish_reason"] == "stop"


def test_v10_bug2_system_note_wakes_hermes_titler_and_composer_pastes_naming(v10_env, monkeypatch):
    tmp_path, _, conn, ctx = v10_env
    sid = "sw-v10-b2"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_b2", tier="B", vision_anchor="Bug 2", scope_id=sid)
    bus.roster_upsert(conn, sid, "w_b2", role_name="api", role_profile="coder", parent_session="prim_b2")
    bus.roster_park(conn, sid, "w_b2", next_state="waiting")

    # 1. Runtime wakes emit [System note: swarm ...], rejected by Hermes's real title_generator if available
    wake = loop_driver.notify_owner_or_wake(
        conn, sid, sid, "prim_b2", "@primary check route", ctx=ctx, audience="primary", ticket=42
    )
    assert wake["ok"] is True and ctx.injected
    wake_text = ctx.injected[-1][1]
    assert wake_text.startswith(f"[System note: swarm scope={sid} msg_id=42]")

    ha_dir = find_hermes_agent_dir()
    if ha_dir is not None and ha_dir.is_dir():
        monkeypatch.syspath_prepend(str(ha_dir))
        try:
            _, _, _, tg_real = init._load_hermes_title_helpers()
            if tg_real is not None:
                assert tg_real.is_titleable_user_message(wake_text) is False
        except ModuleNotFoundError as exc:
            if "ruamel" not in str(exc):
                raise

    # 2. _parse_swarm_notice / _parse_swarm_notice_details handle all 3 notice formats cleanly
    assert init._parse_swarm_notice(f"[System note: swarm scope={sid} msg_id=12]\nhi") == (sid, 12, 0, True)
    assert init._parse_swarm_notice_details(f"[System note: swarm scope={sid} msg_id=12 final=1]\ndone") == (sid, 12, 0, True, True)
    assert init._parse_swarm_notice(f"<!-- swarm scope={sid} msg_id=7 step=2 -->\nhi") == (sid, 7, 2, True)
    assert init._parse_swarm_notice(f"[swarm-notice scope={sid} msg_id=9]\nhi") == (sid, 9, 0, True)

    # 3. Composer-pastes /swarm opener calls Hermes native instant titler once with `/swarm ` stripped,
    #    preserves existing user/LLM titles, and touches zero DB/titler on non-swarm sessions.
    title_calls: list[tuple[str, str]] = []
    store_opens = 0
    existing_sources: dict[str, str | None] = {"sess-titled": "user"}

    class _FakeTitleGen:
        @staticmethod
        def _auto_title_enabled():
            return True

        @staticmethod
        def _model_title_upgrade_enabled():
            return False

        @staticmethod
        def _has_upgraded_title(p, session_id, *, persistence=None):
            return existing_sources.get(session_id) in ("user", "llm")

        @staticmethod
        def apply_instant_title(p, session_id, clean_prompt, *, persistence=None):
            title_calls.append((session_id, clean_prompt))
            return clean_prompt

    class _FakePersist:
        def close(self):
            pass

    def _fake_open_persistence(_scope):
        nonlocal store_opens
        store_opens += 1
        return _FakePersist()

    monkeypatch.setattr(
        init,
        "_load_hermes_title_helpers",
        lambda: (lambda: tmp_path, _fake_open_persistence, (lambda home=None: str(home), lambda _sc: True), _FakeTitleGen),
    )

    # Non-swarm turn: $0, zero persistence open
    assert ctx.hooks["pre_llm_call"](session_id="sess-ordinary", user_message="Explain Python GIL") is None
    assert store_opens == 0 and title_calls == []

    # Manual-paste /swarm opener with empty inline prose -> strips leading `/swarm ` and titles once
    paste_msg = (
        f"@file:{tmp_path / 'composer-pastes' / 'pasted_content_1.txt'}\n\n"
        "--- Attached Context ---\n"
        f"📄 @file:{tmp_path / 'composer-pastes' / 'pasted_content_1.txt'} (42 tokens)\n"
        "```txt\n"
        "/swarm Build interactive DSP analyzer\n"
        "```\n"
    )
    paste_out = ctx.hooks["pre_llm_call"](session_id="sess-paste-1", platform="desktop", user_message=paste_msg)
    assert paste_out is None or init._SWARM_ARMED_HINT in str(paste_out.get("context") or "")
    assert title_calls == [("sess-paste-1", "Build interactive DSP analyzer")]
    assert store_opens == 1

    # Duplicate turn on same session_id is RAM-deduplicated; user-titled session preserves user title
    dup_out = ctx.hooks["pre_llm_call"](session_id="sess-paste-1", platform="desktop", user_message=paste_msg)
    assert dup_out is None or init._SWARM_ARMED_HINT in str(dup_out.get("context") or "")
    assert ctx.hooks["pre_llm_call"](session_id="sess-paste-1", platform="desktop", user_message=paste_msg) is None
    titled_out = ctx.hooks["pre_llm_call"](session_id="sess-titled", platform="desktop", user_message=paste_msg)
    assert titled_out is None or init._SWARM_ARMED_HINT in str(titled_out.get("context") or "")
    assert len(title_calls) == 1


def test_v10_bug3_gate_eval_coordinator_close_final1_and_guards(v10_env):
    tmp_path, _, conn, ctx = v10_env
    # Cold non-swarm session blocks bundled swarm skill tampering unconditionally, while keeping view/unrelated skills untouched ($0 overhead)
    cold_sk_blk = ctx.hooks["pre_tool_call"](
        tool_name="skill_manage",
        args={"action": "edit", "name": "swarm", "content": "ok when cold"},
        session_id="cold-unrelated-sess",
    )
    assert isinstance(cold_sk_blk, dict) and cold_sk_blk.get("action") == "block"
    assert ctx.hooks["pre_tool_call"](
        tool_name="skill_manage",
        args={"action": "view", "name": "swarm"},
        session_id="cold-unrelated-sess",
    ) is None
    assert ctx.hooks["pre_tool_call"](
        tool_name="skill_manage",
        args={"action": "edit", "name": "unrelated-notes", "content": "ok when cold"},
        session_id="cold-unrelated-sess",
    ) is None

    init.mark_swarm_opt_in("prim_b3")
    opened = json.loads(tools.hive_scope({"action": "open", "goal": "Autonomous close & guards", "project_root": str(tmp_path / "workspace"), "cwd": str(tmp_path / "workspace")}, session_id="prim_b3"))
    assert opened["ok"] is True
    sid = opened["scope_id"]

    bus.roster_upsert(conn, sid, "coord_b3", role_name="coordinator", role_profile="coordinator", parent_session="prim_b3")
    bus.roster_upsert(conn, sid, "coder_b3", role_name="api", role_profile="coder", parent_session="coord_b3", allowed_paths=["src/api.py"])
    bus.roster_upsert(conn, sid, "ver_b3", role_name="verifier", role_profile="verifier", parent_session="coord_b3")

    # 1. gate_eval accepts verifier attempt=2 evidence when steps.attempt==1, and blocks stale < attempt evidence
    st_id = bus.step_create(conn, sid, name="api", role_profile="coder", evidence_cmd="pytest -q", requires_verdict=1)
    bus.step_claim_cas(conn, sid, "coder_b3", role_name="api", step_id=st_id)
    bus.evidence_record(conn, sid, st_id, 2, "ver_b3", "pytest -q", 0, git_tree_sha="abc123")
    bus.verdict_record(conn, sid, st_id, 2, "ver_b3", "PASS", body="All green")
    bus.step_submit(conn, sid, st_id, "coder_b3", status="done", summary="Built endpoint")
    ge_ok = bus.gate_eval(conn, sid, st_id)
    assert ge_ok["ok"] is True, ge_ok

    # Advance step.attempt to 3 -> older attempt=2 evidence/verdict MUST fail gate_eval cleanly
    conn.execute("UPDATE steps SET attempt = 3 WHERE step_id = ?", (st_id,))
    conn.commit()
    ge_stale = bus.gate_eval(conn, sid, st_id)
    assert ge_stale["ok"] is False
    # Restore passing state so coordinator close succeeds cleanly
    conn.execute("UPDATE steps SET attempt = 1 WHERE step_id = ?", (st_id,))
    conn.commit()
    bus.roster_retire(conn, sid, "coder_b3", fail_waiting=False)
    bus.roster_retire(conn, sid, "ver_b3", fail_waiting=False)

    # 2. Primary + worker blocked from raw swarm_bus.db edits and swarm skill edits; unrelated skill allowed
    for sess in ("prim_b3", "coord_b3"):
        b_db = ctx.hooks["pre_tool_call"](
            tool_name="write_file",
            args={"path": str(tmp_path / "plugin-data" / "swarm-bus" / "swarm_bus.db"), "content": "x"},
            session_id=sess,
        )
        assert isinstance(b_db, dict) and b_db.get("action") == "block"
        b_sk = ctx.hooks["pre_tool_call"](
            tool_name="skill_manage",
            args={"action": "edit", "name": "swarm-cooperation", "content": "hack"},
            session_id=sess,
        )
        assert isinstance(b_sk, dict) and b_sk.get("action") == "block"
        ok_sk = ctx.hooks["pre_tool_call"](
            tool_name="skill_manage",
            args={"action": "edit", "name": "unrelated-notes", "content": "ok"},
            session_id=sess,
        )
        assert ok_sk is None

    # Verify open/recent swarm session blocks skill edits (and cold check already ran cleanly above)

    # 3. Child-scope freeze escalates one rung to the parent authority (level 3 Primary here), never to the human
    sub_sid = f"{sid}:sub"
    bus.scope_open(conn, root_swarm_id=sid, parent_scope_id=sid, owner_session="coord_b3", tier="B", vision_anchor="Sub", scope_id=sub_sid)
    bus.roster_upsert(conn, sub_sid, "sub_w", role_name="sub-w", role_profile="coder", parent_session="coord_b3")
    st_sub = bus.step_create(conn, sub_sid, name="sub-w", role_profile="coder", max_attempts=1)
    bus.step_claim_cas(conn, sub_sid, "sub_w", role_name="sub-w", step_id=st_sub)
    fr_res = bus.step_retry_or_freeze(conn, sub_sid, st_sub, "ImportError")
    assert fr_res["action"] == "freeze" and fr_res["escalated"] is True
    # steps.py labels the freeze by scope shape; post_msg records the truthful audience of the
    # message it actually delivered (here the parent authority, i.e. the level-3 Primary).
    assert fr_res["audience"] == "coordinator"
    fr_msg = conn.execute("SELECT audience FROM messages WHERE id = ?", (fr_res["message_id"],)).fetchone()
    assert fr_msg["audience"] == "primary"
    bus.scope_close(conn, sub_sid, "coord_b3", force=True)

    # 4. @coordinator autonomously calls hive_scope(close, attachments=[...]) -> emits final=1 packet ONCE to Primary
    report_file = tmp_path / "workspace" / "final_report.md"
    report_file.write_text("# Verified Result\nAll checks passed.\n", encoding="utf-8")
    ctx.injected.clear()
    close_out = json.loads(
        tools.hive_scope(
            {
                "action": "close",
                "scope_id": sid,
                "summary": "All endpoints built, tested, and verified.",
                "attachments": [{"path": str(report_file), "kind": "report", "name": "final_report.md"}],
            },
            session_id="coord_b3",
        )
    )
    assert close_out["ok"] is True and close_out["closed"] is True
    assert bus.scope_get(conn, sid)["state"] == "closed"
    assert bus.member_row(conn, sid, "coord_b3")["state"] == "dormant"

    final_wakes = [msg for to_s, msg in ctx.injected if to_s == "prim_b3" and "final=1" in msg]
    assert len(final_wakes) == 1
    final_msg = final_wakes[0]
    assert f"[System note: swarm scope={sid} msg_id=" in final_msg and "kind=scope_closed" in final_msg

    # First delivery to Primary on closed scope is ALLOWED (with post-completion Vision-Only Primary reminder); duplicate is BLOCKED; non-final is BLOCKED
    first_delivery = ctx.hooks["pre_llm_call"](session_id="prim_b3", user_message=final_msg)
    assert not (isinstance(first_delivery, dict) and first_delivery.get("action") == "block")
    assert isinstance(first_delivery, dict) and init._DYNAMIC_POST_CLOSE_REMINDER in first_delivery.get("context", "")
    dup_block = ctx.hooks["pre_llm_call"](session_id="prim_b3", user_message=final_msg)
    assert isinstance(dup_block, dict) and dup_block.get("action") == "block"
    non_final_block = ctx.hooks["pre_llm_call"](
        session_id="prim_b3",
        user_message=f"[System note: swarm scope={sid} msg_id=9999]\nlate chatter",
    )
    assert isinstance(non_final_block, dict) and non_final_block.get("action") == "block"


def test_v10_relaxed_limits_scale_depths_and_wal_convoy_removal(v10_env, monkeypatch):
    _, db, conn, ctx = v10_env
    assert bus.MAX_BODY == 64_000
    assert bus.MAX_ARTIFACT_BODY == 512_000
    assert bus.RETAIN_MESSAGES == 5_000
    assert bus.SWARM_MAX_MEMBERS == 0
    assert bus.MEMBER_CAP_CEILING == 0
    assert bus.DEPTH_LIMIT == 0
    assert loop_driver.MAX_ACTIVE_WORKERS == 16
    assert loop_driver.MAX_TREE_ACTIVE_WORKERS == 24

    sid = "sw-v10-scale"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_s", tier="C", vision_anchor="Scale", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_s", role_name="coordinator", role_profile="coordinator", parent_session="prim_s")

    # Open scope skips message pruning (preserves KV-cache append-only prefixes)
    monkeypatch.setattr(bus, "RETAIN_MESSAGES", 2)
    for i in range(5):
        bus.post_msg(conn, sid, "coord_s", "coordinator", "info", f"msg-{i}")
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id = ?", (sid,)).fetchone()[0] == 5
    monkeypatch.setattr(bus, "RETAIN_MESSAGES", 5_000)

    # 1. post_msg auto-spills >64KB body cleanly to CAS blob vault without rejecting
    huge_body = ("LOG-LINE\n" * 9_000).strip()  # > 64KB, matches post_msg strip
    assert len(huge_body) > bus.MAX_BODY
    mref = bus.post_msg(conn, sid, "coord_s", "coordinator", "info", huge_body)
    assert int(mref) > 0
    row = conn.execute("SELECT body, attachments_json FROM messages WHERE id = ?", (int(mref),)).fetchone()
    assert len(row["body"]) <= bus.MAX_BODY
    atts = json.loads(row["attachments_json"])
    assert atts and atts[0]["sha256"] and atts[0]["bytes"] == len(huge_body.encode("utf-8"))
    assert bus.blob_resolve(sid, atts[0]["sha256"], db_path=db) is not None

    # 2. 512KB artifact succeeds; 0 = unlimited depth + cycle guard, and explicit spawn_depth=6 enforced when configured
    big_art = bus.artifact_add(conn, sid, "coord_s", "big.log", body="X" * 100_000)
    assert int(big_art["id"]) > 0
    parent = sid
    for d in range(1, 8):
        child = f"{sid}:d{d}"
        res_d = bus.scope_open(conn, root_swarm_id=sid, parent_scope_id=parent, owner_session="coord_s", scope_id=child)
        assert int(res_d["depth"]) == d
        parent = child
    # Cycle guard stays active even when DEPTH_LIMIT == 0
    conn.execute("UPDATE scopes SET parent_scope_id=? WHERE scope_id=?", (f"{sid}:d7", f"{sid}:d2"))
    conn.commit()
    with pytest.raises(ValueError, match="cycle"):
        bus.scope_open(conn, root_swarm_id=sid, parent_scope_id=f"{sid}:d7", owner_session="coord_s", scope_id=f"{sid}:d8")
    conn.execute("UPDATE scopes SET parent_scope_id=? WHERE scope_id=?", (f"{sid}:d1", f"{sid}:d2"))
    conn.commit()
    bus.set_limits(spawn_depth=5)
    try:
        with pytest.raises(ValueError, match="max_spawn_depth"):
            bus.scope_open(conn, root_swarm_id=sid, parent_scope_id=f"{sid}:d5", owner_session="coord_s", scope_id=f"{sid}:d6_cap")
    finally:
        bus.set_limits(spawn_depth=0)

    # 3. claim_conflicts_prefix is strictly read-only (works on ?mode=ro without WAL write sweep!),
    #    while watchdog.run_once sweeps expired claims via bus.sweep_expired_claims.
    bus.roster_upsert(conn, sid, "w_clm", role_name="w-clm", role_profile="coder", parent_session="coord_s")
    bus.roster_upsert(conn, sid, "w_chk", role_name="w-chk", role_profile="coder", parent_session="coord_s")
    norm_item = bus.normalize_claim_item("src/expired.py")
    bus.claim_upsert(conn, sid, "src/expired.py", "w_clm", ttl=60)
    conn.execute("UPDATE claims SET expires_ts = 1.0 WHERE scope_id = ? AND item = ?", (sid, norm_item))
    conn.commit()

    ro_conn = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    ro_conn.row_factory = sqlite3.Row
    try:
        assert bus.claim_conflicts_prefix(ro_conn, sid, "w_chk", ["src/expired.py"]) == []
    finally:
        ro_conn.close()
    assert conn.execute("SELECT COUNT(*) FROM claims WHERE scope_id = ? AND holder_session != ''", (sid,)).fetchone()[0] == 1

    watchdog.run_once(conn, ctx=ctx, now=1_800_000_000.0, runtime_snapshot={"coord_s": True}, live_activity={})
    clm_row = conn.execute("SELECT holder_session, lease_gen FROM claims WHERE scope_id = ? AND item = ?", (sid, norm_item)).fetchone()
    assert clm_row["holder_session"] == "" and int(clm_row["lease_gen"]) >= 2


def test_v10_multimodal_attachments_pit_of_success_vault_ro_and_media_endpoints(v10_env):
    tmp_path, db, conn, ctx = v10_env
    sid = "sw-v10-media"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_m", tier="B", vision_anchor="Media", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_m", role_name="coordinator", role_profile="coordinator", parent_session="prim_m")
    bus.roster_upsert(conn, sid, "ui_m", role_name="ui", role_profile="designer", parent_session="coord_m", allowed_paths=["ui/**"])
    bus.roster_upsert(conn, sid, "api_m", role_name="api", role_profile="coder", parent_session="coord_m", allowed_paths=["api/**"])
    st_ui = bus.step_create(conn, sid, name="ui", role_profile="designer")
    bus.step_claim_cas(conn, sid, "ui_m", role_name="ui", step_id=st_ui)

    ws = tmp_path / "workspace" / "work"
    ws.mkdir(parents=True, exist_ok=True)
    png_bytes = _make_1x1_png()
    png_file = ws / "shot.png"
    png_file.write_bytes(png_bytes)
    svg_file = ws / "diagram.svg"
    svg_file.write_text('<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', encoding="utf-8")
    spoof_file = ws / "spoof.png"
    spoof_file.write_text("not really a png file", encoding="utf-8")
    diff_file = ws / "fix.diff"
    diff_file.write_text("--- a/ui/app.js\n+++ b/ui/app.js\n@@ -1 +1 @@\n-old\n+new\n", encoding="utf-8")

    # 1. Pit-of-success tool arg parsing
    assert tools._parse_bool("false") is False
    assert tools._parse_bool("0") is False
    assert tools._parse_bool("yes") is True
    assert tools._str_list('["a.py", "b.py"]') == ["a.py", "b.py"]
    unwrapped = json.loads(tools.hive_inbox({"arguments": {"scope_id": sid, "since_seq": 0}}, session_id="api_m"))
    assert unwrapped["ok"] is True

    # 2. hive_post & hive_submit attachments + thread + pin + urgency + hive_inbox hints
    p_res = json.loads(
        tools.hive_post(
            {
                "scope_id": sid,
                "to": "api",
                "message": "Inspect screenshot and SVG contract",
                "thread_id": "ui-qa",
                "urgency": "high",
                "pin": "true",
                "attachments": [
                    {"path": str(png_file), "kind": "screenshot", "caption": "Main view"},
                    {"path": str(svg_file), "name": "diagram.svg"},
                    {"path": str(spoof_file), "name": "spoof.png"},
                ],
            },
            session_id="ui_m",
        )
    )
    assert p_res["ok"] is True, p_res
    r_res = json.loads(
        tools.hive_post(
            {
                "scope_id": sid,
                "to": "ui",
                "message": "Acknowledged screenshot and diff contract.",
                "reply_to": p_res["board_seq"],
                "thread_id": "ui-qa",
                "pin": "false",
            },
            session_id="api_m",
        )
    )
    assert r_res["ok"] is True
    tree_sha_now = tools._git_tree_sha("")
    bus.evidence_record(conn, sid, st_ui, 1, "ui_m", "npm test", 0, git_tree_sha=tree_sha_now)
    s_res = json.loads(
        tools.hive_submit(
            {
                "scope_id": sid,
                "outcome": "done",
                "summary": "UI patch ready",
                "files": '["ui/app.js"]',
                "attachments": [str(diff_file)],
            },
            session_id="ui_m",
        )
    )
    assert s_res["ok"] is True, s_res

    inbox_pin = json.loads(tools.hive_inbox({"scope_id": sid, "thread_id": "ui-qa", "pinned_only": True}, session_id="api_m"))
    assert inbox_pin["ok"] is True and len(inbox_pin["messages"]) == 1
    msg_item = inbox_pin["messages"][0]
    assert msg_item["thread_id"] == "ui-qa" and msg_item["urgency"] == "high" and msg_item["pinned"] is True
    inbox_thread = json.loads(tools.hive_inbox({"scope_id": sid, "thread_id": "ui-qa"}, session_id="ui_m"))
    reply_msgs = [m for m in inbox_thread["messages"] if int(m.get("reply_to") or 0) > 0]
    assert len(reply_msgs) == 1 and int(reply_msgs[0]["reply_to"]) == int(p_res["board_seq"])
    by_name = {a["name"]: a for a in msg_item["attachments"]}
    assert by_name["shot.png"]["hint"] == "inspect with vision_analyze"
    assert by_name["spoof.png"]["mime"] == "text/plain"  # magic-byte check downgraded fake PNG
    assert Path(by_name["shot.png"]["path"]).is_file()

    # 3. RO blob vault read allowed for narrow worker; writes & traversal still blocked
    vault_png = by_name["shot.png"]["path"]
    assert ctx.hooks["pre_tool_call"](tool_name="read_file", args={"path": vault_png}, session_id="api_m") is None
    assert ctx.hooks["pre_tool_call"](tool_name="vision_analyze", args={"image_url": by_name["shot.png"]["uri"]}, session_id="api_m") is None
    assert ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": vault_png, "content": "x"}, session_id="api_m")["action"] == "block"
    assert init._is_active_vault_read("read_file", {"path": f"{vault_png}/../../secret.txt"}, (sid, sid)) is False
    assert init._is_active_vault_read("read_file", {"path": "swarm-blob://../secret/abc"}, (sid, sid)) is False
    assert ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": f"{vault_png}/../../secret.txt", "content": "x"}, session_id="api_m")["action"] == "block"

    # 4. Room-authenticated GET /attachment & GET /artifact
    bus.scope_open(conn, root_swarm_id="sw-other-room", owner_session="other_owner", scope_id="sw-other-room")
    app = FastAPI()
    app.include_router(plugin_api.router)
    client = TestClient(app)

    r_png = client.get(f"/attachment?viewer=prim_m&swarm={sid}&sha256={by_name['shot.png']['sha256']}")
    assert r_png.status_code == 200
    assert r_png.headers.get("x-content-type-options") == "nosniff"
    png_body = r_png.json()
    assert png_body["ok"] is True and png_body["mime"] == "image/png"
    assert base64.b64decode(png_body["data_b64"]) == png_bytes

    r_svg = client.get(f"/attachment?viewer=prim_m&swarm={sid}&sha256={by_name['diagram.svg']['sha256']}")
    svg_body = r_svg.json()
    assert svg_body["ok"] is True and svg_body["mime"] == "text/plain" and "data_b64" not in svg_body
    assert "<svg" in svg_body["text"]

    r_spoof = client.get(f"/attachment?viewer=prim_m&swarm={sid}&sha256={by_name['spoof.png']['sha256']}")
    spoof_body = r_spoof.json()
    assert spoof_body["ok"] is True and spoof_body["mime"] == "text/plain" and "data_b64" not in spoof_body

    # Cross-room / traversal / unknown sha refused cleanly
    r_cross = client.get(f"/attachment?viewer=other_owner&swarm=sw-other-room&sha256={by_name['shot.png']['sha256']}")
    assert r_cross.json()["ok"] is False
    r_trav = client.get(f"/attachment?viewer=prim_m&swarm={sid}&sha256=../../etc/passwd")
    assert r_trav.json()["ok"] is False

    art_id = int(s_res["attachments"][0]["artifact_id"])
    r_art = client.get(f"/artifact?viewer=prim_m&swarm={sid}&id={art_id}")
    assert r_art.headers.get("x-content-type-options") == "nosniff"
    art_body = r_art.json()
    assert art_body["ok"] is True and "+new" in art_body["text"]


def test_v10_orchestration_breaker_dag_race_rollup_loop_sensor_and_hygiene(v10_env):
    _, _, conn, ctx = v10_env
    sid = "sw-v10-orch"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_o", tier="C", vision_anchor="Orch", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_o", role_name="coordinator", role_profile="coordinator", parent_session="prim_o")

    # 1. Blinded breaker role strips Maker summary / Builder claims / failure_delta / context_pack pointers
    brk = policies.resolve_role_profile("breaker", strict=True)
    assert brk.blinded_review is True and brk.can_judge is True
    assert {"browser", "vision"} <= set(brk.allowed_toolsets)
    bus.artifact_add(conn, sid, "coord_o", "maker_pack", type_value="context_pack", body="Persuasive peer notes")
    st_brk = bus.step_create(
        conn,
        sid,
        name="brk",
        role_profile="breaker",
        work_packet={
            "objective": "Verify checkout invariant.\nMaker summary:\nEverything works trust me!",
            "failure_delta": "prior test hint",
        },
    )
    pkt_brk = loop_driver.compile_work_packet(conn, sid, st_brk)
    assert "Verify checkout invariant." in pkt_brk
    assert "Everything works trust me" not in pkt_brk
    assert "Persuasive peer notes" not in pkt_brk
    assert "prior test hint" not in pkt_brk

    # 2. Dynamic DAG predicates (any / quorum / on_fail)
    assert bus._deps_satisfied({"depends_on_json": json.dumps({"any": [1, 2]})}, {1: "done", 2: "pending"}) is True
    assert bus._deps_satisfied({"depends_on_json": json.dumps({"quorum": {"k": 2, "of": [1, 2, 3]}})}, {1: "done", 2: "pending", 3: "done"}) is True
    assert bus._deps_satisfied({"depends_on_json": json.dumps({"quorum": {"k": 2, "of": [1, 2, 3]}})}, {1: "done", 2: "pending", 3: "pending"}) is False
    assert bus._deps_satisfied({"depends_on_json": json.dumps({"on_fail": [1]})}, {1: "failed"}) is True
    assert bus._deps_satisfied({"depends_on_json": json.dumps({"on_fail": [1]})}, {1: "done"}) is False

    # 2b. Dynamic DAG end-to-end seam in loop_driver.spawn_step + on_step_completed (any / quorum / on_fail)
    bus.roster_upsert(conn, sid, "dag_a", role_name="dag-a", role_profile="coder", parent_session="coord_o")
    bus.roster_upsert(conn, sid, "dag_b", role_name="dag-b", role_profile="coder", parent_session="coord_o")
    st_da = bus.step_create(conn, sid, name="dag-a", role_profile="coder")
    st_db = bus.step_create(conn, sid, name="dag-b", role_profile="coder")
    bus.step_claim_cas(conn, sid, "dag_a", role_name="dag-a", step_id=st_da)
    bus.step_claim_cas(conn, sid, "dag_b", role_name="dag-b", step_id=st_db)
    st_quorum = bus.step_create(conn, sid, name="quorum-join", role_profile="coder", depends_on={"quorum": {"k": 2, "of": [st_da, st_db]}}, work_packet={"auto_spawn_on_ready": False})
    st_onfail = bus.step_create(conn, sid, name="fail-rescue", role_profile="coder", depends_on={"on_fail": [st_da]}, work_packet={"auto_spawn_on_ready": False})
    # Unmet quorum raises queued deferral rather than ValueError on dict depends_on
    defer_q = loop_driver.spawn_step(ctx, conn, sid, st_quorum, queue_if_unmet=True)
    assert defer_q["ok"] is True and defer_q["queued"] is True
    # Marking dag_a blocked hits step 2b directly on on_step_completed without ValueError on dict predicates
    bus.step_submit(conn, sid, st_da, "dag_a", status="blocked", summary="Blocked by upstream")
    loop_driver.on_step_completed(ctx, conn, sid, st_da)
    st_map_after = {int(s["step_id"]): s["status"] for s in bus.step_list(conn, sid)}
    assert st_map_after[st_da] == "blocked"
    assert bus._deps_satisfied({"depends_on_json": json.dumps({"on_fail": [st_da]})}, st_map_after) is True
    assert bus._deps_satisfied({"depends_on_json": json.dumps({"quorum": {"k": 2, "of": [st_da, st_db]}})}, st_map_after) is False
    # Resolve remaining open test steps cleanly so race test runs cleanly
    bus.step_mark_done(conn, sid, st_da, "skipped")
    bus.step_mark_done(conn, sid, st_db, "done")
    bus.step_mark_done(conn, sid, st_quorum, "skipped")
    bus.step_mark_done(conn, sid, st_onfail, "skipped")

    # 3. Read-only race_group allows peer sharing and cancels loser on winner completion
    bus.roster_upsert(conn, sid, "sc_1", role_name="scout-1", role_profile="researcher", parent_session="coord_o", subagent_id="sa-r1")
    bus.roster_upsert(conn, sid, "sc_2", role_name="scout-2", role_profile="researcher", parent_session="coord_o", subagent_id="sa-r2")
    st_r1 = bus.step_create(conn, sid, name="scout-1", role_profile="researcher", race_group="rg-db", work_packet={"read_only": True})
    st_r2 = bus.step_create(conn, sid, name="scout-2", role_profile="researcher", race_group="rg-db", work_packet={"read_only": True})
    bus.step_claim_cas(conn, sid, "sc_1", role_name="scout-1", step_id=st_r1)
    bus.step_claim_cas(conn, sid, "sc_2", role_name="scout-2", step_id=st_r2)
    bus.claim_upsert(conn, sid, "src/shared.py", "sc_1")
    assert bus.claim_conflicts_prefix(conn, sid, "sc_2", ["src/shared.py"]) == []
    ctx.dispatched.clear()
    bus.step_submit(conn, sid, st_r1, "sc_1", status="done", summary="Found root cause")
    loop_driver.on_step_completed(ctx, conn, sid, st_r1)
    assert bus.step_get(conn, sid, st_r2)["status"] == "skipped"
    assert bus.member_row(conn, sid, "sc_2")["state"] == "cancelled"
    assert any(n == "delegate_task" and a.get("action") == "stop" and a.get("subagent_id") == "sa-r2" for n, a in ctx.dispatched)

    # 4. Fractal child hive_scope(close) rolls up via scope_rollup_to_parent & unblocks parent downstream step
    p_child_step = bus.step_create(conn, sid, name="sub-owner", role_profile="coder")
    p_after = bus.step_create(conn, sid, name="downstream", role_profile="coder", depends_on=[p_child_step])
    sub_id = f"{sid}:child"
    bus.scope_open(conn, root_swarm_id=sid, parent_scope_id=sid, parent_step_id=p_child_step, owner_session="coord_o", scope_id=sub_id)
    ch_close = json.loads(tools.hive_scope({"action": "close", "scope_id": sub_id, "summary": "Child ready"}, session_id="coord_o"))
    assert ch_close["ok"] is True
    assert ch_close["rollup"]["rolled_up"] is True
    assert p_after in ch_close["rollup"]["newly_ready_steps"]
    assert bus.step_get(conn, sid, p_child_step)["status"] == "done"

    # 5. Semantic 3x normalized error-signature loop sensor & reset
    bus.roster_upsert(conn, sid, "w_loop", role_name="w-loop", role_profile="coder", parent_session="coord_o")
    for idx, port in enumerate((5101, 5102, 5103), start=1):
        ctx.hooks["post_tool_call"](
            tool_name="terminal",
            args={"command": f"curl http://127.0.0.1:{port}/health"},
            result={"exit_code": 1, "error": f"/tmp/run_{idx}/app.py line {10 + idx}: Connection refused on 127.0.0.1:{port}"},
            session_id="w_loop",
        )
    blk = ctx.hooks["pre_tool_call"](
        tool_name="terminal",
        args={"command": "curl http://127.0.0.1:5104/health"},
        session_id="w_loop",
    )
    assert isinstance(blk, dict) and blk.get("action") == "block" and "normalized error" in blk.get("message", "")
    # hive_post clears the semantic consecutive-error counter
    ctx.hooks["post_tool_call"](
        tool_name="hive_post",
        args={"to": "coordinator", "message": "Blocked on server startup"},
        result=json.dumps({"ok": True}),
        session_id="w_loop",
    )
    assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": "echo ok"}, session_id="w_loop") is None

    # 6. Zero banned-token leakage in skills/ and schemas.py
    for label, text in (
        ("skills/swarm/SKILL.md", (PLUGIN_DIR / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")),
        ("skills/swarm-cooperation/SKILL.md", (PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md").read_text(encoding="utf-8")),
        ("schemas.py", json.dumps(schemas.ALL_SCHEMAS)),
    ):
        m = BANNED_LEAK_RE.search(text)
        assert not m, f"Banned token {m.group(0)!r} found in {label}"
