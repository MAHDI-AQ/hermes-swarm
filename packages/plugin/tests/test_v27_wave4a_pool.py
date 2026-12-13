"""SILENT-09: global LRU cap, FD soft cap, and pool-wide (cross-thread) shutdown.

The pool used to keep a fixed handful of handles per thread and *drop* the evicted
connection's reference without closing it, so every partition database a thread had ever
opened leaked a file descriptor to the GC (never collected for a thread that died abruptly).
These tests pin the replacement: a process-wide LRU ceiling, an FD-derived soft cap, eager
close of evicted-but-idle handles, and a shutdown that reaches other threads' pools.
"""

from __future__ import annotations

import sqlite3
import threading

import pytest
from _kit import load

bus = load("bus")


def _connect(path):
    return bus.connect(path)


def _paths(tmp_path, count):
    return [tmp_path / f"part-{idx:02d}.db" for idx in range(count)]


def _assert_usable(conn):
    assert conn.execute("SELECT COUNT(*) FROM scopes").fetchone() is not None


def _closed(conn) -> bool:
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


def test_pool_cap_evicts_and_actually_closes_the_lru_tail(tmp_path, monkeypatch):
    """N > cap partitions keep the pool at cap and close the evicted handles eagerly."""
    monkeypatch.setenv("SWARM_POOL_MAX_CONNS", "8")
    bus.close_pooled()

    cap = bus.pool_max_conns()
    assert cap == 8, f"environment override was not honoured: {cap}"

    paths = _paths(tmp_path, 12)
    first = _connect(paths[0])
    # Register a weakref transaction lock on the handle that is about to be evicted.
    bus._run_immediate(first, lambda: first.execute("SELECT 1").fetchone())
    assert bus._TX_CONN_LOCKS.get(first) is not None

    conns = [first] + [_connect(path) for path in paths[1:]]

    pool = bus._pool_map()
    assert len(pool) <= cap, f"pool grew to {len(pool)} with cap {cap}"
    assert bus.pool_stats()["open"] == len(pool)

    stats = bus.pool_stats()
    assert stats["max"] == cap
    assert stats["open"] <= stats["max"]
    assert stats["open_global"] >= stats["open"]
    assert stats["evicted"] >= 4, stats
    assert stats["closed"] >= 4, stats
    assert stats["fd_soft_cap"] >= 8

    # The four oldest handles were closed, not merely dropped from the pool: the test still
    # holds a strong reference to every one of them, so this can only be an eager close().
    for stale in conns[:4]:
        assert _closed(stale), "evicted pooled connection was left open"

    # Eviction also unregisters the transaction lock so a reused address cannot inherit one.
    assert bus._TX_CONN_LOCKS.get(first) is None

    for live in conns[-8:]:
        _assert_usable(live)


