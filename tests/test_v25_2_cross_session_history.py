"""v25.2 Wave 2.1: cross-session swarm history and the same-repo collision guard.

Covered contracts:

* ``session_lineage.db`` upgrades a v1 database in place to v2 (``swarm_catalog`` + ``workspace_locks``)
  additively and idempotently — no row is dropped, re-running is a no-op, ``user_version`` is 2.
* a root scope writes one catalog row (goal, repo, state) on open, keeps its close-time record
  (state, ``closed_ts``, verified, ``summary_digest``, ``db_relpath``) and releases the repo lock.
* ``hive_scope(action='history')`` and ``action='inspect_archive'`` are owner-only: a routed worker or
  a roster member of someone else's scope is refused with ``error_code='unauthorized'``.
* a closed swarm stays readable from a *fresh* session after the host's routing rows are gone, and is
  filterable by repo, query and limit; its summary digest, verdicts and cost survive.
* two sessions opening the same ``project_root`` produce the typed ``attach``/``queue``/
  ``isolated_branch`` choice instead of a silent double mutation.
* ``GET /swarms`` serves the same rows as an additive Board API v3 payload.

All fixtures are throwaway homes plus a temp repo; no LLM calls, no network.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
store_schema = load("store_schema")

LINEAGE_DB = "session_lineage.db"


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
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    conn = bus.connect(db)
    base = Path(db).parent
    yield SimpleNamespace(tmp=tmp_path, conn=conn, db=db, base=base)
    with contextlib.suppress(Exception):
        bus.close_lineage_writer()
    bus.close_pooled(db)


def _repo(tmp_path: Path, name: str = "repo") -> Path:
    path = tmp_path / name
    path.mkdir(parents=True, exist_ok=True)
    (path / "README.md").write_text("seed\n", encoding="utf-8")
    return path


def _open(repo: Path, session: str, *, goal: str = "ship the parser fix", **extra) -> dict:
    args = {"action": "open", "goal": goal, "cwd": str(repo)}
    args.update(extra)
    return json.loads(tools.hive_scope(args, session_id=session))


def _close(session: str, **extra) -> dict:
    return json.loads(tools.hive_scope({"action": "close", **extra}, session_id=session))


def _lineage_path(env) -> Path:
    return Path(env.base) / LINEAGE_DB


def _lineage_conn(env) -> sqlite3.Connection:
    conn = sqlite3.connect(str(_lineage_path(env)))
    conn.row_factory = sqlite3.Row
    return conn


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}


# ── lineage v1 → v2 migration ────────────────────────────────────────────────


def test_lineage_v2_migration_is_additive_and_idempotent(env):
    lpath = _lineage_path(env)
    lpath.parent.mkdir(parents=True, exist_ok=True)
    raw = sqlite3.connect(str(lpath))
    for stmt in store_schema.LINEAGE_SCHEMA_STATEMENTS:
        raw.execute(stmt)
    raw.execute(
        "INSERT INTO session_routes(session_id, tip_session_id, root_owner_session, root_swarm_id,"
        " scope_id, db_relpath, updated_ts) VALUES('legacy_sess', '', 'legacy_sess', 'sw-legacy',"
        " 'sw-legacy', 'sessions/legacy/swarm.db', 1.0)"
    )
    raw.execute("PRAGMA user_version = 1")
    raw.commit()
    assert "swarm_catalog" not in _tables(raw)
    assert int(raw.execute("PRAGMA user_version").fetchone()[0]) == 1
    raw.close()

    # Any lineage write upgrades in place; nothing is rewritten and nothing is lost.
    first = bus.catalog_upsert("sw-new", owner_session="sess_new", goal_title="new work")
    assert first is not None
    with _lineage_conn(env) as lc:
        tables = _tables(lc)
        assert {"session_routes", "active_roots", "scope_routes"} <= tables
        assert {"swarm_catalog", "workspace_locks"} <= tables
        assert int(lc.execute("PRAGMA user_version").fetchone()[0]) == 2
        legacy = lc.execute(
            "SELECT root_owner_session, db_relpath FROM session_routes WHERE session_id='legacy_sess'"
        ).fetchone()
        assert legacy is not None and legacy["db_relpath"] == "sessions/legacy/swarm.db"

    # Second application of the same migration is a no-op with identical results.
    bus.catalog_upsert("sw-new", owner_session="sess_new", goal_title="new work")
    with _lineage_conn(env) as lc:
        assert int(lc.execute("PRAGMA user_version").fetchone()[0]) == 2
        assert lc.execute("SELECT COUNT(*) FROM swarm_catalog").fetchone()[0] == 1
        columns = {str(r[1]) for r in lc.execute("PRAGMA table_info(swarm_catalog)").fetchall()}
        assert {
            "root_swarm_id", "owner_session", "project_root_realpath", "repo_label", "goal_title",
            "profile", "state", "verified", "steps_done", "steps_total", "cost_usd", "total_tokens",
            "git_base_sha", "git_landed_sha", "integrate_branch", "pinned", "summary_digest",
            "created_ts", "closed_ts", "db_relpath",
        } <= columns


def test_catalog_upsert_keeps_unset_columns(env):
    bus.catalog_upsert("sw-keep", owner_session="sess_a", goal_title="first title", repo_label="alpha")
    row = bus.catalog_upsert("sw-keep", state="closed")
    assert row["goal_title"] == "first title"
    assert row["repo_label"] == "alpha"
    assert row["owner_session"] == "sess_a"
    assert row["state"] == "closed"


def test_catalog_list_filters_repo_query_limit_and_pin(env):
    repo_a = _repo(env.tmp, "alpha")
    repo_b = _repo(env.tmp, "beta")
    key_a = bus.workspace_repo_key(str(repo_a))
    key_b = bus.workspace_repo_key(str(repo_b))
    bus.catalog_upsert("sw-a1", owner_session="sess_a", project_root_realpath=key_a, repo_label="alpha", goal_title="refactor parser")
    bus.catalog_upsert("sw-a2", owner_session="sess_b", project_root_realpath=key_a, repo_label="alpha", goal_title="add tests")
    bus.catalog_upsert("sw-b1", owner_session="sess_a", project_root_realpath=key_b, repo_label="beta", goal_title="write docs")
    bus.catalog_set_pinned("sw-a2", True)

    only_a = bus.catalog_list(repo_root=str(repo_a))
    assert {r["root_swarm_id"] for r in only_a} == {"sw-a1", "sw-a2"}
    # pinned rows sort first even when older ordering would put them second
    assert only_a[0]["root_swarm_id"] == "sw-a2" and only_a[0]["pinned"] is True

    assert [r["root_swarm_id"] for r in bus.catalog_list(owner_session="sess_a", limit=5)] == ["sw-a1", "sw-b1"]
    assert [r["root_swarm_id"] for r in bus.catalog_list(query="docs")] == ["sw-b1"]
    assert len(bus.catalog_list(limit=1)) == 1
    assert bus.catalog_list(repo_root=str(env.tmp / "missing")) == []


# ── open / close catalog + lock lifecycle ────────────────────────────────────


def test_open_writes_catalog_row_and_close_records_archive(env):
    repo = _repo(env.tmp)
    opened = _open(repo, "sess_owner", goal="land the feature   with  spaces")
    assert opened["ok"] is True and opened.get("repo_locked") is True
    swarm = opened["scope_id"]

    with _lineage_conn(env) as lc:
        row = dict(lc.execute("SELECT * FROM swarm_catalog WHERE root_swarm_id=?", (swarm,)).fetchone())
        lock = dict(lc.execute("SELECT * FROM workspace_locks").fetchone())
    assert row["state"] == "open"
    assert row["owner_session"] == "sess_owner"
    assert row["goal_title"] == "land the feature with spaces"
    assert row["project_root_realpath"] == bus.workspace_repo_key(str(repo))
    assert row["repo_label"] == repo.name
    assert row["integrate_branch"] == f"swarm/{swarm}/integrate"
    assert row["db_relpath"]
    assert lock["active_root_swarm_id"] == swarm
    assert lock["owner_session"] == "sess_owner"

    closed = _close("sess_owner")
    assert closed["ok"] is True and closed["closed"] is True
    with _lineage_conn(env) as lc:
        row = dict(lc.execute("SELECT * FROM swarm_catalog WHERE root_swarm_id=?", (swarm,)).fetchone())
        assert lc.execute("SELECT COUNT(*) FROM workspace_locks").fetchone()[0] == 0
    assert row["state"] == "closed"
    assert row["closed_ts"]
    assert bool(row["verified"]) is bool(closed["verified"])
    assert len(row["summary_digest"]) == 64


def test_closing_a_child_scope_keeps_the_repository_lock(env):
    repo = _repo(env.tmp)
    opened = _open(repo, "sess_owner")
    swarm = opened["scope_id"]
    # A nested pod (coordinator-owned child scope) closing must not hand the repo away.
    child = bus.scope_open(
        env.conn,
        root_swarm_id=swarm,
        parent_scope_id=swarm,
        owner_session="sess_owner",
        vision_anchor={"goal": "helper pod"},
        loop_spec={"tier": "B"},
    )
    bus.scope_close(env.conn, str(child["scope_id"]), closed_by="test")
    with _lineage_conn(env) as lc:
        assert lc.execute("SELECT COUNT(*) FROM workspace_locks").fetchone()[0] == 1
        assert lc.execute(
            "SELECT state FROM swarm_catalog WHERE root_swarm_id=?", (swarm,)
        ).fetchone()[0] == "open"


# ── owner-only access ────────────────────────────────────────────────────────


def test_history_refuses_a_leaf_worker(env):
    repo = _repo(env.tmp)
    opened = _open(repo, "sess_owner")
    bus.roster_upsert(
        env.conn, opened["scope_id"], "cs_worker", role_name="coder", role_profile="coder",
        parent_session="sess_owner",
    )
    denied = json.loads(tools.hive_scope({"action": "history", "repo": "all"}, session_id="cs_worker"))
    assert denied["ok"] is False
    assert denied["error_code"] == "unauthorized"
    assert denied["role"] == "worker"
    assert "owner-only" in denied["error"]
    assert "swarms" not in denied

    denied_archive = json.loads(
        tools.hive_scope(
            {"action": "inspect_archive", "target_swarm_id": opened["scope_id"]}, session_id="cs_worker"
        )
    )
    assert denied_archive["ok"] is False and denied_archive["error_code"] == "unauthorized"

    owner_view = json.loads(tools.hive_scope({"action": "history", "repo": "all"}, session_id="sess_owner"))
    assert owner_view["ok"] is True
    assert [r["swarm_id"] for r in owner_view["swarms"]] == [opened["scope_id"]]


def test_history_refuses_a_routed_child_coordinator(env):
    """Routing rows are the second fence: a child scope's owner session is a worker, not the Primary."""
    repo = _repo(env.tmp)
    opened = _open(repo, "sess_owner")
    swarm = opened["scope_id"]
    bus.scope_open(
        env.conn,
        root_swarm_id=swarm,
        parent_scope_id=swarm,
        owner_session="cs_lead",
        vision_anchor={"goal": "lead pod"},
        loop_spec={"tier": "B"},
    )
    # Simulate the routing row a partitioned install writes for that child session.
    bus.lineage_register("cs_lead", "sess_owner", swarm, f"{swarm}:child", state="open",
                         db_path=env.db, base_db_path=env.db)
    denied = json.loads(tools.hive_scope({"action": "history", "repo": "all"}, session_id="cs_lead"))
    assert denied["ok"] is False
    assert denied["error_code"] == "unauthorized"
    assert denied["role"] == "worker"


