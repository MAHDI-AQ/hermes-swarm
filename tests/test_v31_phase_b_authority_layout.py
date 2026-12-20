"""v0.31 Phase B — Single Role/Glob Authority, Unified Cut-4 External State Layout,
and Hook Pooling / Middleware Deduplication / KV-Cache Hygiene.

Hermetic tests: throwaway ``HERMES_HOME`` and temp repos, zero LLM/network calls.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import unicodedata
from pathlib import Path

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
init = load("__init__")
rs = load("runtime_state")
policies = load("policies")
profiles = load("_policies.profiles")
capability = load("_policies.capability")
guard_paths = load("_guard.paths")
layout = load("_brain.layout")
shift_ritual = load("_brain.shift_ritual")
live_wiring = load("_hooks.live_wiring")
pre_tool = load("_hooks.pre_tool")
post_tool = load("_hooks.post_tool")
pre_llm = load("_hooks.pre_llm")
middleware = load("_hooks.middleware")
telemetry_budget = load("_hooks.telemetry_budget")
lifecycle = load("_hooks.lifecycle")
cascade = load("_spaces.cascade")
wiki = load("_spaces.wiki")
packs = load("_spaces.packs")
voice_distiller = load("_spaces.voice_distiller")
health_doctor = load("_hygiene.health_doctor")
ref_fsck = load("_hygiene.ref_fsck")
memory_artifacts = load("_bus.memory_artifacts")


def _expected_project_state_dir(home: Path, repo: Path) -> Path:
    resolved = os.path.normcase(os.path.realpath(str(repo)))
    h12 = hashlib.sha256(resolved.encode("utf-8", "replace")).hexdigest()[:12]
    return home / "plugin-data" / "hermes-swarm" / "state" / "projects" / h12


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    data = tmp_path / "plugin_data"
    data.mkdir(parents=True, exist_ok=True)
    repo = tmp_path / "clean_repo"
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# Clean Repo\n", encoding="utf-8")
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "alive.py").write_text("OK = True\n", encoding="utf-8")
    for var in (
        "HERMES_SWARM_DATA_DIR",
        "HERMES_SWARM_PROJECT_STORAGE",
        "HERMES_SWARM_DB_PATH",
        "HERMES_SWARM_DB",
        "HERMES_SWARM_BUS_DB",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(home))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    layout.reset_ram_brain_for_tests()
    shift_ritual.reset_state()
    pre_tool.reset_seat_budgets_for_tests()
    telemetry_budget.reset_budget_state_for_tests()
    middleware.reset_middleware_trace()
    cascade.invalidate_cascade_cache()
    conn = bus.connect(db)
    yield {"home": home, "data": data, "repo": repo, "tmp": tmp_path, "db": db, "conn": conn}
    layout.reset_ram_brain_for_tests()
    shift_ritual.reset_state()
    pre_tool.reset_seat_budgets_for_tests()
    telemetry_budget.reset_budget_state_for_tests()
    middleware.reset_middleware_trace()
    cascade.invalidate_cascade_cache()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    bus.close_pooled(db)


# ── 1. Single Role & Glob Authority ──────────────────────────────────────────


def test_canonical_role_predicates_and_hook_delegation(isolated_env):
    # Canonical judge roles + aliases + @-prefix
    for r in ("verifier", "breaker", "critic", "auditor", "security", "warden", "@warden", "judge", "reviewer", "qa", "appsec", "red-team"):
        assert profiles.is_judge_role(r) is True, r
        assert policies.is_judge_role(r) is True, r
        assert profiles.is_maker_role(r) is False, r
        assert profiles.is_manager_role(r) is False, r
        assert profiles.is_readonly_role(r) is True, r

    # Canonical manager roles + aliases
    for r in ("coordinator", "lead", "@coordinator", "@lead", "orchestrator", "manager", "supervisor", "sub-lead"):
        assert profiles.is_manager_role(r) is True, r
        assert profiles.is_coordinator_role(r) is True, r
        assert profiles.is_judge_role(r) is False, r
        assert profiles.is_maker_role(r) is False, r

    # Canonical maker roles
    for r in ("coder", "builder", "architect", "debugger", "perf", "devops", "designer", "refinery", "chore", "documenter", "editor"):
        assert profiles.is_maker_role(r) is True, r
        assert profiles.is_judge_role(r) is False, r
        assert profiles.is_manager_role(r) is False, r
        assert profiles.is_readonly_role(r) is False, r

    # Read-only non-judge roles & stewards
    for r in ("researcher", "briefer", "analyst", "kaizen", "cartographer", "coach", "calibrator", "alchemist"):
        assert profiles.is_readonly_role(r) is True, r
        assert profiles.is_maker_role(r) is False, r
        assert profiles.is_judge_role(r) is False, r

    # Empty string is False for all predicates
    for pred in (profiles.is_judge_role, profiles.is_manager_role, profiles.is_maker_role, profiles.is_readonly_role):
        assert pred("") is False

    # telemetry_budget delegates to canonical predicates (no hardcoded divergence)
    assert telemetry_budget.is_reserve_role("warden") is True
    assert telemetry_budget.is_reserve_role("security") is True
    assert telemetry_budget.is_reserve_role("appsec") is True
    assert telemetry_budget.is_reserve_role("synthesizer") is True
    assert telemetry_budget.is_reserve_role("distiller") is True
    assert telemetry_budget.is_reserve_role("coder") is False
    assert telemetry_budget.is_helper_role("kaizen") is True
    assert telemetry_budget.is_helper_role("cartographer") is True
    assert telemetry_budget.is_helper_role("briefer") is True
    assert telemetry_budget.is_helper_role("coder") is False

    # lifecycle._brain_role_tier delegates to canonical predicates
    assert lifecycle._brain_role_tier("appsec") == "judge"
    assert lifecycle._brain_role_tier("orchestrator") == "coordinator"
    assert lifecycle._brain_role_tier("debugger") == "worker"
    assert lifecycle._brain_role_tier("kaizen") == "helper"

    # pre_tool._resolve_seat_gate_context covers canonical makers & judges (e.g. debugger, warden)
    conn = isolated_env["conn"]
    sid = "sw-role-auth"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="owner-ra", tier="B", vision_anchor="roles", scope_id=sid)
    bus.roster_upsert(conn, sid, "sess-warden", role_name="warden", role_profile="warden", parent_session="owner-ra")
    bus.roster_upsert(conn, sid, "sess-dbg", role_name="dbg", role_profile="debugger", parent_session="owner-ra")
    bus.roster_upsert(conn, sid, "sess-spec", role_name="spec_test_author", role_profile="spec_test_author", parent_session="owner-ra")
    conn.commit()
    ctx_warden = pre_tool._resolve_seat_gate_context("sess-warden", (sid, sid))
    assert ctx_warden["is_verifier"] is True and ctx_warden["is_readonly_judge"] is True and ctx_warden["is_maker"] is False
    ctx_dbg = pre_tool._resolve_seat_gate_context("sess-dbg", (sid, sid))
    assert ctx_dbg["is_maker"] is True and ctx_dbg["is_readonly_judge"] is False
    ctx_spec = pre_tool._resolve_seat_gate_context("sess-spec", (sid, sid))
    assert ctx_spec["is_spec_test_author"] is True and ctx_spec["is_readonly_judge"] is True


def test_guard_paths_delegates_segment_aware_glob_matching(isolated_env):
    repo = isolated_env["repo"]

    # '*' stays inside a single segment; '**' traverses nested subdirectories.
    assert guard_paths._matches_pattern("src/app.py", "src/*.py") is True
    assert guard_paths._matches_pattern("src/sub/app.py", "src/*.py") is False
    assert guard_paths._matches_pattern("src/sub/app.py", "src/**/*.py") is True
    assert guard_paths._matches_pattern("src/app.py", "src/**/*.py") is True
    assert guard_paths._matches_pattern("src/sub/deep/app.py", "src/**") is True
    assert guard_paths._matches_pattern("docs/guide.md", "src/**") is False

    # Same contract via _matches_allowed_target with absolute paths + project_root.
    assert guard_paths._matches_allowed_target(str(repo / "src" / "app.py"), "src/*.py", str(repo), str(repo)) is True
    assert guard_paths._matches_allowed_target(str(repo / "src" / "sub" / "app.py"), "src/*.py", str(repo), str(repo)) is False
    assert guard_paths._matches_allowed_target(str(repo / "src" / "sub" / "app.py"), "src/**/*.py", str(repo), str(repo)) is True

    # Unicode NFC/NFD + case folding still matches cleanly.
    nfc = unicodedata.normalize("NFC", "src/caf\u00e9.py")
    nfd = unicodedata.normalize("NFD", "src/caf\u00e9.py")
    assert guard_paths._matches_pattern(nfc, nfd) is True
    assert capability.match_path_glob("src/sub/app.py", "src/*.py") is False
    assert capability.match_path_glob("src/sub/app.py", "src/**/*.py") is True


# ── 2. Unified Cut-4 2-Tier External State Layout ────────────────────────────


def test_two_tier_layout_wiki_close_and_onboard_roundtrip(isolated_env, monkeypatch):
    home = isolated_env["home"]
    repo = isolated_env["repo"]
    conn = isolated_env["conn"]
    scope_id = "sw-phaseb-wiki"

    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session="owner-wiki",
        tier="B",
        vision_anchor="Wiki continuity",
        scope_id=scope_id,
        loop_spec={"project_root": str(repo)},
    )
    conn.commit()

    monkeypatch.setattr(live_wiring, "steward_post_close_dispatch", lambda *a, **kw: {"ok": True, "skipped": True})
    out = live_wiring.run_close_time_hooks(
        conn,
        scope_id,
        result={"verified": True, "summary": "Learned cache invalidation invariant"},
    )

    proj_dir = _expected_project_state_dir(home, repo)
    scope_dir = home / "plugin-data" / "hermes-swarm" / "state" / "scopes" / scope_id

    # Project-durable: wiki/INDEX.md lives under state/projects/<hash12>/
    assert out["wiki"]["ok"] is True
    assert Path(out["wiki"]["path"]) == proj_dir / "wiki" / "INDEX.md"
    assert Path(out["wiki"]["path"]).is_file()

    # Scope-ephemeral: close_hooks/<scope_id>.json lives under state/scopes/<scope_id>/
    assert Path(out["report_path"]) == scope_dir / "close_hooks" / f"{scope_id}.json"
    assert Path(out["report_path"]).is_file()

    # /swarm onboard (wiki.build_onboard_brief) reads what the closed scope wrote!
    onboard = wiki.build_onboard_brief(project_root=repo)
    assert onboard["ok"] is True
    assert scope_id in onboard["brief"]
    assert "Learned cache invalidation invariant" in onboard["brief"]

    # Zero .swarm/ pollution inside the clean repo.
    assert not (repo / ".swarm").exists()


def test_ram_flush_and_shift_start_share_project_durable_brain_while_leases_stay_scoped(isolated_env):
    home = isolated_env["home"]
    repo = isolated_env["repo"]
    scope_id = "sw-phaseb-ram"

    layout.ram_brain_init(scope_id, project_root=str(repo), goal="Ship unified state layout")
    layout.ram_brain_register_step(
        scope_id,
        1,
        role="coder",
        objective="Implement layout split",
        dead_ends=["avoid writing HANDOVER under state/scopes/<id>"],
        project_root=str(repo),
    )
    flushed = layout.flush_ram_brain_to_disk(scope_id, project_root=str(repo), reason="promotion")
    assert flushed["ok"] is True and flushed["flushed"] is True

    proj_dir = _expected_project_state_dir(home, repo)
    assert (proj_dir / "brain" / "HANDOVER.md").is_file()
    assert (proj_dir / "brain" / "ledger.json").is_file()
    assert not (home / "plugin-data" / "hermes-swarm" / "state" / "scopes" / scope_id / "brain").exists()
    assert not (repo / ".swarm").exists()

    # shift_start_packet reads the exact project-durable HANDOVER + dead ends flushed above.
    pkt = shift_ritual.shift_start_packet(project_root=repo)
    assert "Ship unified state layout" in pkt
    assert "avoid writing HANDOVER under state/scopes/<id>" in pkt

    # Scope leases stayed isolated under the mission tree for scope_id.
    leases_dir = layout.leases_root(None, scope_id)
    assert leases_dir.is_dir() and any(leases_dir.iterdir())


def test_cut4_clean_repo_cascade_wiki_packs_voice_and_hygiene(isolated_env):
    home = isolated_env["home"]
    repo = isolated_env["repo"]
    proj_dir = _expected_project_state_dir(home, repo)

    # 1. cascade.resolve_swarm_dir no longer bypasses layout on clean repos when project_storage="project_dir".
    assert cascade.resolve_swarm_dir(repo, project_storage="project_dir") == proj_dir
    assert cascade.resolve_swarm_dir(repo) == proj_dir
    assert cascade.resolve_swarm_dir(repo, in_repo_state=True) == repo / ".swarm"
    assert not (repo / ".swarm").exists()

    # 2. wiki delegates ASI06 trust triage directly to _bus.memory_artifacts (no duplicated tables).
    assert not hasattr(wiki, "_TRUST_ALIASES")
    assert not hasattr(wiki, "_BEHAVIORAL_FILENAMES")
    assert wiki.triage_trust_origin("https://example.com/doc") == memory_artifacts.TRUST_UNTRUSTED_EXTERNAL
    assert wiki.fence_untrusted_external("hello") == memory_artifacts.fence_untrusted_external("hello")
    blocked = wiki.guard_behavioral_promotion("PINNED.md", trust_origin="untrusted_external")
    assert blocked["blocked"] is True

    # 3. voice_distiller writes/reads rubrics/voice.md under external project state (no repo .swarm/).
    samples = [
        "Keep answers short and clear. Prefer concrete evidence over hand-waving.\n\nShip small diffs.",
        "Run the targeted suite before claiming success. Report exact counts.\n\nAvoid filler prose.",
        "Measure first, then optimize. Name the root cause clearly.\n\nKeep state isolated.",
    ]
    v_res = voice_distiller.write_voice_rubric(repo, samples=samples)
    assert v_res["ok"] is True
    assert Path(v_res["path"]) == proj_dir / "rubrics" / "voice.md"
    assert Path(v_res["path"]).is_file()
    assert voice_distiller.load_voice_rubric(repo)["ok"] is True
    assert not (repo / ".swarm").exists()

    # 4. packs resolves clean repos through external project state (no repo .swarm/).
    pack_src = isolated_env["tmp"] / "demo.swarm.yaml"
    pack_src.write_text(
        "kind: swarmpack\nschema_version: 1\nname: demo\nfiles:\n  PINNED.md: '# PINNED\\n- rule 1\\n'\n",
        encoding="utf-8",
    )
    imp = packs.import_pack(pack_src, project_root=repo)
    assert imp["ok"] is True
    assert Path(imp["swarm_dir"]) == proj_dir.resolve()
    assert (proj_dir / "PINNED.md").is_file()
    assert not (repo / ".swarm").exists()

    # 5. health_doctor sees external wiki/brain/PINNED on clean repos & ref_fsck quarantines externally.
    wdir = proj_dir / "wiki"
    wdir.mkdir(parents=True, exist_ok=True)
    lessons = wdir / "LESSONS.md"
    lessons.write_text("# Lessons\n- keep `src/alive.py`\n- stale `src/deleted_file.py`\n", encoding="utf-8")

    scan = health_doctor.scan_hygiene(repo, hermes_home=home)
    dead_findings = [f for f in scan["findings"] if f["code"] == "dead_ref"]
    assert len(dead_findings) == 1
    assert dead_findings[0]["dead_refs"] == ["src/deleted_file.py"]
    assert Path(dead_findings[0]["path"]) == lessons

    fsck_res = ref_fsck.fsck_markdown_file(lessons, project_root=repo, apply=True)
    assert fsck_res["changed"] is True
    qpath = Path(fsck_res["quarantined_path"])
    assert qpath.is_file() and qpath.parent == proj_dir / "quarantine"
    assert "src/alive.py" in lessons.read_text(encoding="utf-8")
    assert "src/deleted_file.py" not in lessons.read_text(encoding="utf-8")
    assert not (repo / ".swarm").exists()


# ── 3. Hook Pooling, Middleware Deduplication, Lifecycle & KV-Cache ──────────


def test_middleware_deduplicates_worktree_virtualization_and_pre_tool_owns_it(isolated_env):
    conn = isolated_env["conn"]
    repo = isolated_env["repo"]
    wt = isolated_env["tmp"] / "wt-lane"
    (wt / "src").mkdir(parents=True, exist_ok=True)
    (wt / "src" / "alive.py").write_text("OK = 'worktree'\n", encoding="utf-8")

    sid = "sw-mw-dedup"
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session="owner-mw",
        tier="B",
        vision_anchor="dedup",
        scope_id=sid,
        loop_spec={"project_root": str(repo), "opt_in": True},
    )
    bus.roster_upsert(
        conn, sid, "lane-mw", role_name="lane-mw", role_profile="coder", parent_session="owner-mw", worktree_path=str(wt)
    )
    st = bus.step_create(
        conn,
        sid,
        name="lane-mw",
        role_profile="coder",
        lane_key="lane-mw",
        work_packet={"objective": "edit src", "project_root": str(repo), "worktree_path": str(wt), "allowed_paths": ["src/**"]},
    )
    bus.step_claim_cas(conn, sid, "lane-mw", role_name="lane-mw", lane_key="lane-mw", step_id=st)
    conn.commit()

    target = str(repo / "src" / "alive.py")
    # Middleware does NOT duplicate worktree virtualization.
    assert middleware.on_tool_request(tool_name="read_file", args={"path": target}, session_id="lane-mw") is None
    # Middleware STILL repairs tool_call role-as-tool envelopes.
    repaired = middleware.on_tool_request(
        tool_name="tool_call",
        args={"calls": [{"name": "coder", "arguments": {"brief": "work"}}]},
        session_id="lane-mw",
    )
    assert isinstance(repaired, dict) and repaired["args"]["calls"][0]["name"] == "hive_spawn"
    # pre_tool owns worktree virtualization exclusively.
    pt_res = pre_tool._on_pre_tool_call(
        tool_name="read_file",
        args={"path": target},
        session_id="lane-mw",
        tool_call_id="tc-mw-1",
    )
    assert isinstance(pt_res, dict) and pt_res["action"] == "modify"
    assert str(pt_res["args"]["path"]).replace("\\", "/").lower() == (wt / "src" / "alive.py").as_posix().lower()


def test_hook_sqlite_connection_pooling_single_open_per_invocation(isolated_env, monkeypatch):
    conn = isolated_env["conn"]
    repo = isolated_env["repo"]
    sid = "sw-pool-1"
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session="owner-pool",
        tier="B",
        vision_anchor="pool",
        scope_id=sid,
        loop_spec={"project_root": str(repo), "opt_in": True},
    )
    bus.roster_upsert(conn, sid, "worker-pool", role_name="worker-pool", role_profile="coder", parent_session="owner-pool")
    st = bus.step_create(
        conn,
        sid,
        name="worker-pool",
        role_profile="coder",
        lane_key="worker-pool",
        work_packet={"objective": "pool test", "project_root": str(repo), "allowed_paths": ["src/**"]},
    )
    bus.step_claim_cas(conn, sid, "worker-pool", role_name="worker-pool", lane_key="worker-pool", step_id=st)
    conn.commit()
    rs._session_coords_set("worker-pool", sid, sid)

    orig_open_hook = rs._open_hook_conn
    orig_gate_open = pre_tool._open_gate_conn
    orig_post_borrow = post_tool._borrow_post_tool_conn
    orig_api_borrow = telemetry_budget._borrow_api_conn
    counts = {"hook_opens": 0, "borrows": 0}

    def counted_open_hook(*a, **kw):
        counts["hook_opens"] += 1
        return orig_open_hook(*a, **kw)

    def counted_gate_open(*a, **kw):
        counts["borrows"] += 1
        return orig_gate_open(*a, **kw)

    def counted_post_borrow(*a, **kw):
        counts["borrows"] += 1
        return orig_post_borrow(*a, **kw)

    def counted_api_borrow(*a, **kw):
        counts["borrows"] += 1
        return orig_api_borrow(*a, **kw)

    monkeypatch.setattr(rs, "_open_hook_conn", counted_open_hook)
    monkeypatch.setattr(pre_tool, "_open_gate_conn", counted_gate_open)
    monkeypatch.setattr(post_tool, "_borrow_post_tool_conn", counted_post_borrow)
    monkeypatch.setattr(telemetry_budget, "_borrow_api_conn", counted_api_borrow)

    # Warm one-time persisted opt-out hydration cache so we measure steady-state hook opens.
    rs.mark_swarm_opt_in("worker-pool", user_armed=True)
    rs._is_opted_out("worker-pool")

    # 1. pre_tool_call: seat gate + main gate borrow >= 2 times but open == 1 SQLite conn.
    counts["hook_opens"] = counts["borrows"] = 0
    pre_tool._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(repo / "src" / "alive.py"), "content": "OK = True\n"},
        session_id="worker-pool",
        tool_call_id="tc-pool-pre",
    )
    assert counts["borrows"] >= 2, counts
    assert counts["hook_opens"] == 1, counts

    # 2. post_tool_call: FinOps + focus/spin + evidence borrow >= 3 times but open == 1 SQLite conn.
    counts["hook_opens"] = counts["borrows"] = 0
    post_tool._on_post_tool_call(
        tool_name="terminal",
        args={"command": "pytest -q"},
        result={"exit_code": 0, "output": "1 passed"},
        session_id="worker-pool",
        tool_call_id="tc-pool-post",
        status="ok",
    )
    assert counts["borrows"] >= 3, counts
    assert counts["hook_opens"] == 1, counts

    # 3. post_api_request: FinOps attribution + budget 75% downshift persist borrow >= 2 times, open == 1.
    conn.execute(
        "UPDATE scopes SET budget_json=? WHERE scope_id=?",
        (json.dumps({"limits": {"max_cost_usd": 1.0}, "usage": {"cost_usd": 0.0}}), sid),
    )
    conn.commit()
    rs._SCOPE_USAGE_BUFFER.drop_scope(sid) if hasattr(rs._SCOPE_USAGE_BUFFER, "drop_scope") else rs._SCOPE_USAGE_BUFFER._buckets.pop(sid, None)
    rs._SCOPE_USAGE_BUFFER.check_budget("worker-pool", sid)
    counts["hook_opens"] = counts["borrows"] = 0
    telemetry_budget._on_post_api_request(
        session_id="worker-pool",
        model="gpt-5",
        provider="openai",
        usage={"input_tokens": 500, "output_tokens": 200, "cost_usd": 0.80},
    )
    assert counts["borrows"] >= 2, counts
    assert counts["hook_opens"] == 1, counts


def test_lifecycle_removed_reflection_shim_and_duplicate_cartographer(isolated_env):
    assert not hasattr(lifecycle, "_brain_invoke")
    assert not hasattr(lifecycle, "_brain_cartographer_hook")
    assert not hasattr(lifecycle, "_brain_invoke_cartographer")

    conn = isolated_env["conn"]
    repo = isolated_env["repo"]
    sid = "sw-lc-direct"
    scope = bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session="owner-lc",
        tier="B",
        vision_anchor="direct brain",
        scope_id=sid,
        loop_spec={"project_root": str(repo)},
    )
    conn.commit()
    opened = lifecycle.brain_on_scope_open(conn, scope)
    assert opened["available"] is True
    assert Path(opened["project_dir"]) == _expected_project_state_dir(isolated_env["home"], repo) / "brain"
    assert not (repo / ".swarm").exists()

    closed = lifecycle.brain_on_scope_close(conn, sid, result={"verified": True, "summary": "done"})
    assert closed["ok"] is True
    assert "cartographer" not in (closed["scopes"][sid])


def test_pre_llm_kv_cache_immutability_tail_ordering_and_zero_rw_when_idle_or_unarmed(isolated_env, monkeypatch):
    conn = isolated_env["conn"]
    repo = isolated_env["repo"]
    home = isolated_env["home"]
    sid_unarmed = "sw-kv-unarmed"
    owner_unarmed = "owner-kv-unarmed"
    sid_armed = "sw-kv-armed"
    owner_armed = "owner-kv-armed"

    # Seed project-durable brain so shift_start_packet fires on Turn 1.
    layout.ensure_project_brain(repo, primary_session=owner_armed)
    shift_ritual.write_handover_entry(project_root=repo, event="wrap", scope_id="prev", summary="Previous shift state")

    bus.scope_open(
        conn,
        root_swarm_id=sid_unarmed,
        owner_session=owner_unarmed,
        tier="B",
        vision_anchor="KV cache unarmed",
        scope_id=sid_unarmed,
        loop_spec={"project_root": str(repo), "opt_in": True, "needs_coordinator": True},
    )
    bus.scope_open(
        conn,
        root_swarm_id=sid_armed,
        owner_session=owner_armed,
        tier="B",
        vision_anchor="KV cache armed",
        scope_id=sid_armed,
        loop_spec={"project_root": str(repo), "opt_in": True, "needs_coordinator": True},
    )
    conn.commit()

    # Track RW vs RO opens inside _on_pre_llm_call.
    orig_open_hook = rs._open_hook_conn
    rw_opens: list[bool] = []

    def tracking_open_hook(*a, read_only: bool = False, **kw):
        if not read_only:
            rw_opens.append(True)
        return orig_open_hook(*a, read_only=read_only, **kw)

    monkeypatch.setattr(rs, "_open_hook_conn", tracking_open_hook)

    # 1. Unarmed/opted-out session: zero RW opens inside pre_llm_call even with a pending wake.
    bus.roster_upsert(conn, sid_unarmed, "w-idle-u", role_name="w-idle-u", role_profile="coder", parent_session=owner_unarmed)
    bus.roster_park(conn, sid_unarmed, "w-idle-u", next_state="waiting")
    conn.execute("UPDATE roster SET pending_wake=1 WHERE scope_id=? AND child_session='w-idle-u'", (sid_unarmed,))
    conn.commit()
    rs.mark_swarm_opt_out(owner_unarmed, persist=False)
    rw_opens.clear()
    pre_llm._on_pre_llm_call(session_id=owner_unarmed, platform="cli", user_message="just chatting", project_root=str(repo))
    assert rw_opens == [], "unarmed/opted-out session must not open RW DB in pre_llm_call"

    # 2. Armed session with NO pending wakes: zero RW opens inside pre_llm_call!
    bus.roster_upsert(conn, sid_armed, "w-idle-a", role_name="w-idle-a", role_profile="coder", parent_session=owner_armed)
    bus.roster_park(conn, sid_armed, "w-idle-a", next_state="waiting")
    conn.execute("UPDATE roster SET pending_wake=0 WHERE scope_id=? AND child_session='w-idle-a'", (sid_armed,))
    conn.commit()
    rs.mark_swarm_opt_in(owner_armed, user_armed=True)
    turn0 = pre_llm._system_prompt_section({"session_id": owner_armed, "platform": "cli"})
    assert turn0 == pre_llm._ROOT_PROMPT_PREFIX

    rw_opens.clear()
    rs._role_hint_put(owner_armed, "[swarm] volatile hint tail")
    out = pre_llm._on_pre_llm_call(session_id=owner_armed, platform="cli", user_message="continue work", project_root=str(repo))
    assert rw_opens == [], "armed session with no pending wakes must stay 100% RO in pre_llm_call"

    # Stable orientation precedes volatile per-turn role_hint (volatile strictly in trailing tail).
    ctx_txt = str((out or {}).get("context") or "")
    assert "[SHIFT-START ORIENTATION" in ctx_txt and "volatile hint tail" in ctx_txt
    assert ctx_txt.index("[SHIFT-START ORIENTATION") < ctx_txt.index("volatile hint tail")

    # System prompt section remains byte-identical after Turn 0 across subsequent turns.
    for idx in range(4):
        rs._role_hint_put(owner_armed, f"[swarm] turn {idx} volatile notice")
        pre_llm._on_pre_llm_call(session_id=owner_armed, platform="cli", user_message=f"turn {idx}", project_root=str(repo))
        assert pre_llm._system_prompt_section({"session_id": owner_armed, "platform": "cli"}) == turn0
    assert not (repo / ".swarm").exists()
    assert (_expected_project_state_dir(home, repo) / "brain" / "HANDOVER.md").is_file()
