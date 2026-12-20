"""v25.1 Wave 1.3 -- event-driven claim wait queue.

Covers the shared-repo hand-off between two lanes:

* a worker that claims a task whose paths another live lane leases parks in
  ``claim_waiters`` at ``state='waiting'`` instead of burning turns or failing a
  write (``wait_on_conflict=True`` is the default for ``hive_task(claim)``);
* the holder's release publishes ``claim.released`` on EVENT_HUB, the dispatcher
  acquires the lease for the waiter and wakes it -- with no idle SQLite polling;
* every terminal path is typed and bounded: ``wait_timeout`` on deadline,
  ``wait_cancelled`` / ``waiter_gone`` / ``scope_closed`` / ``step_settled`` when
  the wait can no longer be served, and duplicate registrations collapse;
* ``wait_on_conflict=False`` keeps the previous typed conflict refusal.
"""

from __future__ import annotations

import json
import time

import pytest
from _kit import load

bus = load("bus")
init = load("__init__")
loop_driver = load("loop_driver")
tools = load("tools")
claims_mod = load("_bus.claims")
wake_mod = load("_runner.wake_steer")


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
        return '{"ok": true, "subagent_id": "sa-wait-%d"}' % self._seq


def _reset_wake_state() -> None:
    """Drop cross-test wake/steer bookkeeping the runner keeps in module globals."""
    for attr in ("_RECENT_WAKE_DISPATCH", "_QUEUED_WAKES", "_QUEUED_WAKE_TEXTS", "_REDELIVERY_TIMERS"):
        reg = getattr(loop_driver, attr, None)
        if isinstance(reg, dict):
            reg.clear()
    for attr in ("_COOLDOWN_TIMERS",):
        reg = getattr(loop_driver, attr, None)
        if isinstance(reg, dict):
            reg.clear()


@pytest.fixture()
def wait_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    claims_mod.reset_claim_clock_for_tests()
    _reset_wake_state()
    wake_mod.reset_claim_wait_dispatcher_for_tests()
    ctx = _Ctx({"claims_enforce": "refuse"})
    init.register(ctx)
    tools.set_ctx(ctx)
    conn = bus.connect(db)
    try:
        yield {"tmp": tmp_path, "db": db, "conn": conn, "ctx": ctx}
    finally:
        wake_mod.reset_claim_wait_dispatcher_for_tests()
        _reset_wake_state()
        tools.set_ctx(None)
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        bus.close_pooled(db)


def _open(conn, scope_id: str, owner: str = "prim_wait") -> None:
    bus.scope_open(conn, root_swarm_id=scope_id, owner_session=owner, tier="B", vision_anchor=scope_id, scope_id=scope_id)


def _seats(conn, scope_id: str):
    return {
        str(r["child_session"]): dict(r)
        for r in conn.execute("SELECT * FROM roster WHERE scope_id=?", (scope_id,)).fetchall()
    }


def _claim_holder(conn, scope_id: str, item: str) -> str:
    row = conn.execute(
        "SELECT holder_session FROM claims WHERE scope_id=? AND item=?",
        (scope_id, bus.normalize_claim_item(item)),
    ).fetchone()
    return "" if row is None else str(row["holder_session"] or "")


def _waiters(conn, scope_id: str, state: str = "") -> list[dict]:
    return bus.claim_wait_list(conn, scope_id, state=state, limit=200)


