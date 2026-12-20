"""v25 SCALE-04 wall-clock fragility and scale residuals.

Covers:
* SCALE-04 (P1): leases are decided by monotonic elapsed time, so a +1801s clock step can
  neither reap a live 1800s lease nor let another holder take the path, and a future-dated
  roster heartbeat can no longer silence zombie recovery. A backward step delays expiry but
  never steals, and real elapsed time still expires leases (no permanent-stall regression).
* SCALE-01 tail latency: writers queue per database file instead of racing SQLite's busy
  handler, so a 64-thread mixed burst enters the retry/backoff path zero times.
* SCALE-02 residual: a per-holder fair share stops one agent from taking every path while
  another holder competes, without capping how many workers may exist.
* SCALE-08 residual: one sweep pass is bounded by a monotonic budget and resumes from a
  cursor, so a large partition is swept across ticks instead of overrunning the poll window.
"""

from __future__ import annotations

import os
import threading
import time

import pytest
from _kit import load

bus = load("bus")
init = load("__init__")
loop_driver = load("loop_driver")
tools = load("tools")
watchdog = load("watchdog")
claims_mod = load("_bus.claims")
pool_mod = load("_bus.pool")
sweep_mod = load("_watchdog.sweep")
state_mod = load("_watchdog.state")


class _Ctx:
    """Minimal PluginContext stand-in (registration + fake wakes)."""

    def __init__(self, config: dict | None = None) -> None:
        self.config = dict(config or {})
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self._seq = 0

    def register_tool(self, *, name, toolset="", schema=None, handler=None, **_kw):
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
        return None

    def on_unload(self, fn):
        return None

    def session_cwd(self) -> str:
        return ""

    def get_config(self, key, default=None):
        return self.config.get(key, default)

    def inject_message(self, content, *, session_key="", **_kw):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self._seq += 1
        return '{"ok": true, "subagent_id": "sa-scale-%d"}' % self._seq


@pytest.fixture()
def scale_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)
    watchdog.reset_state_for_tests()
    _reset_clock_bookkeeping()
    loop_driver.reset_runtime_for_start()
    ctx = _Ctx({"claims_enforce": "refuse"})
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    conn = bus.connect(db)
    try:
        yield {"tmp": tmp_path, "db": db, "conn": conn, "ctx": ctx}
    finally:
        watchdog.reset_state_for_tests()
        _reset_clock_bookkeeping()
        tools.set_ctx(None)
        watchdog.set_plugin_ctx(None)
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        bus.close_pooled(db)


def _open(conn, scope_id: str, owner: str = "owner") -> None:
    bus.scope_open(conn, root_swarm_id=scope_id, owner_session=owner, tier="B", vision_anchor=scope_id, scope_id=scope_id)


def _row(conn, scope_id: str, item: str):
    return conn.execute(
        "SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND item=?",
        (scope_id, bus.normalize_claim_item(item)),
    ).fetchone()


# ---------------------------------------------------------------------------
# SCALE-04: leases must not be stolen by a clock step
# ---------------------------------------------------------------------------
def test_forward_clock_step_keeps_a_live_lease_and_blocks_takeover(scale_env, monkeypatch):
    """+1801s step: a live 1800s lease is not swept, not stolen, and keeps ~1800s of life."""
    conn = scale_env["conn"]
    sid = "sw-v25-clock-fwd"
    _open(conn, sid, "owner_fwd")
    wall = time.time()
    granted = bus.claim_upsert(conn, sid, "src/live.py", "holder_a", ttl=1800)
    assert granted["ok"] is True and granted["lease_gen"] == 1

    monkeypatch.setattr(bus, "_now", lambda: wall + 1801.0)  # NTP/CMOS correction forward

    assert bus.sweep_expired_claims(conn, sid) == 0
    row = _row(conn, sid, "src/live.py")
    assert row["holder_session"] == "holder_a" and int(row["lease_gen"]) == 1

    steal = bus.claim_upsert(conn, sid, "src/live.py", "holder_b", ttl=1800)
    assert steal["ok"] is False and steal["held_by"] == "holder_a"
    live = bus.open_claims(conn, sid)
    assert len(live) == 1 and live[0]["holder_session"] == "holder_a"
    assert bus.claim_renew(conn, sid, "src/live.py", "holder_a", ttl=1800)["ok"] is True

    # The saved lease republished its deadline in the stepped epoch, so a fresh reader
    # sees roughly the life it has left instead of an already-expired stamp.
    assert float(row["expires_ts"]) >= wall + 1801.0 + 1790.0


