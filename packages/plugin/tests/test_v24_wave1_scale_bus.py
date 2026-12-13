"""v24 Wave 1.1 SQLite Scale Engine, Connection/Schema Hygiene, runtime_kv, O(1) board_seq, Retention GC & Passive WAL tests."""
from __future__ import annotations

import gc
import os
import sqlite3
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import pytest

from _kit import load as _kit_load

bus = _kit_load("bus")
store_schema = _kit_load("store_schema")
watchdog = _kit_load("watchdog")


@pytest.fixture(autouse=True)
def _clean_bus_and_watchdog_state():
    yield
    bus.close_all()
    bus.set_retention_days(None)
    with bus._RETENTION_LOCK:
        bus._LAST_RETENTION_TS.clear()
    watchdog.reset_state_for_tests()


def test_600_connects_run_schema_pragmas_once_per_inode_and_weak_tx_locks_never_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """600 unpooled + pooled connects verify schema once per inode; _TX_CONN_LOCKS never drops live locks."""
    db_path = tmp_path / "scale_connect.db"

    assert isinstance(bus._TX_CONN_LOCKS, weakref.WeakKeyDictionary)

    schema_calls = 0
    orig_ensure = store_schema.ensure_schema
    orig_cols = store_schema._cols
    cols_calls = 0

    def _counting_ensure(conn: sqlite3.Connection) -> bool:
        nonlocal schema_calls
        schema_calls += 1
        return orig_ensure(conn)

    def _counting_cols(conn: sqlite3.Connection, table: str) -> set[str]:
        nonlocal cols_calls
        cols_calls += 1
        return orig_cols(conn, table)

    monkeypatch.setattr(store_schema, "ensure_schema", _counting_ensure)
    monkeypatch.setattr(bus, "migrate_v6_to_v7", _counting_ensure)
    monkeypatch.setattr(store_schema, "_cols", _counting_cols)

    # First open initializes schema exactly once.
    live_conn = bus.connect(db_path, pooled=True)
    assert schema_calls == 1
    initial_cols_calls = cols_calls

    # Acquire a live lock on live_conn inside _TX_CONN_LOCKS and verify its identity never changes
    # even after 600+ additional unpooled & pooled connects + _run_immediate transactions.
    bus._run_immediate(live_conn, lambda: live_conn.execute("SELECT 1").fetchone())
    live_lock_before = bus._TX_CONN_LOCKS.get(live_conn)
    assert live_lock_before is not None

    ephemeral_refs: list[weakref.ref[Any]] = []
    for i in range(600):
        if i % 2 == 0:
            c = bus.connect(db_path, pooled=False)
            try:
                bus._run_immediate(c, lambda _c=c: _c.execute("SELECT 1").fetchone())
                assert bus._TX_CONN_LOCKS.get(c) is not None
                ephemeral_refs.append(weakref.ref(c))
            finally:
                c.close()
                del c
        else:
            pc = bus.connect(db_path, pooled=True)
            assert pc is live_conn
            bus._run_immediate(pc, lambda _c=pc: _c.execute("SELECT 1").fetchone())

    # Zero extra schema-drift checks or PRAGMA table_info calls on all 600 warm opens!
    assert schema_calls == 1
    assert cols_calls == initial_cols_calls

    # Live lock identity survived 600+ opens without clearing.
    assert bus._TX_CONN_LOCKS.get(live_conn) is live_lock_before

    # Dead unpooled connections are GC'd automatically from _TX_CONN_LOCKS.
    gc.collect()
    assert all(r() is None for r in ephemeral_refs)
    assert len(bus._TX_CONN_LOCKS) <= 4
    assert live_conn in bus._TX_CONN_LOCKS

    # Replacing the DB file on disk (new inode) triggers re-initialization cleanly.
    bus.close_pooled(db_path)
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        if p.exists():
            p.unlink()
    recreated = bus.connect(db_path, pooled=True)
    try:
        assert schema_calls == 2
        assert recreated.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='scope_counters'").fetchone() is not None
    finally:
        bus.close_pooled(db_path)


