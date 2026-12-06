"""16+ thread concurrency stress tests on a real WAL SQLite database."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from _kit import load

bus = load("bus")


def test_16_threads_step_claim_cas_budget_and_messages(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    conn = bus.connect(db)
    root = "sw_conc_01"
    bus.scope_open(
        conn, root_swarm_id=root, owner_session="coord", tier="A", vision_anchor="Concurrency", max_members=8, scope_id=root
    )
    step_ids = [bus.step_create(conn, root, name=f"step-{i}", role_profile="coder") for i in range(8)]
    bus.close_pooled(db)

    errors: list[Exception] = []
    claimed: list[int] = []
    lock = threading.Lock()
    barrier = threading.Barrier(16)

    def worker(idx: int):
        c = bus.connect(db)
        try:
            sess = f"worker_{idx:02d}"
            barrier.wait(timeout=10)
            bus.roster_upsert(c, root, sess, role_name=f"w-{idx:02d}", role_profile="coder", parent_session="coord")
            b = bus.budget_check(c, root, root)
            assert "tree_live" in b and "tree_cap" in b
            st = bus.step_claim_cas(c, root, sess, role_name=f"w-{idx:02d}")
            if st is not None:
                with lock:
                    claimed.append(st["step_id"])
                bus.evidence_record(c, root, st["step_id"], 1, sess, "pytest", 0, git_tree_sha=f"t{idx}")
            bus.post_msg(c, root, sess, f"w-{idx:02d}", "info", f"hello from {idx}")
            bus.inbox_bounded(c, root, sess, limit=5)
        except Exception as exc:  # pragma: no cover
            with lock:
                errors.append(exc)
        finally:
            bus.close_pooled(db)

    with ThreadPoolExecutor(max_workers=16) as pool:
        futures = [pool.submit(worker, i) for i in range(16)]
        for f in futures:
            f.result(timeout=20)

    assert not errors, f"Concurrency errors occurred: {errors}"
    # Exactly 8 steps created -> at most 8 claimed and ZERO duplicates
    assert len(claimed) == len(set(claimed)) == len(step_ids)

    c_final = bus.connect(db)
    try:
        msg_cnt = c_final.execute("SELECT COUNT(*) FROM messages WHERE scope_id=?", (root,)).fetchone()[0]
        assert msg_cnt == 16
        b_after = bus.budget_check(c_final, root, root)
        assert b_after["allowed"] is False
        assert b_after["tree_live"] >= 8
    finally:
        bus.close_pooled(db)