def test_lease_still_expires_once_the_republished_deadline_passes(scale_env, monkeypatch):
    """The step guard is not a permanent exemption: the lease dies when its deadline passes."""
    conn = scale_env["conn"]
    sid = "sw-v25-clock-deadline"
    _open(conn, sid, "owner_dl")
    wall = time.time()
    bus.claim_upsert(conn, sid, "src/timed.py", "holder_a", ttl=1800)
    monkeypatch.setattr(bus, "_now", lambda: wall + 1801.0)
    assert bus.sweep_expired_claims(conn, sid) == 0
    deadline = float(_row(conn, sid, "src/timed.py")["expires_ts"])

    # Clock and projection now agree (the sweep adopted the corrected epoch); one second
    # past the republished deadline the lease is released and the path is claimable.
    monkeypatch.setattr(bus, "_now", lambda: deadline + 1.0)
    monkeypatch.setattr(claims_mod, "_PROJ_WALL_BASE", deadline + 1.0)
    monkeypatch.setattr(claims_mod, "_PROJ_MONO_BASE", time.monotonic())
    assert bus.sweep_expired_claims(conn, sid) == 1
    row = _row(conn, sid, "src/timed.py")
    assert row["holder_session"] == "" and int(row["lease_gen"]) == 2
    assert bus.claim_upsert(conn, sid, "src/timed.py", "holder_b", ttl=1800)["ok"] is True


def test_backward_clock_step_never_steals_and_expiry_follows_elapsed_time(scale_env, monkeypatch):
    """-3600s step: a live lease is not reaped early and cannot be taken; it dies at its stamp."""
    conn = scale_env["conn"]
    sid = "sw-v25-clock-back"
    _open(conn, sid, "owner_back")
    wall = time.time()
    bus.claim_upsert(conn, sid, "src/back.py", "holder_a", ttl=600)
    deadline = float(_row(conn, sid, "src/back.py")["expires_ts"])

    # A backward step can only make a lease look younger: it is never reaped early and a
    # competing holder still cannot take the path.
    monkeypatch.setattr(bus, "_now", lambda: wall - 3600.0)
    assert bus.sweep_expired_claims(conn, sid) == 0
    assert _row(conn, sid, "src/back.py")["holder_session"] == "holder_a"
    steal = bus.claim_upsert(conn, sid, "src/back.py", "holder_b", ttl=600)
    assert steal["ok"] is False and steal["held_by"] == "holder_a"

    # Expiry follows the stamped deadline (no permanent stall): once the corrected clock
    # reaches it, the lease is released exactly once.
    monkeypatch.setattr(bus, "_now", lambda: deadline + 1.0)
    monkeypatch.setattr(claims_mod, "_PROJ_WALL_BASE", deadline + 1.0)
    monkeypatch.setattr(claims_mod, "_PROJ_MONO_BASE", time.monotonic())
    assert bus.sweep_expired_claims(conn, sid) == 1
    row = _row(conn, sid, "src/back.py")
    assert row["holder_session"] == "" and int(row["lease_gen"]) == 2


def test_absurd_future_lease_stamp_is_reaped_so_nothing_holds_a_path_forever(scale_env):
    """A deadline beyond MAX_CLAIM_TTL + skew (foreign/corrupt epoch) is stale, not honoured."""
    conn = scale_env["conn"]
    sid = "sw-v25-clock-horizon"
    _open(conn, sid, "owner_h")
    bus.claim_upsert(conn, sid, "src/forever.py", "holder_a", ttl=600)
    item = bus.normalize_claim_item("src/forever.py")
    conn.execute("UPDATE claims SET expires_ts=? WHERE scope_id=? AND item=?", (time.time() + 10_000_000.0, sid, item))
    conn.commit()
    assert bus.sweep_expired_claims(conn, sid) == 1
    assert _row(conn, sid, "src/forever.py")["holder_session"] == ""