def test_fd_soft_cap_derives_from_rlimit_and_never_starves_the_pool(monkeypatch):
    """The cap is ~50% of the POSIX FD limit, floored at 8, and the env override is clamped."""
    monkeypatch.delenv("SWARM_POOL_MAX_CONNS", raising=False)
    stats = bus.pool_stats()

    assert stats["max"] >= 8
    assert stats["fd_soft_cap"] >= 8
    assert stats["max"] <= stats["configured_max"]

    resource = getattr(bus, "_resource", None)
    if resource is not None:
        soft = int(resource.getrlimit(resource.RLIMIT_NOFILE)[0])
        if soft > 0:
            assert stats["fd_soft_cap"] <= max(8, soft // 2)
            assert stats["max"] <= max(8, soft // 2)

    # A too-small override is floored: the pool may not be configured into uselessness.
    monkeypatch.setenv("SWARM_POOL_MAX_CONNS", "1")
    assert bus.pool_max_conns() == 8
    monkeypatch.setenv("SWARM_POOL_MAX_CONNS", "not-a-number")
    assert bus.pool_max_conns() == stats["configured_max"]


def test_fd_soft_cap_follows_the_posix_rlimit_branch(tmp_path, monkeypatch):
    """The POSIX rlimit branch, exercised on every platform via a stand-in ``resource``."""
    pool_mod = load("_bus.pool")

    class _FakeResource:
        RLIMIT_NOFILE = 7

        @staticmethod
        def getrlimit(which):
            assert which == 7
            return (32, 1024)

    monkeypatch.setattr(pool_mod, "_resource", _FakeResource, raising=False)
    monkeypatch.delenv("SWARM_POOL_MAX_CONNS", raising=False)
    assert pool_mod._fd_soft_cap() == 16  # 32 // 2
    assert pool_mod.pool_max_conns() == 16  # min(default 64, 16)
    stats = pool_mod.pool_stats()
    assert stats["fd_soft_cap"] == 16 and stats["max"] == 16

    class _TinyResource(_FakeResource):
        @staticmethod
        def getrlimit(which):
            return (4, 1024)

    monkeypatch.setattr(pool_mod, "_resource", _TinyResource, raising=False)
    assert pool_mod._fd_soft_cap() == 8  # floored, never below 8
    assert pool_mod.pool_max_conns() == 8


def test_small_working_set_keeps_default_pooling_behaviour(tmp_path, monkeypatch):
    """Below the cap nothing changes: one handle per database, reused, nothing evicted."""
    monkeypatch.delenv("SWARM_POOL_MAX_CONNS", raising=False)
    bus.close_pooled()
    evicted_before = bus.pool_stats()["evicted"]

    first_db, second_db = tmp_path / "one.db", tmp_path / "two.db"
    first = _connect(first_db)
    assert _connect(first_db) is first, "pooled handle was not reused"
    second = _connect(second_db)
    assert second is not first
    assert _connect(first_db) is first, "LRU entry was dropped too eagerly"

    assert len(bus._pool_map()) == 2
    assert bus.pool_stats()["evicted"] == evicted_before
    _assert_usable(first)
    _assert_usable(second)


def test_close_all_from_another_thread_closes_foreign_handles_and_is_idempotent(tmp_path):
    """A shutdown thread reclaims handles owned by other threads' pools, twice, without error."""
    bus.close_pooled()
    local = _connect(tmp_path / "local.db")

    ready, release = threading.Event(), threading.Event()
    held: list[sqlite3.Connection] = []

    def worker():
        held.append(_connect(tmp_path / "worker.db"))
        ready.set()
        release.wait(15)

    holder = threading.Thread(target=worker, daemon=True)
    holder.start()
    assert ready.wait(15), "worker never opened its pooled connection"
    foreign = held[0]
    _assert_usable(foreign)

    assert bus.pool_stats()["open_global"] >= 2

    def closer():
        bus.close_all()
        bus.close_all()  # idempotent: a second shutdown is a no-op, not an error

    shutdown_thread = threading.Thread(target=closer)
    shutdown_thread.start()
    shutdown_thread.join(20)
    assert not shutdown_thread.is_alive(), "close_all() deadlocked"

    for conn in (local, foreign):
        assert _closed(conn), "close_all() left a pooled handle open"

    stats = bus.pool_stats()
    assert stats["open"] == 0
    assert stats["shutdown"] is True

    release.set()
    holder.join(15)
    assert not holder.is_alive()


def test_connect_after_shutdown_returns_a_usable_fresh_generation(tmp_path):
    """Post-shutdown connect() never hands back a closed handle from the dead pool generation."""
    bus.close_pooled()
    db = tmp_path / "after-shutdown.db"
    _connect(db)
    bus.close_all()
    assert bus.pool_stats()["shutdown"] is True

    fresh = _connect(db)
    try:
        _assert_usable(fresh)
        assert bus.pool_stats()["shutdown"] is False, "shutdown flag was never cleared"
        assert _connect(db) is fresh, "fresh generation did not resume pooling"
    finally:
        bus.close_pooled(db)


def test_concurrent_connects_respect_the_cap_and_never_hand_out_closed_handles(tmp_path, monkeypatch):
    """Eight threads churning partitions: every handle stays usable and each pool stays capped."""
    monkeypatch.setenv("SWARM_POOL_MAX_CONNS", "8")
    bus.close_pooled()

    errors: list[BaseException] = []
    barrier = threading.Barrier(8)

    def worker(idx: int) -> None:
        try:
            barrier.wait(15)
            for slot in range(3):
                path = tmp_path / f"w{idx}-{slot}.db"
                conn = _connect(path)
                _assert_usable(conn)
                assert len(bus._pool_map()) <= bus.pool_max_conns()
                bus.close_pooled(path)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(idx,), daemon=True) for idx in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)

    assert not [t for t in threads if t.is_alive()], "pool locking deadlocked a worker"
    assert not errors, errors
    assert len(bus._pool_map()) <= bus.pool_max_conns()