def test_lineage_writer_is_pooled_reopens_on_close_or_replace_and_closes_on_shutdown(tmp_path: Path):
    """session_lineage.db uses a pooled writer under _LINEAGE_LOCK and closes cleanly on close_all/shutdown."""
    bus_root = tmp_path / "swarm-bus"
    base_db = bus_root / "swarm_bus.db"

    bus.lineage_register("sess-1", "owner-1", "sw-root-1", "sw-root-1", base_db_path=base_db)
    w1 = bus._LINEAGE_WRITER_CONN
    assert w1 is not None

    for i in range(2, 25):
        bus.lineage_register(f"sess-{i}", "owner-1", "sw-root-1", "sw-root-1", base_db_path=base_db)
    w2 = bus._LINEAGE_WRITER_CONN
    assert w2 is w1  # Reused pooled writer, zero open/close churn!

    bus.lineage_mark_state("owner-1", "closed", root_swarm_id="sw-root-1", base_db_path=base_db)
    assert bus._LINEAGE_WRITER_CONN is w1

    # Simulate unexpected close: next write transparently reopens cleanly.
    w1.close()
    bus.lineage_update_root_state("sw-root-1", "open", root_owner_session="owner-1", base_db_path=base_db)
    w3 = bus._LINEAGE_WRITER_CONN
    assert w3 is not None and w3 is not w1

    resolved = bus.lineage_resolve("sess-10", base_db_path=base_db)
    assert resolved is not None and resolved["root_swarm_id"] == "sw-root-1"

    # close_all / shutdown closes pooled lineage writer cleanly.
    bus.shutdown()
    assert bus._LINEAGE_WRITER_CONN is None


def test_50_thread_concurrent_post_msg_claim_upsert_audit_append_zero_busy_and_monotonic_board_seq(tmp_path: Path):
    """50-thread stress test on post_msg + claim_upsert + audit_append: 0 SQLITE_BUSY and gap-free board_seq."""
    db_path = tmp_path / "stress50.db"
    init_conn = bus.connect(db_path, pooled=False)
    try:
        bus.scope_open(init_conn, root_swarm_id="sw-stress", owner_session="owner-stress")
        # Also open a child scope sharing root_swarm_id='sw-stress' to test cross-scope shared board_seq monotonicity.
        bus.scope_open(
            init_conn,
            root_swarm_id="sw-stress",
            parent_scope_id="sw-stress",
            scope_id="sw-stress:pod1",
            owner_session="owner-stress",
        )
    finally:
        init_conn.close()

    n_threads = 50
    msgs_per_thread = 4
    barrier = threading.Barrier(n_threads)
    errors: list[BaseException] = []
    board_seqs: list[int] = []
    bseq_lock = threading.Lock()

    def _worker(tid: int) -> None:
        conn = bus.connect(db_path, pooled=True)
        try:
            barrier.wait(timeout=10.0)
            target_scope = "sw-stress" if tid % 2 == 0 else "sw-stress:pod1"
            for j in range(msgs_per_thread):
                ref = bus.post_msg(
                    conn,
                    target_scope,
                    f"worker-{tid}",
                    f"w{tid}",
                    "info",
                    f"msg-{tid}-{j}",
                    parse_mentions=False,
                )
                with bseq_lock:
                    board_seqs.append(int(ref.board_seq))
            res = bus.claim_upsert(conn, target_scope, f"src/mod_{tid}.py", f"worker-{tid}", ttl=600)
            assert res["ok"] is True
            aud = bus.audit_append(
                conn,
                target_scope,
                actor_session=f"worker-{tid}",
                role="coder",
                event_type="stress.op",
                tool_name="hive_post",
                decision="allow",
            )
            assert aud["ok"] is True
        except BaseException as exc:
            with bseq_lock:
                errors.append(exc)
        finally:
            bus.close_pooled(db_path)

    with ThreadPoolExecutor(max_workers=n_threads) as ex:
        futs = [ex.submit(_worker, i) for i in range(n_threads)]
        for f in as_completed(futs):
            f.result()

    assert errors == [], f"Unexpected errors under 50-thread stress: {errors!r}"

    expected_total = n_threads * msgs_per_thread
    assert len(board_seqs) == expected_total
    assert sorted(board_seqs) == list(range(1, expected_total + 1))

    check = bus.connect(db_path, pooled=False)
    try:
        ctr = check.execute(
            "SELECT next_board_seq FROM scope_counters WHERE root_swarm_id='sw-stress'"
        ).fetchone()
        assert ctr is not None and int(ctr["next_board_seq"]) == expected_total
        ver = bus.audit_verify(check)
        assert ver["verified"] is True
        assert ver["total_chain_entries"] == n_threads
    finally:
        check.close()