def test_history_requires_a_session_identity(env):
    denied = json.loads(tools.hive_scope({"action": "history"}, session_id=""))
    assert denied["ok"] is False
    assert denied["error_code"] == "unauthorized"


# ── cross-session survival + filters ─────────────────────────────────────────


def test_closed_swarm_survives_a_fresh_session_after_routing_is_pruned(env):
    repo = _repo(env.tmp)
    other = _repo(env.tmp, "unrelated")
    opened = _open(repo, "sess_owner", goal="archive me")
    swarm = opened["scope_id"]
    # One completed verifier step + budget_json cost (EL-25: catalog cost never sums audit_chain).
    step_id = bus.step_create(env.conn, swarm, "judge the delta", role_profile="verifier")
    env.conn.execute("UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?", (swarm, step_id))
    env.conn.execute(
        "UPDATE scopes SET budget_json=? WHERE scope_id=?",
        (json.dumps({"usage": {"cost_usd": 0.42, "tokens": 1200}}), swarm),
    )
    env.conn.commit()
    bus.artifact_add(
        env.conn, swarm, "verifier_sess", "verdict:1", type_value="verdict",
        body="pass", meta={"verdict": "pass", "checks": ["pytest -q"]},
    )
    closed = _close("sess_owner")
    assert closed["closed"] is True
    # Seed the close-capsule cost total (EL-25: catalog sync reads close_capsule_json, never audit_chain).
    cur_cap_raw = env.conn.execute("SELECT close_capsule_json FROM scopes WHERE scope_id=?", (swarm,)).fetchone()[0]
    cur_cap = json.loads(cur_cap_raw) if cur_cap_raw else {}
    cur_cap.setdefault("totals", {})["cost_usd"] = 0.42
    env.conn.execute("UPDATE scopes SET close_capsule_json=? WHERE scope_id=?", (json.dumps(cur_cap), swarm))
    env.conn.commit()
    bus.catalog_sync_scope(env.conn, swarm)

    # The host prunes its session/subagent rows: only the catalog row is left pointing at the archive.
    with _lineage_conn(env) as lc:
        lc.execute("DELETE FROM session_routes")
        lc.commit()

    fresh = json.loads(tools.hive_scope({"action": "history", "repo": "all"}, session_id="sess_later"))
    assert fresh["ok"] is True
    assert fresh["count"] == 1
    row = fresh["swarms"][0]
    assert row["swarm_id"] == swarm
    assert row["goal"] == "archive me"
    assert row["state"] == "closed"
    assert row["steps_done"] == 1 and row["steps_total"] == 1
    assert row["cost_usd"] == pytest.approx(0.42, abs=1e-6)
    assert row["available"] is True
    assert row["mine"] is False
    assert len(row["summary_digest"]) == 64

    # repo='current' is scoped to the given root; the unrelated repo has nothing.
    scoped = json.loads(
        tools.hive_scope({"action": "history", "repo": "current", "project_root": str(repo)}, session_id="sess_later")
    )
    assert [r["swarm_id"] for r in scoped["swarms"]] == [swarm]
    empty = json.loads(
        tools.hive_scope({"action": "history", "repo": "current", "project_root": str(other)}, session_id="sess_later")
    )
    assert empty["swarms"] == [] and empty["count"] == 0

    # Query + limit filters, and a fresh-session inspection of the archived board.
    assert json.loads(
        tools.hive_scope({"action": "history", "repo": "all", "query": "archive"}, session_id="sess_later")
    )["count"] == 1
    assert json.loads(
        tools.hive_scope({"action": "history", "repo": "all", "query": "nope"}, session_id="sess_later")
    )["count"] == 0

    inspected = json.loads(
        tools.hive_scope({"action": "inspect_archive", "target_swarm_id": swarm}, session_id="sess_later")
    )
    assert inspected["ok"] is True
    assert inspected["available"] is True
    assert inspected["summary"] == closed["summary"]
    assert inspected["verified"] is bool(closed["verified"])
    assert inspected["steps"] == {"done": 1}
    assert inspected["members"] == 0
    assert [v["verdict"] for v in inspected["verdicts"]] == ["pass"]
    assert any(a["type"] == "verdict" for a in inspected["artifacts"])
    # v9 (Wave 2.2): close now writes a real capsule, so the archive links it instead of {present: False}.
    assert inspected["capsule"]["present"] is True
    assert len(inspected["capsule"]["digest"]) == 64


