"""v25.2 Wave 2.2: dual-database lifecycle sync (close capsule, two-tier retention, tombstone, fsck).

Covered contracts:

* ``SCHEMA_VERSION`` 8 -> 9 is additive and idempotent: ``member_snapshots`` and
  ``scopes.close_capsule_json`` appear on an existing store, no row is lost, ``user_version`` is 9.
* closing (or cancelling) a swarm freezes final per-member telemetry (input/cached/output/reasoning
  tokens, cost, model, turns) and a compact turn/deliverable digest into the swarm database, and the
  capsule feeds the cross-session catalog cost/token columns.
* ``/telemetry`` and ``/transcript`` fall back to those snapshots when the host ``state.db`` pruned
  the member's rows, and still answer when the host store is gone entirely.
* two-tier retention: tier 1 (24 h) removes scratch and already-merged worktree directories; tier 2
  (``retention_days``) prunes unreferenced blobs and VACUUMs but never removes a swarm database while
  an owner/tip session still exists — and purges it completely (privacy tombstone) once every one of
  those sessions is deleted.
* ``storage_fsck`` reports missing CAS blobs as metadata tombstones, ``repair`` stamps them, and
  ``/artifact`` answers a tombstone instead of a 500; open worktrees re-materialize from their branch.

All fixtures are throwaway homes plus temp repos; no LLM calls, no network.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
store_schema = load("store_schema")
plugin_api = load("dashboard.plugin_api")

DAY = 86_400.0


# ── fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    local = tmp_path / "localappdata"
    home.mkdir(parents=True, exist_ok=True)
    local.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    db = bus.db_path()
    conn = bus.connect(db)
    yield SimpleNamespace(
        tmp=tmp_path,
        home=home,
        conn=conn,
        db=db,
        bus_root=Path(db).parent,
        state_db=home / "state.db",
    )
    with contextlib.suppress(Exception):
        bus.close_lineage_writer()
    bus.set_retention_days(None)
    bus.close_pooled(db)


def _make_state_db(
    path: Path,
    sessions: dict[str, dict] | None = None,
    messages: dict[str, list[tuple[str, str]]] | None = None,
) -> None:
    """Minimal host store: ``sessions`` (with token/cost columns) + ``messages``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, model TEXT, tool_call_count INTEGER DEFAULT 0,"
        " estimated_cost_usd REAL DEFAULT 0.0, input_tokens INTEGER DEFAULT 0, cache_read_tokens INTEGER DEFAULT 0,"
        " cache_write_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0, reasoning_tokens INTEGER DEFAULT 0)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT,"
        " content TEXT, tool_name TEXT, timestamp REAL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS session_model_usage (session_id TEXT, model TEXT, input_tokens INTEGER,"
        " cache_read_tokens INTEGER, cache_write_tokens INTEGER, output_tokens INTEGER, reasoning_tokens INTEGER,"
        " api_call_count INTEGER, estimated_cost_usd REAL, first_seen REAL, last_seen REAL)"
    )
    for sid, info in (sessions or {}).items():
        conn.execute(
            "INSERT OR REPLACE INTO sessions(id, model, tool_call_count, estimated_cost_usd, input_tokens,"
            " cache_read_tokens, cache_write_tokens, output_tokens, reasoning_tokens)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (
                sid,
                info.get("model", "gpt-5"),
                int(info.get("tool_calls", 0)),
                float(info.get("cost_usd", 0.0)),
                int(info.get("input_tokens", 0)),
                int(info.get("cached_tokens", 0)),
                int(info.get("cache_write_tokens", 0)),
                int(info.get("output_tokens", 0)),
                int(info.get("reasoning_tokens", 0)),
            ),
        )
    for sid, turns in (messages or {}).items():
        for idx, (role, text) in enumerate(turns, start=1):
            conn.execute(
                "INSERT INTO messages(session_id, role, content, tool_name, timestamp) VALUES(?,?,?,?,?)",
                (sid, role, text, "", float(idx)),
            )
    conn.commit()
    conn.close()


def _host(session_id: str) -> SimpleNamespace:
    """The gateway's pre-attached request state (host-authenticated session)."""
    return SimpleNamespace(state=SimpleNamespace(session_id=session_id), headers={})