def test_scope_counters_seeds_from_legacy_messages_once_and_stays_o1(tmp_path: Path):
    """First post_msg for a root_swarm_id missing from scope_counters seeds from legacy MAX(board_seq) once."""
    db_path = tmp_path / "legacy_seed.db"
    conn = bus.connect(db_path, pooled=False)
    try:
        bus.scope_open(conn, root_swarm_id="sw-legacy", owner_session="owner-l")
        # Simulate pre-v24 messages already present with board_seq 1..7 and no scope_counters row.
        for k in range(1, 8):
            conn.execute(
                "INSERT INTO messages(scope_id, sender_session, sender_name, kind, body, channel, ts, board_seq)"
                " VALUES('sw-legacy', 'owner-l', 'owner', 'info', ?, 'main', ?, ?)",
                (f"old-{k}", time.time(), k),
            )
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM scope_counters").fetchone()[0] == 0

        r8 = bus.post_msg(conn, "sw-legacy", "owner-l", "owner", "info", "new-8", parse_mentions=False)
        assert r8.board_seq == 8

        # Now trace SQL on subsequent post_msg and confirm NO MAX(m.board_seq) join scan runs!
        traced_sql: list[str] = []
        conn.set_trace_callback(traced_sql.append)
        try:
            r9 = bus.post_msg(conn, "sw-legacy", "owner-l", "owner", "info", "new-9", parse_mentions=False)
            r10 = bus.post_msg(conn, "sw-legacy", "owner-l", "owner", "info", "new-10", parse_mentions=False)
        finally:
            conn.set_trace_callback(None)

        assert r9.board_seq == 9
        assert r10.board_seq == 10
        assert not any("max(m.board_seq)" in s.lower() for s in traced_sql)
        assert any("update scope_counters" in s.lower() for s in traced_sql)
    finally:
        conn.close()


def test_runtime_kv_round_trip_and_survives_reconnect(tmp_path: Path):
    """runtime_kv_get/set/delete support arbitrary JSON values and persist across reconnects."""
    db_path = tmp_path / "kv_store.db"
    c1 = bus.connect(db_path, pooled=False)
    try:
        assert bus.runtime_kv_get(c1, "global", "aimd", default={"limit": 8}) == {"limit": 8}
        payload = {"limit": 4, "cooldown_until_wall_ts": 1700000123.5, "consecutive_429": 2, "tags": ["a", "b"]}
        bus.runtime_kv_set(c1, "global", "aimd", payload)
        bus.runtime_kv_set(c1, "sw-1", "pair_bounces", {"coder->qa": 3})
        assert bus.runtime_kv_get(c1, "global", "aimd") == payload
        assert bus.runtime_kv_get(c1, "sw-1", "pair_bounces") == {"coder->qa": 3}

        # Overwrite existing key.
        payload2 = {**payload, "limit": 6, "consecutive_429": 0}
        bus.runtime_kv_set(c1, "global", "aimd", payload2)
        assert bus.runtime_kv_get(c1, "global", "aimd") == payload2
    finally:
        c1.close()

    # Reconnect and verify durability + deletion.
    c2 = bus.connect(db_path, pooled=False)
    try:
        assert bus.runtime_kv_get(c2, "global", "aimd") == {
            "limit": 6,
            "cooldown_until_wall_ts": 1700000123.5,
            "consecutive_429": 0,
            "tags": ["a", "b"],
        }
        assert bus.runtime_kv_get(c2, "sw-1", "pair_bounces") == {"coder->qa": 3}

        bus.runtime_kv_delete(c2, "sw-1", "pair_bounces")
        assert bus.runtime_kv_get(c2, "sw-1", "pair_bounces", default=None) is None
        assert bus.runtime_kv_get(c2, "global", "aimd") is not None
    finally:
        c2.close()