def test_inspect_archive_links_a_close_capsule_when_one_exists(env):
    """Wave 2.2's capsule is linked, not required: presence + digest + totals when the column exists."""
    repo = _repo(env.tmp)
    opened = _open(repo, "sess_owner")
    swarm = opened["scope_id"]
    _close("sess_owner")
    # The v9 schema owns this column now; the archive must still read whatever an older store holds.
    capsule = {
        "totals": {"cost_usd": 1.25, "total_tokens": 4096, "calls": 12},
        "members": [{"name": "coder", "total_tokens": 4096}],
    }
    env.conn.execute(
        "UPDATE scopes SET close_capsule_json=? WHERE scope_id=?",
        (json.dumps(capsule), swarm),
    )
    env.conn.commit()

    out = json.loads(
        tools.hive_scope({"action": "inspect_archive", "target_swarm_id": swarm}, session_id="sess_owner")
    )
    assert out["ok"] is True and out["available"] is True
    cap = out["capsule"]
    assert cap["present"] is True
    assert cap["cost_usd"] == 1.25
    assert cap["total_tokens"] == 4096
    assert cap["member_count"] == 1
    assert len(cap["digest"]) == 64


def test_inspect_archive_returns_a_tombstone_when_the_database_is_gone(env):
    repo = _repo(env.tmp)
    opened = _open(repo, "sess_owner")
    swarm = opened["scope_id"]
    _close("sess_owner")
    archived = Path(env.db)
    assert archived.is_file()
    # Windows: drop every open handle before the simulated external cleaner deletes the partition.
    env.conn.close()
    bus.close_pooled(env.db)
    archived.unlink()

    out = json.loads(
        tools.hive_scope({"action": "inspect_archive", "target_swarm_id": swarm}, session_id="sess_owner")
    )
    assert out["ok"] is True
    assert out["available"] is False
    assert out["archive_missing"] is True
    assert out["reason"] in ("database_missing", "database_unreadable")
    assert out["target_swarm_id"] == swarm
    # the catalog row still names the swarm, its digest and its repo
    assert out["swarm"]["repo_label"] == repo.name
    assert len(out["summary_digest"]) == 64

    missing = json.loads(
        tools.hive_scope({"action": "inspect_archive", "target_swarm_id": "sw-does-not-exist"}, session_id="sess_owner")
    )
    assert missing["ok"] is False
    assert missing["error_code"] == "not_found"

    no_target = json.loads(tools.hive_scope({"action": "inspect_archive"}, session_id="sess_owner"))
    assert no_target["ok"] is False and no_target["error_code"] == "missing_param"


