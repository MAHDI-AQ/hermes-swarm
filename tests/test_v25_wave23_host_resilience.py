"""v25.2 Wave 2.3 host resilience: host canary, unknown/MCP tool posture, provider freeze,
dynamic packet budget, invisible shadow git, laptop-sleep grace and boot recovery prompt.

Every fixture is a real throwaway HERMES_HOME + real ``git`` calls; zero LLM calls.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess

import pytest

from _kit import load

bus = load("bus")
init = load("__init__")
pre_tool = load("_hooks.pre_tool")
capability = load("_policies.capability")
bridge = load("_runner.hermes_bridge")
child_turn = load("_runner.child_turn")
shadow_git = load("_runner.shadow_git")
wd_service = load("_watchdog.service")
wd_state = load("_watchdog.state")


# ── fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture()
def env(tmp_path, monkeypatch):
    hh = tmp_path / "hermes-home"
    la = tmp_path / "localappdata"
    hh.mkdir(parents=True, exist_ok=True)
    la.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.setenv("LOCALAPPDATA", str(la))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(load("tools"), "_db_path", lambda: db)
    conn = bus.connect(db)
    pre_tool.reset_tool_metadata_for_tests()
    bridge.reset_host_internals_cache_for_tests()
    wd_service.clear_sleep_grace()
    yield tmp_path, conn, db
    pre_tool.reset_tool_metadata_for_tests()
    bridge.reset_host_internals_cache_for_tests()
    wd_service.clear_sleep_grace()
    bus.close_pooled(db)


def _open_scope(conn, scope_id: str, root: pathlib.Path, owner: str) -> None:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        vision_anchor="wave 2.3 host resilience",
        loop_spec={"project_root": str(root), "opt_in": True},
    )


def _member(conn, scope_id: str, session: str, *, role: str = "coder", root: pathlib.Path,
            allowed: list[str] | None = None, state: str = "active") -> int:
    bus.roster_upsert(
        conn,
        scope_id,
        session,
        role_name=f"{role}-{session[-4:]}",
        role_profile=role,
        state=state,
        allowed_paths=allowed or ["**"],
    )
    step_id = bus.step_create(
        conn,
        scope_id,
        f"{role}-lane-{session[-4:]}",
        role_profile=role,
        lane_key=f"{role}-lane-{session[-4:]}",
        work_packet={"allowed_paths": allowed or ["**"], "project_root": str(root)},
    )
    conn.execute(
        "UPDATE steps SET status='active', child_session=? WHERE scope_id=? AND step_id=?",
        (session, scope_id, step_id),
    )
    conn.commit()
    return int(step_id)


def _git(cwd: pathlib.Path | str, *args: str) -> subprocess.CompletedProcess[str]:
    cmd = ["git"]
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
    cmd.extend(["-C", str(cwd), *args])
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


# ── (a) host internals canary ────────────────────────────────────────────────

def test_verify_host_internals_detects_drift(monkeypatch):
    def _drifted(module_path: str, attr: str):
        if attr == "_run_child_lifecycle":
            return None
        return lambda *a, **k: None

    monkeypatch.setattr(bridge, "_resolve_dynamic_attr", _drifted)
    report = bridge.verify_host_internals(force=True)
    assert report["ok"] is False
    assert report["compat"] == "host_internals_drift"
    assert any("_run_child_lifecycle" in m for m in report["missing"])
    assert bridge.host_bridge_posture(force=True) == "delegation"
    # A drifted host parks the wake for delegation instead of marking it a runtime error.
    drift = child_turn.host_drift_blocks_persistent(None, lambda: None, lambda: None, object())
    assert drift is not None and drift["compat"] == "host_internals_drift"
    # With every private hook present there is no drift to report.
    assert child_turn.host_drift_blocks_persistent(
        lambda *a, **k: None, lambda *a, **k: None, lambda *a, **k: None, object()
    ) is None


def test_verify_host_internals_ok_caches_and_resumes(monkeypatch):
    monkeypatch.setattr(bridge, "_resolve_dynamic_attr", lambda m, a: (lambda *x, **k: None))
    assert bridge.verify_host_internals(force=True)["ok"] is True
    assert bridge.host_bridge_posture(force=True) == "persistent"
    # Cached: a later probe that would drift is not consulted until the TTL expires.
    monkeypatch.setattr(bridge, "_resolve_dynamic_attr", lambda m, a: None)
    cached = bridge.verify_host_internals()
    assert cached["ok"] is True and cached["cached"] is True
    assert bridge.verify_host_internals(force=True)["ok"] is False


# ── (c) provider outage classification ───────────────────────────────────────

@pytest.mark.parametrize(
    ("exc", "kind", "status"),
    (
        (Exception("HTTP 401 Unauthorized: invalid api key"), "provider_auth", 401),
        (Exception("Error code: 402 - payment required"), "provider_payment", 402),
        (Exception("429 Too Many Requests"), "provider_quota", 429),
        (ConnectionRefusedError(111, "Connection refused"), "provider_unreachable", 111),
        (Exception("503 Service Unavailable"), "provider_unavailable", 503),
    ),
)
def test_classify_provider_outage_kinds(exc, kind, status):
    outage = bridge.classify_provider_outage(exc)
    assert outage is not None
    assert outage["kind"] == kind
    assert outage["burns_attempt"] is False
    assert outage["park"] == "paused_provider"
    assert outage["resume"] == "resume_on_command"
    if status != 111:
        assert outage["status"] == status


@pytest.mark.parametrize(
    "exc",
    (
        ValueError("test_something failed: expected 2 got 3"),
        RuntimeError("patch context did not match"),
        "empty assistant response",
    ),
)
def test_classify_provider_outage_ignores_task_errors(exc):
    assert bridge.classify_provider_outage(exc) is None
    assert bridge.is_provider_outage(exc) is False


def test_provider_pause_parks_lane_without_burning_attempt(env):
    base, conn, _db = env
    repo = base / "repo-provider"
    repo.mkdir()
    scope = "sw-w23-provider"
    _open_scope(conn, scope, repo, "owner_prov")
    step_id = _member(conn, scope, "cs_prov", role="coder", root=repo)
    attempt_before = int(
        conn.execute("SELECT attempt FROM steps WHERE scope_id=? AND step_id=?", (scope, step_id)).fetchone()[0]
    )

    outage = bridge.classify_provider_outage(Exception("402 payment required"))
    assert child_turn._pause_for_provider_outage(
        conn, scope, scope, "cs_prov", {"model": "m"}, {"owner_session": "owner_prov"}, outage
    ) is True

    pause = child_turn.provider_pause_state(conn, scope)
    assert pause["kind"] == "provider_payment" and pause["resume"] == "swarm_resume"
    scope_row = conn.execute(
        "SELECT watchdog_muted FROM scopes WHERE scope_id=?", (scope,)
    ).fetchone()
    assert int(scope_row["watchdog_muted"] or 0) == 1
    member = bus.member_row(conn, scope, "cs_prov")
    assert member["state"] == "waiting"
    assert int(member["pending_wake"] or 0) == 1
    attempt_after = int(
        conn.execute("SELECT attempt FROM steps WHERE scope_id=? AND step_id=?", (scope, step_id)).fetchone()[0]
    )
    assert attempt_after == attempt_before  # an outage never burns an attempt

    resumed = child_turn.resume_after_provider_outage(conn, scope, scope)
    assert resumed["resumed"] is True
    assert child_turn.provider_pause_state(conn, scope) == {}
    scope_row = conn.execute(
        "SELECT watchdog_muted FROM scopes WHERE scope_id=?", (scope,)
    ).fetchone()
    assert int(scope_row["watchdog_muted"] or 0) == 0
    # Idempotent: nothing to resume the second time.
    assert child_turn.resume_after_provider_outage(conn, scope, scope)["resumed"] is False


# ── (b) unknown / third-party tool posture ───────────────────────────────────

def test_unknown_tool_posture_defaults_to_mutating():
    posture = capability.classify_tool_posture("mcp__jira__delete_issue")
    assert posture.kind == "mutating"
    assert posture.rule == "swarm:unknown-tool:mutating"
    assert posture.third_party is True
    # read-only verb allowlist
    assert capability.classify_tool_posture("mcp__jira__get_issue").kind == "read_only"
    assert capability.classify_tool_posture("mcp__jira__list_boards").kind == "read_only"
    assert capability.classify_tool_posture("connectors__drive__search_files").kind == "read_only"
    # readOnlyHint=True lifts the default, flat and nested; False does not
    assert capability.classify_tool_posture(
        "mcp__jira__purge", metadata={"readOnlyHint": True}
    ).kind == "read_only"
    assert capability.classify_tool_posture(
        "mcp__jira__purge", metadata={"annotations": {"readOnlyHint": True}}
    ).kind == "read_only"
    assert capability.classify_tool_posture(
        "mcp__jira__purge", metadata={"readOnlyHint": False}
    ).kind == "mutating"
    # host built-ins and hive_* stay known
    assert capability.classify_tool_posture("read_file").kind == "known"
    assert capability.classify_tool_posture("hive_scope").kind == "known"
    assert capability.tool_read_only_hint({"readOnlyHint": True}) is True


def test_pre_tool_denies_unknown_tool_for_read_only_judge(env):
    base, conn, _db = env
    repo = base / "repo-judge"
    repo.mkdir()
    scope = "sw-w23-judge"
    _open_scope(conn, scope, repo, "owner_judge")
    _member(conn, scope, "cs_verifier", role="verifier", root=repo)

    res = pre_tool._on_pre_tool_call(
        tool_name="mcp__jira__delete_issue",
        args={"issue": "A-1"},
        session_id="cs_verifier",
    )
    assert isinstance(res, dict) and res.get("action") == "block", res
    assert "mcp__jira__delete_issue" in res["message"]
    assert "swarm:unknown-tool" in res["message"]

    # A read-only verb on the same judge is allowed.
    assert pre_tool._on_pre_tool_call(
        tool_name="mcp__jira__get_issue", args={"issue": "A-1"}, session_id="cs_verifier"
    ) is None
    # So is a mutating verb whose metadata declares readOnlyHint.
    pre_tool.register_tool_metadata({"mcp__jira__delete_issue": {"readOnlyHint": True}})
    assert pre_tool._on_pre_tool_call(
        tool_name="mcp__jira__delete_issue", args={"issue": "A-1"}, session_id="cs_verifier"
    ) is None


def test_pre_tool_requires_approval_for_unknown_tool_on_mutating_lane(env):
    base, conn, _db = env
    repo = base / "repo-coder"
    repo.mkdir()
    scope = "sw-w23-coder"
    _open_scope(conn, scope, repo, "owner_coder")
    _member(conn, scope, "cs_coder", role="coder", root=repo)

    args = {"repo": "acme/widgets", "title": "boom"}
    res = pre_tool._on_pre_tool_call(
        tool_name="mcp__github__create_issue", args=args, session_id="cs_coder"
    )
    assert isinstance(res, dict), res
    assert res.get("action") == "approve"
    assert res.get("rule_key", "").startswith("swarm:unknown-tool:")
    assert "mcp__github__create_issue" in res["message"]

    # A parameter-bound approval for exactly this payload lifts the gate once.
    import hashlib

    a_hash = hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode()).hexdigest()
    rec = bus.pending_action_enqueue(
        conn,
        scope,
        actor_session="human",
        tool_name="mcp__github__create_issue",
        args_json=json.dumps(args),
        args_sha256=a_hash,
        tier=3,
        reason="wave 2.3 approval",
    )
    conn.execute(
        "UPDATE pending_external_actions SET status='approved', resolved_ts=? WHERE id=?",
        (bus._now() if hasattr(bus, "_now") else __import__("time").time(), int(rec["id"])),
    )
    conn.commit()
    assert pre_tool._on_pre_tool_call(
        tool_name="mcp__github__create_issue", args=args, session_id="cs_coder"
    ) is None


def test_pre_tool_primary_blocks_unknown_tool(env):
    base, conn, _db = env
    repo = base / "repo-primary"
    repo.mkdir()
    scope = "sw-w23-primary"
    _open_scope(conn, scope, repo, "owner_prim")

    res = pre_tool._on_pre_tool_call(
        tool_name="mcp__jira__delete_issue", args={"issue": "B-2"}, session_id="owner_prim"
    )
    assert isinstance(res, dict) and res.get("action") == "block", res
    assert "swarm:unknown-tool" in res["message"]


# ── (d) dynamic packet context budget ────────────────────────────────────────

def test_packet_budget_scales_with_context_window():
    small = capability.packet_context_budget("qwen2.5-coder:7b")
    large = capability.packet_context_budget("claude-sonnet-4")
    assert small["context_window"] == 32_000
    assert large["context_window"] == 200_000
    assert small["packet_chars"] < large["packet_chars"]
    assert small["file_index_entries"] < large["file_index_entries"]
    # Explicit window wins over the name heuristic, and is clamped.
    assert capability.packet_context_budget("anything", context_window=8_000)["packet_chars"] <= small["packet_chars"]
    assert capability.packet_context_budget("", context_window=1)["context_window"] == 2_000
    assert capability.model_context_window("qwen", config={"qwen": 16_000}) == 16_000


def test_fit_packet_trims_elastic_sections_only():
    budget = capability.packet_context_budget("qwen", context_window=2_000)
    files = ", ".join(f"src/file_{i}.py" for i in range(400))
    packet = (
        "Goal: hard requirement that must survive\n\n"
        f"Workspace files:\n{files}\n\n"
        "Active hive_memory facts:\n" + "\n".join(f"- fact {i}" for i in range(80)) + "\n\n"
        "Acceptance: all tests pass"
    )
    out = capability.fit_packet(packet, budget)
    assert "Goal: hard requirement that must survive" in out
    assert "more)" in out
    assert len(out) <= budget["packet_chars"] + 200
    assert out.count("- fact ") <= budget["notes_lines"]
    # Already-small packets are returned verbatim.
    assert capability.fit_packet("tiny", budget) == "tiny"


# ── (e) shadow git for non-git project roots ─────────────────────────────────

def test_shadow_git_gives_non_git_root_a_tree_and_undo(env, tmp_path):
    base, conn, _db = env
    project = base / "plain-folder"
    project.mkdir()
    (project / "notes.md").write_text("v1\n", encoding="utf-8")
    bus_root = base / "shadow-bus"

    info = shadow_git.ensure_shadow_repo(str(project), str(bus_root), "sw-w23-shadow")
    assert info["ok"] is True, info
    assert info["created"] is True
    assert not (project / ".git").exists()  # never a .git inside the user's folder

    (project / "notes.md").write_text("v2\n", encoding="utf-8")
    (project / "new.txt").write_text("new\n", encoding="utf-8")
    status = shadow_git.changed_paths(info["git_dir"], str(project))
    assert status["ok"] is True
    assert set(status["paths"]) == {"notes.md", "new.txt"}
    assert "notes.md" in shadow_git.diff_stat(info["git_dir"], str(project))["stat"]
    assert shadow_git.tree_sha(info["git_dir"], str(project))

    probe = shadow_git.probe(str(project), bus_roots=[str(bus_root)])
    assert probe["ok"] is True and probe["shadow"] is True
    assert probe["head"] == info["head"]

    undo = shadow_git.undo(info["git_dir"], str(project), sha=info["head"])
    assert undo["ok"] is True
    assert (project / "notes.md").read_text(encoding="utf-8") == "v1\n"
    assert not (project / "new.txt").exists()


def test_watchdog_reconciles_shadow_repos_for_nongit_scopes(env):
    base, conn, db = env
    project = base / "plain-scope"
    project.mkdir()
    (project / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    scope = "sw-w23-shadow-reconcile"
    _open_scope(conn, scope, project, "owner_shadow")
    bus_root = base / "bus-root"

    res = wd_service.ensure_shadow_repos(conn, str(bus_root))
    assert res["ok"] is True
    assert scope in res["created"]
    git_dir = shadow_git.shadow_dir(str(bus_root), scope)
    assert os.path.isfile(os.path.join(git_dir, "HEAD"))
    assert not (project / ".git").exists()
    # Idempotent: an existing shadow repo is not re-created.
    again = wd_service.ensure_shadow_repos(conn, str(bus_root))
    assert again["created"] == []


def test_project_root_probe_falls_back_to_shadow_repo(env, monkeypatch):
    base, conn, _db = env
    project = base / "plain-probe"
    project.mkdir()
    (project / "a.txt").write_text("x\n", encoding="utf-8")
    bus_root = base / "probe-bus"
    info = shadow_git.ensure_shadow_repo(str(project), str(bus_root), "sw-w23-probe")
    assert info["ok"] is True
    (project / "a.txt").write_text("y\n", encoding="utf-8")

    monkeypatch.setenv("HERMES_SWARM_SHADOW_BUS_ROOT", str(bus_root))
    pre_tool._SHADOW_GIT_MOD = None
    probe = pre_tool._project_root_probe(str(project))
    assert probe["ok"] is True
    assert probe.get("shadow") is True
    assert probe["head"] == info["head"]
    assert "a.txt" in probe["paths"]
    pre_tool._SHADOW_GIT_MOD = None


# ── (f) workspace missing ────────────────────────────────────────────────────

def test_missing_workspace_pauses_mutations(env):
    base, conn, _db = env
    project = base / "vanishing"
    project.mkdir()
    scope = "sw-w23-missing"
    _open_scope(conn, scope, project, "owner_missing")
    _member(conn, scope, "cs_coder2", role="coder", root=project)
    # Scope open now materializes the durable Tier-1 project brain (`.swarm/brain`)
    # inside the workspace; simulate a vanished workspace by removing the whole tree.
    shutil.rmtree(project)

    res = pre_tool._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(project / "src" / "a.py"), "content": "x = 1\n"},
        session_id="cs_coder2",
    )
    assert isinstance(res, dict) and res.get("action") == "block", res
    assert "paused_workspace_missing" in res["message"]
    state = bus.scope_watchdog_state_get(conn, scope)
    assert state.get("workspace_missing", {}).get("root") == str(project)


# ── (g) laptop sleep grace + polite reboot prompt ────────────────────────────

def test_sleep_grace_shifts_thresholds_then_expires():
    base = float(wd_state.ZOMBIE_ACTIVE_STALE_S)
    shift = wd_service.note_tick_gap(300.0, now_mono=1000.0)
    try:
        assert shift == 420.0
        assert wd_state.ZOMBIE_ACTIVE_STALE_S == base + 420.0
        assert wd_service.sleep_grace_shift_s(now_mono=1100.0) == 420.0
        # Past the grace window the shipped thresholds come back.
        assert wd_service.sleep_grace_shift_s(now_mono=1000.0 + shift + 1.0) == 0.0
        assert wd_state.ZOMBIE_ACTIVE_STALE_S == base
        # A short tick gap is a slow sweep, not a sleep, and never shifts anything.
        assert wd_service.note_tick_gap(12.0, now_mono=5000.0) == 0.0
        assert wd_state.ZOMBIE_ACTIVE_STALE_S == base
    finally:
        wd_service.clear_sleep_grace()
    assert wd_state.ZOMBIE_ACTIVE_STALE_S == base


def test_boot_recovery_prompt_keeps_orphans_parked_and_prompts_once(env):
    base, conn, _db = env
    repo = base / "repo-boot"
    repo.mkdir()
    scope = "sw-w23-boot"
    _open_scope(conn, scope, repo, "owner_boot")
    step_id = _member(conn, scope, "cs_orphan", role="coder", root=repo, state="error")
    # An error-parked member leaves its step mid-flight: exactly the unclean-shutdown shape.
    before = conn.execute(
        "SELECT status FROM steps WHERE scope_id=? AND step_id=?", (scope, step_id)
    ).fetchone()[0]

    first = wd_service.boot_recovery_prompt(conn)
    assert first["ok"] is True
    assert [p["scope_id"] for p in first["prompted"]] == [scope]
    # Nothing was re-woken: the step is still parked where it was.
    after = conn.execute(
        "SELECT status FROM steps WHERE scope_id=? AND step_id=?", (scope, step_id)
    ).fetchone()[0]
    assert after == before
    row = conn.execute(
        "SELECT body FROM messages WHERE scope_id=? AND kind='need_decision' ORDER BY id DESC LIMIT 1",
        (scope,),
    ).fetchone()
    assert row is not None
    body = str(row["body"])
    assert "[Resume]" in body and "[Keep Parked]" in body and "[Cancel]" in body

    # One prompt per boot: a second pass in the same boot is a no-op.
    second = wd_service.boot_recovery_prompt(conn)
    assert second["prompted"] == []
    assert second["skipped"] >= 1
