"""Iteration 5B Lane A regression tests: A-01, CI5-05, CI5-08, CI5-09, WeakValueDictionary."""
from __future__ import annotations

import gc
import os
import sqlite3
import subprocess
import weakref
from pathlib import Path

import bus
import store_schema
from _bus import lineage, workstreams


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")
    }
    env.update(
        {
            "GIT_AUTHOR_NAME": "test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
    )
    cflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0) if os.name == "nt" else 0
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=cflags,
    )


def test_a01_facts_trust_origin_in_fresh_and_legacy_migrated_dbs(tmp_path: Path) -> None:
    # 1. Fresh DB has trust_origin immediately in schema (no lazy ALTER TABLE rollback).
    db_fresh = tmp_path / "fresh.db"
    conn = bus.connect(db_fresh, pooled=False)
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(facts)").fetchall()}
        assert "trust_origin" in cols
        bus.scope_open(conn, root_swarm_id="s_a01", owner_session="owner1")
        res = bus.fact_put(conn, "s_a01", "env_key", "ok", trust_origin="human_direct")
        assert res["ok"] is True
        assert res["trust_origin"] == "human_direct"
        q = bus.fact_query(conn, "s_a01")
        assert q["ok"] is True and len(q["facts"]) == 1
    finally:
        conn.close()

    # 2. Legacy pre-v28.14 DB missing facts.trust_origin migrates cleanly without losing rows.
    db_old = tmp_path / "legacy.db"
    raw = sqlite3.connect(str(db_old))
    raw.execute(
        """CREATE TABLE facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT NOT NULL,
            project_key TEXT NOT NULL DEFAULT '', namespace TEXT NOT NULL DEFAULT 'workspace',
            key TEXT NOT NULL, value_json TEXT NOT NULL DEFAULT '{}',
            kind TEXT NOT NULL DEFAULT 'env', confidence REAL NOT NULL DEFAULT 0.8,
            status TEXT NOT NULL DEFAULT 'active', author_session TEXT NOT NULL DEFAULT '',
            author_name TEXT NOT NULL DEFAULT '', evidence_ref TEXT NOT NULL DEFAULT '',
            supersedes_id INTEGER NOT NULL DEFAULT 0, created_ts REAL NOT NULL
        )"""
    )
    raw.commit()
    raw.close()

    conn2 = bus.connect(db_old, pooled=False)
    try:
        cols2 = {str(r[1]) for r in conn2.execute("PRAGMA table_info(facts)").fetchall()}
        assert "trust_origin" in cols2
        bus.scope_open(conn2, root_swarm_id="s_old", owner_session="owner1")
        res2 = bus.fact_put(conn2, "s_old", "k2", "v2", trust_origin="human_direct")
        assert res2["ok"] is True
        # Ensure persisted across fresh read-only connection (not rolled back!).
        ro = bus.connect(db_old, read_only=True, pooled=False)
        try:
            assert ro.execute("SELECT trust_origin FROM facts WHERE scope_id='s_old'").fetchone()[0] == "human_direct"
        finally:
            ro.close()
    finally:
        conn2.close()