# ── same-repo collision guard ────────────────────────────────────────────────


def test_same_repo_collision_is_surfaced_with_the_typed_choice(env, monkeypatch):
    """Advisory default: the second tab opens shared, is told who holds the repo, and gets the choice."""
    monkeypatch.delenv("HERMES_SWARM_REPO_GUARD", raising=False)
    repo = _repo(env.tmp)
    first = _open(repo, "sess_a")
    assert first["ok"] is True

    second = _open(repo, "sess_b", goal="different work")
    assert second["ok"] is True
    assert second["repo_mode"] == "attach"
    assert second["repo_collision"] is True
    assert second["repo_collision_advisory"] is True
    assert [c["id"] for c in second["choices"]] == ["attach", "queue", "isolated_branch"]
    assert second["holder"]["root_swarm_id"] == first["scope_id"]
    assert second["holder"]["owner_tag"] == "sess_a"
    # the repo stays owned by the first open: no lock hand-over, no second lander
    assert "repo_locked" not in second
    with _lineage_conn(env) as lc:
        assert lc.execute("SELECT active_root_swarm_id FROM workspace_locks").fetchone()[0] == first["scope_id"]
    sc = bus.scope_get(env.conn, second["scope_id"])
    lp = json.loads(sc["loop_spec_json"])
    assert lp["repo_mode"] == "attach"
    assert lp["attached_root_swarm_id"] == first["scope_id"]