def _wait_until(pred, timeout: float = 5.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(interval)
    return pred()


@pytest.fixture()
def fake_wakes(monkeypatch):
    """Capture dispatcher wakes instead of driving a real runner."""
    calls: list[dict] = []

    def _fake(root_swarm_id, scope_id, target_session, wakeup_text, **kwargs):
        calls.append(
            {
                "root": root_swarm_id,
                "scope_id": scope_id,
                "session": target_session,
                "text": wakeup_text,
                **kwargs,
            }
        )
        return {"ok": True, "woke": True, "mode": "test"}

    monkeypatch.setattr(wake_mod, "wake_teammate", _fake)
    return calls


# --------------------------------------------------------------------------- #
# Bus-level: waiter rows, duplicates, cancellation, expiry
# --------------------------------------------------------------------------- #
def test_wait_register_is_idempotent_and_typed(wait_env):
    conn = wait_env["conn"]
    sid = "sw-wait-dup"
    _open(conn, sid)
    bus.claim_upsert(conn, sid, "src/a.py", "hold_a", ttl=600)

    first = bus.claim_wait_register(conn, sid, "wait_b", ["src/a.py"], holder_session="hold_a", timeout_s=120)
    assert first["ok"] is True and first["waiting"] is True
    assert first["items"] == ["src/a.py"] and len(first["wait_ids"]) == 1
    assert first["duplicates"] == 0

    # A retried claim must not spawn a second waiter, and must not shorten the deadline.
    second = bus.claim_wait_register(conn, sid, "wait_b", ["src/a.py"], holder_session="hold_a", timeout_s=30)
    assert second["wait_ids"] == first["wait_ids"]
    assert second["duplicates"] == 1
    rows = _waiters(conn, sid)
    assert len(rows) == 1
    row = rows[0]
    assert row["state"] == "waiting" and row["waiter_session"] == "wait_b"
    assert row["holder_session"] == "hold_a" and row["item"] == "src/a.py"
    assert row["deadline_ts"] >= first["deadline_ts"] - 0.001
    assert int(conn.execute("SELECT COUNT(*) FROM claim_waiters").fetchone()[0]) == 1


def test_wait_cancel_withdraws_only_its_own_items(wait_env):
    conn = wait_env["conn"]
    sid = "sw-wait-cancel"
    _open(conn, sid)
    bus.claim_upsert(conn, sid, "src/a.py", "hold_a", ttl=600)
    bus.claim_upsert(conn, sid, "src/b.py", "hold_a", ttl=600)
    bus.claim_wait_register(conn, sid, "wait_b", ["src/a.py", "src/b.py"], holder_session="hold_a")

    assert bus.claim_wait_cancel(conn, sid, "wait_b", items=["src/a.py"], reason="wait_declined") == 1
    rows = {r["item"]: r for r in _waiters(conn, sid)}
    assert rows["src/a.py"]["state"] == "cancelled" and rows["src/a.py"]["reason"] == "wait_declined"
    assert rows["src/b.py"]["state"] == "waiting"

    assert bus.claim_wait_cancel(conn, sid, "wait_b", reason="wait_cancelled") == 1
    assert all(r["state"] == "cancelled" for r in _waiters(conn, sid))
    # Idempotent: nothing left to withdraw.
    assert bus.claim_wait_cancel(conn, sid, "wait_b") == 0


def test_wait_expires_with_typed_reason_instead_of_hanging(wait_env, monkeypatch):
    conn = wait_env["conn"]
    sid = "sw-wait-timeout"
    _open(conn, sid)
    bus.claim_upsert(conn, sid, "src/a.py", "hold_a", ttl=600)
    reg = bus.claim_wait_register(conn, sid, "wait_b", ["src/a.py"], holder_session="hold_a", timeout_s=30)
    assert reg["waiting"] is True
    deadline = float(reg["deadline_ts"])

    assert bus.claim_wait_sweep(conn, sid, now=deadline - 1.0) == []
    expired = bus.claim_wait_sweep(conn, sid, now=deadline + 1.0)
    assert len(expired) == 1
    assert expired[0]["state"] == "expired" and expired[0]["reason"] == "wait_timeout"
    assert expired[0]["waiter_session"] == "wait_b"
    # The path stays with its holder: expiry never steals a live lease.
    assert _claim_holder(conn, sid, "src/a.py") == "hold_a"
    assert bus.claim_wait_sweep(conn, sid, now=deadline + 2.0) == []


def test_wait_withdrawn_when_waiter_retires_or_scope_closes(wait_env):
    conn = wait_env["conn"]
    sid = "sw-wait-gone"
    _open(conn, sid)
    bus.roster_upsert(conn, sid, "wait_b", role_name="api", role_profile="coder", parent_session="owner")
    bus.claim_upsert(conn, sid, "src/a.py", "hold_a", ttl=600)
    bus.claim_wait_register(conn, sid, "wait_b", ["src/a.py"], holder_session="hold_a", timeout_s=600)

    bus.roster_retire(conn, sid, "wait_b", summary="done")
    gone = bus.claim_wait_sweep(conn, sid)
    assert [(r["state"], r["reason"]) for r in gone] == [("cancelled", "waiter_gone")]

    other = "sw-wait-scope-closed"
    _open(conn, other)
    bus.claim_upsert(conn, other, "src/a.py", "hold_a", ttl=600)
    bus.claim_wait_register(conn, other, "wait_b", ["src/a.py"], holder_session="hold_a", timeout_s=600)
    conn.execute("UPDATE scopes SET state='closed', closed_ts=? WHERE scope_id=?", (time.time(), other))
    conn.commit()
    closed = bus.claim_wait_sweep(conn, other)
    assert [(r["state"], r["reason"]) for r in closed] == [("cancelled", "scope_closed")]


def test_terminal_wait_rows_are_pruned_after_retention(wait_env):
    conn = wait_env["conn"]
    sid = "sw-wait-prune"
    _open(conn, sid)
    bus.claim_upsert(conn, sid, "src/a.py", "hold_a", ttl=600)
    reg = bus.claim_wait_register(conn, sid, "wait_b", ["src/a.py"], holder_session="hold_a", timeout_s=30)
    bus.claim_wait_sweep(conn, sid, now=float(reg["deadline_ts"]) + 1.0)
    assert len(_waiters(conn, sid)) == 1
    assert bus.claim_wait_prune(conn, now=float(reg["deadline_ts"]) + claims_mod.CLAIM_WAIT_RETENTION_S + 5.0) == 1
    assert _waiters(conn, sid) == []


# --------------------------------------------------------------------------- #
# Release -> acquire -> wake, and no idle polling
# --------------------------------------------------------------------------- #
def test_hub_delivers_only_the_subscribed_claim_events(wait_env):
    """The dispatcher's wake must be typed: board noise must not wake the wait queue."""
    hub = bus.EVENT_HUB
    sub_id, ev = hub.subscribe_sync(None, event_types=wake_mod.CLAIM_WAIT_EVENTS)
    try:
        hub.publish("board.post", root_swarm_id="sw-hub", scope_id="sw-hub", payload={"seq": 1})
        assert ev.is_set() is False
        hub.publish("claim.released", root_swarm_id="sw-hub", scope_id="sw-hub", payload={"item": "src/a.py"})
        assert ev.wait(1.0) is True
        ev.clear()
        hub.publish("claim.expired", scope_id="sw-hub", payload={"item": "src/b.py", "reason": "expire"})
        assert ev.wait(1.0) is True
    finally:
        hub.unsubscribe_sync(sub_id)


def test_release_auto_acquires_and_wakes_the_waiter(wait_env, fake_wakes):
    conn = wait_env["conn"]
    sid = "sw-wait-release"
    _open(conn, sid)
    bus.roster_upsert(conn, sid, "hold_a", role_name="api", role_profile="coder", parent_session="owner")
    bus.roster_upsert(conn, sid, "wait_b", role_name="ui", role_profile="coder", parent_session="owner")
    bus.claim_upsert(conn, sid, "src/a.py", "hold_a", ttl=600)
    reg = bus.claim_wait_register(conn, sid, "wait_b", ["src/a.py"], holder_session="hold_a", timeout_s=120)
    wake_mod.arm_claim_wait(sid, db_path=wait_env["db"], deadline_ts=float(reg["deadline_ts"]), items=["src/a.py"])

    assert _claim_holder(conn, sid, "src/a.py") == "hold_a"
    bus.claim_release(conn, sid, "src/a.py", "hold_a")

    assert _wait_until(lambda: _claim_holder(conn, sid, "src/a.py") == "wait_b"), "waiter never acquired the lease"
    assert _wait_until(lambda: fake_wakes), "waiter was never woken"
    assert fake_wakes[-1]["session"] == "wait_b"
    assert fake_wakes[-1]["reason"] == "claim_released"
    assert "Lease acquired" in fake_wakes[-1]["text"] and "src/a.py" in fake_wakes[-1]["text"]
    rows = _waiters(conn, sid)
    assert [r["state"] for r in rows] == ["fulfilled"]
    assert rows[0]["reason"] == "claim_released"


def test_two_waiters_are_served_fifo_one_lease_per_holder(wait_env, fake_wakes):
    conn = wait_env["conn"]
    sid = "sw-wait-two"
    _open(conn, sid)
    bus.claim_upsert(conn, sid, "src/a.py", "hold_a", ttl=600)
    bus.claim_wait_register(conn, sid, "wait_b", ["src/a.py"], holder_session="hold_a", timeout_s=120)
    bus.claim_wait_register(conn, sid, "wait_c", ["src/a.py"], holder_session="hold_a", timeout_s=120)
    wake_mod.arm_claim_wait(sid, db_path=wait_env["db"], deadline_ts=time.time() + 120.0)

    bus.claim_release(conn, sid, "src/a.py", "hold_a")
    assert _wait_until(lambda: _claim_holder(conn, sid, "src/a.py") in ("wait_b", "wait_c"))
    first = _claim_holder(conn, sid, "src/a.py")
    assert first == "wait_b"  # oldest waiter wins the lease
    assert _wait_until(lambda: len(fake_wakes) == 1)
    assert fake_wakes[0]["session"] == "wait_b"

    # The second waiter keeps waiting (typed), and is served on the next release.
    remaining = [r for r in _waiters(conn, sid) if r["state"] == "waiting"]
    assert [r["waiter_session"] for r in remaining] == ["wait_c"]
    bus.claim_release(conn, sid, "src/a.py", "wait_b")
    assert _wait_until(lambda: _claim_holder(conn, sid, "src/a.py") == "wait_c")
    assert _wait_until(lambda: len(fake_wakes) == 2)
    assert fake_wakes[1]["session"] == "wait_c"


def test_dispatcher_does_not_poll_while_idle(wait_env, fake_wakes):
    conn = wait_env["conn"]
    sid = "sw-wait-nopoll"
    _open(conn, sid)
    bus.claim_upsert(conn, sid, "src/a.py", "hold_a", ttl=600)
    # Nothing armed: the thread blocks on the hub event with NO timeout at all.
    disp = wake_mod.claim_wait_dispatcher()
    assert disp._next_timeout() is None

    reg = bus.claim_wait_register(conn, sid, "wait_b", ["src/a.py"], holder_session="hold_a", timeout_s=120)
    wake_mod.arm_claim_wait(sid, db_path=wait_env["db"], deadline_ts=float(reg["deadline_ts"]))
    assert _wait_until(lambda: wake_mod.claim_wait_dispatcher_snapshot().get("drains", 0) >= 1)
    ticks_after_arm = wake_mod.claim_wait_dispatcher_snapshot()["ticks"]

    # Half a second of a genuinely idle queue must not re-read SQLite at all.
    time.sleep(0.5)
    snap = wake_mod.claim_wait_dispatcher_snapshot()
    assert snap["ticks"] == ticks_after_arm
    assert snap["drains"] <= 2
    assert fake_wakes == []
    # The armed deadline is far away, so the wait itself is bounded by the
    # cross-process safety interval, not by a poll tick.
    assert disp._next_timeout() > 1.0


def test_timeout_wakes_the_parked_worker_with_a_typed_reason(wait_env, fake_wakes, monkeypatch):
    conn = wait_env["conn"]
    sid = "sw-wait-timeout-wake"
    _open(conn, sid)
    bus.roster_upsert(conn, sid, "wait_b", role_name="ui", role_profile="coder", parent_session="owner")
    bus.claim_upsert(conn, sid, "src/a.py", "hold_a", ttl=600)
    reg = bus.claim_wait_register(conn, sid, "wait_b", ["src/a.py"], holder_session="hold_a", timeout_s=120)
    # Force the deadline into the near future instead of sleeping out a lease TTL.
    near = time.time() + 0.25
    conn.execute("UPDATE claim_waiters SET deadline_ts=? WHERE wait_id=?", (near, int(reg["wait_ids"][0])))
    conn.commit()
    wake_mod.arm_claim_wait(sid, db_path=wait_env["db"], deadline_ts=near, items=["src/a.py"])

    assert _wait_until(lambda: fake_wakes, timeout=6.0), "timeout never fired"
    assert fake_wakes[-1]["reason"] == "claim_wait_timeout"
    assert "timed out" in fake_wakes[-1]["text"]
    rows = _waiters(conn, sid)
    assert [(r["state"], r["reason"]) for r in rows] == [("expired", "wait_timeout")]
    assert _claim_holder(conn, sid, "src/a.py") == "hold_a"


def test_unwakeable_waiter_never_strands_the_acquired_lease(wait_env, monkeypatch):
    conn = wait_env["conn"]
    sid = "sw-wait-nowake"
    _open(conn, sid)
    bus.claim_upsert(conn, sid, "src/a.py", "hold_a", ttl=600)
    reg = bus.claim_wait_register(conn, sid, "wait_b", ["src/a.py"], holder_session="hold_a", timeout_s=120)

    monkeypatch.setattr(wake_mod, "wake_teammate", lambda *a, **k: {"ok": False, "error": "no live runner"})
    bus.claim_release(conn, sid, "src/a.py", "hold_a")
    wake_mod.arm_claim_wait(sid, db_path=wait_env["db"], deadline_ts=float(reg["deadline_ts"]))
    assert _wait_until(lambda: _waiters(conn, sid)[0]["state"] == "fulfilled")
    # Wake failed -> the freshly acquired lease is handed back instead of blocking the swarm.
    assert _wait_until(lambda: _claim_holder(conn, sid, "src/a.py") == "")
    assert wake_mod.claim_wait_dispatcher_snapshot()["wake_failed"] >= 1


# --------------------------------------------------------------------------- #
# Tool-level: two workers, claim -> park -> release -> wake
# --------------------------------------------------------------------------- #
def _two_lane_scope(conn, sid: str, path: str = "src/shared.py") -> tuple[int, int]:
    _open(conn, sid, "owner_w")
    bus.roster_upsert(conn, sid, "hold_a", role_name="api", role_profile="coder", parent_session="owner_w")
    bus.roster_upsert(conn, sid, "wait_b", role_name="ui", role_profile="coder", parent_session="owner_w")
    step_a = bus.step_create(conn, sid, name="api", role_profile="coder", work_packet={"objective": "API", "allowed_paths": [path]})
    step_b = bus.step_create(conn, sid, name="ui", role_profile="coder", work_packet={"objective": "UI", "allowed_paths": [path]})
    return int(step_a), int(step_b)


def test_hive_task_claim_parks_on_conflict_and_release_wakes(wait_env):
    conn = wait_env["conn"]
    sid = "sw-wait-tool"
    step_a, step_b = _two_lane_scope(conn, sid)

    claim_a = json.loads(tools.hive_task({"action": "claim", "scope_id": sid, "task": str(step_a)}, session_id="hold_a"))
    assert claim_a["ok"] is True and claim_a.get("waiting") is not True
    assert _claim_holder(conn, sid, "src/shared.py") == "hold_a"

    claim_b = json.loads(tools.hive_task({"action": "claim", "scope_id": sid, "task": str(step_b)}, session_id="wait_b"))
    assert claim_b["ok"] is True and claim_b["claimed"] is True
    assert claim_b["waiting"] is True and claim_b["parked"] is True
    assert claim_b["status"] == "waiting" and claim_b["paths"] == []
    assert claim_b["wait_items"] == ["src/shared.py"]
    assert claim_b["holder"] == "hold_a"
    # Zero-token park: the lane is parked, not busy, and holds no rival lease.
    assert _seats(conn, sid)["wait_b"]["state"] == "waiting"
    assert _claim_holder(conn, sid, "src/shared.py") == "hold_a"
    waiting_rows = _waiters(conn, sid, state="waiting")
    assert len(waiting_rows) == 1 and waiting_rows[0]["waiter_session"] == "wait_b"
    assert waiting_rows[0]["step_id"] == step_b

    # A parked worker that touches the same path again must not duplicate the waiter.
    again = json.loads(
        tools.hive_task(
            {
                "action": "lease",
                "scope_id": sid,
                "op": "renew",
                "paths": ["src/shared.py"],
                "wait_on_conflict": True,
            },
            session_id="wait_b",
        )
    )
    assert again["ok"] is True and again["waiting"] is True
    assert len(_waiters(conn, sid, state="waiting")) == 1

    rel = json.loads(
        tools.hive_task({"action": "lease", "scope_id": sid, "op": "release", "paths": ["src/shared.py"]}, session_id="hold_a")
    )
    assert rel["ok"] is True

    assert _wait_until(lambda: _claim_holder(conn, sid, "src/shared.py") == "wait_b"), "auto-acquire never happened"
    assert _wait_until(lambda: _seats(conn, sid)["wait_b"]["state"] == "active"), "waiter was never woken"
    assert int(_seats(conn, sid)["wait_b"]["wake_count"] or 0) >= 1
    rows = _waiters(conn, sid)
    assert [r["state"] for r in rows] == ["fulfilled"]

    status = json.loads(tools.hive_task({"action": "lease", "scope_id": sid, "op": "wait_status"}, session_id="wait_b"))
    assert status["ok"] is True and status["waiting"] is False
    assert status["count"] == 1


def test_hive_task_claim_without_wait_keeps_the_typed_conflict(wait_env):
    conn = wait_env["conn"]
    sid = "sw-wait-declined"
    step_a, step_b = _two_lane_scope(conn, sid)
    tools.hive_task({"action": "claim", "scope_id": sid, "task": str(step_a)}, session_id="hold_a")

    claim_b = json.loads(
        tools.hive_task(
            {"action": "claim", "scope_id": sid, "task": str(step_b), "wait_on_conflict": False},
            session_id="wait_b",
        )
    )
    assert claim_b["ok"] is True and claim_b["claimed"] is True
    assert claim_b.get("waiting") is not True
    cw = claim_b["claim_wait"]
    assert cw["waiting"] is False and cw["error_code"] == "claim_conflict"
    assert cw["items"] == ["src/shared.py"]
    assert _waiters(conn, sid, state="waiting") == []
    assert _seats(conn, sid)["wait_b"]["state"] == "active"


def test_cancel_and_wait_cancel_withdraw_the_queue(wait_env):
    conn = wait_env["conn"]
    sid = "sw-wait-cancel-tool"
    step_a, step_b = _two_lane_scope(conn, sid)
    tools.hive_task({"action": "claim", "scope_id": sid, "task": str(step_a)}, session_id="hold_a")
    parked = json.loads(tools.hive_task({"action": "claim", "scope_id": sid, "task": str(step_b)}, session_id="wait_b"))
    assert parked["waiting"] is True

    out = json.loads(tools.hive_task({"action": "lease", "scope_id": sid, "op": "wait_cancel"}, session_id="wait_b"))
    assert out["ok"] is True and out["withdrawn"] == 1
    assert _waiters(conn, sid, state="waiting") == []

    # A fresh wait (the worker keeps touching the path) then a coordinator cancel:
    # the step's waiters must be withdrawn with the task, not left to time out.
    reparked = json.loads(
        tools.hive_task(
            {
                "action": "lease",
                "scope_id": sid,
                "op": "renew",
                "paths": ["src/shared.py"],
                "wait_on_conflict": True,
            },
            session_id="wait_b",
        )
    )
    assert reparked["waiting"] is True
    cancelled = json.loads(
        tools.hive_task({"action": "cancel", "scope_id": sid, "task": str(step_b), "summary": "hand off"}, session_id="owner_w")
    )
    assert cancelled["ok"] is True
    assert _waiters(conn, sid, state="waiting") == []


def test_wait_renew_parks_a_touching_writer(wait_env):
    conn = wait_env["conn"]
    sid = "sw-wait-renew"
    step_a, step_b = _two_lane_scope(conn, sid)
    bus.step_claim_cas(conn, sid, "wait_b", role_name="ui", step_id=step_b)
    bus.claim_upsert(conn, sid, "src/shared.py", "hold_a", ttl=600)

    res = json.loads(
        tools.hive_task(
            {
                "action": "lease",
                "scope_id": sid,
                "op": "renew",
                "paths": ["src/shared.py"],
                "wait_on_conflict": True,
                "wait_timeout_s": 60,
            },
            session_id="wait_b",
        )
    )
    assert res["ok"] is True and res["waiting"] is True
    assert res["renewed"] == [] and res["wait_items"] == ["src/shared.py"]
    rows = _waiters(conn, sid, state="waiting")
    assert len(rows) == 1 and rows[0]["step_id"] == step_b
    assert _seats(conn, sid)["wait_b"]["state"] == "waiting"