def test_ci5_05_workstream_land_atomic_rollback_and_foreign_claim_check(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "a.txt").write_text("base-a\n", encoding="utf-8")
    (repo / "b.txt").write_text("base-b\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    head_base = _git(repo, "rev-parse", "HEAD").stdout.strip()

    # lane-1 cleanly modifies a.txt
    _git(repo, "checkout", "-b", "swarm/s_ci505/lane-1")
    (repo / "a.txt").write_text("lane-1-a\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "lane-1")

    # Advance main on b.txt so lane-2 conflicts
    _git(repo, "checkout", "main")
    (repo / "b.txt").write_text("main-b-conflict\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "main-b")
    head_before = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert head_before != head_base

    _git(repo, "checkout", "-b", "swarm/s_ci505/lane-2", head_base)
    (repo / "b.txt").write_text("lane-2-b-conflict\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "lane-2")
    _git(repo, "checkout", "main")

    conn = bus.connect(":memory:", pooled=False)
    bus.scope_open(conn, root_swarm_id="s_ci505", owner_session="owner1", loop_spec={"project_root": str(repo)})
    ws = workstreams.workstream_create(conn, "s_ci505", "ws1", title="WS1")
    s1 = bus.step_create(conn, "s_ci505", "lane-1", work_packet={"workstream": ws["slug"]})
    s2 = bus.step_create(conn, "s_ci505", "lane-2", work_packet={"workstream": ws["slug"]})
    conn.execute("UPDATE steps SET status='done' WHERE scope_id='s_ci505' AND step_id IN (?, ?)", (s1, s2))
    conn.execute(
        "INSERT INTO merge_queue(scope_id, step_id, lane_name, branch_name, state, created_ts, updated_ts)"
        " VALUES('s_ci505', ?, 'lane-1', 'swarm/s_ci505/lane-1', 'ready', 1.0, 1.0)",
        (s1,),
    )
    conn.execute(
        "INSERT INTO merge_queue(scope_id, step_id, lane_name, branch_name, state, created_ts, updated_ts)"
        " VALUES('s_ci505', ?, 'lane-2', 'swarm/s_ci505/lane-2', 'ready', 2.0, 2.0)",
        (s2,),
    )
    conn.commit()

    # Partial conflict rolls back lane-1 atomically to head_before!
    res = workstreams.workstream_land(conn, "s_ci505", ws["slug"], project_root=str(repo))
    assert res["ok"] is False
    assert res["rolled_back"] is True
    assert res["landed_count"] == 0
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == head_before
    assert (repo / "a.txt").read_text(encoding="utf-8") == "base-a\n"
    ws_after = workstreams.workstream_get(conn, "s_ci505", ws["slug"])
    assert ws_after["state"] == "blocked"
    assert bool(ws_after["verified"]) is False

    # Active foreign claim on a.txt also blocks single-branch land of lane-1.
    bus.claim_upsert(conn, "s_ci505", "a.txt", "foreign-worker")
    res_cl = workstreams.workstream_land(
        conn, "s_ci505", ws["slug"], project_root=str(repo), branch="swarm/s_ci505/lane-1"
    )
    assert res_cl["ok"] is False
    assert res_cl["conflicts"][0]["reason"] == "claim_conflict"
    assert (repo / "a.txt").read_text(encoding="utf-8") == "base-a\n"


def test_ci5_08_carved_child_claim_surfaces_and_supports_exclude_children() -> None:
    conn = bus.connect(":memory:", pooled=False)
    bus.scope_open(conn, root_swarm_id="s_ci508", owner_session="owner1")
    assert bus.claim_upsert(conn, "s_ci508", "src/", "worker-A")["ok"] is True
    carve = bus.claim_transfer(conn, "s_ci508", "worker-A", "worker-C", ["src/foo.py"])
    assert carve["ok"] is True

    # Default transfer reports carved_children explicitly instead of opaque conflict.
    blocked = bus.claim_transfer(conn, "s_ci508", "worker-A", "worker-D", ["src/"])
    assert blocked["ok"] is False
    assert blocked["conflicts"][0]["reason"] == "overlap_conflict"
    assert blocked["conflicts"][0]["carved_children"][0]["holder_session"] == "worker-C"

    # Explicit exclude_children=True allows clean parent handoff while keeping child with worker-C.
    ok = bus.claim_transfer(conn, "s_ci508", "worker-A", "worker-D", ["src/"], exclude_children=True)
    assert ok["ok"] is True
    assert ok["transferred"][0]["excluded_children"][0]["item"] == "src/foo.py"
    holders = {c["item"]: c["holder_session"] for c in bus.open_claims(conn, "s_ci508")}
    assert holders["src"] == "worker-D"
    assert holders["src/foo.py"] == "worker-C"


def test_ci5_09_freeze_on_done_step_clears_stale_ended_ts() -> None:
    conn = bus.connect(":memory:", pooled=False)
    bus.scope_open(conn, root_swarm_id="s_ci509", owner_session="owner1")
    st = bus.step_create(conn, "s_ci509", "lane", role_profile="coder", max_attempts=1)
    bus.step_mark_done(conn, "s_ci509", st, "done")
    assert bus.step_get(conn, "s_ci509", st)["ended_ts"] is not None

    fr = bus.step_retry_or_freeze(conn, "s_ci509", st, "verifier_fail")
    assert fr["action"] == "freeze"
    row = bus.step_get(conn, "s_ci509", st)
    assert row["status"] == "waiting"
    assert row["ended_ts"] is None


def test_cross_profile_rlocks_is_weak_value_dictionary() -> None:
    assert isinstance(lineage._CROSS_PROFILE_RLOCKS, weakref.WeakValueDictionary)
    lk = lineage._CROSS_PROFILE_RLOCKS.setdefault("ephemeral-key", __import__("threading").RLock())
    assert "ephemeral-key" in lineage._CROSS_PROFILE_RLOCKS
    del lk
    gc.collect()
    assert "ephemeral-key" not in lineage._CROSS_PROFILE_RLOCKS