def _make_host_state_db(path: Path, session_ids: set[str] | None = None) -> None:
    """Create a minimal host ``state.db`` with the tables ``retention_pass`` reads."""
    path.parent.mkdir(parents=True, exist_ok=True)
    host = sqlite3.connect(str(path))
    try:
        host.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, model TEXT)")
        host.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT)")
        for sid in sorted(session_ids or set()):
            host.execute("INSERT INTO sessions (id, model) VALUES (?, 'gpt-5')", (str(sid),))
        host.commit()
    finally:
        host.close()


def test_retention_pass_gc_preserves_live_recent_referenced_and_audit_chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """retention_pass purges an expired closed partition (readable host store, sessions gone) while keeping live data, recent partitions, referenced blobs and audit_chain."""
    bus_root = tmp_path / "swarm-bus"
    central_db = bus_root / "swarm_bus.db"
    now = time.time()
    old_ts = now - (20 * 86400.0)
    recent_ts = now - (1 * 86400.0)

    # 1. Disabled mode returns immediate no-op.
    bus.set_retention_days(0)
    disabled_res = bus.retention_pass(None, bus_root=bus_root, force=True)
    assert disabled_res == {"ok": True, "skipped": "disabled"}

    bus.set_retention_days(14)

    # The host session store is readable and holds none of this swarm's owner/tip sessions
    # ("Delete chat"): only that evidence lets tier 2 purge a closed partition (LIFE2-05).
    host_home = tmp_path / "hermes-home"
    _make_host_state_db(host_home / "state.db", {"unrelated-session"})
    monkeypatch.setenv("HERMES_HOME", str(host_home))

    # 2. Partition A: expired closed partition (should be DELETED + pruned from lineage).
    exp_db = bus.db_path_for_owner("owner-expired", central_db)
    exp_dir = exp_db.parent
    c_exp = bus.connect(exp_db, pooled=True)
    bus.scope_open(c_exp, root_swarm_id="sw-exp", owner_session="owner-expired")
    bus.scope_close(c_exp, "sw-exp", summary="done old", closed_by="owner-expired")
    c_exp.execute("UPDATE scopes SET closed_ts=?, created_ts=? WHERE scope_id='sw-exp'", (old_ts, old_ts - 100.0))
    c_exp.commit()
    (exp_dir / "blobs" / "sw-exp").mkdir(parents=True, exist_ok=True)
    (exp_dir / "blobs" / "sw-exp" / "deadbeef.txt").write_text("old", encoding="utf-8")
    (exp_dir / "scratch" / "sw-exp").mkdir(parents=True, exist_ok=True)
    (exp_dir / "scratch" / "sw-exp" / "tmp.log").write_text("scratch", encoding="utf-8")
    assert bus.lineage_resolve("owner-expired", base_db_path=central_db) is not None

    # 3. Partition B: open partition (MUST BE PRESERVED even if created_ts is old).
    open_db = bus.db_path_for_owner("owner-open", central_db)
    open_dir = open_db.parent
    c_open = bus.connect(open_db, pooled=True)
    bus.scope_open(c_open, root_swarm_id="sw-open-part", owner_session="owner-open")
    c_open.execute("UPDATE scopes SET created_ts=? WHERE scope_id='sw-open-part'", (old_ts,))
    c_open.commit()

    # 4. Partition C: recently closed partition (MUST BE PRESERVED).
    rec_db = bus.db_path_for_owner("owner-recent", central_db)
    rec_dir = rec_db.parent
    c_rec = bus.connect(rec_db, pooled=True)
    bus.scope_open(c_rec, root_swarm_id="sw-recent-part", owner_session="owner-recent")
    bus.scope_close(c_rec, "sw-recent-part", summary="done recently", closed_by="owner-recent")
    c_rec.execute("UPDATE scopes SET closed_ts=? WHERE scope_id='sw-recent-part'", (recent_ts,))
    c_rec.commit()
    bus.close_pooled(rec_db)

    # 5. Live central DB with an open scope, an expired closed scope, a recent closed scope,
    #    events, claim_history, audit_chain, and CAS blobs (referenced vs orphan vs open-scope).
    conn = bus.connect(central_db, pooled=False)
    try:
        bus.scope_open(conn, root_swarm_id="sw-live", owner_session="owner-c")
        bus.scope_open(conn, root_swarm_id="sw-old-closed", owner_session="owner-c2")
        bus.scope_open(conn, root_swarm_id="sw-rec-closed", owner_session="owner-c3")

        # Seed events & claim_history across all three scopes.
        bus.event_append(conn, "sw-live", "step.done", actor="w1", payload={"k": 1})
        bus.event_append(conn, "sw-old-closed", "step.done", actor="w2", payload={"k": 2})
        bus.event_append(conn, "sw-rec-closed", "step.done", actor="w3", payload={"k": 3})

        bus.claim_upsert(conn, "sw-live", "a.py", "w1")
        bus.claim_upsert(conn, "sw-old-closed", "b.py", "w2")
        bus.claim_upsert(conn, "sw-rec-closed", "c.py", "w3")

        # Seed SHA-256 audit_chain entries across open and expired closed scopes.
        bus.audit_append(conn, "sw-old-closed", actor_session="w2", event_type="old.audit", decision="allow", ts=old_ts)
        bus.audit_append(conn, "sw-live", actor_session="w1", event_type="live.audit", decision="allow", ts=now)
        bus.audit_append(conn, "sw-old-closed", actor_session="w2", event_type="old.audit2", decision="deny", ts=old_ts + 1.0)

        # Store 4 blobs in central bus_root/blobs/:
        # (i) referenced by artifact in sw-old-closed -> MUST KEEP
        art_blob = bus.blob_store_bytes(b"artifact-referenced-data", "sw-old-closed", ext=".txt", db_path=central_db)
        bus.artifact_add(
            conn,
            "sw-old-closed",
            "w2",
            "kept-art",
            type_value="evidence",
            sha256=art_blob["sha256"],
        )
        # (ii) referenced by message attachment in sw-old-closed -> MUST KEEP
        msg_blob = bus.blob_store_bytes(b"message-referenced-data", "sw-old-closed", ext=".txt", db_path=central_db)
        bus.post_msg(
            conn,
            "sw-old-closed",
            "owner-c2",
            "owner",
            "info",
            "with attachment",
            attachments=[msg_blob],
            parse_mentions=False,
        )
        # (iii) orphan blob in sw-old-closed aged > 14d -> MUST DELETE
        orphan_blob = bus.blob_store_bytes(b"orphan-expired-data", "sw-old-closed", ext=".txt", db_path=central_db)
        # (iv) unreferenced blob in OPEN scope sw-live aged > 14d -> MUST KEEP (open scope!)
        open_blob = bus.blob_store_bytes(b"open-scope-blob", "sw-live", ext=".txt", db_path=central_db)

        for desc in (art_blob, msg_blob, orphan_blob, open_blob):
            p = Path(desc["path"])
            assert p.is_file()
            os.utime(p, (old_ts, old_ts))

        bus.scope_close(conn, "sw-old-closed", summary="done", closed_by="owner-c2")
        bus.scope_close(conn, "sw-rec-closed", summary="done", closed_by="owner-c3")

        # Backdate old closed scope rows & timestamps to old_ts; keep open scope rows old too to prove open scopes are untouched.
        conn.execute("UPDATE scopes SET closed_ts=?, created_ts=? WHERE scope_id='sw-old-closed'", (old_ts, old_ts))
        conn.execute("UPDATE scopes SET closed_ts=? WHERE scope_id='sw-rec-closed'", (recent_ts,))
        conn.execute("UPDATE events SET ts=? WHERE scope_id IN ('sw-old-closed', 'sw-live')", (old_ts,))
        conn.execute("UPDATE claim_history SET ts=? WHERE scope_id IN ('sw-old-closed', 'sw-live')", (old_ts,))
        conn.commit()

        # Run retention_pass (first call runs; immediate second call without force is throttled).
        res = bus.retention_pass(conn, max_budget_ms=500.0, bus_root=bus_root, force=False)
        assert res["ok"] is True
        assert res["host_store"] == "readable"
        assert res["partitions_deleted"] == 1
        assert res["tombstoned"] == 1
        assert res["kept_no_host_store"] == 0
        assert res["events_pruned"] >= 1
        assert res["claims_pruned"] >= 1
        assert res["blobs_deleted"] == 1

        throttled = bus.retention_pass(conn, max_budget_ms=500.0, bus_root=bus_root, force=False)
        assert throttled["ok"] is True
        assert throttled.get("skipped") == "throttled"

        # Verify partition outcomes + lineage pruning.
        assert not exp_dir.exists()
        assert bus.lineage_resolve("owner-expired", base_db_path=central_db) is None
        assert open_dir.exists()
        assert rec_dir.exists()
        assert bus.lineage_resolve("owner-open", base_db_path=central_db) is not None
        assert bus.lineage_resolve("owner-recent", base_db_path=central_db) is not None

        # Verify live/central DB row preservation vs pruning.
        assert conn.execute("SELECT COUNT(*) FROM events WHERE scope_id='sw-old-closed'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM claim_history WHERE scope_id='sw-old-closed'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM events WHERE scope_id='sw-live'").fetchone()[0] >= 1
        assert conn.execute("SELECT COUNT(*) FROM claim_history WHERE scope_id='sw-live'").fetchone()[0] >= 1
        assert conn.execute("SELECT COUNT(*) FROM events WHERE scope_id='sw-rec-closed'").fetchone()[0] >= 1
        assert conn.execute("SELECT COUNT(*) FROM claim_history WHERE scope_id='sw-rec-closed'").fetchone()[0] >= 1

        # Verify blob outcomes.
        assert not Path(orphan_blob["path"]).exists()
        assert Path(art_blob["path"]).is_file()
        assert Path(msg_blob["path"]).is_file()
        assert Path(open_blob["path"]).is_file()

        # Verify audit_chain is 100% intact (ZERO rows deleted and SHA-256 chain verifies!).
        ver = bus.audit_verify(conn)
        assert ver["verified"] is True
        assert ver["total_chain_entries"] == 3
        assert ver["broken_seq"] is None
    finally:
        conn.close()


