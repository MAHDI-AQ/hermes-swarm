"""Regression tests for v0.35.2 Lane F2 (gateway, events, attachments, outbox dry-run, flamegraph, plugin-config)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from _bus import governance as _gov
from _hub import live_stream as _ls
from _runner import state as _rstate
from dashboard import attachments as _att
from dashboard import auth as _auth
from dashboard import routes_read as _rr
from dashboard import routes_write as _rw
from dashboard import ws_transport as _wt


class _FakeResp:
    def __init__(self) -> None:
        self.status_code = 200
        self.headers: dict[str, str] = {}


class _FakeReq:
    def __init__(self, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None, session: str = "") -> None:
        self._body = dict(body or {})
        self.headers = dict(headers or {})
        self.state = SimpleNamespace(session_id=session, viewer_id=session)
        self.client = SimpleNamespace(host="127.0.0.1")
        self.method = "POST"
        self.url = SimpleNamespace(path="/api/plugins/hermes-swarm/plugin-config")

    async def json(self) -> dict[str, Any]:
        return dict(self._body)


def _make_db(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE scopes (
            scope_id TEXT PRIMARY KEY,
            root_swarm_id TEXT,
            parent_scope_id TEXT,
            scope_path TEXT DEFAULT '',
            depth INTEGER DEFAULT 0,
            owner_session TEXT DEFAULT 'local-owner',
            tier TEXT DEFAULT 'primary',
            state TEXT DEFAULT 'open',
            budget_json TEXT DEFAULT '{}',
            loop_spec_json TEXT DEFAULT '{}',
            created_ts REAL DEFAULT 1.0,
            closed_ts REAL
        );
        CREATE TABLE roster (
            scope_id TEXT,
            child_session TEXT,
            tip_session_id TEXT DEFAULT '',
            role_name TEXT,
            role_profile TEXT,
            state TEXT DEFAULT 'active',
            pending_wake INTEGER DEFAULT 0,
            last_seen_ts REAL DEFAULT 1.0,
            started_ts REAL DEFAULT 1.0,
            worktree_path TEXT DEFAULT ''
        );
        CREATE TABLE steps (
            step_id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope_id TEXT,
            name TEXT,
            kind TEXT DEFAULT 'task',
            status TEXT DEFAULT 'done',
            child_session TEXT DEFAULT '',
            started_ts REAL DEFAULT 1.0,
            ended_ts REAL DEFAULT 2.0,
            depends_on_json TEXT DEFAULT '[]',
            cost_usd REAL DEFAULT 0.0,
            attempt INTEGER DEFAULT 1,
            edges_json TEXT DEFAULT '[]'
        );
        CREATE TABLE events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL DEFAULT 1.5,
            scope_id TEXT,
            event_type TEXT,
            actor TEXT,
            payload_json TEXT DEFAULT '{}'
        );
        CREATE TABLE artifacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope_id TEXT,
            step_id INTEGER,
            attempt INTEGER DEFAULT 1,
            name TEXT,
            type TEXT,
            uri TEXT DEFAULT '',
            sha256 TEXT DEFAULT '',
            body TEXT DEFAULT '',
            meta_json TEXT DEFAULT '{}',
            git_tree_sha TEXT DEFAULT '',
            producer_session TEXT DEFAULT '',
            created_ts REAL DEFAULT 1.0
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope_id TEXT,
            board_seq INTEGER,
            sender_session TEXT,
            sender_name TEXT,
            kind TEXT DEFAULT 'info',
            body TEXT DEFAULT '',
            to_session TEXT DEFAULT '',
            attachments_json TEXT DEFAULT '[]'
        );
        CREATE TABLE pending_external_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope_id TEXT,
            epoch_num INTEGER DEFAULT 0,
            tool_name TEXT DEFAULT 'bash',
            args_json TEXT DEFAULT '{}',
            args_sha256 TEXT DEFAULT '',
            status TEXT DEFAULT 'pending',
            actor_session TEXT DEFAULT 'worker-1',
            reason TEXT DEFAULT '',
            created_ts REAL DEFAULT 1.0,
            resolved_ts REAL
        );
        CREATE TABLE audit_chain (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            scope_id TEXT,
            epoch_num INTEGER,
            actor_session TEXT,
            role TEXT,
            event_type TEXT,
            tool_name TEXT,
            args_sha256 TEXT,
            decision TEXT,
            reason TEXT,
            cost_usd REAL,
            prev_hash TEXT,
            entry_hash TEXT,
            ts REAL
        );
        CREATE TABLE runtime_kv (
            scope_id TEXT,
            key TEXT,
            value_json TEXT,
            updated_ts REAL,
            PRIMARY KEY (scope_id, key)
        );
        CREATE TABLE audit_anchor (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            generation INTEGER DEFAULT 1,
            chain_count INTEGER DEFAULT 0,
            head_seq INTEGER DEFAULT 0,
            head_hash TEXT DEFAULT '',
            updated_ts REAL DEFAULT 0.0
        );
        """
    )
    conn.commit()
    return conn