def test_same_repo_collision_strict_mode_refuses_with_the_typed_choice(env, monkeypatch):
    monkeypatch.setenv("HERMES_SWARM_REPO_GUARD", "strict")
    repo = _repo(env.tmp)
    first = _open(repo, "sess_a")
    assert first["ok"] is True

    blocked = _open(repo, "sess_b", goal="different work")
    assert blocked["ok"] is False
    assert blocked["error_code"] == "repo_collision"
    assert blocked["collision"] is True
    assert [c["id"] for c in blocked["choices"]] == ["attach", "queue", "isolated_branch"]
    assert blocked["holder"]["root_swarm_id"] == first["scope_id"]
    assert blocked["holder"]["owner_tag"] == "sess_a"
    assert "repo_mode" in blocked["next"]
    # strict mode still admits an explicit repo_mode, and nothing was opened by the refusal
    assert json.loads(tools.hive_scope({"action": "status"}, session_id="sess_b"))["ok"] is False
    isolated = _open(repo, "sess_b", repo_mode="isolated_branch")
    assert isolated["ok"] is True


def test_queue_mode_opens_nothing_and_reports_the_holder(env):
    repo = _repo(env.tmp)
    first = _open(repo, "sess_a")
    queued = _open(repo, "sess_b", repo_mode="queue")
    assert queued["ok"] is False
    assert queued["error_code"] == "repo_busy"
    assert queued["queued"] is True
    assert queued["wait_on"] == first["scope_id"]
    assert queued["retryable"] is True
    with _lineage_conn(env) as lc:
        assert lc.execute("SELECT COUNT(*) FROM workspace_locks").fetchone()[0] == 1
        assert lc.execute("SELECT COUNT(*) FROM swarm_catalog").fetchone()[0] == 1


