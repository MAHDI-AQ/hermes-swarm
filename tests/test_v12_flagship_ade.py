"""v12.0.0 Flagship ADE Test Suite.

Strictly isolated in temp HERMES_HOME directories (never touches live swarm_bus.db
or live Hermes state.db). Covers every v12.0.0 tool, StarHop root fix, projection
slice, calm envelope, and anti-leak hygiene contract:
  1. 4 New Orthogonal ADE Tools:
     - hive_memory (put, query with monotonic since_id & cross-session project_key,
       verify confirmed/disputed, retract)
     - hive_artifact (publish, list, fetch, slice, annotate line_range/bbox, plus
       SHA-256 + extensionless stem dedup for 1280x800 vs 1280x800.png without #sha8)
     - hive_task (dag, atomic CAS self-claim + conflict rejection, split with
       depends_on rewiring, direct peer lease transfer, checkpoint)
     - hive_review (open, critique, sealed-bid blinded votes while open,
       quorum changes_requested -> resolve -> round 2 -> converged & author wake)
  2. StarHop Root-Cause & Speed Fixes:
     - Role-narrowed child toolsets + disallowed_parent_mcp_toolsets +
       _with_parent_disabled_toolsets clean restore
     - RoleProfile.default_reasoning_effort forwarded cleanly via _build_child_kwargs
     - Teardown is_live race fixed via exiting=True in drain_steer_tickets_for_session
     - cancel_scope_runners / _silence_scope_runtime exclude_session caller guard &
       retire cooperative drain timer without immediate hard interrupt
     - _infer_hive_tool_from_args explicit action enum precedence before summary+target
       + recursive empty nested tool_call block in active swarm vs cold pass
     - Non-reviewer hive_submit(outcome="pass") self-coercion to "done",
       coordinator step exclusion in digest denominator, and lane scratch_dir grant
     - Both skills ("swarm" and "swarm-cooperation") registered, /swarm-status copy,
       and _ROOT_PROMPT_PREFIX live-schema precedence over stale MEMORY.md
  3. Zero-Slop Backend & New ADE Cockpit Projections:
     - Calm tool envelopes (zero raw *_json, child_session, subagent_id,
       to_sessions, wake_results, attachments_json, git_tree_sha, scope_ids)
     - board_state files, blackboard, graph.timeline.lanes & critical_path_steps,
       is_watchdog scrubbed summaries, pre-v12 missing-table resilience, GET /artifact
       annotations[], GET /transcript omitting dev source/note, zero stale alias/naming
       leaks, and LEAK_HITS=0 across skills, schemas, plugin.yaml, and CHANGELOG.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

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
store_schema = load("store_schema")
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
        ("_OPT_IN_LOCK", "_SLASH_OPT_IN_SESSIONS"),
        ("_OPT_IN_LOCK", "_OPT_OUT_SESSIONS"),
        ("_OPT_IN_LOCK", "_TURN_STATUS_ONLY_SESSIONS"),
        ("_OPT_IN_LOCK", "_STICKY_PROMPT_MODE"),
        ("_ROLE_HINT_LOCK", "_ROLE_HINT_QUEUE"),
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


class _V12FakeCtx:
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
        return json.dumps({"ok": True, "subagent_id": f"sa-v12-{self._seq}"})


@pytest.fixture
def v12_env(tmp_path, monkeypatch):
    hh_dir = tmp_path / "hermes_home"
    hh_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh_dir))
    db = bus.db_path()
    state_db = hh_dir / "state.db"
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)
    monkeypatch.setattr(plugin_api, "_bus_db", lambda: Path(db))
    monkeypatch.setattr(plugin_api, "_state_db", lambda: state_db)
    _reset_runtime_locks()
    loop_driver.reset_runtime_for_start()
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    ctx = _V12FakeCtx(cwd=ws_dir)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    conn = bus.connect(db)
    yield tmp_path, db, conn, ctx, state_db
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    _reset_runtime_locks()
    watchdog.set_plugin_ctx(None)
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    bus.close_pooled(db)


def _seed_state_db(state_db: Path, sessions_messages: dict[str, list[tuple[str, str]]]) -> None:
    sconn = sqlite3.connect(str(state_db))
    sconn.executescript(
        """
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY, model TEXT, tool_call_count INTEGER DEFAULT 0, estimated_cost_usd REAL DEFAULT 0.0
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, role TEXT NOT NULL,
            content TEXT, tool_call_id TEXT, tool_calls TEXT, tool_name TEXT,
            timestamp REAL, finish_reason TEXT, reasoning TEXT, reasoning_content TEXT
        );
        """
    )
    for sid, items in sessions_messages.items():
        sconn.execute("INSERT OR REPLACE INTO sessions(id, model) VALUES(?, ?)", (sid, "hermes-v12"))
        for idx, (role, content) in enumerate(items, 1):
            sconn.execute(
                "INSERT INTO messages(session_id, role, content, timestamp) VALUES(?, ?, ?, ?)",
                (sid, role, content, 1700000000.0 + idx),
            )
    sconn.commit()
    sconn.close()


# ── 1. Four New Orthogonal ADE Tools ─────────────────────────────────────────


def test_v12_hive_memory_fact_lifecycle_and_cross_project_recall(v12_env):
    _, _, conn, _, _ = v12_env
    s1 = "sw-mem-1"
    s2 = "sw-mem-2"
    bus.scope_open(conn, root_swarm_id=s1, owner_session="prim_1", vision_anchor="Run 1", scope_id=s1)
    bus.roster_upsert(conn, s1, "coder_1", role_name="coder", role_profile="coder", parent_session="prim_1")

    p1 = json.loads(
        tools.hive_memory(
            {
                "action": "put",
                "scope_id": s1,
                "key": "test_cmd",
                "value": "pytest -q",
                "kind": "cmd",
                "namespace": "workspace",
                "confidence": 0.7,
                "evidence_ref": "exit=0",
                "project_key": "proj-alpha",
            },
            session_id="coder_1",
        )
    )
    assert p1["ok"] is True and p1["status"] == "active" and p1["key"] == "test_cmd"

    # Superseding same (scope, namespace, key) updates active pointer cleanly
    p2 = json.loads(
        tools.hive_memory(
            {
                "action": "put",
                "scope_id": s1,
                "key": "test_cmd",
                "value": "pytest -q tests/",
                "kind": "cmd",
                "namespace": "workspace",
                "confidence": 0.85,
                "project_key": "proj-alpha",
            },
            session_id="coder_1",
        )
    )
    assert p2["ok"] is True and p2["fact_id"] > p1["fact_id"]
    old_row = conn.execute("SELECT status FROM facts WHERE id=?", (p1["fact_id"],)).fetchone()
    assert old_row["status"] == "superseded"

    # Verify -> status='verified', high confidence
    ver = json.loads(
        tools.hive_memory(
            {"action": "verify", "scope_id": s1, "fact_id": p2["fact_id"], "verdict": "confirmed", "evidence_ref": "ci-pass"},
            session_id="prim_1",
        )
    )
    assert ver["ok"] is True and ver["status"] == "verified" and ver["confidence"] >= 0.95

    # Monotonic since_id query via last_id tail safety
    q1 = json.loads(tools.hive_memory({"action": "query", "scope_id": s1, "since_id": 0}, session_id="coder_1"))
    assert q1["ok"] is True and q1["count"] == 1 and q1["last_id"] == p2["fact_id"]
    q_tail = json.loads(tools.hive_memory({"action": "query", "scope_id": s1, "since_id": q1["last_id"]}, session_id="coder_1"))
    assert q_tail["ok"] is True and q_tail["count"] == 0 and q_tail["facts"] == []

    # Second fact -> dispute -> retract hides it from active query
    p3 = json.loads(
        tools.hive_memory(
            {"action": "put", "scope_id": s1, "key": "api_port", "value": "8000", "kind": "port", "project_key": "proj-alpha"},
            session_id="coder_1",
        )
    )
    dis = json.loads(tools.hive_memory({"action": "verify", "scope_id": s1, "fact_id": p3["fact_id"], "verdict": "disputed"}, session_id="prim_1"))
    assert dis["ok"] is True and dis["status"] == "disputed" and dis["confidence"] <= 0.25
    ret = json.loads(tools.hive_memory({"action": "retract", "scope_id": s1, "fact_id": p3["fact_id"], "reason": "port changed"}, session_id="prim_1"))
    assert ret["ok"] is True and ret["status"] == "retracted"

    # Cross-session isolation blocks foreign prim_2 & cold non-member from reading prim_1's project_key fact,
    # while same-owner continuation scope (prim_1) DOES inherit project_key recall
    bus.scope_open(conn, root_swarm_id=s2, owner_session="prim_2", vision_anchor="Run 2", scope_id=s2)
    q_cross = json.loads(tools.hive_memory({"action": "query", "scope_id": s2, "project_key": "proj-alpha"}, session_id="prim_2"))
    assert q_cross["ok"] is True and q_cross["facts"] == []
    q_no_scope = json.loads(tools.hive_memory({"action": "query", "project_key": "proj-alpha"}, session_id="stranger_sess"))
    assert q_no_scope["ok"] is False and "no active scope" in q_no_scope["error"].lower()

    s1_next = "sw-mem-1-next"
    bus.scope_open(conn, root_swarm_id=s1_next, owner_session="prim_1", vision_anchor="Run 1 Followup", scope_id=s1_next)
    q_same_owner = json.loads(tools.hive_memory({"action": "query", "scope_id": s1_next, "project_key": "proj-alpha"}, session_id="prim_1"))
    assert q_same_owner["ok"] is True and [f["key"] for f in q_same_owner["facts"]] == ["test_cmd"]
    val = q_same_owner["facts"][0]["value"]
    assert "<<<BEGIN UNTRUSTED PEER CONTENT" in val and "pytest -q tests/" in val


def test_v12_hive_artifact_publish_slice_annotate_and_sha_stem_dedup(v12_env):
    _, _, conn, ctx, _ = v12_env
    ws_dir = Path(ctx.session_cwd())
    sid = "sw-art-dedup"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_a", vision_anchor="Artifacts", scope_id=sid)
    bus.roster_upsert(conn, sid, "shooter_a", role_name="shooter", role_profile="designer", parent_session="prim_a")

    png_bytes = b"\x89PNG\r\n\x1a\n" + b"starhop-frame-v12" * 8
    shot_no_ext = ws_dir / "1280x800"
    shot_png = ws_dir / "1280x800.png"
    shot_no_ext.write_bytes(png_bytes)
    shot_png.write_bytes(png_bytes)

    # Reproduces StarHop duplicate slug case: same bytes published with/without .png across members -> 1 artifact row, no #sha8
    pub1 = json.loads(
        tools.hive_artifact(
            {"action": "publish", "scope_id": sid, "kind": "screenshot", "name": "1280x800", "path": str(shot_no_ext)},
            session_id="shooter_a",
        )
    )
    pub2 = json.loads(
        tools.hive_artifact(
            {"action": "publish", "scope_id": sid, "kind": "image", "name": "1280x800.png", "path": str(shot_png)},
            session_id="prim_a",
        )
    )
    assert pub1["ok"] is True and pub2["ok"] is True
    assert pub1["artifact_id"] == pub2["artifact_id"]
    assert pub2["name"] == "1280x800.png" and "#" not in pub2["name"]
    assert conn.execute("SELECT COUNT(*) FROM artifacts WHERE scope_id=?", (sid,)).fetchone()[0] == 1

    # Also verify hive_post + hive_submit with identical attachment does NOT duplicate
    post_att = json.loads(
        tools.hive_post(
            {"scope_id": sid, "message": "Attached frame", "attachments": [{"path": str(shot_png), "kind": "image", "name": "1280x800.png"}]},
            session_id="prim_a",
        )
    )
    assert post_att["ok"] is True
    assert conn.execute("SELECT COUNT(*) FROM artifacts WHERE scope_id=?", (sid,)).fetchone()[0] == 1

    # Inline text report: publish -> list -> fetch -> slice -> annotate (line_range + bbox)
    rep = json.loads(
        tools.hive_artifact(
            {
                "action": "publish",
                "scope_id": sid,
                "kind": "report",
                "name": "audit.md",
                "content": "line 1 header\nline 2 finding\nline 3 fix\nline 4 verified",
                "body": "QA audit summary",
            },
            session_id="shooter_a",
        )
    )
    assert rep["ok"] is True
    rep_id = rep["artifact_id"]

    sl = json.loads(tools.hive_artifact({"action": "slice", "scope_id": sid, "artifact_id": rep_id, "start_line": 2, "end_line": 3}, session_id="prim_a"))
    assert sl["ok"] is True and sl["total_lines"] == 4 and sl["truncated"] is True
    assert sl["text"].startswith(init.DATA_PREFIX)
    assert "line 2 finding\nline 3 fix" in sl["text"]

    img_slice_fail = json.loads(tools.hive_artifact({"action": "slice", "scope_id": sid, "artifact_id": pub1["artifact_id"], "start_line": 1, "end_line": 2}, session_id="prim_a"))
    assert img_slice_fail["ok"] is False

    a1 = json.loads(tools.hive_artifact({"action": "annotate", "scope_id": sid, "artifact_id": rep_id, "severity": "blocker", "anchor": "L2-L3", "body": "Fix null check"}, session_id="prim_a"))
    a2 = json.loads(tools.hive_artifact({"action": "annotate", "scope_id": sid, "artifact_id": pub1["artifact_id"], "severity": "nit", "anchor": "bbox:10,20,300,120", "body": "HUD crisp"}, session_id="prim_a"))
    assert a1["ok"] is True and a1["anchor"] == {"line_range": [2, 3]}
    assert a2["ok"] is True and a2["anchor"] == {"bbox": [10.0, 20.0, 300.0, 120.0]}

    lst = json.loads(tools.hive_artifact({"action": "list", "scope_id": sid}, session_id="prim_a"))
    by_id = {it["artifact_id"]: it for it in lst["artifacts"]}
    assert by_id[rep_id]["annotations_count"] == 1 and by_id[pub1["artifact_id"]]["annotations_count"] == 1
    fetched = json.loads(tools.hive_artifact({"action": "fetch", "scope_id": sid, "artifact_id": rep_id}, session_id="prim_a"))
    assert fetched["ok"] is True and len(fetched["annotations"]) == 1 and "line 2 finding" in fetched["content"]


def test_v12_hive_task_dag_cas_claim_split_lease_and_checkpoint(v12_env):
    tmp_path, _, conn, _, _ = v12_env
    sid = "sw-task-dag"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="coord_t", vision_anchor="DAG", scope_id=sid)
    bus.roster_upsert(conn, sid, "w1_t", role_name="api", role_profile="coder", parent_session="coord_t")
    bus.roster_upsert(conn, sid, "w2_t", role_name="ui", role_profile="coder", parent_session="coord_t")
    bus.roster_upsert(conn, sid, "ver_t", role_name="verifier", role_profile="verifier", parent_session="coord_t")

    f_api = str(tmp_path / "src" / "api.py")
    st_open = bus.step_create(conn, sid, name="open-api", role_profile="coder", work_packet={"objective": "Build API", "allowed_paths": [f_api]})
    st_down = bus.step_create(conn, sid, name="ship", role_profile="coder", depends_on=[st_open], work_packet={"objective": "Ship"})

    dag = json.loads(tools.hive_task({"action": "dag", "scope_id": sid, "filter": "ready"}, session_id="w1_t"))
    assert dag["ok"] is True and [n["step_id"] for n in dag["nodes"]] == [st_open]

    # Split open-api into two chained subtasks -> rewires 'ship' depends_on and skips parent
    spl = json.loads(
        tools.hive_task(
            {
                "action": "split",
                "scope_id": sid,
                "task": "@open-api",
                "subtasks": [
                    {"name": "sub-schema", "objective": "Schema", "paths": [f_api]},
                    {"name": "sub-routes", "objective": "Routes", "depends_on": ["sub-schema"]},
                ],
            },
            session_id="coord_t",
        )
    )
    assert spl["ok"] is True and len(spl["created_steps"]) == 2 and st_down in spl["rewired_steps"]
    assert bus.step_get(conn, sid, st_open)["status"] == "skipped"
    sub1_id, sub2_id = spl["created_steps"][0]["step_id"], spl["created_steps"][1]["step_id"]

    # Atomic CAS self-claim by w1_t succeeds; second claim by w2_t fails cleanly
    cl1 = json.loads(tools.hive_task({"action": "claim", "scope_id": sid, "task": str(sub1_id)}, session_id="w1_t"))
    cl2 = json.loads(tools.hive_task({"action": "claim", "scope_id": sid, "task": str(sub1_id)}, session_id="w2_t"))
    assert cl1["ok"] is True and cl1["claimed"] is True and cl1["status"] == "active"
    assert cl2["ok"] is False

    # Checkpoint writes delta/report artifact without terminating active task
    chk = json.loads(tools.hive_task({"action": "checkpoint", "scope_id": sid, "summary": "Schema 60% complete", "files": [f_api]}, session_id="w1_t"))
    assert chk["ok"] is True and chk["checkpointed"] is True and chk["artifact_id"] > 0
    assert bus.step_get(conn, sid, sub1_id)["status"] == "active"

    # Lease renew -> direct peer transfer to @verifier -> release (bypassing coordinator)
    rn = json.loads(tools.hive_task({"action": "lease", "scope_id": sid, "op": "renew", "paths": [f_api], "ttl_s": 300}, session_id="w1_t"))
    assert rn["ok"] is True and rn["renewed"] == [f_api]
    tr = json.loads(tools.hive_task({"action": "lease", "scope_id": sid, "op": "transfer", "paths": [f_api], "to": "@verifier", "ttl_s": 600}, session_id="w1_t"))
    assert tr["ok"] is True and tr["to"] == "@verifier" and len(tr["transferred"]) == 1
    c_row = conn.execute("SELECT holder_session FROM claims WHERE scope_id=?", (sid,)).fetchone()
    assert c_row is not None and c_row["holder_session"] == "ver_t"
    rel = json.loads(tools.hive_task({"action": "lease", "scope_id": sid, "op": "release", "paths": [f_api]}, session_id="ver_t"))
    assert rel["ok"] is True and conn.execute("SELECT COUNT(*) FROM claims WHERE scope_id=?", (sid,)).fetchone()[0] == 0
    assert sub2_id > sub1_id


def test_v12_hive_review_sealed_bid_blinding_and_quorum_convergence(v12_env):
    _, _, conn, ctx, _ = v12_env
    sid = "sw-rev-quorum"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="coord_r", vision_anchor="Review", scope_id=sid)
    bus.roster_upsert(conn, sid, "auth_r", role_name="coder", role_profile="coder", parent_session="coord_r")
    bus.roster_upsert(conn, sid, "rev1_r", role_name="verifier", role_profile="verifier", parent_session="coord_r")
    bus.roster_upsert(conn, sid, "rev2_r", role_name="auditor", role_profile="auditor", parent_session="coord_r")
    bus.roster_upsert(conn, sid, "rev3_r", role_name="breaker", role_profile="breaker", parent_session="coord_r")

    op = json.loads(
        tools.hive_review(
            {
                "action": "open",
                "scope_id": sid,
                "artifact_ref": "src/game.js",
                "reviewers": ["@verifier", "@auditor", "@breaker"],
                "rubric": ["No runtime console errors", "Boundary checks pass"],
                "quorum_mode": "majority",
                "min_votes": 2,
                "blind": True,
                "max_rounds": 2,
            },
            session_id="auth_r",
        )
    )
    assert op["ok"] is True and op["state"] == "open" and op["blind"] is True
    rid = op["review_id"]

    # Critique raises CR; peer status obscures reviewer identity while sealed
    cr = json.loads(tools.hive_review({"action": "critique", "scope_id": sid, "review_id": rid, "severity": "blocker", "target": "L10-L15", "body": "Null deref"}, session_id="rev1_r"))
    assert cr["ok"] is True and cr["change_requests_count"] == 1
    st_peer = json.loads(tools.hive_review({"action": "status", "scope_id": sid, "review_id": rid}, session_id="rev2_r"))
    assert st_peer["sealed"] is True and st_peer["change_requests"][0]["reviewer_name"] == "blinded"

    # Author cannot vote on own review
    bad_v = json.loads(tools.hive_review({"action": "vote", "scope_id": sid, "review_id": rid, "decision": "approve"}, session_id="auth_r"))
    assert bad_v["ok"] is False

    # Sealed-bid vote 1: rev1 votes request_changes; rev2 sees count=1 but votes=[]
    v1 = json.loads(tools.hive_review({"action": "vote", "scope_id": sid, "review_id": rid, "decision": "request_changes", "body": "Fix L10"}, session_id="rev1_r"))
    assert v1["ok"] is True and v1["state"] == "open" and v1["sealed"] is True and v1["votes_cast_count"] == 1
    st_rev2 = json.loads(tools.hive_review({"action": "status", "scope_id": sid, "review_id": rid}, session_id="rev2_r"))
    assert st_rev2["sealed"] is True and st_rev2["votes_cast_count"] == 1 and st_rev2["votes"] == []

    # Vote 2 trips changes_requested and reveals votes; resolve bumps round -> 2 and opens voting again
    v2 = json.loads(tools.hive_review({"action": "vote", "scope_id": sid, "review_id": rid, "decision": "request_changes", "body": "Confirmed L10"}, session_id="rev2_r"))
    assert v2["ok"] is True and v2["state"] == "changes_requested" and v2["sealed"] is False

    res = json.loads(tools.hive_review({"action": "resolve", "scope_id": sid, "review_id": rid, "body": "Added guard"}, session_id="auth_r"))
    assert res["ok"] is True and res["round"] == 2 and res["state"] == "open" and res["open_change_requests"] == 0

    ctx.injected.clear()
    a1 = json.loads(tools.hive_review({"action": "vote", "scope_id": sid, "review_id": rid, "decision": "approve", "body": "Clean now"}, session_id="rev1_r"))
    assert a1["state"] == "open"
    a2 = json.loads(tools.hive_review({"action": "vote", "scope_id": sid, "review_id": rid, "decision": "approve", "body": "Verified"}, session_id="rev2_r"))
    assert a2["state"] == "converged" and a2["sealed"] is False
    st_final = json.loads(tools.hive_review({"action": "status", "scope_id": sid, "review_id": rid}, session_id="auth_r"))
    assert st_final["state"] == "converged" and len(st_final["votes"]) == 4


# ── 2. StarHop Root-Cause & Speed Fixes ──────────────────────────────────────


def test_v12_starhop_root_fixes_toolsets_effort_teardown_drain_and_envelope_repair(v12_env):
    tmp_path, db, conn, ctx, _ = v12_env

    # 1. Parent toolset narrowing + TOOL-01 MCP inheritance + _with_parent_disabled_toolsets clean restore
    parent_ts = ["file", "terminal", "web", "browser", "vision", "mcp-playwright", "mcp__cloudflare", "delegate_task", "swarm-manage"]
    narrow = policies.resolve_child_toolsets("researcher", parent_toolsets=parent_ts)
    assert set(narrow) == {
        "swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web", "browser", "vision",
        "mcp-playwright", "mcp__cloudflare",
    }
    # MCP servers are inherited by default; only an explicit toolsets=[...] restriction strips them.
    assert policies.disallowed_parent_mcp_toolsets(parent_ts, "researcher") == ()
    dis_mcp = policies.disallowed_parent_mcp_toolsets(
        parent_ts, "researcher", explicit_toolsets=["file", "terminal"]
    )
    assert dis_mcp == ("mcp-playwright", "mcp__cloudflare")
    fake_parent = SimpleNamespace(disabled_toolsets=["legacy-off"])
    with loop_driver._with_parent_disabled_toolsets(fake_parent, dis_mcp):
        assert set(fake_parent.disabled_toolsets) == {"legacy-off", "mcp-playwright", "mcp__cloudflare"}
    assert fake_parent.disabled_toolsets == ["legacy-off"]

    # 2. default_reasoning_effort forwarding via _build_child_kwargs
    assert policies.resolve_role_profile("briefer").default_reasoning_effort == "low"
    assert policies.resolve_role_profile("designer").default_reasoning_effort == "medium"
    assert policies.resolve_role_profile("coordinator").default_reasoning_effort == "high"
    kw = loop_driver._build_child_kwargs(
        goal="Design", context="Ctx", toolsets=["file"], model="test-model", parent_agent=None,
        override_reasoning_effort=policies.resolve_role_profile("designer").default_reasoning_effort,
        disabled_toolsets=dis_mcp,
    )
    assert kw["override_reasoning_effort"] == "medium"

    # 3. Teardown is_live race fix + cancel_scope_runners exclude_session + retire cooperative grace drain
    sid = "sw-starhop-fixes"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_sh", vision_anchor="Fixes", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_sh", role_name="coordinator", role_profile="coordinator", parent_session="prim_sh")
    bus.roster_upsert(conn, sid, "res_sh", role_name="researcher", role_profile="researcher", parent_session="coord_sh")
    st_res = bus.step_create(conn, sid, name="researcher", role_profile="researcher", lane_key="researcher")
    bus.step_claim_cas(conn, sid, "res_sh", role_name="researcher", step_id=st_res)
    bus.roster_park(conn, sid, "res_sh", next_state="waiting")

    fake_agent_res = SimpleNamespace(session_id="res_sh")
    fake_agent_coord = SimpleNamespace(session_id="coord_sh")
    loop_driver.register_active_child(sid, "res_sh", fake_agent_res, subagent_id="sa-res")
    loop_driver.register_active_child(sid, "coord_sh", fake_agent_coord, subagent_id="sa-coord")
    loop_driver.drain_steer_tickets_for_session(sid, "res_sh")
    assert loop_driver._is_live_in_runtime(sid, "res_sh") == (False, None)
    assert loop_driver.steer_or_wake_active_runner(sid, "res_sh", "hi", ticket=1) is False
    w_res = loop_driver.wake_teammate(sid, sid, "res_sh", "nudge", conn=conn, by_session="coord_sh", ctx=ctx)
    assert w_res["ok"] is True and w_res["woke"] is True and not w_res.get("live_registry_guard")
    assert bus.member_row(conn, sid, "res_sh")["state"] == "active"

    # cancel_scope_runners skips caller coord_sh when excluded
    ev_coord = loop_driver._ACTIVE_RUNNERS[(sid, "coord_sh")]["cancel_event"]
    loop_driver.cancel_scope_runners(sid, reason="scope_closed", exclude_session="coord_sh")
    assert not ev_coord.is_set()

    # Non-reviewer self-step hive_submit(outcome="pass") coerces cleanly to "done" + note
    sub_pass = json.loads(tools.hive_submit({"scope_id": sid, "outcome": "pass", "summary": "8 rules"}, session_id="res_sh"))
    assert sub_pass["ok"] is True and sub_pass["status"] == "done" and "Coerced" in sub_pass.get("note", "")

    # Completed step retire uses cooperative drain timer (leaves cancel_event unset immediately)
    loop_driver.register_active_child(sid, "res_sh", fake_agent_res, subagent_id="sa-res")
    ev_res = loop_driver._ACTIVE_RUNNERS[(sid, "res_sh")]["cancel_event"]
    ret_out = loop_driver.wake_member(ctx, conn, sid, "@researcher", "retire", message="done", by_session="coord_sh")
    assert ret_out["ok"] is True and not ev_res.is_set()
    loop_driver._cancel_scope_retire_timers(sid)

    # 4. _infer_hive_tool_from_args precedence + nested empty tool_call guard
    assert init._infer_hive_tool_from_args({"action": "cancel", "target": "@researcher", "summary": "done"}) == "hive_scope"
    assert init._infer_hive_tool_from_args({"action": "claim", "task": "@api", "paths": ["a.py"]}) == "hive_task"
    assert init._infer_hive_tool_from_args({"action": "query", "project_key": "p1"}) == "hive_memory"
    assert init._infer_hive_tool_from_args({"action": "slice", "artifact_id": 1, "start_line": 1}) == "hive_artifact"
    assert init._infer_hive_tool_from_args({"action": "open", "artifact_ref": "a.py"}) == "hive_review"

    blk_nested = ctx.hooks["pre_tool_call"](tool_name="tool_call", args={"arguments": {"calls": []}}, session_id="res_sh")
    assert isinstance(blk_nested, dict) and blk_nested.get("action") == "block"
    assert ctx.hooks["pre_tool_call"](tool_name="tool_call", args={"arguments": {"calls": []}}, session_id="cold_unregistered_sess") is None

    # 5. Digest excludes coordinator overhead step from denominator; hive_spawn grants scratch_dir alongside explicit paths
    st_coord = bus.step_create(conn, sid, name="coordinator", role_profile="coordinator", lane_key="coordinator")
    bus.step_claim_cas(conn, sid, "coord_sh", role_name="coordinator", step_id=st_coord)
    digest_bus = bus._compile_scope_digest(
        bus.scope_get(conn, sid), bus.step_list(conn, sid), "", True
    )
    digest_drv = loop_driver._compile_scope_digest(conn, bus.scope_get(conn, sid), bus.step_list(conn, sid))
    assert "Completed 1/1 tasks" in digest_bus and "Completed 1/1 tasks" in digest_drv

    sp_w = json.loads(
        tools.hive_spawn(
            {"scope_id": sid, "name": "shooter", "role": "designer", "brief": "Shoot UI", "paths": [str(tmp_path / "dist")]},
            session_id="coord_sh",
        )
    )
    assert sp_w["ok"] is True
    shooter_step = bus.step_get(conn, sid, sp_w["step_id"])
    pkt_shooter = json.loads(shooter_step["work_packet_json"])
    assert pkt_shooter["scratch_dir"] in pkt_shooter["allowed_paths"]

    # 6. Both skills registered, /swarm-status copy fixed, static MEMORY.md override
    assert {"swarm", "swarm-cooperation"} <= set(ctx.skills.keys())
    launch_out = ctx.hooks["pre_llm_call"](session_id="prim_sh", user_message="/swarm Ship it")
    assert launch_out is None
    assert "user's newest instruction" in init._ROOT_PROMPT_PREFIX and "persistent memory" in init._ROOT_PROMPT_PREFIX
    assert "/swarm <goal>" in init._SWARM_USAGE and "/swarm status" in init._SWARM_USAGE
    assert "/swarm stop" in init._SWARM_USAGE and "/swarm pause" in init._SWARM_USAGE
    assert "/swarm resume" in init._SWARM_USAGE
    assert "/swarm suspend | resume" not in init._SWARM_USAGE, "help advertises one verb per intention"
    assert "/swarm status" in (ctx.commands["swarm-status"]["fn"]("help"))


# ── 3. Calm Envelopes, Projections, API & Anti-Leak Hygiene ──────────────────


def test_v12_zero_slop_envelopes_board_state_api_and_hygiene(v12_env):
    _, db, conn, ctx, state_db = v12_env
    ws_dir = Path(ctx.session_cwd())
    prim = "prim_calm"
    init.mark_swarm_opt_in(prim)

    opened = json.loads(tools.hive_scope({"action": "open", "goal": "Calm v12 UI", "project_root": str(ws_dir), "cwd": str(ws_dir)}, session_id=prim))
    assert opened["ok"] is True
    sid = opened["scope_id"]
    for leaked in ("vision_anchor_json", "plan_json", "loop_spec_json", "watchdog_state_json", "watchdog_muted", "tier", "owner_session"):
        assert leaked not in opened

    sp_c = json.loads(tools.hive_spawn({"scope_id": sid, "name": "coordinator", "role": "coordinator", "brief": "Lead"}, session_id=prim))
    assert sp_c["ok"] is True
    for leaked in ("child_session", "subagent_id", "mode", "bound_claims"):
        assert leaked not in sp_c

    coord_sess = conn.execute("SELECT child_session FROM roster WHERE scope_id=? AND role_name='coordinator'", (sid,)).fetchone()[0]
    sp_w = json.loads(tools.hive_spawn({"scope_id": sid, "name": "api", "role": "coder", "brief": "Code", "paths": [str(ws_dir / "app.py")]}, session_id=coord_sess))
    assert sp_w["ok"] is True
    for leaked in ("child_session", "subagent_id", "mode", "bound_claims"):
        assert leaked not in sp_w
    api_sess = conn.execute("SELECT child_session FROM roster WHERE scope_id=? AND role_name='api'", (sid,)).fetchone()[0]
    _seed_state_db(state_db, {prim: [("user", "/swarm Calm v12 UI")], api_sess: [("assistant", "Implemented app.py")]})

    shot = ws_dir / "shot.png"
    shot_plain = ws_dir / "shot"
    raw_png = b"\x89PNG\r\n\x1a\n" + b"calm-img" * 4
    shot.write_bytes(raw_png)
    shot_plain.write_bytes(raw_png)

    p = json.loads(
        tools.hive_post(
            {
                "scope_id": sid,
                "to": "@api",
                "message": "Check app.py contract",
                "pin": True,
                "attachments": [{"path": str(shot), "kind": "image", "name": "shot.png"}],
            },
            session_id=coord_sess,
        )
    )
    assert p["ok"] is True and p["woke"] == ["@api"]
    for leaked in ("to_sessions", "wake_results", "message_ids", "board_seqs"):
        assert leaked not in p

    ib = json.loads(tools.hive_inbox({"scope_id": sid, "since_seq": 0}, session_id=api_sess))
    assert ib["ok"] is True and ib["count"] >= 1
    assert "attachments_json" not in ib["messages"][0]

    # Trigger watchdog pause + seed fact, annotation, review -> inspect board_state + FastAPI routes
    bus.post_msg(conn, sid, "watchdog", "watchdog", "need_decision", "[Watchdog Pause] (id=9) <!-- swarm scope=x --> Automated nudges stalled", audience="human")
    pub_s = json.loads(tools.hive_artifact({"action": "publish", "scope_id": sid, "kind": "screenshot", "name": "shot", "path": str(shot_plain)}, session_id=api_sess))
    tools.hive_artifact({"action": "annotate", "scope_id": sid, "artifact_id": pub_s["artifact_id"], "severity": "nit", "anchor": "bbox:1,2,3,4", "body": "Crisp"}, session_id=coord_sess)
    tools.hive_memory({"action": "put", "scope_id": sid, "key": "env_ok", "value": "true", "kind": "env"}, session_id=coord_sess)
    tools.hive_review({"action": "open", "scope_id": sid, "artifact_ref": "shot.png", "reviewers": ["@coordinator"]}, session_id=api_sess)

    bus.evidence_record(conn, sid, sp_w["step_id"], 1, api_sess, "pytest -q", 0)
    sub = json.loads(tools.hive_submit({"scope_id": sid, "outcome": "done", "summary": "Ready", "files": [str(ws_dir / "app.py")], "evidence": ["pytest -q: 1 passed"]}, session_id=api_sess))
    assert sub["ok"] is True
    for leaked in ("git_tree_sha", "submit", "verdict_result"):
        assert leaked not in sub

    payload = board_state.state_payload(conn, sid, viewer=prim)
    assert payload["ok"] is True
    assert set(payload["files"]) == {"items", "locks", "counts"}
    assert sum(1 for fi in payload["files"]["items"] if fi["sha256"] == pub_s["sha256"]) == 1
    assert set(payload["blackboard"]) == {"open_decisions", "resolved_decisions", "contracts", "facts", "reviews", "checks"}
    assert len(payload["blackboard"]["facts"]) == 1 and len(payload["blackboard"]["reviews"]) == 1
    wd_decs = [d for d in payload["blackboard"]["open_decisions"] if d.get("is_watchdog")]
    assert len(wd_decs) == 1 and "[Watchdog Pause]" not in wd_decs[0]["summary"] and "<!-- swarm" not in wd_decs[0]["summary"]
    assert "lanes" in payload["graph"]["timeline"] and "critical_path_steps" in payload["graph"]["timeline"]
    assert {"files", "blackboard"} <= set(payload["slice_revs"].keys())

    # HTTP routes: /artifact includes annotations, /transcript drops dev source/note
    app = FastAPI()
    app.include_router(plugin_api.router, prefix="/api/plugins/hermes-swarm")
    client = TestClient(app)

    art_resp = client.get(f"/api/plugins/hermes-swarm/artifact?viewer={prim}&id={pub_s['artifact_id']}").json()
    assert art_resp["ok"] is True and art_resp["annotations_count"] == 1 and art_resp["annotations"][0]["body"] == "Crisp"

    tx_resp = client.get(f"/api/plugins/hermes-swarm/transcript?viewer={prim}&member={api_sess}").json()
    assert tx_resp["ok"] is True and "source" not in tx_resp and "note" not in tx_resp

    # Pre-v12 DB resilience: dropping v12 tables still keeps state_payload working cleanly
    conn_legacy = sqlite3.connect(":memory:")
    conn_legacy.row_factory = sqlite3.Row
    for tbl in store_schema.V7_TABLES:
        stmt = next(s for s in store_schema.SCHEMA_STATEMENTS if f"CREATE TABLE IF NOT EXISTS {tbl}" in s)
        conn_legacy.execute(stmt)
    bus.scope_open(conn_legacy, root_swarm_id="sw-legacy-ro", owner_session="prim_leg", vision_anchor="Legacy", scope_id="sw-legacy-ro")
    leg_payload = board_state.state_payload(conn_legacy, "sw-legacy-ro", viewer="prim_leg")
    assert leg_payload["ok"] is True and leg_payload["blackboard"]["facts"] == [] and leg_payload["blackboard"]["reviews"] == []

    # Clean close envelope
    cl = json.loads(tools.hive_scope({"action": "close", "scope_id": sid, "force": True, "summary": "Done"}, session_id=prim))
    assert cl["ok"] is True and cl["closed"] is True
    for leaked in ("scope_ids", "session_ids", "digest_id", "closed_by", "digest"):
        assert leaked not in cl

    # Anti-leak & zero-slop scan across all v12 deliverables
    bs_text = (PLUGIN_DIR / "board_state.py").read_text(encoding="utf-8")
    assert "obsidian" not in bs_text.lower()
    assert not re.search(r'"cto"', bs_text, re.IGNORECASE)
    assert payload["viewer"]["is_coordinator"] is False

    changelog_txt = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [12.0.0]" in changelog_txt
    v12_section = changelog_txt.split("## [11.0.0]", 1)[0]
    for label, text in (
        ("skills/swarm/SKILL.md", (PLUGIN_DIR / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")),
        ("skills/swarm-cooperation/SKILL.md", (PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md").read_text(encoding="utf-8")),
        ("schemas.py", json.dumps(schemas.ALL_SCHEMAS)),
        ("plugin.yaml", (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")),
        ("CHANGELOG.md [12.0.0]", v12_section),
    ):
        hits = BANNED_LEAK_RE.findall(text)
        assert not hits, f"Banned plumbing/jargon leak in {label}: {hits}"

    forbidden_name_re = re.compile("gi" + "rl", re.IGNORECASE)
    for scan_dir in (REPO_ROOT / "packages", REPO_ROOT / "CHANGELOG.md"):
        files = [scan_dir] if scan_dir.is_file() else [p for p in scan_dir.rglob("*") if p.is_file() and p.suffix in (".py", ".js", ".md", ".yaml", ".json")]
        for fpath in files:
            txt = fpath.read_text(encoding="utf-8", errors="ignore")
            assert not forbidden_name_re.search(txt), f"Forbidden term found in {fpath}"


# ── 4. Wave 3.5 Security, Isolation & Validation Hardening (P1-A..E, P2-A..C) ──


def test_v12_wave35_cross_scope_idor_and_path_confinement(v12_env, monkeypatch):
    tmp_path, db_file, conn, _, _ = v12_env
    ws_a = tmp_path / "proj_a"
    ws_b = tmp_path / "proj_b"
    outside_dir = tmp_path / "outside"
    scratch_root = tmp_path / "scratch"
    for d in (ws_a, ws_b, outside_dir, scratch_root):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(ws_a)

    # P1-A setup: Two isolated swarms (A with child A:sub, and B)
    bus.scope_open(conn, root_swarm_id="sw-idor-a", owner_session="prim_a", loop_spec={"cwd": str(ws_a), "project_root": str(ws_a)}, vision_anchor="A", scope_id="sw-idor-a")
    bus.roster_upsert(conn, "sw-idor-a", "coord_a", role_name="coordinator", role_profile="coordinator", parent_session="prim_a")
    bus.roster_upsert(conn, "sw-idor-a", "w_a", role_name="w-a", role_profile="coder", parent_session="coord_a")
    bus.scope_open(conn, root_swarm_id="sw-idor-a", parent_scope_id="sw-idor-a", owner_session="coord_a", vision_anchor="Child A", scope_id="sw-idor-a:sub")
    bus.roster_upsert(conn, "sw-idor-a:sub", "sub_a", role_name="sub-a", role_profile="coder", parent_session="coord_a")

    bus.scope_open(conn, root_swarm_id="sw-idor-b", owner_session="prim_b", loop_spec={"cwd": str(ws_b)}, vision_anchor="B", scope_id="sw-idor-b")
    bus.roster_upsert(conn, "sw-idor-b", "w_b", role_name="w-b", role_profile="coder", parent_session="prim_b")

    # Seed private resources inside sw-idor-a and sw-idor-a:sub
    ws_file = ws_a / "notes.md"
    ws_file.write_text("workspace doc\n", encoding="utf-8")
    f_a = json.loads(tools.hive_memory({"action": "put", "scope_id": "sw-idor-a", "key": "secret_k", "value": "secret_v", "kind": "contract"}, session_id="w_a"))
    assert f_a["ok"] is True
    art_a = json.loads(tools.hive_artifact({"action": "publish", "scope_id": "sw-idor-a", "kind": "report", "name": "notes.md", "path": str(ws_file)}, session_id="w_a"))
    assert art_a["ok"] is True
    rev_a = json.loads(tools.hive_review({"action": "open", "scope_id": "sw-idor-a", "artifact_ref": "notes.md", "reviewers": ["@coordinator"]}, session_id="w_a"))
    assert rev_a["ok"] is True
    bus.post_msg(conn, "sw-idor-a", "prim_a", "primary", "info", "Internal message A")

    # Unauthorized w_b passing explicit args["scope_id"] = "sw-idor-a" is blocked across ALL hive_* handlers
    for fn, payload in (
        (tools.hive_memory, {"action": "query", "scope_id": "sw-idor-a"}),
        (tools.hive_memory, {"action": "retract", "scope_id": "sw-idor-a", "fact_id": f_a["fact_id"], "reason": "tamper"}),
        (tools.hive_artifact, {"action": "fetch", "scope_id": "sw-idor-a", "artifact_id": art_a["artifact_id"]}),
        (tools.hive_review, {"action": "vote", "scope_id": "sw-idor-a", "review_id": rev_a["review_id"], "decision": "request_changes"}),
        (tools.hive_inbox, {"scope_id": "sw-idor-a", "since_seq": 0}),
        (tools.hive_post, {"scope_id": "sw-idor-a", "message": "Spoofed cross-scope post"}),
        (tools.hive_scope, {"action": "status", "scope_id": "sw-idor-a"}),
    ):
        resp = json.loads(fn(payload, session_id="w_b"))
        assert resp["ok"] is False and "not authorized" in resp["error"].lower(), (fn.__name__, resp)

    # Confirm private fact & review in sw-idor-a remained untouched
    q_a = json.loads(tools.hive_memory({"action": "query", "scope_id": "sw-idor-a"}, session_id="w_a"))
    val_a = q_a["facts"][0]["value"]
    assert q_a["count"] == 1 and "<<<BEGIN UNTRUSTED PEER CONTENT" in val_a and "secret_v" in val_a
    r_a = json.loads(tools.hive_review({"action": "status", "scope_id": "sw-idor-a", "review_id": rev_a["review_id"]}, session_id="w_a"))
    assert r_a["state"] == "open" and r_a["votes_cast_count"] == 0

    # Nonexistent scope oracle returns same unauthorized message, while legitimate member & ancestor coordinator succeed
    oracle = json.loads(tools.hive_scope({"action": "status", "scope_id": "sw-nonexistent"}, session_id="w_b"))
    assert oracle["ok"] is False and "not authorized" in oracle["error"].lower()
    assert json.loads(tools.hive_scope({"action": "status", "scope_id": "sw-idor-a:sub"}, session_id="sub_a"))["ok"] is True
    assert json.loads(tools.hive_scope({"action": "status", "scope_id": "sw-idor-a:sub"}, session_id="coord_a"))["ok"] is True
    assert json.loads(tools.hive_scope({"action": "status", "scope_id": "sw-idor-a:sub"}, session_id="prim_a"))["ok"] is True

    # P1-B: Path confinement rejects ../outside/secret.txt, absolute outside, HERMES_HOME/state.db, and outside symlinks
    outside_secret = outside_dir / "secret.txt"
    outside_secret.write_text("TOP_SECRET", encoding="utf-8")
    fake_state = tmp_path / "state.db"
    fake_state.write_text("SECRET_DB", encoding="utf-8")

    bad_paths: list[str] = ["../outside/secret.txt", str(outside_secret), str(fake_state)]
    symlink_file = ws_a / "escape_link.txt"
    try:
        symlink_file.symlink_to(outside_secret)
        bad_paths.append(str(symlink_file))
    except OSError:
        pass

    for bad_p in bad_paths:
        res_art = json.loads(tools.hive_artifact({"action": "publish", "scope_id": "sw-idor-a", "kind": "file", "path": bad_p}, session_id="w_a"))
        assert res_art["ok"] is False and "outside" in res_art["error"].lower(), (bad_p, res_art)
        res_post = json.loads(tools.hive_post({"scope_id": "sw-idor-a", "message": "Leaking", "attachments": [bad_p]}, session_id="w_a"))
        assert res_post["ok"] is False and "outside" in res_post["error"].lower(), (bad_p, res_post)

    # v13: Legacy unscoped HERMES_HOME/scratch is BLOCKED, while session-owned scratch & workspace-relative files are allowed
    legacy_scratch = scratch_root / "note.txt"
    legacy_scratch.write_text("legacy scratch artifact", encoding="utf-8")
    res_legacy = json.loads(tools.hive_artifact({"action": "publish", "scope_id": "sw-idor-a", "kind": "report", "path": str(legacy_scratch)}, session_id="w_a"))
    assert res_legacy["ok"] is False and "outside" in res_legacy["error"].lower()

    own_scratch_dir = bus.scratch_root_for_owner("", "sw-idor-a", base_db_path=db_file)
    own_scratch_dir.mkdir(parents=True, exist_ok=True)
    scratch_ok = own_scratch_dir / "note.txt"
    scratch_ok.write_text("session-confined scratch artifact", encoding="utf-8")
    pub_ok = json.loads(tools.hive_artifact({"action": "publish", "scope_id": "sw-idor-a", "kind": "report", "path": str(scratch_ok)}, session_id="w_a"))
    assert pub_ok["ok"] is True, pub_ok
    pub_rel = json.loads(tools.hive_artifact({"action": "publish", "scope_id": "sw-idor-a", "kind": "report", "path": "notes.md"}, session_id="w_a"))
    assert pub_rel["ok"] is True, pub_rel


def test_v12_wave35_blinding_outsiders_split_and_validation(v12_env):
    tmp_path, _, conn, _, _ = v12_env
    ws = tmp_path / "ws_w35"
    ws.mkdir(parents=True, exist_ok=True)
    sid = "sw-w35-hardening"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_h", loop_spec={"cwd": str(ws)}, vision_anchor="W35", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_h", role_name="coordinator", role_profile="coordinator", parent_session="prim_h")
    bus.roster_upsert(conn, sid, "auth_h", role_name="coder", role_profile="coder", parent_session="coord_h")
    bus.roster_upsert(conn, sid, "out_h", role_name="outsider", role_profile="coder", parent_session="coord_h")
    bus.roster_upsert(conn, sid, "r1_h", role_name="rev1", role_profile="verifier", parent_session="coord_h")
    bus.roster_upsert(conn, sid, "r2_h", role_name="rev2", role_profile="auditor", parent_session="coord_h")
    bus.roster_upsert(conn, sid, "r3_h", role_name="rev3", role_profile="breaker", parent_session="coord_h")

    # P1-C + P1-D: Sealed blinding in board_state.state_payload & outsider rejection in hive_review
    op = json.loads(
        tools.hive_review(
            {
                "action": "open",
                "scope_id": sid,
                "artifact_ref": "app.py",
                "reviewers": ["@rev1", "@rev2", "@rev3"],
                "quorum_mode": "majority",
                "min_votes": 2,
                "blind": True,
                "max_rounds": 2,
            },
            session_id="auth_h",
        )
    )
    assert op["ok"] is True
    rid = op["review_id"]

    # Unlisted outsider cannot critique, vote, or resolve
    assert json.loads(tools.hive_review({"action": "critique", "scope_id": sid, "review_id": rid, "severity": "blocker", "body": "Nope"}, session_id="out_h"))["ok"] is False
    assert json.loads(tools.hive_review({"action": "vote", "scope_id": sid, "review_id": rid, "decision": "approve"}, session_id="out_h"))["ok"] is False
    assert json.loads(tools.hive_review({"action": "resolve", "scope_id": sid, "review_id": rid, "body": "Bypass"}, session_id="out_h"))["ok"] is False

    # Listed rev1 submits critique mentioning @rev1 + r1_h and votes request_changes (still open & sealed since 1 <= 3-2)
    cr_ok = json.loads(tools.hive_review({"action": "critique", "scope_id": sid, "review_id": rid, "severity": "blocker", "target": "L12-L14", "body": "@rev1 (r1_h) found bug"}, session_id="r1_h"))
    assert cr_ok["ok"] is True
    v1_ok = json.loads(tools.hive_review({"action": "vote", "scope_id": sid, "review_id": rid, "decision": "request_changes", "body": "Fix @rev1 finding"}, session_id="r1_h"))
    assert v1_ok["ok"] is True and v1_ok["state"] == "open" and v1_ok["sealed"] is True

    # Inspect board_state.state_payload for peer (r2_h), author (auth_h), owner (prim_h), and self (r1_h)
    for masked_viewer in ("r2_h", "auth_h", "prim_h"):
        st_masked = board_state.state_payload(conn, sid, viewer=masked_viewer)["blackboard"]["reviews"][0]
        assert st_masked["sealed"] is True and st_masked["votes"] == []
        cr_masked = st_masked["change_requests"][0]
        assert cr_masked["reviewer_session"] == "" and cr_masked["reviewer_name"] == "blinded"
        assert "r1_h" not in cr_masked["summary"] and "@rev1" not in cr_masked["summary"]

    st_self = board_state.state_payload(conn, sid, viewer="r1_h")["blackboard"]["reviews"][0]
    assert st_self["sealed"] is True and len(st_self["votes"]) == 1 and st_self["change_requests"][0]["reviewer_session"] == "r1_h"

    # Second request_changes flips to changes_requested -> unseals; resolve opens round 2 -> re-seals
    assert json.loads(tools.hive_review({"action": "vote", "scope_id": sid, "review_id": rid, "decision": "request_changes", "body": "Confirmed"}, session_id="r2_h"))["state"] == "changes_requested"
    st_unsealed = board_state.state_payload(conn, sid, viewer="auth_h")["blackboard"]["reviews"][0]
    assert st_unsealed["sealed"] is False and len(st_unsealed["votes"]) == 2
    assert st_unsealed["change_requests"][0]["reviewer_session"] == "r1_h"

    assert json.loads(tools.hive_review({"action": "resolve", "scope_id": sid, "review_id": rid, "body": "Fixed bug"}, session_id="auth_h"))["round"] == 2
    assert json.loads(tools.hive_review({"action": "critique", "scope_id": sid, "review_id": rid, "severity": "nit", "body": "@rev2 round2 note"}, session_id="r2_h"))["ok"] is True
    st_r2 = board_state.state_payload(conn, sid, viewer="r1_h")["blackboard"]["reviews"][0]
    assert st_r2["round"] == 2 and st_r2["sealed"] is True and st_r2["votes_count"] == 0
    assert all(v["reviewer_session"] == "r1_h" for v in st_r2["votes"])
    assert st_r2["change_requests"][1]["reviewer_name"] == "blinded"
    st_r2_r3 = board_state.state_payload(conn, sid, viewer="r3_h")["blackboard"]["reviews"][0]
    assert st_r2_r3["sealed"] is True and st_r2_r3["votes"] == []
    assert json.loads(tools.hive_review({"action": "vote", "scope_id": sid, "review_id": rid, "decision": "approve"}, session_id="r1_h"))["state"] == "open"
    assert json.loads(tools.hive_review({"action": "vote", "scope_id": sid, "review_id": rid, "decision": "approve"}, session_id="r3_h"))["state"] == "converged"
    assert board_state.state_payload(conn, sid, viewer="auth_h")["blackboard"]["reviews"][0]["sealed"] is False

    # P1-E: split mixed deps preserved + cross-step transitive cycle rejected atomically
    s_parent = bus.step_create(conn, sid, name="split-parent", role_profile="coder")
    s_ext = bus.step_create(conn, sid, name="ext-dep", role_profile="coder")
    s_down = bus.step_create(conn, sid, name="down-mid", role_profile="coder", depends_on=[s_parent])
    s_leaf = bus.step_create(conn, sid, name="down-leaf", role_profile="coder", depends_on=[s_down])

    # Attempting to depend on transitive downstream @down-leaf rejects atomically with 0 new rows
    pre_steps_cnt = conn.execute("SELECT COUNT(*) FROM steps WHERE scope_id=?", (sid,)).fetchone()[0]
    cyc_res = json.loads(
        tools.hive_task(
            {
                "action": "split",
                "scope_id": sid,
                "task": "@split-parent",
                "subtasks": [
                    {"name": "cyc-a", "objective": "First"},
                    {"name": "cyc-b", "objective": "Cycle", "depends_on": ["cyc-a", "@down-leaf"]},
                ],
            },
            session_id="coord_h",
        )
    )
    assert cyc_res["ok"] is False and "cycle" in cyc_res["error"].lower()
    assert conn.execute("SELECT COUNT(*) FROM steps WHERE scope_id=?", (sid,)).fetchone()[0] == pre_steps_cnt
    assert bus.step_get(conn, sid, s_parent)["status"] == "pending"

    # Mixed intra-split + external dependency preserves BOTH
    mix_res = json.loads(
        tools.hive_task(
            {
                "action": "split",
                "scope_id": sid,
                "task": "@split-parent",
                "subtasks": [
                    {"name": "mix-a", "objective": "Part A"},
                    {"name": "mix-b", "objective": "Part B", "depends_on": ["mix-a", "@ext-dep"]},
                ],
            },
            session_id="coord_h",
        )
    )
    assert mix_res["ok"] is True
    mix_a_id, mix_b_id = mix_res["created_steps"][0]["step_id"], mix_res["created_steps"][1]["step_id"]
    deps_b = json.loads(bus.step_get(conn, sid, mix_b_id)["depends_on_json"])
    assert mix_a_id in deps_b and s_ext in deps_b and s_leaf > 0

    # P2-A: hive_memory strict kind and finite confidence validation
    for bad_mem in (
        {"action": "put", "scope_id": sid, "key": "k1", "value": "v", "kind": "invalid_kind_xyz"},
        {"action": "put", "scope_id": sid, "key": "k2", "value": "v", "kind": "env", "confidence": -0.5},
        {"action": "put", "scope_id": sid, "key": "k3", "value": "v", "kind": "env", "confidence": 1.5},
        {"action": "put", "scope_id": sid, "key": "k4", "value": "v", "kind": "env", "confidence": True},
        {"action": "put", "scope_id": sid, "key": "k5", "value": "v", "kind": "env", "confidence": "bad"},
        {"action": "put", "scope_id": sid, "key": "k6", "value": "v", "kind": "env", "confidence": float("nan")},
        {"action": "put", "scope_id": sid, "key": "k7", "value": "v", "kind": "env", "confidence": float("inf")},
    ):
        m_resp = json.loads(tools.hive_memory(bad_mem, session_id="auth_h"))
        assert m_resp["ok"] is False, bad_mem
    assert bus.fact_put(conn, sid, "direct", "v", kind="bogus")["ok"] is False
    assert bus.fact_put(conn, sid, "direct", "v", kind="env", confidence=float("nan"))["ok"] is False

    # P2-B: Binary .bin blob rejected on hive_artifact(slice)
    bin_file = ws / "blob.bin"
    bin_file.write_bytes(b"\x00\xff\x00\xfeBINARY")
    bin_pub = json.loads(tools.hive_artifact({"action": "publish", "scope_id": sid, "kind": "data", "name": "blob.bin", "path": str(bin_file)}, session_id="auth_h"))
    assert bin_pub["ok"] is True
    bin_slice = json.loads(tools.hive_artifact({"action": "slice", "scope_id": sid, "artifact_id": bin_pub["artifact_id"], "start_line": 1, "end_line": 2}, session_id="auth_h"))
    assert bin_slice["ok"] is False and "binary" in bin_slice["error"].lower()

    # P2-C: Lease transfer blocks non-holder tampering, same-holder transfer, and unclaimed path minting
    locked_p = str(ws / "locked.py")
    unclaimed_p = str(ws / "unclaimed.py")
    bus.claim_upsert(conn, sid, locked_p, "auth_h", ttl=600)
    gen_before = conn.execute("SELECT lease_gen, holder_session FROM claims WHERE scope_id=?", (sid,)).fetchone()
    assert int(gen_before["lease_gen"]) == 1 and gen_before["holder_session"] == "auth_h"

    # Non-holder out_h cannot transfer auth_h's lock or bump lease_gen
    t_tamper = json.loads(tools.hive_task({"action": "lease", "scope_id": sid, "op": "transfer", "paths": [locked_p], "to": "@rev1"}, session_id="out_h"))
    assert t_tamper["ok"] is False
    # Non-holder out_h cannot spoof to='@coder' on unclaimed path to mint claims
    t_mint = json.loads(tools.hive_task({"action": "lease", "scope_id": sid, "op": "transfer", "paths": [unclaimed_p], "to": "@coder"}, session_id="out_h"))
    assert t_mint["ok"] is False
    # Holder cannot self-transfer to bump lease_gen
    t_self = json.loads(tools.hive_task({"action": "lease", "scope_id": sid, "op": "transfer", "paths": [locked_p], "to": "@coder"}, session_id="auth_h"))
    assert t_self["ok"] is False

    gen_after = conn.execute("SELECT lease_gen, holder_session, COUNT(*) AS cnt FROM claims WHERE scope_id=?", (sid,)).fetchone()
    assert int(gen_after["lease_gen"]) == 1 and gen_after["holder_session"] == "auth_h" and int(gen_after["cnt"]) == 1


def test_v12_wave36_parent_scope_auth_cr_scrub_and_lease_release(v12_env):
    tmp_path, _, conn, _, _ = v12_env
    ws = tmp_path / "ws_w36"
    ws.mkdir(parents=True, exist_ok=True)
    sa = "sw-w36-a"
    sb = "sw-w36-b"
    bus.scope_open(conn, root_swarm_id=sa, owner_session="prim_36a", loop_spec={"cwd": str(ws)}, vision_anchor="A36", scope_id=sa)
    bus.roster_upsert(conn, sa, "coord_36a", role_name="coordinator", role_profile="coordinator", parent_session="prim_36a")
    bus.roster_upsert(conn, sa, "wa_36", role_name="coder", role_profile="coder", parent_session="coord_36a")
    bus.roster_upsert(conn, sa, "r1_36", role_name="rev1", role_profile="verifier", parent_session="coord_36a")
    bus.roster_upsert(conn, sa, "r2_36", role_name="rev2", role_profile="auditor", parent_session="coord_36a")
    bus.roster_upsert(conn, sa, "r3_36", role_name="rev3", role_profile="breaker", parent_session="coord_36a")

    bus.scope_open(conn, root_swarm_id=sb, owner_session="prim_36b", loop_spec={"cwd": str(ws)}, vision_anchor="B36", scope_id=sb)
    bus.roster_upsert(conn, sb, "wb_36", role_name="wb", role_profile="coder", parent_session="prim_36b")

    # P1-NEW-1: parent_scope_id child injection blocked for foreign worker, cold unopted outsider, and nonexistent parent
    for rogue_sess, par_id in (
        ("wb_36", sa),
        ("cold_unopted_outsider", sa),
        ("wb_36", "sw-missing-parent"),
    ):
        rogue = json.loads(tools.hive_scope({"action": "open", "parent_scope_id": par_id, "goal": "Rogue child"}, session_id=rogue_sess))
        assert rogue["ok"] is False and "not authorized" in rogue["error"].lower(), (rogue_sess, par_id, rogue)
    assert conn.execute("SELECT COUNT(*) FROM scopes WHERE parent_scope_id=?", (sa,)).fetchone()[0] == 0

    legit = json.loads(tools.hive_scope({"action": "open", "parent_scope_id": sa, "goal": "Legit sub"}, session_id="coord_36a"))
    assert legit["ok"] is True and legit["parent_scope_id"] == sa

    # P2-NEW-1: hive_review(status) scrubs @handle and session in CR summary & findings while sealed
    rev = json.loads(
        tools.hive_review(
            {
                "action": "open",
                "scope_id": sa,
                "artifact_ref": "core.py",
                "reviewers": ["@rev1", "@rev2", "@rev3"],
                "quorum_mode": "majority",
                "min_votes": 2,
                "blind": True,
            },
            session_id="wa_36",
        )
    )
    rid = rev["review_id"]
    cr = json.loads(
        tools.hive_review(
            {
                "action": "critique",
                "scope_id": sa,
                "review_id": rid,
                "severity": "blocker",
                "target": "L2",
                "body": "Issue from @rev1 (r1_36) on line 2",
            },
            session_id="r1_36",
        )
    )
    assert cr["ok"] is True

    for masked_s in ("r2_36", "wa_36"):
        st_m = json.loads(tools.hive_review({"action": "status", "scope_id": sa, "review_id": rid}, session_id=masked_s))
        assert st_m["sealed"] is True
        c_m = st_m["change_requests"][0]
        assert c_m["reviewer_name"] == "blinded" and c_m["reviewer_session"] == ""
        assert "@rev1" not in c_m["summary"] and "r1_36" not in c_m["summary"] and "[blinded]" in c_m["summary"]
        findings_dump = json.dumps(c_m.get("findings") or [])
        assert "@rev1" not in findings_dump and "r1_36" not in findings_dump

    st_self = json.loads(tools.hive_review({"action": "status", "scope_id": sa, "review_id": rid}, session_id="r1_36"))
    assert st_self["change_requests"][0]["reviewer_session"] == "r1_36" and "@rev1" in st_self["change_requests"][0]["summary"]

    assert json.loads(tools.hive_review({"action": "vote", "scope_id": sa, "review_id": rid, "decision": "approve"}, session_id="r1_36"))["state"] == "open"
    assert json.loads(tools.hive_review({"action": "vote", "scope_id": sa, "review_id": rid, "decision": "approve"}, session_id="r2_36"))["state"] == "converged"
    st_unsealed = json.loads(tools.hive_review({"action": "status", "scope_id": sa, "review_id": rid}, session_id="wa_36"))
    assert st_unsealed["sealed"] is False and "@rev1" in st_unsealed["change_requests"][0]["summary"]

    # P3-NEW-1: non-holder & unclaimed lease release return ok=False without dropping real holder's lock
    owned_f = str(ws / "owned.py")
    bus.claim_upsert(conn, sa, owned_f, "wa_36", ttl=600)
    rel_bad = json.loads(tools.hive_task({"action": "lease", "scope_id": sa, "op": "release", "paths": [owned_f]}, session_id="r1_36"))
    assert rel_bad["ok"] is False and rel_bad.get("released", []) == []
    assert conn.execute("SELECT holder_session FROM claims WHERE scope_id=?", (sa,)).fetchone()["holder_session"] == "wa_36"

    rel_unclaimed = json.loads(tools.hive_task({"action": "lease", "scope_id": sa, "op": "release", "paths": [str(ws / "ghost.py")]}, session_id="wa_36"))
    assert rel_unclaimed["ok"] is False and rel_unclaimed.get("released", []) == []

    rel_ok = json.loads(tools.hive_task({"action": "lease", "scope_id": sa, "op": "release", "paths": [owned_f]}, session_id="wa_36"))
    assert rel_ok["ok"] is True and conn.execute("SELECT COUNT(*) FROM claims WHERE scope_id=?", (sa,)).fetchone()[0] == 0