def test_signal_board_event_publishes_board_mutated(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    fake_hub = SimpleNamespace(publish=lambda ev, **kw: events.append(ev))
    monkeypatch.setattr(_rstate, "_event_hub", SimpleNamespace(EVENT_HUB=fake_hub))
    monkeypatch.setattr(_rstate, "_BOARD_EVENT_PUB_LAST_MONO", 0.0)
    _rstate.signal_board_event()
    assert "board.mutated" in events

    # Dashboard fallback publishes when loop_driver is unavailable.
    events.clear()
    monkeypatch.setattr(_auth, "_loop_driver", lambda: None)
    monkeypatch.setattr(_auth, "_event_hub", lambda board=None: (fake_hub, None))
    _auth._signal_board_event(None, root_swarm_id="sw-1", scope_id="sw-1")
    assert "board.mutated" in events


def test_plugin_config_post_auth_and_atomic_updates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_auth, "_enforce_post_origin", lambda req, resp: None)
    monkeypatch.setattr(_auth, "_rate_limited", lambda *a, **kw: None)
    monkeypatch.setattr(_auth, "_resolve_viewer_db", lambda aliases, swarm_ref="": (None, "", True))
    monkeypatch.setattr(_auth, "_signal_board_event", lambda *a, **kw: None)
    monkeypatch.setattr(_auth, "_audit", lambda entry: None)

    written: dict[str, Any] = {}
    published: list[str] = []
    fake_cfg = SimpleNamespace(
        set_runtime_config_override=lambda k, v: (written.__setitem__(k, v) or {"ok": True}),
        reset_runtime_config_override=lambda k=None: (written.pop(k, None) if k else written.clear() or {"ok": True}),
        get_runtime_config_snapshot=lambda: {"effective": dict(written), "overrides": dict(written)},
    )
    fake_pcfg = SimpleNamespace(
        CONFIG_DEFAULTS={"rsi_mode": "shadow", "interaction_mode": "pyramid"},
        CONFIG_CHOICES={"rsi_mode": ("off", "shadow", "canary_auto"), "interaction_mode": ("pyramid", "room")},
    )
    monkeypatch.setattr(_rw, "_hooks_submodule", lambda name: fake_cfg)
    monkeypatch.setattr(_rw, "_dashboard_policies_config", lambda: fake_pcfg)
    monkeypatch.setattr(_auth, "_event_hub", lambda board=None: (SimpleNamespace(publish=lambda ev, **kw: published.append(ev)), None))

    # 1. Subagent worker with swarm="" must be refused 403!
    resp_w = _FakeResp()
    req_w = _FakeReq({"op": "set", "key": "rsi_mode", "value": "off", "viewer": "20261221_101010_abcdef"})
    monkeypatch.setattr(_auth, "_resolve_mutation_viewer_or_error", lambda *a, **kw: ("20261221_101010_abcdef", ["20261221_101010_abcdef"], None))
    out_w = asyncio.run(_rw.plugin_config_post(req_w, response=resp_w))
    assert out_w["ok"] is False and out_w["error_code"] == "forbidden" and resp_w.status_code == 403
    assert written == {}

    # 2. Local Desktop owner with partial-invalid updates MUST write ZERO keys!
    monkeypatch.setattr(_auth, "_resolve_mutation_viewer_or_error", lambda *a, **kw: ("local-owner", ["local-owner"], None))
    resp_bad = _FakeResp()
    req_bad = _FakeReq({"op": "set", "updates": {"rsi_mode": "off", "interaction_mode": "bogus"}, "viewer": "local-owner"})
    out_bad = asyncio.run(_rw.plugin_config_post(req_bad, response=resp_bad))
    assert out_bad["ok"] is False and out_bad["error_code"] == "invalid_request" and resp_bad.status_code == 400
    assert written == {}

    # 3. Valid atomic multi-key update succeeds and emits settings.changed event!
    resp_ok = _FakeResp()
    req_ok = _FakeReq({"op": "set", "updates": {"rsi_mode": "shadow", "interaction_mode": "room"}, "viewer": "local-owner"})
    out_ok = asyncio.run(_rw.plugin_config_post(req_ok, response=resp_ok))
    assert out_ok["ok"] is True
    assert written == {"rsi_mode": "shadow", "interaction_mode": "room"}
    assert "plugin.hermes-swarm.settings.changed" in published