def test_attach_and_isolated_branch_proceed_without_taking_the_lock(env):
    repo = _repo(env.tmp)
    first = _open(repo, "sess_a")

    attached = _open(repo, "sess_b", goal="second tab", repo_mode="attach")
    assert attached["ok"] is True
    assert attached["repo_mode"] == "attach"
    with _lineage_conn(env) as lc:
        locks = [dict(r) for r in lc.execute("SELECT * FROM workspace_locks").fetchall()]
        assert len(locks) == 1 and locks[0]["active_root_swarm_id"] == first["scope_id"]
    # the attach is recorded on its own loop spec
    sc = bus.scope_get(env.conn, attached["scope_id"])
    attach_lp = json.loads(sc["loop_spec_json"])
    assert attach_lp["repo_mode"] == "attach"
    assert attach_lp["attached_root_swarm_id"] == first["scope_id"]

    isolated = _open(repo, "sess_c", goal="third tab", repo_mode="isolated_branch")
    assert isolated["ok"] is True
    assert isolated["repo_mode"] == "isolated_branch"
    iso_lp = json.loads(bus.scope_get(env.conn, isolated["scope_id"])["loop_spec_json"])
    assert iso_lp["isolated_from_root_swarm_id"] == first["scope_id"]
    with _lineage_conn(env) as lc:
        assert lc.execute(
            "SELECT active_root_swarm_id FROM workspace_locks"
        ).fetchone()[0] == first["scope_id"]


def test_reopening_the_same_repo_by_the_owner_is_not_a_collision(env):
    repo = _repo(env.tmp)
    first = _open(repo, "sess_a")
    again = _open(repo, "sess_a", goal="same tab again")
    assert again["ok"] is True
    assert again["scope_id"] == first["scope_id"]  # auto-reuse, one root per session


def test_lock_is_released_on_close_so_the_next_session_can_open(env):
    repo = _repo(env.tmp)
    first = _open(repo, "sess_a")
    _close("sess_a")
    with _lineage_conn(env) as lc:
        assert lc.execute("SELECT COUNT(*) FROM workspace_locks").fetchone()[0] == 0

    second = _open(repo, "sess_b", goal="now it is free")
    assert second["ok"] is True
    assert second.get("repo_locked") is True
    with _lineage_conn(env) as lc:
        assert lc.execute("SELECT active_root_swarm_id FROM workspace_locks").fetchone()[0] == second["scope_id"]


def test_a_stale_lock_from_a_dead_root_is_reclaimed(env):
    repo = _repo(env.tmp)
    first = _open(repo, "sess_a")
    # Simulate a crash: the root vanishes without releasing, and the catalog no longer says it is open.
    with _lineage_conn(env) as lc:
        lc.execute("UPDATE swarm_catalog SET state='closed' WHERE root_swarm_id=?", (first["scope_id"],))
        lc.execute("UPDATE active_roots SET state='closed'")
        lc.commit()
    assert bus.workspace_lock_probe(str(repo))["live"] is False
    second = _open(repo, "sess_b", goal="after the crash")
    assert second["ok"] is True
    assert second.get("repo_locked") is True