def test_retention_pass_keeps_expired_partition_when_host_store_is_absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """LIFE2-05: an unresolvable host ``state.db`` is never evidence that the parent chat is gone.

    Deleting a closed partition on age alone destroyed live prompt data whenever the store moved
    (isolated profile, relocated ``HERMES_HOME``, machine-migration copy of the bus). The partition
    and its close capsule must survive; only the non-destructive ledger prune still runs.
    """
    bus_root = tmp_path / "swarm-bus"
    central_db = bus_root / "swarm_bus.db"
    now = time.time()
    old_ts = now - (20 * 86400.0)

    # No ``state.db`` in any candidate location (HERMES_HOME points at a non-existent profile).
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home-absent"))
    assert not (tmp_path / "hermes-home-absent" / "state.db").exists()
    bus.set_retention_days(14)

    part_db = bus.db_path_for_owner("owner-absent", central_db)
    part_dir = part_db.parent
    c_part = bus.connect(part_db, pooled=True)
    bus.scope_open(c_part, root_swarm_id="sw-absent", owner_session="owner-absent")
    bus.scope_close(c_part, "sw-absent", summary="done before the host store moved", closed_by="owner-absent")
    c_part.execute("UPDATE scopes SET closed_ts=?, created_ts=? WHERE scope_id='sw-absent'", (old_ts, old_ts - 100.0))
    c_part.commit()
    bus.close_pooled(part_db)
    assert bus.lineage_resolve("owner-absent", base_db_path=central_db) is not None

    conn = bus.connect(central_db, pooled=False)
    try:
        bus.scope_open(conn, root_swarm_id="sw-central-old", owner_session="owner-absent")
        bus.scope_close(conn, "sw-central-old", summary="done", closed_by="owner-absent")
        bus.event_append(conn, "sw-central-old", "step.done", actor="w1", payload={"k": 1})
        bus.claim_upsert(conn, "sw-central-old", "a.py", "w1")
        bus.audit_append(conn, "sw-central-old", actor_session="w1", event_type="retention.audit", decision="allow", ts=old_ts)
        conn.execute("UPDATE scopes SET closed_ts=?, created_ts=? WHERE scope_id='sw-central-old'", (old_ts, old_ts))
        conn.execute("UPDATE events SET ts=? WHERE scope_id='sw-central-old'", (old_ts,))
        conn.execute("UPDATE claim_history SET ts=? WHERE scope_id='sw-central-old'", (old_ts,))
        conn.commit()

        res = bus.retention_pass(conn, max_budget_ms=500.0, bus_root=bus_root, force=True)
        assert res["ok"] is True
        assert res["host_store"] == "absent"
        assert res["partitions_deleted"] == 0
        assert res["kept_no_host_store"] == 1
        assert res["tombstoned"] == 0

        # The expired partition, its database and its lineage row all survive age alone.
        assert part_dir.is_dir() and part_db.is_file()
        assert bus.lineage_resolve("owner-absent", base_db_path=central_db) is not None

        # The age-based prune of closed ledger rows still happens.
        assert res["events_pruned"] >= 1
        assert res["claims_pruned"] >= 1
        assert conn.execute("SELECT COUNT(*) FROM events WHERE scope_id='sw-central-old'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM claim_history WHERE scope_id='sw-central-old'").fetchone()[0] == 0
        ver = bus.audit_verify(conn)
        assert ver["verified"] is True
        assert ver["total_chain_entries"] == 1
    finally:
        conn.close()

    cap_conn = bus.connect(part_db, pooled=False)
    try:
        assert bus.scope_close_capsule(cap_conn, "sw-absent")["summary"] == "done before the host store moved"
    finally:
        cap_conn.close()
        bus.close_pooled(part_db)