def test_attachment_serves_confined_workspace_and_proof_files_by_sha256(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "swarm_bus.db"
    proj_dir = tmp_path / "project"
    scratch_dir = tmp_path / "scratch"
    proj_dir.mkdir()
    scratch_dir.mkdir()

    ok_file = proj_dir / "summary.txt"
    ok_file.write_text("deliverable ok", encoding="utf-8")
    ok_sha = hashlib.sha256(b"deliverable ok").hexdigest()

    proof_file = scratch_dir / "verify.log"
    proof_file.write_text("27/27 passed", encoding="utf-8")
    proof_sha = hashlib.sha256(b"27/27 passed").hexdigest()

    secret_file = proj_dir / ".env"
    secret_file.write_text("API_KEY=secret123", encoding="utf-8")
    secret_sha = hashlib.sha256(b"API_KEY=secret123").hexdigest()

    conn = _make_db(db_path)
    conn.execute(
        "INSERT INTO scopes (scope_id, root_swarm_id, scope_path, owner_session, loop_spec_json) VALUES (?, ?, ?, ?, ?)",
        ("sw-1", "sw-1", str(proj_dir), "local-owner", json.dumps({"scratch_dir": str(scratch_dir)})),
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(_auth, "_resolve_viewer_or_error", lambda *a, **kw: ("local-owner", ["local-owner"], None))
    monkeypatch.setattr(_auth, "_rate_limited", lambda *a, **kw: None)
    monkeypatch.setattr(_auth, "_resolve_viewer_db", lambda aliases, swarm_ref="": (db_path, "local-owner", True))

    r_ok = _att.attachment(sha256=ok_sha, viewer="local-owner", response=_FakeResp())
    assert r_ok["ok"] is True and r_ok["text"] == "deliverable ok"

    r_proof = _att.attachment(sha256=proof_sha, viewer="local-owner", response=_FakeResp())
    assert r_proof["ok"] is True and r_proof["text"] == "27/27 passed"

    resp_sec = _FakeResp()
    r_sec = _att.attachment(sha256=secret_sha, viewer="local-owner", response=resp_sec)
    assert r_sec["ok"] is False and r_sec["error_code"] == "not_found" and resp_sec.status_code == 404


def test_outbox_dry_run_honesty_and_audit_role_fallback(tmp_path: Path) -> None:
    db_path = tmp_path / "swarm_bus.db"
    conn = _make_db(db_path)
    conn.execute("INSERT INTO scopes (scope_id, root_swarm_id, owner_session) VALUES ('sw-1', 'sw-1', 'local-owner')")
    conn.execute(
        "INSERT INTO pending_external_actions (scope_id, tool_name, actor_session, status) VALUES ('sw-1', 'bash', 'worker-1', 'pending')"
    )
    aid = int(conn.execute("SELECT id FROM pending_external_actions LIMIT 1").fetchone()["id"])
    conn.commit()

    # 1. audit_append fills non-empty fallback role
    _gov.audit_append(conn, "sw-1", actor_session="worker-1", role="", event_type="gate_block", decision="deny")
    role_val = conn.execute("SELECT role FROM audit_chain LIMIT 1").fetchone()["role"]
    assert role_val == "agent"

    # 2. outbox_batch_approve with executor=None MUST report dry_run (never executed / consumed!)
    res = _gov.outbox_batch_approve(conn, "sw-1", None, actor_session="local-owner", execute=True, executor=None)
    assert res["ok"] is True
    assert res["dry_run"] is True
    assert res["execution_mode"] == "dry_run"
    assert res["executed_count"] == 0
    assert res["approved"][0]["status"] == "approved_dry_run"
    db_st = conn.execute("SELECT status FROM pending_external_actions WHERE id=?", (aid,)).fetchone()["status"]
    assert db_st == "approved"
    conn.close()


def test_inline_edit_refuses_raw_diff_overwrite(tmp_path: Path) -> None:
    db_path = tmp_path / "swarm_bus.db"
    proj = tmp_path / "proj"
    proj.mkdir()
    src = proj / "app.py"
    src.write_text("print('real code')\n", encoding="utf-8")

    conn = _make_db(db_path)
    conn.execute(
        "INSERT INTO scopes (scope_id, root_swarm_id, scope_path, owner_session, loop_spec_json) VALUES ('sw-1', 'sw-1', ?, 'local-owner', ?)",
        (str(proj), json.dumps({"project_root": str(proj)})),
    )
    conn.execute("INSERT INTO artifacts (scope_id, name, type, body) VALUES ('sw-1', 'app.py', 'diff', 'diff --git a/app.py b/app.py')")
    conn.commit()

    resp = _FakeResp()
    out = _rw._handle_inline_edit_payload(
        conn,
        None,
        "sw-1",
        "sw-1",
        "local-owner",
        "local-owner",
        {"path": "app.py", "content": "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n"},
        response=resp,
    )
    conn.close()
    assert out["ok"] is False and out["error_code"] == "invalid_request" and resp.status_code == 400
    assert src.read_text(encoding="utf-8") == "print('real code')\n"


def test_pause_persists_paused_and_approve_all_wakes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "swarm_bus.db"
    conn = _make_db(db_path)
    conn.execute("INSERT INTO scopes (scope_id, root_swarm_id, owner_session) VALUES ('sw-1', 'sw-1', 'local-owner')")
    conn.execute("INSERT INTO roster (scope_id, child_session, role_name, role_profile, state) VALUES ('sw-1', 'w-1', 'coder', 'coder', 'active')")
    conn.commit()
    conn.close()

    woken: list[str] = []
    posts: list[str] = []
    fake_bus = SimpleNamespace(post_msg=lambda c, sc, s, n, k, b, **kw: (posts.append(b) or 1))
    fake_ld = SimpleNamespace(wake_teammate=lambda *a, **kw: (woken.append(a[2]) or {"woke": True, "state": "active"}), signal_board_event=lambda: None)
    monkeypatch.setattr(_auth, "_resolve_mutation_viewer_or_error", lambda *a, **kw: ("local-owner", ["local-owner"], None))
    monkeypatch.setattr(_auth, "_rate_limited", lambda *a, **kw: None)
    monkeypatch.setattr(_auth, "_resolve_viewer_db", lambda aliases, swarm_ref="": (db_path, "local-owner", True))
    monkeypatch.setattr(_auth, "_board_state", lambda: SimpleNamespace(resolve_room=lambda *a, **kw: "sw-1"))
    monkeypatch.setattr(_auth, "_bus_module", lambda: fake_bus)
    monkeypatch.setattr(_auth, "_loop_driver", lambda: fake_ld)
    monkeypatch.setattr(_auth, "_audit", lambda entry: None)

    out_p = _rw._write_say({"action": "pause", "to": "coder", "scope_id": "sw-1"}, response=_FakeResp())
    assert out_p["ok"] is True and out_p["member_state"] == "paused"
    c = sqlite3.connect(str(db_path))
    assert c.execute("SELECT state FROM roster WHERE child_session='w-1'").fetchone()[0] == "paused"
    c.close()

    out_a = _rw._write_say({"action": "approve_all", "scope_id": "sw-1", "body": "Ship it"}, response=_FakeResp())
    assert out_a["ok"] is True, out_a
    assert out_a["woke"] is True, out_a
    assert "local-owner" in woken


def test_flamegraph_splits_tokens_without_double_count_and_includes_child_spans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "swarm_bus.db"
    conn = _make_db(db_path)
    conn.execute("INSERT INTO scopes (scope_id, root_swarm_id, scope_path, owner_session, created_ts) VALUES ('sw-1', 'sw-1', '', 'local-owner', 10.0)")
    conn.execute("INSERT INTO scopes (scope_id, root_swarm_id, parent_scope_id, owner_session, created_ts) VALUES ('ch-1', 'sw-1', 'sw-1', 'local-owner', 11.0)")
    conn.execute("INSERT INTO roster (scope_id, child_session, role_name, role_profile) VALUES ('sw-1', 'w-1', 'coder', 'coder')")
    conn.execute("INSERT INTO steps (scope_id, name, status, child_session, started_ts, ended_ts) VALUES ('sw-1', 'step-a', 'done', 'w-1', 10.0, 12.0)")
    conn.execute("INSERT INTO steps (scope_id, name, status, child_session, started_ts, ended_ts) VALUES ('sw-1', 'step-b', 'done', 'w-1', 12.0, 18.0)")
    conn.execute("INSERT INTO events (ts, scope_id, event_type, actor, payload_json) VALUES (13.0, 'ch-1', 'span.tool_execution', 'w-1', ?)", (json.dumps({"duration_ms": 250, "tool_name": "pytest"}),))
    conn.commit()

    fake_board = SimpleNamespace(
        collect_room_telemetry=lambda *a, **kw: {
            "by_canonical": {"w-1": {"proc": 1000, "pure": 200, "cached": 700, "out": 100, "cost_usd": 0.4}},
            "by_raw_session": {},
            "tip_to_canonical": {},
        },
        parse_dep_step_ids=lambda raw: [],
        _event_hub_module=lambda: None,
    )
    monkeypatch.setattr(_auth, "_open_ro_board_room", lambda *a, **kw: ({"conn": conn, "board": fake_board, "root_id": "sw-1", "target_scope": "sw-1", "sc_row": ("sw-1", 10.0)}, None))
    monkeypatch.setattr(_rr, "_state_db_path", lambda: tmp_path / "missing_state.db")

    out = _rr.flamegraph_endpoint(viewer="local-owner", response=_FakeResp())
    assert out["ok"] is True
    step_spans = [s for s in out["spans"] if s["span_id"].startswith("step:")]
    assert len(step_spans) == 2
    assert sum(s["tokens"] for s in step_spans) == out["total_tokens"] == 1000
    assert all("duration_ms" in s for s in step_spans)
    child_spans = [s for s in out["spans"] if s["span_id"].startswith("span:")]
    assert len(child_spans) == 1 and child_spans[0]["title"] == "pytest"


def test_live_stream_sidecar_keeps_telemetry_and_ws_events_registered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _ls.LiveMemberStreamStore()
    written: list[Any] = []
    monkeypatch.setattr(_ls._sidecar, "write_live_state_sidecar", lambda bdir, payload, force=False: (written.append(payload) or True))
    monkeypatch.setattr(_ls, "_collect_inproc_activity_and_telemetry", lambda rid: (7, {}, {"sessions": {"w-1": {"tool_calls": 5}}, "scopes": {}}))

    ok = store.mirror_sidecar(bus_dir=tmp_path, root_swarm_id="sw-1")
    assert ok is True
    assert written and isinstance(written[0], dict)
    assert written[0]["telemetry"]["sessions"]["w-1"]["tool_calls"] == 5

    assert "tool.generating" in _wt._LANE_STREAM_EVENTS
    # room_settings helper remains callable for pyramid/room mode queries
    assert callable(getattr(_rw, "room_settings", None))
    # _hub/live_stream.py hard cap <= 1100 physical lines
    assert len(Path("_hub/live_stream.py").read_text(encoding="utf-8").splitlines()) <= 1100