def _open_close(conn: sqlite3.Connection, *, root: str, owner: str, member: str, member_meta: dict | None = None) -> dict:
    bus.scope_open(conn, root_swarm_id=root, owner_session=owner)
    bus.roster_upsert(
        conn,
        root,
        member,
        role_name="coder",
        role_profile="coder",
        parent_session=owner,
        model=str((member_meta or {}).get("model", "")),
    )
    return bus.scope_close(conn, root, summary="shipped the parser fix", closed_by=owner)


# ── schema migration ─────────────────────────────────────────────────────────


def test_v9_migration_is_additive_and_idempotent(env):
    conn = env.conn
    bus.scope_open(conn, root_swarm_id="sw-v8-keep", owner_session="sess_v8")
    bus.post_msg(conn, "sw-v8-keep", "sess_v8", "owner", "info", "pre-migration row")
    closed = bus.scope_close(conn, "sw-v8-keep", summary="old work", closed_by="sess_v8")
    assert closed["ok"] is True

    # Rewind the store to a real v8 shape: no capsule column, no snapshot table.
    raw = sqlite3.connect(str(env.db))
    raw.execute("DROP TABLE member_snapshots")
    raw.execute("ALTER TABLE scopes DROP COLUMN close_capsule_json")
    raw.execute("PRAGMA user_version = 8")
    raw.commit()
    cols = {str(r[1]) for r in raw.execute("PRAGMA table_info(scopes)").fetchall()}
    assert "close_capsule_json" not in cols
    raw.close()
    bus.close_pooled(env.db)

    upgraded = bus.connect(env.db)
    try:
        assert int(upgraded.execute("PRAGMA user_version").fetchone()[0]) == store_schema.SCHEMA_VERSION == 12
        tables = {str(r[0]) for r in upgraded.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "member_snapshots" in tables
        assert set(store_schema.V9_TABLES) <= tables
        cols = {str(r[1]) for r in upgraded.execute("PRAGMA table_info(scopes)").fetchall()}
        assert "close_capsule_json" in cols
        # Nothing was rewritten by the upgrade itself.
        row = upgraded.execute("SELECT summary FROM scopes WHERE scope_id='sw-v8-keep'").fetchone()
        assert row is not None and row[0] == "old work"
        assert upgraded.execute("SELECT COUNT(*) FROM messages WHERE scope_id='sw-v8-keep'").fetchone()[0] == 1

        # Re-running is a no-op with identical results.
        store_schema.ensure_schema(upgraded)
        assert int(upgraded.execute("PRAGMA user_version").fetchone()[0]) == store_schema.SCHEMA_VERSION
        assert upgraded.execute("SELECT COUNT(*) FROM member_snapshots").fetchone()[0] == 0
    finally:
        bus.close_pooled(env.db)


# ── close capsule ────────────────────────────────────────────────────────────


def test_close_capsule_freezes_member_telemetry_and_digest(env):
    _make_state_db(
        env.state_db,
        sessions={"leaf_a": {"model": "gpt-5.1", "tool_calls": 9, "cost_usd": 0.42, "input_tokens": 1000, "cached_tokens": 250, "output_tokens": 300, "reasoning_tokens": 40}},
        messages={"leaf_a": [("user", "build the parser"), ("assistant", "parser implemented and tested")]},
    )
    conn = env.conn
    bus.scope_open(conn, root_swarm_id="sw-cap", owner_session="sess_owner")
    bus.roster_upsert(conn, "sw-cap", "leaf_a", role_name="coder", role_profile="coder", parent_session="sess_owner")
    bus.post_msg(conn, "sw-cap", "leaf_a", "coder", "info", "packet: parser done, tests green")
    blob = bus.blob_store_bytes(b"parser output", "sw-cap", ext=".txt", db_path=env.db)
    bus.artifact_add(
        conn,
        "sw-cap",
        "leaf_a",
        "parser-report",
        type_value="report",
        body="parser report body",
        sha256=blob["sha256"],
        uri=blob["uri"],
        mime_type=blob["mime"],
        byte_size=blob["bytes"],
    )

    closed = bus.scope_close(conn, "sw-cap", summary="parser fixed", closed_by="sess_owner")
    assert closed["ok"] is True and closed["capsule_members"] == 1

    snap = dict(conn.execute("SELECT * FROM member_snapshots WHERE scope_id='sw-cap'").fetchone())
    assert snap["child_session"] == "leaf_a"
    assert snap["model"] == "gpt-5.1"
    assert (snap["input_tokens"], snap["cached_tokens"], snap["output_tokens"], snap["reasoning_tokens"]) == (1000, 250, 300, 40)
    assert snap["tool_calls"] == 9
    assert abs(float(snap["cost_usd"]) - 0.42) < 1e-9
    assert snap["turns"] == 2
    assert snap["source"] == "state_db"
    digest = json.loads(snap["digest_json"])
    assert [t["text"] for t in digest["turns"]] == ["build the parser", "parser implemented and tested"]
    assert any(d["name"].startswith("parser-report") for d in digest["deliverables"])
    assert any(s["status"] == "done" for s in digest["steps"]) or digest["steps"] == []

    capsule = bus.scope_close_capsule(conn, "sw-cap")
    assert capsule["totals"]["total_tokens"] == 1550
    assert abs(capsule["totals"]["cost_usd"] - 0.42) < 1e-9
    assert capsule["totals"]["members"] == 1
    assert capsule["members"][0]["session"] == "leaf_a"
    assert capsule["summary"] == "parser fixed"
    assert len(capsule["summary_digest"]) == 64
    assert capsule["verified"] is True
    assert [s["child_session"] for s in bus.capsule_member_snapshots(conn, "sw-cap")] == ["leaf_a"]

    # The catalog row is refreshed from the capsule (cross-session history keeps the numbers).
    row = bus.catalog_get("sw-cap", base_db_path=env.db)
    assert row is not None
    assert int(row["total_tokens"]) == 1550
    assert abs(float(row["cost_usd"]) - 0.42) < 1e-9


def test_cancel_writes_capsules_for_the_whole_tree(env):
    conn = env.conn
    bus.scope_open(conn, root_swarm_id="sw-cancel", owner_session="sess_owner")
    bus.scope_open(conn, root_swarm_id="sw-cancel", parent_scope_id="sw-cancel", scope_id="sw-cancel:child", owner_session="sess_owner")
    bus.roster_upsert(conn, "sw-cancel:child", "leaf_c", role_name="coder", role_profile="coder", parent_session="sess_owner")
    out = bus.scope_cancel(conn, "sw-cancel", reason="operator stopped it")
    assert out["ok"] is True
    assert out["capsule_scopes"] == 2
    assert out["capsule_members"] == 1
    rows = conn.execute("SELECT scope_id, source FROM member_snapshots ORDER BY scope_id").fetchall()
    assert [r["scope_id"] for r in rows] == ["sw-cancel:child"]
    assert rows[0]["source"] == "roster"  # no host store in this fixture: roster-only facts, never a crash
    for sid in ("sw-cancel", "sw-cancel:child"):
        capsule = bus.scope_close_capsule(conn, sid)
        assert capsule["closed_by"] == "cancelled"
        assert capsule["summary"] == "operator stopped it"


# ── dashboard fallbacks ──────────────────────────────────────────────────────


def _frozen_swarm(env) -> tuple[str, str]:
    _make_state_db(
        env.state_db,
        sessions={"leaf_cap": {"model": "gpt-5", "tool_calls": 4, "cost_usd": 0.25, "input_tokens": 800, "cached_tokens": 100, "output_tokens": 200}},
        messages={"leaf_cap": [("user", "fix the lexer"), ("assistant", "lexer fixed, oracle green")]},
    )
    conn = env.conn
    bus.scope_open(conn, root_swarm_id="sw-frozen", owner_session="sess_owner")
    bus.roster_upsert(conn, "sw-frozen", "leaf_cap", role_name="coder", role_profile="coder", parent_session="sess_owner")
    bus.artifact_add(conn, "sw-frozen", "leaf_cap", "lexer-diff", type_value="delta", body="diff --git a/lexer.py")
    bus.scope_close(conn, "sw-frozen", summary="lexer fixed", closed_by="sess_owner")
    # The host prunes the lane: this is exactly what compaction / "Delete chat" does.
    host = sqlite3.connect(str(env.state_db))
    host.execute("DELETE FROM session_model_usage")
    host.execute("DELETE FROM messages")
    host.execute("DELETE FROM sessions")
    host.commit()
    host.close()
    return "sw-frozen", "leaf_cap"


def test_telemetry_falls_back_to_the_capsule(env):
    root, member = _frozen_swarm(env)
    out = plugin_api.telemetry(viewer="sess_owner", swarm=root, request=_host("sess_owner"))
    assert out["ok"] is True, out
    assert out["capsule_fallback"] == 1
    assert out["capsule_members"] == 1
    body = next(m for m in out["members"] if m["session"] == member)
    assert body["telemetry_source"] == "capsule"
    assert body["telemetry"]["pure"] == 800
    assert body["telemetry"]["cached"] == 100
    assert body["telemetry"]["out"] == 200
    assert abs(float(body["telemetry"]["cost_usd"]) - 0.25) < 1e-9
    assert body["telemetry"]["models"] == ["gpt-5"]
    assert body["telemetry"]["source"] == "capsule"
    assert out["totals"]["pure"] == 800
    assert abs(float(out["totals"]["cost_usd"]) - 0.25) < 1e-9


def test_telemetry_prefers_live_rows_over_the_capsule(env):
    root, member = _frozen_swarm(env)
    # A later host row for the same session must win: the capsule is a fallback, never an overlay.
    host = sqlite3.connect(str(env.state_db))
    host.execute("INSERT INTO sessions(id, model, input_tokens, output_tokens) VALUES('leaf_cap','gpt-6',5,7)")
    host.commit()
    host.close()
    out = plugin_api.telemetry(viewer="sess_owner", swarm=root, request=_host("sess_owner"))
    assert out["ok"] is True
    body = next(m for m in out["members"] if m["session"] == member)
    assert "telemetry_source" not in body
    assert int(body["telemetry"]["pure"]) == 5


def test_telemetry_surfaces_a_snapshot_whose_roster_row_was_reaped(env):
    root, member = _frozen_swarm(env)
    env.conn.execute("DELETE FROM roster WHERE scope_id=?", (root,))
    env.conn.commit()
    out = plugin_api.telemetry(viewer="sess_owner", swarm=root, request=_host("sess_owner"))
    assert out["ok"] is True, out
    body = next(m for m in out["members"] if m["session"] == member)
    assert body["telemetry_source"] == "capsule"
    assert body["state"] == "capsule"
    assert body["telemetry"]["pure"] == 800
    assert abs(float(out["totals"]["cost_usd"]) - 0.25) < 1e-9


def test_transcript_falls_back_to_the_capsule(env):
    root, member = _frozen_swarm(env)
    out = plugin_api.transcript(viewer="sess_owner", member=member, request=_host("sess_owner"))
    assert out["ok"] is True, out
    assert out["capsule_fallback"] is True
    assert out["model"] == "gpt-5"
    assert out["count"] == 2
    rows = [i for i in out["items"] if not i["tool"]]
    assert [i["role"] for i in rows] == ["user", "assistant"]
    assert rows[1]["text"] == "lexer fixed, oracle green"
    assert all(i["source"] == "capsule" for i in out["items"])
    assert [d["name"] for d in out["deliverables"]] == ["lexer-diff"]
    assert out["telemetry"]["input_tokens"] == 800
    assert "pruned" in out["note"]


def test_transcript_still_answers_when_the_host_store_is_gone(env):
    root, member = _frozen_swarm(env)
    env.state_db.unlink()
    out = plugin_api.transcript(viewer="sess_owner", member=member, request=_host("sess_owner"))
    assert out["ok"] is True, out
    assert out["capsule_fallback"] is True
    assert out["count"] == 2


# ── two-tier retention ───────────────────────────────────────────────────────


def _partition(env, owner: str, root: str, *, age_days: float, seed=None) -> tuple[Path, Path]:
    """Create one closed per-owner partition, backdate its close, and release every handle."""
    part_db = bus.db_path_for_owner(owner, env.bus_root / "swarm_bus.db")
    conn = bus.connect(part_db, pooled=False)
    bus.scope_open(conn, root_swarm_id=root, owner_session=owner)
    bus.scope_close(conn, root, summary=f"closed {root}", closed_by=owner)
    closed_ts = time.time() - age_days * DAY
    conn.execute("UPDATE scopes SET closed_ts=?, created_ts=? WHERE scope_id=?", (closed_ts, closed_ts - 60.0, root))
    conn.commit()
    if seed is not None:
        seed(conn, part_db)
        conn.commit()
    conn.close()  # Windows refuses rmtree over an open handle
    bus.close_pooled(part_db)
    return part_db, part_db.parent


def test_retention_keeps_the_partition_while_the_owner_session_lives(env):
    _make_state_db(env.state_db, sessions={"owner_live": {"model": "gpt-5"}}, messages={"owner_live": [("user", "hi")]})
    blobs: list[dict] = []

    def _seed(conn: sqlite3.Connection, part_db: Path) -> None:
        blob = bus.blob_store_bytes(b"referenced evidence", "sw-alive", ext=".txt", db_path=part_db, owner_session="owner_live")
        bus.artifact_add(conn, "sw-alive", "owner_live", "evidence", type_value="evidence", sha256=blob["sha256"], uri=blob["uri"])
        orphan = bus.blob_store_bytes(b"orphan scratch bytes", "sw-alive", ext=".txt", db_path=part_db, owner_session="owner_live")
        blobs.extend((blob, orphan))

    part_db, part_dir = _partition(env, "owner_live", "sw-alive", age_days=20.0, seed=_seed)
    old = time.time() - 20 * DAY
    for desc in blobs:
        os.utime(desc["path"], (old, old))

    bus.set_retention_days(14)
    res = bus.retention_pass(None, bus_root=env.bus_root, force=True)
    assert res["ok"] is True
    assert res["host_store"] == "readable"
    assert res["kept_alive"] == 1
    assert res["partitions_deleted"] == 0
    assert res["blobs_deleted"] == 1  # the unreferenced intermediate blob goes…
    assert Path(blobs[0]["path"]).is_file()  # …the referenced evidence stays…
    assert not Path(blobs[1]["path"]).exists()
    assert part_dir.is_dir() and part_db.is_file()  # …and the database + capsule survive.

    check = bus.connect(part_db, pooled=False)
    try:
        assert bus.scope_close_capsule(check, "sw-alive")["summary"] == "closed sw-alive"
        assert bus.catalog_get("sw-alive", base_db_path=env.bus_root / "swarm_bus.db") is not None
    finally:
        check.close()
        bus.close_pooled(part_db)


def test_privacy_tombstone_purges_once_every_session_is_deleted(env):
    blobs: list[dict] = []

    def _seed(conn: sqlite3.Connection, part_db: Path) -> None:
        blob = bus.blob_store_bytes(b"prompt data", "sw-gone", ext=".txt", db_path=part_db, owner_session="owner_gone")
        bus.artifact_add(conn, "sw-gone", "owner_gone", "evidence", type_value="evidence", sha256=blob["sha256"], uri=blob["uri"])
        blobs.append(blob)

    part_db, part_dir = _partition(env, "owner_gone", "sw-gone", age_days=20.0, seed=_seed)
    # The user deleted the chat: the host store is readable and holds none of the swarm's sessions.
    _make_state_db(env.state_db, sessions={"someone_else": {"model": "gpt-5"}}, messages={"someone_else": [("user", "unrelated")]})
    assert bus.catalog_get("sw-gone", base_db_path=env.bus_root / "swarm_bus.db") is not None

    bus.set_retention_days(14)
    res = bus.retention_pass(None, bus_root=env.bus_root, force=True)
    assert res["tombstoned"] == 1
    assert res["partitions_deleted"] == 1
    assert not part_dir.exists()
    assert not Path(blobs[0]["path"]).exists()
    assert bus.catalog_get("sw-gone", base_db_path=env.bus_root / "swarm_bus.db") is None


def test_partition_is_kept_when_the_host_store_is_absent(env):
    """LIFE2-05: an unresolvable host store is not evidence the parent chat is gone.

    Deleting a partition on age alone destroyed live prompt data whenever ``state.db`` moved
    (isolated profile, relocated ``HERMES_HOME``, machine-migration copy). The partition and its
    capsule stay; only the non-destructive blob prune runs.
    """
    blobs: list[dict] = []

    def _seed(conn: sqlite3.Connection, part_db: Path) -> None:
        orphan = bus.blob_store_bytes(b"orphan scratch bytes", "sw-orphan", ext=".txt", db_path=part_db, owner_session="owner_orphan")
        blobs.append(orphan)

    _part_db, part_dir = _partition(env, "owner_orphan", "sw-orphan", age_days=20.0, seed=_seed)
    old = time.time() - 20 * DAY
    for desc in blobs:
        os.utime(desc["path"], (old, old))
    assert not env.state_db.exists()
    bus.set_retention_days(14)
    res = bus.retention_pass(None, bus_root=env.bus_root, force=True)
    assert res["host_store"] == "absent"
    assert res["partitions_deleted"] == 0
    assert res["kept_no_host_store"] == 1
    assert part_dir.is_dir()
    assert blobs and not Path(blobs[0]["path"]).exists()  # unreferenced blobs are still reclaimed


def test_tier1_prunes_scratch_and_merged_worktrees_at_24h(env):
    def _seed(conn: sqlite3.Connection, part_db: Path) -> None:
        pass

    part_db, part_dir = _partition(env, "owner_t1", "sw-t1", age_days=2.0, seed=_seed)  # closed 2 days ago
    conn = bus.connect(part_db, pooled=False)
    scratch = part_dir / "scratch" / "sw-t1"
    scratch.mkdir(parents=True, exist_ok=True)
    (scratch / "tmp.log").write_text("scratch bytes", encoding="utf-8")
    old = time.time() - 2 * DAY
    os.utime(scratch / "tmp.log", (old, old))
    os.utime(scratch, (old, old))

    merged_dir = env.bus_root / "wt" / "merged0001"
    live_dir = env.bus_root / "wt" / "live0002"
    for d in (merged_dir, live_dir):
        d.mkdir(parents=True, exist_ok=True)
        (d / "file.txt").write_text("x", encoding="utf-8")
        os.utime(d, (old, old))
    bus.worktree_register(conn, "sw-t1", str(merged_dir), branch_name="swarm/sw-t1/merged", status="merged")
    bus.worktree_register(conn, "sw-t1", str(live_dir), branch_name="swarm/sw-t1/live", status="active")
    conn.close()
    bus.close_pooled(part_db)

    # An open neighbour must keep its scratch: tier 1 only touches closed partitions.
    open_db = bus.db_path_for_owner("owner_t1_open", env.bus_root / "swarm_bus.db")
    open_conn = bus.connect(open_db, pooled=False)
    bus.scope_open(open_conn, root_swarm_id="sw-open-t1", owner_session="owner_t1_open")
    open_scratch = open_db.parent / "scratch" / "sw-open-t1"
    open_scratch.mkdir(parents=True, exist_ok=True)
    (open_scratch / "keep.txt").write_text("keep", encoding="utf-8")
    os.utime(open_scratch, (old, old))
    open_conn.close()
    bus.close_pooled(open_db)

    bus.set_retention_days(14)
    res = bus.retention_pass(None, bus_root=env.bus_root, force=True)
    assert res["scratch_pruned"] >= 1
    assert res["worktrees_pruned"] == 1
    assert res["worktrees_kept"] == 1
    assert res["partitions_deleted"] == 0
    assert not scratch.exists()
    assert not merged_dir.exists()
    assert live_dir.is_dir()  # an unmerged checkout is never deleted
    assert open_scratch.is_dir() and (open_scratch / "keep.txt").is_file()
    assert part_dir.is_dir()


def test_pinned_swarm_is_never_tier2_pruned(env):
    part_db, part_dir = _partition(env, "owner_pin", "sw-pin", age_days=20.0)
    _make_state_db(env.state_db, sessions={"stranger": {"model": "gpt-5"}})
    bus.catalog_set_pinned("sw-pin", True, base_db_path=env.bus_root / "swarm_bus.db")
    try:
        bus.set_retention_days(14)
        res = bus.retention_pass(None, bus_root=env.bus_root, force=True)
        assert res["pinned_kept"] == 1
        assert res["partitions_deleted"] == 0
        assert part_dir.is_dir() and part_db.is_file()
    finally:
        bus.catalog_set_pinned("sw-pin", False, base_db_path=env.bus_root / "swarm_bus.db")


# ── self-healing storage ─────────────────────────────────────────────────────


def test_fsck_reports_and_repairs_a_missing_blob(env):
    conn = env.conn
    bus.scope_open(conn, root_swarm_id="sw-fsck", owner_session="sess_owner")
    blob = bus.blob_store_bytes(b"evidence body", "sw-fsck", ext=".txt", db_path=env.db)
    art = bus.artifact_add(
        conn,
        "sw-fsck",
        "sess_owner",
        "evidence-log",
        type_value="evidence",
        body="",
        sha256=blob["sha256"],
        uri=blob["uri"],
        mime_type=blob["mime"],
        byte_size=blob["bytes"],
        meta={"summary": "16 tests green", "verdict": "pass"},
    )
    Path(blob["path"]).unlink()  # an external cleaner removes the CAS file

    report = bus.storage_fsck(conn, root_id="sw-fsck")
    assert report["ok"] is True
    assert report["checked_artifacts"] >= 1
    assert len(report["missing_blobs"]) == 1
    tomb = report["missing_blobs"][0]
    assert tomb["blob_missing"] is True
    assert tomb["artifact_id"] == art["id"]
    assert tomb["sha256"] == blob["sha256"]
    assert tomb["summary"] == "16 tests green"
    assert tomb["verdict"] == "pass"

    # /artifact answers the metadata tombstone instead of a 500 or an empty body.
    out = plugin_api.artifact(id=art["id"], viewer="sess_owner", request=_host("sess_owner"))
    assert out["ok"] is True, out
    assert out["blob_missing"] is True
    assert out["sha256"] == blob["sha256"]
    assert "blob missing" in out["text"]
    assert "16 tests green" in out["text"]

    repaired = bus.storage_fsck(conn, root_id="sw-fsck", repair=True)
    assert repaired["repaired"] == 1
    meta = json.loads(conn.execute("SELECT meta_json FROM artifacts WHERE id=?", (art["id"],)).fetchone()[0])
    assert meta["blob_missing"] is True
    assert meta["tombstone_sha256"] == blob["sha256"]

    # Restoring the file clears the flag on the next repair pass.
    Path(blob["path"]).write_bytes(b"evidence body")
    cleared = bus.storage_fsck(conn, root_id="sw-fsck", repair=True)
    assert cleared["missing_blobs"] == []
    meta = json.loads(conn.execute("SELECT meta_json FROM artifacts WHERE id=?", (art["id"],)).fetchone()[0])
    assert not meta.get("blob_missing")


def test_missing_worktree_rematerializes_from_its_branch(env):
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    repo = env.tmp / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("seed\n", encoding="utf-8")

    def _git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    _git("init", "-q")
    _git("config", "user.email", "swarm@example.invalid")
    _git("config", "user.name", "swarm test")
    _git("add", "-A")
    _git("commit", "-q", "-m", "seed")
    _git("branch", "swarm/sw-wt/coder")

    conn = env.conn
    bus.scope_open(conn, root_swarm_id="sw-wt", owner_session="sess_owner", plan_json={"project_root": str(repo)})
    wt_path = env.bus_root / "wt" / "coder0001"
    bus.worktree_register(conn, "sw-wt", str(wt_path), branch_name="swarm/sw-wt/coder", status="active")

    report = bus.storage_fsck(conn, root_id="sw-wt", repair=True)
    assert len(report["missing_worktrees"]) == 1
    assert report["rematerialized"] == 1
    assert (wt_path / "README.md").is_file()