def test_watchdog_passive_wal_checkpoint_uses_passive_never_truncate_and_throttles(tmp_path: Path):
    """Watchdog passive WAL helper runs PRAGMA wal_checkpoint(PASSIVE) (never TRUNCATE) when -wal > threshold."""
    db_path = tmp_path / "wal_maint.db"
    conn = bus.connect(db_path, pooled=False)
    try:
        bus.scope_open(conn, root_swarm_id="sw-wal", owner_session="owner-wal")
        # Write enough data to materialize a non-empty -wal file.
        for i in range(40):
            bus.post_msg(conn, "sw-wal", "owner-wal", "owner", "info", f"payload-{i}-" + ("x" * 1024), parse_mentions=False)

        wal_file = Path(str(db_path) + "-wal")
        assert wal_file.is_file()
        wal_sz = wal_file.stat().st_size
        assert wal_sz > 0

        # Below threshold: does NOT checkpoint.
        t0 = 1_700_000_000.0
        r_below = watchdog.maybe_passive_wal_checkpoint(
            conn, now=t0, threshold_bytes=wal_sz + 1024, interval_s=60.0
        )
        assert r_below["ok"] is True
        assert r_below["checkpointed"] is False
        assert r_below["reason"] == "below_threshold"

        # Within 60s window: throttled even if threshold is lowered.
        r_throt = watchdog.maybe_passive_wal_checkpoint(
            conn, now=t0 + 10.0, threshold_bytes=1, interval_s=60.0
        )
        assert r_throt["ok"] is True
        assert r_throt["checkpointed"] is False
        assert r_throt["reason"] == "throttled"

        # After 60s and above threshold: executes PRAGMA wal_checkpoint(PASSIVE), NEVER TRUNCATE!
        traced: list[str] = []
        conn.set_trace_callback(traced.append)
        try:
            r_ckpt = watchdog.maybe_passive_wal_checkpoint(
                conn, now=t0 + 65.0, threshold_bytes=1, interval_s=60.0
            )
        finally:
            conn.set_trace_callback(None)

        assert r_ckpt["ok"] is True
        assert r_ckpt["checkpointed"] is True
        assert r_ckpt["mode"] == "PASSIVE"
        assert any("wal_checkpoint(passive)" in s.lower() for s in traced)
        assert not any("truncate" in s.lower() for s in traced)

        # Also verify watchdog.run_once wires passive WAL + retention_pass cleanly without TRUNCATE.
        traced_run: list[str] = []
        conn.set_trace_callback(traced_run.append)
        try:
            watchdog.run_once(conn, now=t0 + 200.0)
        finally:
            conn.set_trace_callback(None)
        assert not any("wal_checkpoint(truncate)" in s.lower() for s in traced_run)
    finally:
        conn.close()