# ---------------------------------------------------------------------------
# SCALE-04: watchdog stall ages
# ---------------------------------------------------------------------------
def _zombie_actions(acts):
    return [a for a in acts if str(a.get("rule") or "") == "zombie_active_member"]


def _reset_clock_bookkeeping() -> None:
    """Reset per-process clock bookkeeping if this build has it (keeps the tests red on old code)."""
    for mod, attr in ((claims_mod, "reset_claim_clock_for_tests"), (state_mod, "reset_heartbeat_anchors")):
        fn = getattr(mod, attr, None)
        if callable(fn):
            fn()


def _db_key(conn) -> str:
    fn = getattr(sweep_mod, "_sweep_db_key", None)
    return str(fn(conn)) if callable(fn) else ""


def _seed_member(conn, sid, session, *, now, started, seen, pid=None, boot=None):
    bus.roster_upsert(conn, sid, session, role_name=session, role_profile="coder", parent_session="coord")
    conn.execute(
        "UPDATE roster SET state='active', owner_pid=?, boot_epoch_id=?, started_ts=?, last_seen_ts=?"
        " WHERE scope_id=? AND child_session=?",
        (os.getpid() if pid is None else pid, bus.BOOT_EPOCH_ID if boot is None else boot, started, seen, sid, session),
    )
    conn.commit()


def test_future_dated_heartbeat_no_longer_silences_zombie_recovery(scale_env):
    """SCALE-04 probe: last_seen_ts = now+600 on an alive pid must be recovered at now."""
    conn, ctx = scale_env["conn"], scale_env["ctx"]
    sid = "sw-v25-zombie-future"
    now = time.time()
    _open(conn, sid, "owner_z")
    bus.roster_upsert(conn, sid, "coord", role_name="coordinator", role_profile="coordinator", parent_session="owner_z")
    bus.roster_park(conn, sid, "coord", next_state="waiting")
    conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (now - 200.0, sid))
    conn.commit()
    _seed_member(conn, sid, "z_hung", now=now, started=now - 300.0, seen=now + 600.0)

    acts = watchdog.run_once(conn, ctx=ctx, now=now, runtime_snapshot={}, live_activity={})
    assert _zombie_actions(acts), acts
    assert bus.member_row(conn, sid, "z_hung")["state"] == "waiting"


def test_forward_step_does_not_zombify_a_live_member_but_real_time_still_does(scale_env, monkeypatch):
    """Monotonic heartbeat anchors: a +1801s step cannot reap a live member, elapsed time can."""
    conn, ctx = scale_env["conn"], scale_env["ctx"]
    sid = "sw-v25-zombie-live"
    wall = time.time()
    _open(conn, sid, "owner_live")
    bus.roster_upsert(conn, sid, "coord", role_name="coordinator", role_profile="coordinator", parent_session="owner_live")
    bus.roster_park(conn, sid, "coord", next_state="waiting")
    conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (wall - 200.0, sid))
    conn.commit()
    _seed_member(conn, sid, "w_live", now=wall, started=wall - 300.0, seen=wall - 5.0)

    # Live clock pass: the watchdog observes and anchors this heartbeat.
    assert _zombie_actions(watchdog.run_once(conn, ctx=ctx, runtime_snapshot={}, live_activity={})) == []

    # +1801s wall step. Naive age would be 1806s > the 45s zombie threshold.
    monkeypatch.setattr(sweep_mod.time, "time", lambda: wall + 1801.0)
    assert _zombie_actions(watchdog.run_once(conn, ctx=ctx, runtime_snapshot={}, live_activity={})) == []
    assert bus.member_row(conn, sid, "w_live")["state"] == "active"

    # ... while the anchor keeps ageing on the monotonic clock: 60s of real silence recovers it.
    real_mono = time.monotonic
    monkeypatch.setattr(state_mod.time, "monotonic", lambda: real_mono() + 60.0)
    acts = watchdog.run_once(conn, ctx=ctx, runtime_snapshot={}, live_activity={})
    assert _zombie_actions(acts), acts
    assert bus.member_row(conn, sid, "w_live")["state"] == "waiting"