def test_invalid_repo_mode_is_a_typed_parameter_error(env):
    repo = _repo(env.tmp)
    out = _open(repo, "sess_a", repo_mode="share")
    assert out["ok"] is False
    assert out["error_code"] == "invalid_param"
    assert "attach" in json.dumps(out["choices"])


# ── GET /swarms ──────────────────────────────────────────────────────────────


class _Req:
    """Duck-typed request: no host-attested state, loopback peer."""

    def __init__(self, session_id: str = "") -> None:
        self.headers: dict[str, str] = {}
        self.query_params: dict[str, str] = {}
        self.client = SimpleNamespace(host="127.0.0.1")
        self.state = SimpleNamespace()
        if session_id:
            self.state.session_id = session_id

    async def json(self) -> dict:
        return {}


class _Resp:
    def __init__(self) -> None:
        self.status_code = 200
        self.headers: dict[str, str] = {}


def test_get_swarms_route_serves_the_archive(env):
    api = load("dashboard.plugin_api")
    repo = _repo(env.tmp)
    opened = _open(repo, "sess_owner", goal="route me")
    _close("sess_owner")

    resp = _Resp()
    out = api.swarms(viewer="sess_owner", repo="all", request=_Req(), response=resp)
    assert out["ok"] is True
    assert out["v"] == 3  # additive on Board API v3
    assert out["generated_at"]
    assert out["count"] == 1
    row = out["swarms"][0]
    assert row["swarm_id"] == opened["scope_id"]
    assert row["goal"] == "route me"
    assert row["mine"] is True
    assert row["available"] is True
    assert resp.status_code == 200

    assert callable(api.swarms)  # routed through the dashboard facade
    assert any(getattr(r, "path", "") == "/swarms" for r in api.router.routes)


def test_get_swarms_route_refuses_a_worker_viewer(env):
    api = load("dashboard.plugin_api")
    repo = _repo(env.tmp)
    opened = _open(repo, "sess_owner")
    bus.roster_upsert(
        env.conn, opened["scope_id"], "cs_worker2", role_name="verifier", role_profile="verifier",
        parent_session="sess_owner",
    )
    resp = _Resp()
    out = api.swarms(viewer="cs_worker2", repo="all", request=_Req(), response=resp)
    assert out["ok"] is False
    assert out["refused"] is True
    assert out["swarms"] == []
    assert resp.status_code == 403


def test_get_swarms_route_rejects_a_bad_limit(env):
    api = load("dashboard.plugin_api")
    resp = _Resp()
    out = api.swarms(viewer="sess_owner", repo="all", limit="zero", request=_Req(), response=resp)
    assert out["ok"] is False
    assert out["error_code"] == "invalid_query_parameter"
    assert resp.status_code == 400


# ── schema surface ───────────────────────────────────────────────────────────


def test_hive_scope_schema_exposes_history_actions():
    schema = load("schemas")
    actions = schema.HIVE_SCOPE["parameters"]["properties"]["action"]["enum"]
    assert "history" in actions and "inspect_archive" in actions
    # v31 Cut 2: only the 27-action enum stays LLM-facing; history/inspect kwargs (repo, query,
    # mine_only, pinned, target_swarm_id, repo_mode) are still parsed by the handler (Loose-In).
    props = schema.HIVE_SCOPE["parameters"]["properties"]
    assert not ({"repo", "query", "mine_only", "pinned", "target_swarm_id", "repo_mode"} & set(props))
    scope_src = (Path(__file__).resolve().parent.parent / "_tools" / "scope.py").read_text(encoding="utf-8")
    for kw in ("repo", "query", "mine_only", "pinned", "target_swarm_id", "repo_mode"):
        assert f'"{kw}"' in scope_src, kw
    assert store_schema.LINEAGE_SCHEMA_VERSION == 2
    assert bus.LINEAGE_SCHEMA_VERSION == 2
