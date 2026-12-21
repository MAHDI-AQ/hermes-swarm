"""v27 Wave 3.3 — tool/harness universality (TOOL-01/02/03/04/07/09/10).

Each contract this file pins is a *behaviour* the engine promises a teammate, not an
implementation detail:

* **TOOL-01** a swarmed child inherits the user's skills toolset and the parent's live
  ``mcp-*`` servers; only an explicit ``toolsets=[...]`` narrows them, and the spawn report
  says which servers came along (``inherited_mcp``) and which were dropped.
* **TOOL-02** an unknown/MCP tool is read-only when a *token segment* proves it
  (``mcp__jira__jql_search``, ``cloudflare_search_docs``), a mutating segment outranks a read
  segment, and the tool's own ``readOnlyHint`` always wins.
* **TOOL-03** one predicate (``is_workspace_write_entry``) decides "this call writes a file"
  for host editors, MCP servers and plugins, so claims/virtualization/evidence cannot drift.
* **TOOL-04** a structured verifier (browser run, non-mutating ``execute_code``, read-only MCP
  test-runner) records evidence bound to ``git_tree_sha`` without shelling out.
* **TOOL-07** a spawn is attributed to a lane only on positive evidence (thread lease,
  ContextVar, env marker) — never because "exactly one lane happens to be running".
* **TOOL-09** a cancelled thread wedged in blocking I/O past the grace window is detached, its
  leaf slot and roster row released, and the lane exposed as ``abandoned_threads``.
* **TOOL-10** every host symbol is reached through ``host_adapter`` with a signature guard.

No LLM calls; throwaway ``HERMES_HOME``/bus stores and real threads only.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
policies = load("policies")
rs = load("runtime_state")
post_tool = load("_hooks.post_tool")
pre_tool = load("_hooks.pre_tool")
storage_paths = load("_guard.storage_paths")
proc_tree = load("_runner.proc_tree")
cancel_steer = load("_runner.cancel_steer")
host_adapter = load("_runner.host_adapter")


# ── shared throwaway environment ─────────────────────────────────────────────


@pytest.fixture
def w33_env(tmp_path, monkeypatch):
    """Isolated HERMES_HOME + cwd + one open scope with an active coder lane."""
    hh_dir = tmp_path / "hermes"
    hh_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh_dir))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv(proc_tree.LANE_ID_ENV, raising=False)
    ws_dir = tmp_path / "workspace"
    (ws_dir / "src").mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(ws_dir)

    owner = "sess_w33_owner"
    scope_id = "sw-w33-scope"
    coder = "sess_w33_coder"
    db_file = bus.db_path_for_owner(owner)
    conn = bus.connect(db_file)
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        tier="C",
        vision_anchor="Wave 3.3 universality",
        scope_id=scope_id,
    )
    bus.roster_upsert(
        conn,
        scope_id,
        coder,
        subagent_id="sa-w33",
        role_name="coder",
        role_profile="coder",
        allowed_paths=["**"],
        state="active",
    )
    step_id = int(
        bus.step_create(
            conn,
            scope_id,
            name="coder",
            role_profile="coder",
            work_packet={"objective": "Ship 3.3", "project_root": str(ws_dir)},
        )
    )
    bus.step_claim_cas(conn, scope_id, coder, step_id=step_id)
    rs._session_coords_set(coder, scope_id, scope_id)
    rs._session_coords_set(owner, scope_id, scope_id)
    try:
        yield SimpleNamespace(
            hh_dir=hh_dir, ws_dir=ws_dir, owner=owner, coder=coder, scope_id=scope_id,
            db_file=db_file, conn=conn, step_id=step_id,
        )
    finally:
        cancel_steer.clear_abandoned_threads()
        with contextlib.suppress(Exception):
            bus.close_pooled(db_file)
        with contextlib.suppress(Exception):
            pathlib_unlink(db_file)


def pathlib_unlink(path: str) -> None:
    for suffix in ("", "-wal", "-shm"):
        try:
            os.unlink(str(path) + suffix)
        except OSError:
            pass


# ── TOOL-01: skills + parent MCP inheritance ─────────────────────────────────


def test_every_role_profile_ships_the_skills_toolset():
    assert policies.ROLE_PROFILES, "no role profiles loaded"
    for name, prof in policies.ROLE_PROFILES.items():
        assert "skills" in prof.allowed_toolsets, f"{name} cannot read user skills"
        assert "skills" in policies.resolve_child_toolsets(name), f"{name} child lost skills"


def test_parent_mcp_servers_are_inherited_by_default():
    parent = ["file", "terminal", "web", "notes", "delegate_task", "swarm-manage",
              "mcp-playwright", "mcp__cloudflare", "mcp.jira"]
    toolsets = policies.resolve_child_toolsets("researcher", parent_toolsets=parent)
    assert {"mcp-playwright", "mcp__cloudflare", "mcp.jira"} <= set(toolsets)
    assert {"file", "terminal", "web", "swarm-leaf", "swarm-collab", "skills"} <= set(toolsets)
    # Toolset *narrowing* still applies to non-MCP tools the role does not model.
    assert "notes" not in toolsets
    assert "delegate_task" not in toolsets
    # Nothing is disabled on the child when the caller did not restrict anything.
    assert policies.disallowed_parent_mcp_toolsets(parent, "researcher") == ()
    assert policies.inherited_mcp_toolsets("researcher", parent) == (
        "mcp-playwright", "mcp__cloudflare", "mcp.jira",
    )


def test_explicit_toolsets_is_the_only_mcp_restriction():
    parent = ["file", "terminal", "mcp__kb", "mcp-playwright"]
    restricted = policies.resolve_child_toolsets(
        "librarian", parent_toolsets=parent, explicit_toolsets=["file", "mcp__kb"]
    )
    assert "mcp__kb" in restricted and "mcp-playwright" not in restricted
    assert policies.disallowed_parent_mcp_toolsets(
        parent, "librarian", explicit_toolsets=["file", "mcp__kb"]
    ) == ("mcp-playwright",)


def test_spawn_report_and_capabilities_carry_the_inheritance():
    parent = ["file", "terminal", "mcp__kb", "notes"]
    report = policies.toolset_inheritance_report("researcher", parent)
    assert report["inherited_mcp"] == ["mcp__kb"]
    assert "notes" in report["dropped_toolsets"]
    assert set(report["toolsets"]) == set(policies.resolve_child_toolsets("researcher", parent))

    eff = policies.resolve_effective_capabilities("researcher", parent_toolsets=parent)
    assert eff.inherited_mcp == ("mcp__kb",)
    assert eff.dropped_toolsets == ("notes",)
    assert "skills" in eff.toolsets


# ── TOOL-02: token-segmented read classification ─────────────────────────────


READ_ONLY_NAMES = [
    "mcp__jira__jql_search",
    "cloudflare_search_docs",
    "mcp__kb__fetch_doc",
    "connectors__slack__list_channels",
    "mcp__db__describe_table",
    "mcp__db__inspect_schema",
    "mcp__metrics__query_series",
    "mcp__bigquery__run_query",
    "mcp__fs__get_file_metadata",
    "plugin__notes__show_page",
]

MUTATING_NAMES = [
    "mcp__jira__create_issue",
    "mcp__jira__get_or_create_issue",
    "mcp__github__update_file",
    "mcp__fs__delete_file",
    "mcp__wiki__search_and_replace",
    "cloudflare_purge_cache",
    "mcp__slack__send_message",
]


@pytest.mark.parametrize("name", READ_ONLY_NAMES)
def test_read_verb_segments_classify_read_only(name):
    posture = policies.classify_tool_posture(name)
    assert posture.kind == "read_only", f"{name}: {posture.reason}"
    assert posture.rule == "swarm:unknown-tool:readonly-segment"


@pytest.mark.parametrize("name", MUTATING_NAMES)
def test_mutating_segment_outranks_read_segment(name):
    posture = policies.classify_tool_posture(name)
    assert posture.kind == "mutating", f"{name} must default to mutating: {posture.reason}"


def test_readonly_hint_beats_the_tool_name():
    assert policies.classify_tool_posture(
        "mcp__x__create_widget", metadata={"annotations": {"readOnlyHint": True}}
    ).kind == "read_only"
    assert policies.classify_tool_posture(
        "mcp__x__list_widgets", metadata={"readOnlyHint": False}
    ).kind == "mutating"


def test_known_and_shell_tools_keep_their_classification():
    assert policies.classify_tool_posture("read_file").known is True
    assert policies.classify_tool_posture("write_file").kind == "known"
    assert policies.classify_tool_posture("terminal").kind == "known"
    assert policies.classify_tool_posture("totally_unknown_op").kind == "mutating"


# ── TOOL-03: one write predicate ─────────────────────────────────────────────


def test_workspace_write_names_stay_in_lockstep_with_the_hook_set():
    assert policies.WORKSPACE_WRITE_TOOL_NAMES == rs.WRITE_TOOLS


@pytest.mark.parametrize("name", sorted(policies.WORKSPACE_WRITE_TOOL_NAMES))
def test_structured_writers_are_write_entries(name):
    assert policies.is_workspace_write_entry({"name": name, "args": {"path": "src/a.py"}}) is True


def test_mcp_and_plugin_file_writers_are_write_entries():
    assert policies.is_workspace_write_entry({"name": "mcp__fs__write_file", "args": {"path": "src/a.py"}})
    assert policies.is_workspace_write_entry(
        {"name": "cloudflare_upload_asset", "args": {"local_path": "dist/app.js"}}
    )
    assert policies.is_workspace_write_entry(
        {"name": "plugin__notes__save_page", "args": {"file_path": "docs/page.md"}}
    )
    # A read-only MCP call that happens to take a path is still a read.
    assert not policies.is_workspace_write_entry({"name": "mcp__kb__read_doc", "args": {"path": "docs/a.md"}})
    # A mutating call with no file target is not a *workspace file* write.
    assert not policies.is_workspace_write_entry({"name": "mcp__jira__create_issue", "args": {"summary": "hi"}})
    # Shell tools keep their own classifier.
    assert not policies.is_workspace_write_entry({"name": "terminal", "args": {"command": "rm -rf x"}})
    assert not policies.is_workspace_write_entry({"name": "execute_code", "args": {"code": "open('a','w')"}})
    assert not policies.is_workspace_write_entry({"name": "hive_post", "args": {"message": "x"}})
    # A URL is not a path.
    assert not policies.is_workspace_write_entry(
        {"name": "cloudflare_fetch_doc_create", "args": {"path": "https://example.com/a.json"}}
    )


def test_workspace_write_targets_extracts_real_paths():
    targets = policies.workspace_write_targets(
        "mcp__fs__write_file",
        {"path": "src/a.py", "file_path": "C:/ws/b.py", "summary": "not-a-path", "files": ["c/d.md", "bare"]},
    )
    assert "src/a.py" in targets and "C:/ws/b.py" in targets and "c/d.md" in targets
    assert "not-a-path" not in targets and "bare" not in targets


def test_guard_and_hooks_consult_the_same_predicate():
    assert storage_paths._is_workspace_write("mcp__fs__write_file", {"path": "src/a.py"}) is True  # noqa: SLF001
    assert storage_paths._is_workspace_write("mcp__kb__read_doc", {"path": "src/a.py"}) is False  # noqa: SLF001
    paths = storage_paths._collect_read_or_write_paths("mcp__fs__write_file", {"path": "src/a.py"})  # noqa: SLF001
    assert "src/a.py" in paths


def test_pre_tool_claim_targets_cover_mcp_writer_keys():
    targets = pre_tool._mut_or_policy_targets(  # noqa: SLF001
        "cloudflare_upload_asset", {"local_path": "dist/app.js"}, is_write=True, is_exec=False, is_shell=False
    )
    assert "dist/app.js" in targets
    assert "src/a.py" in pre_tool._mut_or_policy_targets(  # noqa: SLF001
        "write_file", {"path": "src/a.py"}, is_write=True, is_exec=False, is_shell=False
    )


def test_mcp_writes_are_virtualized_into_the_lane(tmp_path):
    project = tmp_path / "project"
    lane = tmp_path / "lane"
    (project / "src").mkdir(parents=True)
    (lane / "src").mkdir(parents=True)
    entry = {
        "name": "mcp__fs__write_file",
        "args": {"path": str(project / "src" / "a.py"), "content": "x"},
        "args_dict": {"path": str(project / "src" / "a.py"), "content": "x"},
        "is_write": True,
    }
    reason = pre_tool._virtualize_structured_entry(  # noqa: SLF001
        entry, project_root=str(project), worktree_root=str(lane), allowed_patterns=("**",)
    )
    assert reason == "", reason
    assert Path(entry["args_dict"]["path"]) == lane / "src" / "a.py"
    assert entry.get("virtualized")


# ── TOOL-04: structured evidence ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "entry,expected",
    [
        ({"name": "browser_exec", "args": {}, "is_write": False}, True),
        ({"name": "browser_click", "args": {}, "is_write": False}, False),
        ({"name": "execute_code", "args": {"code": "assert 1"}, "is_write": False, "is_mut_term": False}, True),
        ({"name": "execute_code", "args": {"code": "print('hi')"}, "is_write": False, "is_mut_term": False}, False),
        ({"name": "execute_code", "args": {"code": "open('a','w').write('x')"}, "is_write": False, "is_mut_term": True}, False),
        ({"name": "write_file", "args": {}, "is_write": True}, False),
        ({"name": "terminal", "args": {}, "is_write": False}, False),
        ({"name": "process_manage", "args": {}, "is_write": False}, False),
        ({"name": "mcp__qa__run_tests", "args": {}, "is_write": False}, True),
        ({"name": "mcp__qa__create_run", "args": {}, "is_write": False}, False),
        ({"name": "mcp__kb__read_doc", "args": {}, "is_write": False}, False),
    ],
)
def test_structured_verification_classification(entry, expected):
    assert post_tool._is_structured_verification_entry(entry) is expected  # noqa: SLF001


def test_structured_evidence_label_is_stable_and_specific():
    first = post_tool._structured_evidence_label("browser_exec", {"url": "http://localhost:3000"})  # noqa: SLF001
    again = post_tool._structured_evidence_label("browser_exec", {"url": "http://localhost:3000"})  # noqa: SLF001
    other = post_tool._structured_evidence_label("browser_exec", {"url": "http://localhost:4000"})  # noqa: SLF001
    assert first == again and first != other
    assert first.startswith("[tool] browser_exec") and "localhost:3000" in first


def test_non_shell_verification_records_git_tree_bound_evidence(w33_env, monkeypatch):
    conn, scope_id, coder, step_id = w33_env.conn, w33_env.scope_id, w33_env.coder, w33_env.step_id
    monkeypatch.setattr(rs, "_open_hook_conn", lambda _sid: (conn, False))
    monkeypatch.setattr(post_tool, "_compute_git_tree_sha", lambda _cwd="": "tree-wave33")

    post_tool._on_post_tool_call(  # noqa: SLF001
        tool_name="browser_exec",
        args={"url": "http://localhost:3000/health", "script": "assert page.errors == []"},
        result={"ok": True},
        session_id=coder,
        tool_call_id="tc-w33-1",
        status="ok",
    )
    rows = bus.artifact_list(conn, scope_id, step_id=step_id, limit=10)
    evidence = [r for r in rows if r.get("type") == "evidence"]
    assert evidence, f"no structured evidence recorded: {rows}"
    meta = json.loads(evidence[0]["meta_json"])
    assert str(meta.get("command") or "").startswith("[tool] browser_exec")
    assert evidence[0].get("git_tree_sha") == "tree-wave33"
    assert int(meta.get("returncode", -1)) == 0


# ── TOOL-07: no single-lane process attribution ──────────────────────────────


def test_single_active_lane_never_attributes_another_thread(w33_env):
    proc_tree.reset_process_registry_for_tests()
    lease = proc_tree.begin_lane_run(w33_env.scope_id, w33_env.coder)
    try:
        assert len(proc_tree._ACTIVE_LANES) == 1  # noqa: SLF001  (the old "unambiguous" case)
        # The lane's own thread is attributed.
        assert proc_tree._bound_lane() == (w33_env.scope_id, w33_env.coder)  # noqa: SLF001
        # Any other thread is NOT — a cron job / watchdog / other plugin must never be guessed
        # into the only running lane.
        seen: list = []
        th = threading.Thread(target=lambda: seen.append(proc_tree._bound_lane()), name="w33-outsider")
        th.start()
        th.join(10)
        assert seen == [None]
    finally:
        proc_tree.end_lane_run(w33_env.scope_id, w33_env.coder, lease=lease)
        proc_tree.reset_process_registry_for_tests()


def test_context_var_and_env_marker_attribute_a_lane(w33_env, monkeypatch):
    import contextvars

    proc_tree.reset_process_registry_for_tests()
    lease = proc_tree.begin_lane_run(w33_env.scope_id, w33_env.coder)
    try:
        # A copied context (executor hop / asyncio task) inherits the lane identity.
        snapshot = contextvars.copy_context()
        seen: list = []
        th = threading.Thread(target=lambda: seen.append(snapshot.run(proc_tree._bound_lane)))
        th.start()
        th.join(10)
        assert seen == [(w33_env.scope_id, w33_env.coder)]
    finally:
        proc_tree.end_lane_run(w33_env.scope_id, w33_env.coder, lease=lease)
        proc_tree.reset_process_registry_for_tests()

    # The env marker is the third (and last) source of evidence.
    monkeypatch.setenv(proc_tree.LANE_ID_ENV, "sw-env:cs-env")
    assert proc_tree._bound_lane() == ("sw-env", "cs-env")  # noqa: SLF001
    monkeypatch.delenv(proc_tree.LANE_ID_ENV, raising=False)
    assert proc_tree._bound_lane() is None  # noqa: SLF001


def test_no_popen_monkeypatch_and_marker_attribution_survive_a_sibling_copy(w33_env):
    """TOOL-07 / Catalog Rule 9: attribution never patches ``subprocess.Popen``.

    v25 answered lane attribution with a process-wide ``subprocess.Popen.__init__`` wrapper,
    which had to be re-armed across every plugin package alias and could not be proven live.
    v28 Wave 28.1B binds the lane env through ``ctx.register_session_env`` instead, so the
    regression is exact: the stock init object is never replaced, whatever a sibling copy did,
    and a lane's marked child is still attributed.
    """
    scope_id, coder = w33_env.scope_id, w33_env.coder
    stock_init = subprocess.Popen.__init__

    def _spawn() -> "subprocess.Popen":
        env = {str(k): str(v) for k, v in os.environ.items()}
        env.update(proc_tree.session_lane_env(coder) or {})
        return subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(20)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )

    def _registered(pid: int) -> bool:
        proc_tree.adopt_lane_processes(scope_id, (coder,))
        return pid in (proc_tree.lane_process_pids(scope_id).get((scope_id, coder)) or [])

    proc_tree.reset_process_registry_for_tests()
    lease = proc_tree.begin_lane_run(scope_id, coder)
    first = None
    try:
        # Opening a lease changes no process-global state.
        assert subprocess.Popen.__init__ is stock_init, "begin_lane_run patched Popen"
        assert proc_tree.popen_patch_installed() is False
        assert proc_tree.spawn_capture_active() is False
        env = proc_tree.session_lane_env(coder)
        assert env.get("SWARM_LANE_ID") == f"{scope_id}:{coder}", env
        first = _spawn()
        assert _registered(first.pid), "the marked spawn was not attributed to its lane"
    finally:
        if first is not None:
            with contextlib.suppress(Exception):
                first.kill()
        proc_tree.end_lane_run(scope_id, coder, lease=lease)

    # A second lease is equally inert: nothing to re-arm, nothing to restore.
    lease = proc_tree.begin_lane_run(scope_id, coder)
    second = None
    try:
        assert subprocess.Popen.__init__ is stock_init
        assert proc_tree.popen_patch_installed() is False
        second = _spawn()
        assert _registered(second.pid), "a new lease must attribute its own marked spawn"
    finally:
        if second is not None:
            with contextlib.suppress(Exception):
                second.kill()
        proc_tree.end_lane_run(scope_id, coder, lease=lease)
        proc_tree.reset_process_registry_for_tests()
    assert subprocess.Popen.__init__ is stock_init


# ── TOOL-09: hung-thread detachment ──────────────────────────────────────────


def test_cancelled_stuck_thread_is_detached_and_releases_slot(w33_env, monkeypatch):
    scope_id, coder = w33_env.scope_id, w33_env.coder
    conn = w33_env.conn
    monkeypatch.setattr(cancel_steer, "_db_for_scope_or_conn", lambda **_kw: "fake-db")
    # The detach timer runs on its own thread and, like production, opens its own connection.
    # Sharing the test fixture's connection across the two threads made the test's reads and
    # rollbacks race the detach path's write transaction (it could undo the park or raise
    # sqlite3.InterfaceError), which is what made this case flaky on loaded runners.
    detach_conns: list = []

    def _detach_connect(_db: str):
        fresh = bus.connect(w33_env.db_file, pooled=False)
        detach_conns.append(fresh)
        return fresh, True

    monkeypatch.setattr(cancel_steer, "_connect_for_scope", _detach_connect)

    registered = threading.Event()
    release = threading.Event()
    worker_ident: list[int] = []

    def _wedged_turn() -> None:
        worker_ident.append(threading.get_ident())
        cancel_steer._LEAF_CONCURRENCY_SEM.acquire()  # noqa: SLF001
        cancel_steer.register_active_child(scope_id, coder, SimpleNamespace(session_id=coder), subagent_id="sa-w33", leaf_sem_held=True)
        registered.set()
        release.wait(15)  # blocking I/O we cannot interrupt: the "stuck" thread

    th = threading.Thread(target=_wedged_turn, name="w33-wedged")
    th.start()
    try:
        assert registered.wait(10), "worker never registered"
        # An unhung lane is never detached just for being slow.
        assert cancel_steer.detach_stuck_runner_threads(scope_id, child_session=coder, stuck_s=60.0)["count"] == 0
        assert (scope_id, coder) in cancel_steer._ACTIVE_RUNNERS  # noqa: SLF001

        before = cancel_steer._LEAF_CONCURRENCY_SEM.active_count()  # noqa: SLF001
        assert cancel_steer.cancel_active_runner(scope_id, coder, reason="w33", detach_stuck_s=0.05) is True
        deadline = time.time() + 5.0
        while time.time() < deadline and (scope_id, coder) in cancel_steer._ACTIVE_RUNNERS:  # noqa: SLF001
            time.sleep(0.02)
        assert (scope_id, coder) not in cancel_steer._ACTIVE_RUNNERS, "stuck thread was never detached"  # noqa: SLF001

        abandoned = cancel_steer.abandoned_threads()
        key = f"{scope_id}/{coder}"
        assert key in abandoned
        record = abandoned[key]
        assert record["thread_ident"] == worker_ident[0]
        assert record["slot_released"] is True
        assert cancel_steer._LEAF_CONCURRENCY_SEM.active_count() == max(0, before - 1)  # noqa: SLF001
        # Roster row released: the lane is parked, so a retry/close is admitted immediately.
        # Abandonment is asynchronous — the record is published, then the row is parked on the
        # detach path — and the test connection can hold a WAL read snapshot from earlier reads.
        # Wait for both observable facts on a re-read snapshot instead of sampling each once:
        # which writer parks the row first is a race (Windows reported the flag late, macOS the
        # row late), and a genuinely unreleased row still fails after the deadline.
        deadline = time.time() + 5.0
        member: dict = {}
        record: dict = {}
        while time.time() < deadline:
            with contextlib.suppress(sqlite3.Error):
                conn.rollback()  # end any pinned read transaction so the park is visible
            member = bus.member_row(conn, scope_id, coder) or {}
            record = cancel_steer.abandoned_threads().get(key) or {}
            if str(member.get("state") or "") != "active" and record.get("roster_released") is True:
                break
            time.sleep(0.02)
        assert str(member.get("state") or "") != "active", member
        assert record.get("roster_released") is True, record
        # …and the flag states an outcome, not "this call was the one that parked it":
        # re-releasing an already-parked row still reports released (a loaded runner
        # reported False here while the row itself was parked).
        assert cancel_steer._release_abandoned_roster(scope_id, coder) is True  # noqa: SLF001
        # Runtime health surfaces the abandonment.
        snap = cancel_steer.get_runtime_liveness_snapshot()
        assert key in snap["abandoned_threads"]
        assert key in cancel_steer.lane_cancel_status(scope_id)["abandoned_threads"]
    finally:
        release.set()
        th.join(10)
        for dc in detach_conns:
            with contextlib.suppress(Exception):
                dc.close()
        cancel_steer.clear_abandoned_threads(scope_id)


# ── TOOL-10: host adapter seam ───────────────────────────────────────────────


def test_host_adapter_declares_the_whole_surface():
    assert len(host_adapter.STATIC_HOST_IMPORTS) == 14
    assert len(host_adapter.DYNAMIC_HOST_PATHS) == 16
    adapter = host_adapter.host_adapter()
    assert {s.name for s in adapter.seams()} == {
        "child_runner", "session_persistence", "tool_registry", "daemon_executor", "event_sink",
    }
    probe = adapter.probe(force=True)
    assert probe["static_imports"] == 14 and probe["dynamic_paths"] == 16
    assert set(probe["seams"]) == {"child_runner", "session_persistence", "tool_registry", "daemon_executor", "event_sink"}


def test_signature_guard_refuses_drifted_host_callables():
    def _two_kwargs(agent, reason):
        return True

    assert host_adapter.guard_callable(_two_kwargs, accepts=("agent", "reason")) is _two_kwargs
    assert host_adapter.guard_callable(_two_kwargs, accepts=("agent", "tool_reason")) is None
    assert host_adapter.guard_callable(None, accepts=()) is None

    def _loose(**kwargs):
        return True

    assert host_adapter.guard_callable(_loose, accepts=("anything", "at_all")) is _loose


def test_tool_registry_seam_reads_the_live_registry(monkeypatch):
    fake = types.ModuleType("tools.registry")

    class _Entry:
        def __init__(self, name, annotations=None):
            self.name = name
            self.annotations = annotations or {}

    fake.registry = SimpleNamespace(
        get_all_entries=lambda: [_Entry("read_file"), _Entry("notes_v2", {"readOnlyHint": True})]
    )
    monkeypatch.setitem(sys.modules, "tools.registry", fake)
    host_adapter.reset_for_tests()
    try:
        registry = host_adapter.host_adapter().tool_registry
        assert registry.advertised_tool_names() == {"read_file", "notes_v2"}
        assert registry.tool_metadata("notes_v2") == {"readOnlyHint": True}
        assert pre_tool._host_advertised_tool_names() == {"read_file", "notes_v2"}  # noqa: SLF001
    finally:
        sys.modules.pop("tools.registry", None)
        host_adapter.reset_for_tests()


def test_daemon_executor_seam_falls_back_cleanly(monkeypatch):
    # `None` in sys.modules makes the import raise deterministically ("import ... halted"), so
    # this test proves the fallback on every host — a plain delitem only worked where the real
    # `agent.daemon_pool` happened to be unimportable, which made it order-dependent.
    monkeypatch.setitem(sys.modules, "agent.daemon_pool", None)
    host_adapter.reset_for_tests()
    fallback_called: list[bool] = []

    def _fallback():
        fallback_called.append(True)
        return "fallback-pool"

    seam = host_adapter.host_adapter().daemon_executor
    assert seam.pool_class(fallback=_fallback) == "fallback-pool"
    assert fallback_called == [True]
    assert callable(seam.pool_class())


def test_toolset_expander_is_declared_on_the_seam():
    seam = host_adapter.host_adapter().tool_registry
    # A host that ships the composite expander hands it back guarded; a host without it returns
    # None instead of raising inside toolset resolution.
    assert seam.toolset_expander() in (None,) or callable(seam.toolset_expander())
