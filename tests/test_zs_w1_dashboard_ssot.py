"""Tests for Zero-Slop Wave 1 Lane W1-E (dashboard attachments, step_control, budget/pause SSOT, audit redaction)."""

from __future__ import annotations

import json
import sqlite3
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from _board import steps_overview as _so
from dashboard import attachments as _att
from dashboard import auth as _auth
from dashboard import routes_write as _rw


class _FakeResp:
    def __init__(self) -> None:
        self.status_code = 200
        self.headers: dict[str, str] = {}


def _make_bus_db(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE scopes (
            scope_id TEXT PRIMARY KEY,
            root_swarm_id TEXT,
            parent_scope_id TEXT,
            depth INTEGER DEFAULT 0,
            owner_session TEXT,
            state TEXT DEFAULT 'open',
            scope_path TEXT DEFAULT '',
            budget_json TEXT DEFAULT '{}',
            loop_spec_json TEXT DEFAULT '{}',
            watchdog_state_json TEXT DEFAULT '{}',
            created_ts REAL DEFAULT 1.0,
            closed_ts REAL
        );
        CREATE TABLE roster (
            scope_id TEXT,
            child_session TEXT,
            role_name TEXT,
            role_profile TEXT,
            state TEXT DEFAULT 'active',
            worktree_path TEXT DEFAULT ''
        );
        CREATE TABLE steps (
            step_id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope_id TEXT,
            name TEXT DEFAULT 'step',
            role_profile TEXT DEFAULT 'coder',
            status TEXT DEFAULT 'pending',
            attempt INTEGER DEFAULT 0,
            max_attempts INTEGER DEFAULT 2,
            ended_ts REAL,
            escalation_json TEXT,
            work_packet_json TEXT
        );
        CREATE TABLE artifacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope_id TEXT,
            step_id INTEGER,
            attempt INTEGER DEFAULT 1,
            name TEXT,
            type TEXT,
            uri TEXT,
            sha256 TEXT,
            body TEXT,
            meta_json TEXT DEFAULT '{}',
            git_tree_sha TEXT DEFAULT '',
            producer_session TEXT DEFAULT '',
            created_ts REAL DEFAULT 1.0
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope_id TEXT,
            kind TEXT DEFAULT 'info',
            body TEXT DEFAULT '',
            meta_json TEXT DEFAULT '{}'
        );
        """
    )
    conn.execute(
        "INSERT INTO scopes (scope_id, root_swarm_id, owner_session, state, scope_path, budget_json) "
        "VALUES ('sc-1', 'sc-1', 'sess-owner', 'open', ?, ?)",
        (str(path.parent), json.dumps({"limits": {"max_tokens": 1000}, "usage": {"tokens": 100}})),
    )
    conn.commit()
    return conn


def test_sg03_artifact_and_attachment_rate_limit_and_invalid_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "swarm_bus.db"
    conn = _make_bus_db(db_path)
    conn.close()

    monkeypatch.setattr(_auth, "_resolve_viewer_or_error", lambda req, v, ss, resp: ("sess-owner", ["sess-owner"], None))
    monkeypatch.setattr(_auth, "_resolve_viewer_db", lambda aliases, swarm_ref="": (db_path, "sess-owner", True))
    monkeypatch.setattr(_auth, "_rate_seen_backup", None, raising=False)
    monkeypatch.setattr(_auth, "_RATE_SEEN", {})

    resp = _FakeResp()
    bad_art = _att.artifact(id="not-an-int", response=resp)
    assert bad_art["ok"] is False
    assert bad_art["error_code"] == "invalid_request"
    assert resp.status_code == 400

    resp_bool = _FakeResp()
    bad_bool = _att.artifact(id=True, response=resp_bool)
    assert bad_bool["ok"] is False
    assert bad_bool["error_code"] == "invalid_request"
    assert resp_bool.status_code == 400

    resp_att = _FakeResp()
    bad_att = _att.attachment(artifact_id="abc", response=resp_att)
    assert bad_att["ok"] is False
    assert bad_att["error_code"] == "invalid_request"
    assert resp_att.status_code == 400

    monkeypatch.setattr(_auth, "READ_PER_MINUTE", 1)
    r1 = _FakeResp()
    _att.artifact(id=99999, response=r1)
    r2 = _FakeResp()
    limited = _att.artifact(id=99999, response=r2)
    assert limited["ok"] is False
    assert limited["error_code"] == "rate_limited"
    assert r2.status_code == 429

    # Independent bucket for /attachment
    monkeypatch.setattr(_auth, "_RATE_SEEN", {})
    ra1 = _FakeResp()
    _att.attachment(artifact_id=99999, response=ra1)
    ra2 = _FakeResp()
    limited_att = _att.attachment(artifact_id=99999, response=ra2)
    assert limited_att["ok"] is False
    assert limited_att["error_code"] == "rate_limited"
    assert ra2.status_code == 429


def test_sg03_tombstone_never_echoes_claimed_mime(tmp_path: Path) -> None:
    db_path = tmp_path / "swarm_bus.db"
    conn = _make_bus_db(db_path)
    conn.execute(
        "INSERT INTO artifacts (scope_id, name, type, uri, sha256, body, meta_json) "
        "VALUES ('sc-1', 'evil.html', 'report', '', '', '', ?)",
        (json.dumps({"mime": "text/html", "summary": "missing blob"}),),
    )
    conn.commit()
    art_id = int(conn.execute("SELECT id FROM artifacts LIMIT 1").fetchone()["id"])
    resp = _FakeResp()
    out = _att._artifact_by_id_for_conn(
        conn,
        None,
        root_id="sc-1",
        art_id=art_id,
        db_file=db_path,
        owner_session="sess-owner",
        is_legacy=True,
        response=resp,
    )
    conn.close()
    assert out["ok"] is True
    assert out["tombstone"] is True
    assert out["mime"] == "text/plain"


def test_sg03_say_attachments_block_sensitive_files(tmp_path: Path) -> None:
    db_path = tmp_path / "swarm_bus.db"
    conn = _make_bus_db(db_path)
    for fname in (".env", "priv.pem", "server.key", "id_rsa", "config.yaml", "audit.log", "auth.json", "notes.txt"):
        (tmp_path / fname).write_text("sample", encoding="utf-8")

    stored_paths: list[str] = []

    def _fake_store(rp: Path, root_id: str, **kwargs: object) -> dict[str, object]:
        stored_paths.append(rp.name)
        return {"name": rp.name, "kind": "file", "sha256": "a" * 64}

    bus_mod = SimpleNamespace(blob_store_file=_fake_store)
    res = _att._resolve_say_attachments(
        conn,
        bus_mod,
        root_id="sc-1",
        scope_id="sc-1",
        raw_attachments=[{"path": str(tmp_path / n)} for n in (".env", "priv.pem", "server.key", "id_rsa", "config.yaml", "audit.log", "auth.json", "notes.txt")]
        + [{"artifact_id": "not-an-int"}],
        db_file=db_path,
        owner_session="sess-owner",
        is_legacy=True,
    )
    conn.close()
    assert stored_paths == ["notes.txt"]
    assert [r["name"] for r in res] == ["notes.txt"]


def test_sg04_audit_redacts_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_auth, "_data_dir", lambda: tmp_path)
    fake_key = "sk" + "-" + "1234567890abcdefghijklmnop"
    _auth._audit(
        {
            "action": "say",
            "token": f"Bearer {fake_key}",
            "nested": ["api_key=supersecretvalue999999"],
        }
    )
    log_path = tmp_path / _auth.AUDIT_FILENAME
    raw = log_path.read_text(encoding="utf-8")
    assert fake_key not in raw
    assert "supersecretvalue999999" not in raw
    parsed = json.loads(raw.strip())
    assert parsed["action"] == "say"


def test_ac01_step_control_canonical_ops_and_delegation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import bus as _real_bus
    db_path = tmp_path / "swarm_bus.db"
    conn = _real_bus.connect(db_path)
    conn.execute(
        "INSERT INTO scopes (scope_id, root_swarm_id, owner_session, state, scope_path, budget_json, created_ts) "
        "VALUES ('sc-1', 'sc-1', 'sess-owner', 'open', ?, ?, 1.0)",
        (str(tmp_path), json.dumps({"limits": {"max_tokens": 1000}, "usage": {"tokens": 100}})),
    )
    conn.execute("INSERT INTO steps (scope_id, name, status, attempt, escalation_json) VALUES ('sc-1', 's1', 'failed', 3, '{\"k\":1}')")
    step_id = int(conn.execute("SELECT step_id FROM steps LIMIT 1").fetchone()["step_id"])
    conn.commit()
    conn.close()

    monkeypatch.setattr(_auth, "_resolve_mutation_viewer_or_error", lambda *a, **kw: ("sess-owner", ["sess-owner"], None))
    monkeypatch.setattr(_auth, "_rate_limited", lambda *a, **kw: None)
    monkeypatch.setattr(_auth, "_resolve_viewer_db", lambda aliases, swarm_ref="": (db_path, "sess-owner", True))
    monkeypatch.setattr(_auth, "_signal_board_event", lambda: None)
    monkeypatch.setattr(_auth, "_audit", lambda entry: None)
    monkeypatch.setattr(_auth, "_board_state", lambda: SimpleNamespace(resolve_room=lambda *a, **kw: "sc-1"))
    monkeypatch.setattr(_auth, "_bus_module", lambda: _real_bus)

    def _run_op(op: str) -> tuple[dict[str, object], sqlite3.Row]:
        resp = _FakeResp()
        out = _rw._write_say({"action": "step_control", "scope_id": "sc-1", "step_id": step_id, "op": op}, response=resp)
        c = sqlite3.connect(str(db_path))
        c.row_factory = sqlite3.Row
        row = c.execute("SELECT status, attempt, escalation_json FROM steps WHERE step_id=?", (step_id,)).fetchone()
        c.close()
        return out, row

    out, row = _run_op("pause")
    assert out["ok"] is True, out
    assert out["status"] == "paused" and row["status"] == "paused"

    out, row = _run_op("cancel")
    assert out["ok"] is True and out["status"] == "cancelled" and row["status"] == "cancelled"

    out, row = _run_op("reset_attempts")
    assert out["ok"] is True and row["attempt"] == 0

    out, row = _run_op("retry")
    assert out["ok"] is True and out["status"] == "pending" and row["attempt"] == 1 and not row["escalation_json"]

    out, row = _run_op("reset")
    assert out["ok"] is True and out["status"] == "pending" and row["attempt"] == 0 and not row["escalation_json"]

    out, row = _run_op("unblock")
    assert out["ok"] is True and out["status"] == "pending" and not row["escalation_json"]

    out, row = _run_op("skip")
    assert out["ok"] is True and out["status"] == "skipped" and row["status"] == "skipped"

    out, row = _run_op("resume")
    assert out["ok"] is True and out["status"] == "pending" and row["status"] == "pending"

    # When bus_mod exposes step_control (Lock 1), dashboard MUST delegate to it.
    calls: list[tuple[object, ...]] = []

    def _mock_bus_step_control(c: object, sc: str, sid: int, op: str, **kw: object) -> dict[str, object]:
        calls.append((sc, sid, op, kw.get("actor")))
        return {"ok": True, "scope_id": sc, "step_id": sid, "op": op, "status": "paused"}

    monkeypatch.setattr(_auth, "_bus_module", lambda: SimpleNamespace(step_control=_mock_bus_step_control))
    out_del = _rw._write_say({"action": "step_control", "scope_id": "sc-1", "step_id": step_id, "op": "pause"}, response=_FakeResp())
    assert out_del["ok"] is True
    assert calls and calls[0][:3] == ("sc-1", step_id, "pause")

    # Cross-swarm isolation: step in another root swarm must return not_found and stay untouched.
    c = sqlite3.connect(str(db_path))
    c.execute(
        "INSERT INTO scopes (scope_id, root_swarm_id, owner_session, state, scope_path, created_ts) "
        "VALUES ('sc-other', 'sc-other', 'sess-other', 'open', '', 1.0)",
    )
    c.execute("INSERT INTO steps (scope_id, name, status) VALUES ('sc-other', 'foreign', 'failed')")
    foreign_id = int(c.execute("SELECT step_id FROM steps WHERE scope_id='sc-other' LIMIT 1").fetchone()[0])
    c.commit()
    c.close()
    import bus as _real_bus
    monkeypatch.setattr(_auth, "_bus_module", lambda: _real_bus)
    resp_f = _FakeResp()
    out_f = _rw._write_say({"action": "step_control", "scope_id": "sc-1", "step_id": foreign_id, "op": "cancel"}, response=resp_f)
    assert out_f["ok"] is False and out_f["error_code"] == "not_found" and resp_f.status_code == 404
    c = sqlite3.connect(str(db_path))
    assert c.execute("SELECT status FROM steps WHERE step_id=?", (foreign_id,)).fetchone()[0] == "failed"
    c.close()


def test_sb10_clear_scope_budget_freeze_ram_clears_both_stores(monkeypatch: pytest.MonkeyPatch) -> None:
    db_calls: list[str] = []
    tb_calls: list[tuple[str, str]] = []
    buf: dict[str, dict[str, object]] = {"sc-9": {"frozen": True, "freeze_reason": "limit"}}

    fake_db = types.SimpleNamespace(clear_scope_budget_freeze_ram=lambda sid: db_calls.append(sid))
    fake_tb = types.SimpleNamespace(
        _set_scope_budget_frozen=lambda sid, reason: tb_calls.append((sid, reason)),
        _SCOPE_USAGE_BUFFER=buf,
    )
    monkeypatch.setattr(_rw, "_hooks_submodule", lambda name: fake_db if name == "db_conn" else fake_tb)
    _rw._clear_scope_budget_freeze_ram("sc-9")

    assert db_calls == ["sc-9"]
    assert tb_calls == [("sc-9", "")]
    assert buf["sc-9"]["frozen"] is False
    assert buf["sc-9"]["freeze_reason"] == ""


def test_sb02_sb05_sb06_steps_overview_ssot_invariants(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. freeze_reason masked when not frozen; reserve_locked status preserved; cost_status strict.
    summary = _so._build_budget_summary(
        {
            "scope_id": "sc-1",
            "budget_json": json.dumps(
                {
                    "limits": {"max_tokens": 1000},
                    "usage": {"tokens": 860, "cost_status": "reported"},
                    "status": "reserve_locked",
                    "reserve_locked": True,
                    "freeze_reason": "stale reason",
                }
            ),
        },
        cost_usd=0.0,
    )
    assert summary["frozen"] is False
    assert summary["freeze_reason"] == ""
    assert summary["status"] == "reserve_locked"
    assert summary["cost_status"] == "unknown"

    # 2. _scope_budget_summary_from_conn forwards live token_summary.
    db_path = tmp_path / "swarm_bus.db"
    conn = _make_bus_db(db_path)
    monkeypatch.setattr(_auth, "_bus_module", lambda: SimpleNamespace())
    b_live = _rw._scope_budget_summary_from_conn(
        conn,
        "sc-1",
        token_summary={"input_tokens": 400, "output_tokens": 100, "cache_read_tokens": 200, "cache_write_tokens": 50},
    )
    conn.close()
    assert b_live["usage"]["tokens"] == 750
    assert b_live["pct_used"] == 75.0

    # 3. Raw note mentioning 'workspace_missing' must NOT trigger workspace_missing pause.
    ps_clean = _so._compute_pause_summary(
        None,
        "sc-1",
        active_row={"scope_id": "sc-1", "watchdog_state_json": json.dumps({"note": "workspace_missing resolved"})},
        root_scope={},
        steps=[],
        budget_summary={"budget_frozen": False},
        waiting_reason=None,
        closed=False,
        cancelled=False,
    )
    assert ps_clean["kind"] == "none"

    ps_ws = _so._compute_pause_summary(
        None,
        "sc-1",
        active_row={
            "scope_id": "sc-1",
            "watchdog_state_json": json.dumps({"pause_state": {"reason_code": "workspace_missing", "state": "paused"}}),
        },
        root_scope={},
        steps=[],
        budget_summary={"budget_frozen": False},
        waiting_reason=None,
        closed=False,
        cancelled=False,
    )
    assert ps_ws["kind"] == "workspace_missing"

    # 4. _is_transient_interrupt_reason delegates to bus SSOT when present.
    seen: list[object] = []
    monkeypatch.setattr(
        _so,
        "load_bus",
        lambda: SimpleNamespace(is_transient_interrupt_reason=lambda r: (seen.append(r) or r == "custom_transient")),
    )
    assert _so._is_transient_interrupt_reason("custom_transient") is True
    assert seen == ["custom_transient"]
