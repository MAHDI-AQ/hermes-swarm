"""v27 Wave 4A backend — silent-bug elimination, lifecycle plumbings and self-observability.

Covers the parts of Wave 4A that live in the bus/hub/board layers:

* SILENT-01 — a malformed ``config.yaml`` is reported as ``parse_error`` with line/column and a
  bounded internal-warning counter instead of a silent ``return {}``.
* SILENT-02 + LIFE2-10 — ``worktrees`` rows are written/cleaned/reconciled and store bus-relative
  paths so a ``$HERMES_HOME`` migration keeps working.
* SILENT-06 — a fork records a real 40-hex commit SHA (historical when it can be reconstructed).
* SILENT-07 — ``scope.*`` / ``escalation.*`` / ``board.*`` events survive queue pressure and a real
  loss is flagged with ``resync`` for WS/SSE clients.
* LIFE2-02 — the repository lock is self-contained (state / owner_pid / boot epoch) and survives a
  missed catalog sync.
* LIFE2-03/08 — a clean warm worktree is rebased onto a moved base on reopen.
* OBS-04 — partial streamed token estimates are flushed when a turn is cancelled.
* OBS-05 — the projection explains "why is nothing moving?".
* OBS-07 — flamegraph control-flow edges + retry spans.
* OBS-09 — per-scope metrics (recorded + derived).

No LLM calls, no network; git tests skip cleanly when git is unavailable.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
hub_core = load("_hub.core")
hub_stream = load("_hub.live_stream")
hub_telemetry = load("_hub.telemetry")
bus_lineage = load("_bus.lineage")
hooks_config = load("_hooks.config")
projection = load("_board.projection")

HAS_GIT = shutil.which("git") is not None
needs_git = pytest.mark.skipif(not HAS_GIT, reason="git is not installed")


# ── fixtures / helpers ───────────────────────────────────────────────────────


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
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    conn = bus.connect(db)
    yield SimpleNamespace(tmp=tmp_path, conn=conn, db=db, home=home)
    with contextlib.suppress(Exception):
        bus.close_lineage_writer()
    bus.close_pooled(db)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"
    return proc.stdout.strip()


def _commit(repo: Path, name: str, body: str) -> str:
    (repo / name).write_text(body, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(
        repo,
        "-c", "user.email=wave4a@example.test",
        "-c", "user.name=Wave4A",
        "commit", "-m", body,
    )
    return _git(repo, "rev-parse", "HEAD")


def _scope(conn, scope_id: str = "sw-w4a", *, loop_spec: dict | None = None, goal: str = "wave 4a"):
    return bus.scope_open(
        conn,
        scope_id=scope_id,
        root_swarm_id=scope_id,
        owner_session="sess-owner",
        tier="A",
        vision_anchor={"goal": goal},
        loop_spec=loop_spec or {},
    )


# ── SILENT-01: honest YAML status + internal warning telemetry ───────────────


def test_malformed_yaml_is_a_typed_parse_error_with_line_column(env, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(env.home))
    cfg = env.home / "config.yaml"
    cfg.write_text("plugins:\n  hermes-swarm:\n    config: [oops\n", encoding="utf-8")
    hooks_config.reset_internal_warnings()

    overrides = hooks_config._read_yaml_plugin_overrides()

    assert overrides == {}  # safe defaults, no crash
    dep = hooks_config.dependency_status()
    assert dep["pyyaml"] == "parse_error"
    err = dep["config_parse_error"]
    assert isinstance(err, dict)
    assert err["error_code"] == "config_parse_error"
    assert int(err["line"]) >= 1 and int(err["column"]) >= 1
    assert err["problem"]
    warn = hooks_config.internal_warnings()
    assert warn["by_area"].get("config:yaml_parse_error") == 1

    # A fixed file clears the error and returns to "ok".
    cfg.write_text("plugins:\n  hermes-swarm:\n    config:\n      max_spawn_depth: 4\n", encoding="utf-8")
    assert hooks_config._read_yaml_plugin_overrides() == {"max_spawn_depth": 4}
    assert hooks_config.dependency_status()["pyyaml"] == "ok"
    assert hooks_config.yaml_parse_error() is None


def test_absent_config_yaml_is_ok_not_unknown(env, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(env.home))
    assert hooks_config._read_yaml_plugin_overrides() == {}
    assert hooks_config.dependency_status()["pyyaml"] == "ok"


# ── SILENT-07: protected events + resync marker ──────────────────────────────


def test_protected_events_are_never_dropped_for_a_stream_delta():
    q: asyncio.Queue = asyncio.Queue(maxsize=2)
    q.put_nowait({"type": "stream.delta", "delta": "a"})
    q.put_nowait({"type": "tool.complete", "tool": "x"})

    hub_core._enqueue_coalesced(q, {"type": "escalation.opened", "id": 1})

    kept = []
    while not q.empty():
        kept.append(q.get_nowait())
    types = [e["type"] for e in kept]
    assert "escalation.opened" in types
    assert "tool.complete" in types
    assert "stream.delta" not in types  # the low-priority delta is the victim


def test_saturated_protected_queue_emits_a_resync_marker():
    q: asyncio.Queue = asyncio.Queue(maxsize=2)
    q.put_nowait({"type": "scope.opened", "scope_id": "a"})
    q.put_nowait({"type": "board.post", "id": 2})

    hub_core._enqueue_coalesced(q, {"type": "escalation.opened", "id": 3})

    kept = []
    while not q.empty():
        kept.append(q.get_nowait())
    last = kept[-1]
    assert last["type"] == "escalation.opened"
    assert last["resync"] is True
    assert last["resync_reason"] == "queue_overflow"
    assert last["resync_dropped_type"] == "scope.opened"


def test_bridge_eviction_protects_scope_and_board_events(monkeypatch):
    monkeypatch.setattr(hub_core, "_BRIDGE_QUEUE_MAX", 2)
    hub = hub_core.EventHub()
    try:
        with hub._lock:
            hub._enqueue_bridge_locked("stream.delta", "sess-1", "root-1", {"type": "stream.delta", "delta": "a"})
            hub._enqueue_bridge_locked("telemetry.delta", "sess-2", "root-1", {"type": "telemetry.delta"})
            # Queue now holds two low-priority entries; protected events must evict one of them.
            hub._enqueue_bridge_locked("board.post", "sess-3", "root-1", {"type": "board.post", "id": 1})
            hub._enqueue_bridge_locked("scope.closed", "sess-4", "root-1", {"type": "scope.closed"})
            types = [e["type"] for e in hub._bridge_queue]
        assert "board.post" in types and "scope.closed" in types
        assert len(types) <= 3
        # A low-priority delta may not evict a protected lifecycle event.
        with hub._lock:
            hub._enqueue_bridge_locked("stream.delta", "sess-9", "root-1", {"type": "stream.delta", "delta": "b"})
            types = [e["type"] for e in hub._bridge_queue]
        assert "board.post" in types and "scope.closed" in types
    finally:
        hub.shutdown()


# ── OBS-04: partial streamed token estimates ─────────────────────────────────


def test_cancelled_turn_flushes_partial_token_estimates():
    store = hub_stream.LiveMemberStreamStore()
    store.set_text("sess-c", "x" * 400)
    store.set_thinking("sess-c", "y" * 40)

    snap = store.flush_partial_estimates("sess-c", reason="cancel")

    assert snap is not None
    assert snap["partial_tokens"] == 100
    assert snap["partial_thinking_tokens"] == 10
    assert snap["partial_flush_reason"] == "cancel"
    stored = store.snapshot("sess-c")
    assert stored["partial_tokens"] == 100
    # A second flush never lowers the recorded estimate (replace, not append).
    store.set_text("sess-c", "zz", append=False)
    again = store.flush_partial_estimates("sess-c")
    assert again["partial_tokens"] == 100


# ── OBS-07: flamegraph control-flow edges + retry spans ──────────────────────


def test_flamegraph_edges_and_retry_spans():
    steps = [
        {
            "step_id": 1,
            "name": "coder",
            "attempt": 2,
            "edges_json": json.dumps([
                {"condition": "on_fail", "to_step": "2", "max_loops": 2},
                {"condition": "quorum 2 of 3", "to_step": "coder"},
                {"condition": "always", "to_step": "verifier"},
            ]),
        },
        {"step_id": 2, "name": "verifier", "attempt": 1, "edges_json": "[]"},
    ]
    spans = [{"span_id": "step:1", "step_id": 1, "start_ms": 0, "dur_ms": 1000, "member": "coder"}]

    out = hub_telemetry.annotate_flamegraph(spans, steps)

    kinds = [e["kind"] for e in out["edges"]]
    assert kinds == ["on_fail", "quorum", "any"]
    assert out["edges"][0]["to_step"] == 2
    assert out["edge_counts"]["on_fail"] == 1 and out["edge_counts"]["quorum"] == 1
    assert out["retry_spans"] == 1
    retry = [s for s in out["spans"] if s.get("kind") == "retry"][0]
    assert retry["span_id"] == "retry:1:2"
    assert retry["parent_id"] == "step:1"
    assert retry["title"] == "attempt 2/2"


# ── SILENT-06: a fork records a real 40-hex commit ───────────────────────────


@needs_git
def test_fork_uses_recorded_historical_commit_not_head(env):
    repo = env.tmp / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    sha1 = _commit(repo, "a.txt", "v1")
    _scope(env.conn, "sw-src", loop_spec={"project_root": str(repo)})
    env.conn.execute(
        "INSERT INTO artifacts(scope_id, step_id, attempt, name, type, body, meta_json, git_tree_sha,"
        " producer_session, created_ts) VALUES(?, 0, 1, 'run-evidence', 'evidence', '', ?, ?, 'sess-owner', ?)",
        ("sw-src", json.dumps({"git_commit_sha": sha1}), "0123456789abcdef", __import__("time").time() - 5),
    )
    env.conn.commit()
    bus.post_msg(env.conn, "sw-src", "sess-owner", "owner", "info", "started", parse_mentions=False)
    # HEAD moves on *after* the recorded state: a fork must not use it.
    sha2 = _commit(repo, "b.txt", "v2")
    assert sha2 != sha1

    res = bus.fork_scope_from_seq(env.conn, "sw-src", at_seq=1)

    assert res["ok"] is True
    assert res["git_commit_sha"] == sha1
    assert len(res["git_base_sha"]) == 40
    assert res["base_source"] == "history"
    forked = bus.scope_get(env.conn, res["scope_id"])
    lp = json.loads(forked["loop_spec_json"])
    assert lp["git_base_sha"] == sha1
    assert lp["git_base_tree_fingerprint"] == "0123456789abcdef"
    ev = env.conn.execute(
        "SELECT payload_json FROM events WHERE scope_id=? AND event_type='scope.forked'", (res["scope_id"],)
    ).fetchone()
    assert json.loads(ev["payload_json"])["git_commit_sha"] == sha1


# ── SILENT-02 / LIFE2-10: worktree rows with bus-relative paths ──────────────


def test_worktree_rows_store_bus_relative_paths_and_reconcile(env):
    bus_root = env.tmp / "bus-root"
    lane = bus_root / "worktrees" / "sw-wt" / "lane-1"
    lane.mkdir(parents=True)
    (lane / ".git").write_text("gitdir: /tmp/fake\n", encoding="utf-8")
    _scope(env.conn, "sw-wt")

    res = bus.worktree_register(
        env.conn, "sw-wt", step_id=3, lane_key="coder", branch_name="swarm/sw-wt/coder",
        wt_path=str(lane), bus_root=str(bus_root), base_sha="a" * 40,
    )
    assert res["ok"] is True
    rows = bus.worktree_rows(env.conn, "sw-wt")
    assert rows[0]["wt_path"] == "worktrees/sw-wt/lane-1"  # LIFE2-10
    assert bus.resolve_bus_path(str(bus_root), rows[0]["wt_path"]) == str(lane)
    assert rows[0]["base_sha"] == "a" * 40

    # The directory vanishes -> the row is reconciled to "missing", not silently trusted.
    shutil.rmtree(lane)
    rec = bus.worktree_reconcile(env.conn, "sw-wt", bus_root=str(bus_root))
    assert rec["vanished"] and bus.worktree_rows(env.conn, "sw-wt")[0]["status"] == "missing"

    n = bus.worktree_mark_cleaned(env.conn, "sw-wt", step_id=3, bus_root=str(bus_root))
    assert n == 1
    assert bus.worktree_rows(env.conn, "sw-wt")[0]["status"] == "cleaned"


# ── LIFE2-03 / LIFE2-08: rebase a clean warm worktree onto a moved base ──────


@needs_git
def test_clean_warm_worktree_is_rebased_onto_moved_base(env):
    repo = env.tmp / "rebase-repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    base1 = _commit(repo, "a.txt", "v1")
    _git(repo, "branch", "lane")
    wt = env.tmp / "lane-wt"
    _git(repo, "worktree", "add", "-q", str(wt), "lane")
    base2 = _commit(repo, "b.txt", "v2")
    assert base2 != base1

    _scope(env.conn, "sw-rb")
    bus.worktree_register(
        env.conn, "sw-rb", step_id=1, lane_key="coder", branch_name="lane",
        wt_path=str(wt), bus_root=str(env.tmp), base_sha=base2,
    )

    out = bus.rebase_drifted_worktrees(env.conn, "sw-rb", bus_root=str(env.tmp))

    assert out["checked"] == 1
    assert len(out["rebased"]) == 1
    assert _git(wt, "merge-base", "--is-ancestor", base2, "HEAD") == ""


@needs_git
def test_dirty_worktree_is_reported_and_left_alone(env):
    repo = env.tmp / "dirty-repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    base1 = _commit(repo, "a.txt", "v1")
    _git(repo, "branch", "lane")
    wt = env.tmp / "dirty-wt"
    _git(repo, "worktree", "add", "-q", str(wt), "lane")
    base2 = _commit(repo, "b.txt", "v2")
    (wt / "uncommitted.txt").write_text("work in progress\n", encoding="utf-8")

    _scope(env.conn, "sw-dirty")
    bus.worktree_register(
        env.conn, "sw-dirty", step_id=1, lane_key="coder", branch_name="lane",
        wt_path=str(wt), bus_root=str(env.tmp), base_sha=base2,
    )

    out = bus.rebase_drifted_worktrees(env.conn, "sw-dirty", bus_root=str(env.tmp))

    assert out["rebased"] == [] and out["dirty"]
    assert (wt / "uncommitted.txt").is_file()


# ── LIFE2-02: the workspace lock is self-contained ───────────────────────────


def test_workspace_lock_records_identity_and_survives_missed_catalog_sync(env):
    repo = env.tmp / "lock-repo"
    repo.mkdir()
    (repo / "README.md").write_text("seed\n", encoding="utf-8")
    opened = json.loads(tools.hive_scope({"action": "open", "goal": "lock it", "cwd": str(repo)}, session_id="sess-a"))
    assert opened["ok"] is True
    swarm = opened["scope_id"]

    import sqlite3

    lconn = sqlite3.connect(str(Path(env.db).parent / "session_lineage.db"))
    lconn.row_factory = sqlite3.Row
    try:
        row = dict(lconn.execute("SELECT * FROM workspace_locks").fetchone())
        assert row["state"] == "open"
        assert int(row["owner_pid"]) == os.getpid()
        assert str(row["boot_epoch_id"]) != ""
        # Simulate the best-effort catalog sync never landing: the lock must stay live.
        lconn.execute("DELETE FROM swarm_catalog")
        lconn.execute("DELETE FROM active_roots")
        lconn.commit()
    finally:
        lconn.close()

    probe = bus.workspace_lock_probe(str(repo))
    assert probe["held"] is True and probe["live"] is True

    # A row that is explicitly released (or whose root is authoritatively closed) is not live.
    lconn = sqlite3.connect(str(Path(env.db).parent / "session_lineage.db"))
    try:
        lconn.execute("UPDATE workspace_locks SET state='released'")
        lconn.commit()
    finally:
        lconn.close()
    assert bus.workspace_lock_probe(str(repo))["live"] is False


# ── OBS-09 + OBS-05: scope metrics and the waiting-reason banner ─────────────


def test_scope_metrics_merge_recorded_and_derived_values(env):
    _scope(env.conn, "sw-metrics")
    bus.post_msg(env.conn, "sw-metrics", "sess-owner", "owner", "steer", "tighten the loop", parse_mentions=False)
    bus.post_msg(env.conn, "sw-metrics", "sess-owner", "owner", "steer", "again", parse_mentions=False)
    assert bus.record_scope_metric(env.conn, "sw-metrics", "gate_blocks")["value"] == 1
    assert bus.record_scope_metric(env.conn, "sw-metrics", "gate_blocks")["value"] == 2
    assert bus.record_scope_metric(env.conn, "sw-metrics", "nope")["ok"] is False

    metrics = bus.scope_metrics(env.conn, "sw-metrics")

    assert metrics["gate_blocks"] == 2
    assert metrics["steers_delivered"] == 2
    assert set(bus.SCOPE_METRIC_KEYS) <= set(metrics.keys())
    assert metrics["source"] == "recorded+derived"


def test_waiting_reason_is_none_while_active_and_explains_idle_rooms():
    base = dict(
        conn=None,
        run_status="running",
        waiting_steps=[],
        need_decisions=[],
        paused_pods=[],
        capacity={"queued": 0},
        active_row={"state": "open"},
        closed=False,
        cancelled=False,
    )
    assert projection._compute_waiting_reason(members_active=2, **base) is None

    queued = projection._compute_waiting_reason(members_active=0, **{**base, "capacity": {"queued": 3}})
    assert queued["code"] == "capacity_queued"

    human = projection._compute_waiting_reason(
        members_active=0, **{**base, "need_decisions": [{"step_id": 7}]}
    )
    assert human["code"] == "awaiting_human_decision" and human["detail"]["step_ids"] == [7]

    verdict = projection._compute_waiting_reason(
        members_active=0, **{**base, "waiting_steps": [{"step_id": 2, "status": "waiting"}]}
    )
    assert verdict["code"] == "awaiting_verdict_on_step"

    missing = projection._compute_waiting_reason(
        members_active=0,
        **{**base, "active_row": {"state": "open", "watchdog_state_json": json.dumps({"workspace_missing": {"project_root": "/gone"}})}},
    )
    assert missing["code"] == "workspace_missing"
    assert missing["detail"]["project_root"] == "/gone"

    cooling = projection._compute_waiting_reason(
        members_active=0, **{**base, "capacity": {"rate_limit_cooldown_s": 42}}
    )
    assert cooling["code"] == "rate_limit_cooldown_42s"

    idle = projection._compute_waiting_reason(members_active=0, **base)
    assert idle["code"] == "no_active_members"