# ---------------------------------------------------------------------------
# SCALE-02 residual: per-holder claim fairness (no worker cap)
# ---------------------------------------------------------------------------
def test_per_holder_fair_share_stops_a_path_hog_without_capping_workers(scale_env):
    conn = scale_env["conn"]
    sid = "sw-v25-fair"
    _open(conn, sid, "owner_fair")

    # A solo holder is never capped: there is nobody to starve.
    for i in range(40):
        assert bus.claim_upsert(conn, sid, f"src/solo_{i:02d}.py", "solo")["ok"] is True

    # A competing holder appears ...
    assert bus.claim_upsert(conn, sid, "src/rival.py", "rival")["ok"] is True

    # ... so the hog may no longer *grow* past its fair share of the group's live leases.
    refused = bus.claim_upsert(conn, sid, "src/solo_extra.py", "solo")
    assert refused["ok"] is False and refused["error_code"] == "claim_quota"
    assert refused["held"] == 40 and refused["group_live"] == 41
    assert refused["quota"] == max(claims_mod.CLAIM_FAIR_FLOOR, int(refused["quota"]))
    assert refused["other_holders_live"] == 1
    assert _row(conn, sid, "src/solo_extra.py") is None

    # Renewing what it already holds and releasing paths both stay allowed.
    assert bus.claim_upsert(conn, sid, "src/solo_00.py", "solo")["ok"] is True
    assert bus.claim_release(conn, sid, "src/solo_00.py", "solo")["ok"] is True

    # The rival grows inside its own share and total worker count is untouched.
    for i in range(5):
        assert bus.claim_upsert(conn, sid, f"src/rival_{i}.py", "rival")["ok"] is True
    assert len({c["holder_session"] for c in bus.open_claims(conn, sid)}) == 2


# ---------------------------------------------------------------------------
# SCALE-01 residual: fair write admission, jittered bounded backoff
# ---------------------------------------------------------------------------
def test_concurrent_writers_queue_instead_of_retrying_and_stay_bounded(scale_env, monkeypatch):
    conn = scale_env["conn"]
    sid = "sw-v25-admit"
    _open(conn, sid, "owner_adm")

    backoffs: list[tuple] = []
    monkeypatch.setattr(pool_mod, "_backoff_sleep", lambda *a, **k: backoffs.append(a) or 0.0)

    n_threads, rounds = 64, 2
    barrier = threading.Barrier(n_threads)
    errors: list[BaseException] = []
    latencies: list[float] = []
    lock = threading.Lock()

    def _worker(i: int) -> None:
        c = bus.connect(scale_env["db"])
        try:
            barrier.wait(timeout=30.0)
            for k in range(rounds):
                t0 = time.perf_counter()
                bus.roster_upsert(c, sid, f"w{i:03d}", role_name=f"w{i:03d}", role_profile="coder", parent_session="owner_adm")
                bus.post_msg(c, sid, f"w{i:03d}", f"w{i:03d}", "info", f"m{i}-{k}", parse_mentions=False)
                bus.claim_upsert(c, sid, f"src/mod_{i:03d}.py", f"w{i:03d}", ttl=600)
                with lock:
                    latencies.append(time.perf_counter() - t0)
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)
        finally:
            bus.close_pooled(scale_env["db"])

    started = time.perf_counter()
    threads = [threading.Thread(target=_worker, args=(i,), daemon=True) for i in range(n_threads)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=120.0)
    wall = time.perf_counter() - started

    assert errors == []
    assert len(latencies) == n_threads * rounds
    assert backoffs == [], f"fair admission must prevent SQLITE_BUSY retries, saw {backoffs!r}"
    p95 = sorted(latencies)[int(len(latencies) * 0.95) - 1]
    assert p95 < 1.5, f"p95 {p95 * 1000:.0f}ms for 3 ops behind {n_threads - 1} queued writers"
    assert wall < 30.0
    assert int(conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id=?", (sid,)).fetchone()[0]) == n_threads * rounds


def test_backoff_is_full_jitter_and_budget_bounded(monkeypatch):
    """Sleeps are drawn uniformly inside the ceiling and can never exceed the retry budget."""
    slept: list[float] = []
    monkeypatch.setattr(pool_mod.time, "sleep", lambda s: slept.append(s))
    for attempt in range(12):
        pool_mod._backoff_sleep(attempt, base_s=0.01, cap_s=0.5)
    assert len(slept) == 12
    assert max(slept) <= 0.5
    assert all(s >= 0.0 for s in slept)
    # jitter really is jitter: the ceiling is not the value for every attempt
    monkeypatch.setattr(pool_mod.random, "uniform", lambda a, b: b)
    assert pool_mod._backoff_sleep(0, base_s=0.01, cap_s=0.5) == pytest.approx(0.01)
    assert pool_mod._backoff_sleep(4, base_s=0.01, cap_s=0.5) == pytest.approx(0.16)
    assert pool_mod._backoff_sleep(9, base_s=0.01, cap_s=0.5) == pytest.approx(0.5)
    assert pool_mod._backoff_sleep(9, base_s=0.01, cap_s=0.5, remaining_s=0.02) == pytest.approx(0.02)


# ---------------------------------------------------------------------------
# SCALE-08 residual: bounded sweep pass with a resume cursor
# ---------------------------------------------------------------------------
def test_sweep_pass_is_time_bounded_and_resumes_from_a_cursor(scale_env, monkeypatch):
    conn, ctx = scale_env["conn"], scale_env["ctx"]
    scope_ids = [f"sw-v25-budget-{i:02d}" for i in range(12)]
    base = time.time()
    for i, sid in enumerate(scope_ids):
        bus.scope_open(conn, root_swarm_id=sid, owner_session=f"own_{i}", tier="B", vision_anchor=sid, scope_id=sid)
        conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (base - 600.0 + i, sid))
        conn.commit()

    real_run_scope = sweep_mod._run_scope
    visited: list[str] = []

    def _spy(conn_, scope, root_scope, **kwargs):
        visited.append(str(scope["scope_id"]))
        time.sleep(0.01)
        return real_run_scope(conn_, scope, root_scope, **kwargs)

    monkeypatch.setattr(sweep_mod, "_run_scope", _spy)
    db_key = _db_key(conn)
    state_mod.sweep_cursor_set(db_key, None)

    started = time.perf_counter()
    watchdog.run_once(conn, ctx=ctx, now=base, budget_s=0.02, runtime_snapshot={}, live_activity={})
    elapsed = time.perf_counter() - started

    # Bounded: one pass costs about one visit, not all twelve.
    assert elapsed < 0.5, f"sweep overran its budget: {elapsed:.3f}s"
    assert 1 <= len(visited) < len(scope_ids)
    assert state_mod._STATS["sweep_truncated"] is True
    assert state_mod.sweep_cursor_get(db_key) is not None

    first_pass = list(visited)
    assert first_pass == scope_ids[: len(first_pass)]

    # Every later pass continues *after* the cursor, and the union still covers every scope.
    for _ in range(40):
        watchdog.run_once(conn, ctx=ctx, now=base, budget_s=0.02, runtime_snapshot={}, live_activity={})
        if state_mod.sweep_cursor_get(db_key) is None:
            break
    assert state_mod.sweep_cursor_get(db_key) is None
    assert set(visited) == set(scope_ids)
    # No scope was re-visited before the pass wrapped around.
    assert visited[: len(scope_ids)] == scope_ids

    # The next full pass starts again from the top (round-robin, no starvation).
    visited.clear()
    watchdog.run_once(conn, ctx=ctx, now=base, budget_s=5.0, runtime_snapshot={}, live_activity={})
    assert visited == scope_ids


def test_sweep_budget_defaults_inside_the_poll_interval(scale_env):
    """The shipped budget must leave headroom inside POLL_DEFAULT_S."""
    budget = getattr(state_mod, "SWEEP_BUDGET_S", None)
    assert budget is not None, "watchdog has no bounded sweep budget"
    assert budget < state_mod.POLL_DEFAULT_S
    assert state_mod.sweep_budget_s(None) == budget
