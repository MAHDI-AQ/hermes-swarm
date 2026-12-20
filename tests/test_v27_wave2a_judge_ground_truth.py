"""v27 Wave 2A: judge ground-truth worktrees, combined-tree integration and review briefs.

Covers ``VER-01`` (a read-only judge inspects the candidate/integrate tree through a detached,
hydrated inspection worktree, never the stale ``project_root``), ``VER-02`` (the merged tree is
proven by the scope's own oracle before ``project_root`` moves, and a red combination reopens the
scope instead of landing) and ``VER-06``/``CTX-09`` (Base/Candidate SHA, bounded unified diff and
an automatic ``[TEST INTEGRITY WARNING]`` banner in every judge packet).

All fixtures are real throwaway git repositories and real worktrees; no LLM calls.
"""

from __future__ import annotations

import json
import pathlib
import sys

import pytest

from _gitkit import GITIGNORE_STD
from _gitkit import commit_all as _commit_all
from _gitkit import git as _git
from _gitkit import init_repo as _init_repo_kit
from _kit import load

bus = load("bus")
loop_driver = load("loop_driver")
init = load("__init__")
tools = load("tools")

_CONTRACT = "def slug(v):\n    return v\n"
_BASE_TEST = "def test_base():\n    assert True\n"
#: Two sparse files: a shared contract plus one always-green test, so a lane tree runs.
FILES_CONTRACT: dict[str, str] = {"src/contract.py": _CONTRACT, "tests/test_base.py": _BASE_TEST}
_CONTRACT_TEST = (
    "from pathlib import Path\n"
    "\n"
    "def test_contract_shape():\n"
    "    src = (Path(__file__).resolve().parent.parent / 'src' / 'contract.py').read_text()\n"
    "    assert 'return v' in src\n"
    "    assert 'v.lower()' not in src\n"
)


# ── helpers ──────────────────────────────────────────────────────────────────

def _init_repo(path: pathlib.Path) -> str:
    return _init_repo_kit(path, files=FILES_CONTRACT, gitignore=GITIGNORE_STD)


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
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    conn = bus.connect(db)
    yield tmp_path, conn, db
    bus.close_pooled(db)


def _open_scope(conn, scope_id: str, repo: pathlib.Path, base_sha: str, owner: str) -> None:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        vision_anchor="ground truth",
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )


def _lane(conn, scope_id: str, repo: pathlib.Path, bus_root: pathlib.Path, base_sha: str, lane: str, session: str):
    wt = loop_driver.provision_worker_worktree(repo, bus_root, scope_id, lane, base_sha)
    assert wt["ok"] is True, wt
    step_id = bus.step_create(
        conn,
        scope_id,
        lane,
        role_profile="coder",
        lane_key=lane,
        work_packet={
            "allowed_paths": ["src/**", "tests/**"],
            "project_root": str(repo),
            "worktree_path": wt["worktree_path"],
            "branch_name": wt["branch_name"],
            "base_sha": base_sha,
        },
    )
    bus.roster_upsert(
        conn,
        scope_id,
        session,
        role_name=lane,
        role_profile="coder",
        state="active",
        worktree_path=wt["worktree_path"],
        allowed_paths=["src/**", "tests/**"],
    )
    conn.execute(
        "UPDATE steps SET status='active', child_session=? WHERE scope_id=? AND step_id=?",
        (session, scope_id, step_id),
    )
    conn.commit()
    return step_id, pathlib.Path(wt["worktree_path"]), wt["branch_name"]


def _judge_step(conn, scope_id: str, lane: str, *, target_step_id: int = 0, project_root: str = "") -> int:
    packet: dict = {"project_root": project_root, "read_only": True}
    if target_step_id:
        packet["verify_of_step"] = int(target_step_id)
        packet["target_step_id"] = int(target_step_id)
    return int(
        bus.step_create(
            conn,
            scope_id,
            lane,
            role_profile="verifier",
            lane_key=lane,
            work_packet=packet,
        )
    )


def _judge_worktree_fixture(env, suffix: str):
    base, conn, _db = env
    repo = base / f"repo-{suffix}"
    base_sha = _init_repo(repo)
    scope = f"sw-{suffix}"
    _open_scope(conn, scope, repo, base_sha, f"owner_{suffix}")
    bus_root = base / f"bus-{suffix}"
    step_id, wtp, branch = _lane(conn, scope, repo, bus_root, base_sha, "lane-c", "cs_c")
    return base, conn, repo, base_sha, scope, bus_root, step_id, wtp, branch


# ── VER-01: judges get a detached inspection worktree ────────────────────────

def test_ver01_judge_worktree_is_detached_at_the_candidate_tree(env):
    base, conn, repo, base_sha, scope, bus_root, step_id, wtp, _branch = _judge_worktree_fixture(env, "ver01")
    (wtp / "src" / "contract.py").write_text("def slug(v):\n    return v.lower()\n", encoding="utf-8")
    cand_sha = _commit_all(wtp, "lane change")
    assert cand_sha != base_sha
    # A project-root dependency cache must be hydrated into the inspection tree.
    (repo / "node_modules").mkdir()

    judge_id = _judge_step(conn, scope, "verifier", target_step_id=step_id, project_root=str(repo))
    judge_step = bus.step_get(conn, scope, judge_id)
    profile = loop_driver.get_role_profile("verifier")
    assert profile.can_judge is True

    bind = loop_driver.bind_judge_workspace(
        conn,
        scope,
        lane_key="verifier",
        profile=profile,
        step=judge_step,
        project_root=str(repo),
        bus_root=str(bus_root),
    )
    assert bind["ok"] is True, bind
    judge_wt = pathlib.Path(bind["worktree_path"])
    assert judge_wt != repo and judge_wt.is_dir()
    assert judge_wt != wtp

    # Detached at the candidate commit: no branch, never project_root.
    assert _git(judge_wt, "rev-parse", "HEAD").stdout.strip() == cand_sha
    assert _git(judge_wt, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == "HEAD"
    assert bind["candidate_sha"] == cand_sha
    assert bind["base_sha"] == base_sha

    # The unmerged edit is visible in the inspection tree and absent from project_root.
    assert "return v.lower()" in (judge_wt / "src" / "contract.py").read_text(encoding="utf-8")
    assert "return v.lower()" not in (repo / "src" / "contract.py").read_text(encoding="utf-8")

    # Launch binding: cwd / workspace root / env all point at the inspection tree.
    upd = bind["pkt_updates"]
    assert upd["worktree_path"] == bind["worktree_path"]
    assert upd["cwd"] == bind["worktree_path"]
    assert upd["workspace_root"] == bind["worktree_path"]
    assert upd["env"]["SWARM_WORKSPACE_ROOT"] == bind["worktree_path"]
    assert upd["judge_worktree"] is True
    assert upd["review_tree"]["candidate_sha"] == cand_sha

    # Dependency caches hydrated like a builder worktree, so the suite can actually run.
    assert (judge_wt / "node_modules").is_dir()


def test_ver01_warm_wake_refreshes_the_judge_worktree_to_the_new_candidate(env):
    base, conn, repo, base_sha, scope, bus_root, step_id, wtp, _branch = _judge_worktree_fixture(env, "ver01w")
    profile = loop_driver.get_role_profile("verifier")
    (wtp / "src" / "contract.py").write_text("def slug(v):\n    return v.lower()\n", encoding="utf-8")
    first_sha = _commit_all(wtp, "first")
    judge_id = _judge_step(conn, scope, "verifier", target_step_id=step_id, project_root=str(repo))
    bind1 = loop_driver.bind_judge_workspace(
        conn, scope, lane_key="verifier", profile=profile,
        step=bus.step_get(conn, scope, judge_id), project_root=str(repo), bus_root=str(bus_root),
    )
    assert bind1["ok"] is True, bind1

    (wtp / "src" / "contract.py").write_text("def slug(v):\n    return v.upper()\n", encoding="utf-8")
    second_sha = _commit_all(wtp, "second")
    assert second_sha != first_sha
    bind2 = loop_driver.bind_judge_workspace(
        conn, scope, lane_key="verifier", profile=profile,
        step=bus.step_get(conn, scope, judge_id), project_root=str(repo), bus_root=str(bus_root),
    )
    assert bind2["ok"] is True, bind2
    assert bind2["worktree_path"] == bind1["worktree_path"]
    assert bind2["candidate_sha"] == second_sha
    # Reused (not rebuilt) yet moved to the new commit: the judge reviews current work.
    assert bind2["review_tree"]["candidate_sha"] == second_sha
    assert "return v.upper()" in (pathlib.Path(bind2["worktree_path"]) / "src" / "contract.py").read_text(encoding="utf-8")


def test_ver01_spawn_spec_launches_the_judge_in_the_inspection_tree(env):
    base, conn, repo, _base_sha, scope, bus_root, step_id, wtp, _branch = _judge_worktree_fixture(env, "ver01s")
    (wtp / "src" / "contract.py").write_text("def slug(v):\n    return v.lower()\n", encoding="utf-8")
    cand_sha = _commit_all(wtp, "lane change")
    judge_id = _judge_step(conn, scope, "verifier", target_step_id=step_id, project_root=str(repo))

    res = loop_driver.spawn_step(
        None, conn, scope, judge_id, role_profile="verifier", lane_key="verifier"
    )
    assert res.get("ok") is True, res
    assert res.get("mode") == "spec_only"
    spec = res["launch_spec"]
    judge_wt = str(spec["cwd"])
    assert judge_wt and pathlib.Path(judge_wt).is_dir()
    assert judge_wt != str(repo)
    assert spec["read_only"] is True
    assert spec["env"]["SWARM_WORKSPACE_ROOT"] == judge_wt
    assert _git(judge_wt, "rev-parse", "HEAD").stdout.strip() == cand_sha
    packet = bus.step_get(conn, scope, judge_id)["work_packet_json"]
    pkt = json.loads(packet)
    assert pkt["judge_worktree"] is True and pkt["worktree_path"] == judge_wt


# ── VER-01 (guard): reads resolve into the inspection tree, code runs there ──

def test_ver01_guard_maps_project_root_reads_into_the_inspection_tree(env):
    base, conn, repo, _base_sha, scope, bus_root, step_id, wtp, _branch = _judge_worktree_fixture(env, "ver01g")
    (wtp / "src" / "contract.py").write_text("def slug(v):\n    return v.lower()\n", encoding="utf-8")
    _commit_all(wtp, "lane change")
    judge_id = _judge_step(conn, scope, "verifier", target_step_id=step_id, project_root=str(repo))
    profile = loop_driver.get_role_profile("verifier")
    bind = loop_driver.bind_judge_workspace(
        conn, scope, lane_key="verifier", profile=profile,
        step=bus.step_get(conn, scope, judge_id), project_root=str(repo), bus_root=str(bus_root),
    )
    assert bind["ok"] is True, bind
    judge_wt = bind["worktree_path"]
    loop_driver._update_step_packet(conn, scope, judge_id, bind["pkt_updates"])
    bus.roster_upsert(
        conn, scope, "ver_g", role_name="verifier", role_profile="verifier", state="active",
        worktree_path=judge_wt,
    )
    conn.execute(
        "UPDATE steps SET status='active', child_session='ver_g' WHERE scope_id=? AND step_id=?",
        (scope, judge_id),
    )
    conn.commit()

    project_spelling = str(repo / "src" / "contract.py")
    rewritten = init._on_pre_tool_call(
        tool_name="read_file", args={"path": project_spelling}, session_id="ver_g"
    )
    # Absolute project-root reads are transparently rewritten into the inspection tree.
    assert rewritten is not None and rewritten.get("action") == "modify", rewritten
    mapped = str((rewritten.get("args") or {}).get("path") or "")
    assert mapped.replace("\\", "/").startswith(judge_wt.replace("\\", "/"))
    assert mapped.replace("\\", "/").endswith("src/contract.py")
    # A relative project-root spelling is mapped too (the judge's cwd is the project root).
    rel = init._on_pre_tool_call(
        tool_name="grep", args={"pattern": "slug", "path": "src"}, session_id="ver_g"
    )
    assert rel is None or str((rel.get("args") or {}).get("path") or "").replace("\\", "/").startswith(
        judge_wt.replace("\\", "/")
    )
    # Running the suite from the stale project root is refused with the in-tree spelling.
    block = init._on_pre_tool_call(
        tool_name="terminal", args={"command": "python -m pytest -q"}, session_id="ver_g"
    )
    assert block is not None and block.get("action") == "block", block
    assert judge_wt in str(block.get("message") or block)
    # The in-tree spelling is allowed.
    assert init._on_pre_tool_call(
        tool_name="terminal", args={"command": f'cd "{judge_wt}" && python -m pytest -q'}, session_id="ver_g"
    ) is None


# ── VER-06 / CTX-09: review brief, bounded diff, test-tamper banner ──────────

def test_ver06_judge_packet_carries_base_candidate_diff_and_tamper_banner(env):
    base, conn, repo, base_sha, scope, bus_root, step_id, wtp, _branch = _judge_worktree_fixture(env, "ver06")
    (wtp / "src" / "contract.py").write_text("def slug(v):\n    return v.lower()\n", encoding="utf-8")
    (wtp / "tests" / "test_base.py").write_text(
        "import pytest\n\n\n@pytest.mark.skip(reason='flaky')\ndef test_base():\n    pass\n",
        encoding="utf-8",
    )
    cand_sha = _commit_all(wtp, "weaken tests")
    judge_id = _judge_step(conn, scope, "critic", target_step_id=step_id, project_root=str(repo))
    profile = loop_driver.get_role_profile("critic")
    bind = loop_driver.bind_judge_workspace(
        conn, scope, lane_key="critic", profile=profile,
        step=bus.step_get(conn, scope, judge_id), project_root=str(repo), bus_root=str(bus_root),
    )
    assert bind["ok"] is True, bind
    loop_driver._update_step_packet(conn, scope, judge_id, bind["pkt_updates"])

    text = loop_driver.compile_work_packet(conn, scope, judge_id)
    assert f"Base SHA: {base_sha}" in text
    assert f"Candidate SHA: {cand_sha}" in text
    assert "Unified diff (bounded)" in text
    assert "Diff summary:" in text
    # The actual change is in the brief, and the weakened test is called out.
    assert "return v.lower()" in text
    assert "[TEST INTEGRITY WARNING]" in text
    assert "test_base.py" in text
    assert bind["worktree_path"] in text


def test_ver06_clean_diff_has_no_integrity_warning(env):
    _base, conn, repo, _base_sha, scope, bus_root, step_id, wtp, _branch = _judge_worktree_fixture(env, "ver06ok")
    (wtp / "src" / "contract.py").write_text("def slug(v):\n    return v.lower()\n", encoding="utf-8")
    _commit_all(wtp, "clean change")
    judge_id = _judge_step(conn, scope, "verifier", target_step_id=step_id, project_root=str(repo))
    profile = loop_driver.get_role_profile("verifier")
    bind = loop_driver.bind_judge_workspace(
        conn, scope, lane_key="verifier", profile=profile,
        step=bus.step_get(conn, scope, judge_id), project_root=str(repo), bus_root=str(bus_root),
    )
    loop_driver._update_step_packet(conn, scope, judge_id, bind["pkt_updates"])
    text = loop_driver.compile_work_packet(conn, scope, judge_id)
    assert "Unified diff (bounded)" in text
    assert "[TEST INTEGRITY WARNING]" not in text


def test_ver06_bounded_diff_clips_and_reports_omitted_files(env):
    base, conn, _db = env
    repo = base / "repo-ver06clip"
    _init_repo(repo)
    for idx in range(12):
        target = repo / "src" / f"bulk_{idx}.py"
        target.write_text("".join(f"VALUE_{i} = {i}\n" for i in range(400)), encoding="utf-8")
    head = _commit_all(repo, "bulk")
    for idx in range(12):
        target = repo / "src" / f"bulk_{idx}.py"
        target.write_text("".join(f"VALUE_{i} = {i + 1}\n" for i in range(400)), encoding="utf-8")
    cand = _commit_all(repo, "bulk change")
    diff_text, meta = loop_driver.bounded_unified_diff(str(repo), head, cand, budget_chars=4_000)
    assert meta["clipped"] is True
    assert meta["files"] == 12
    assert meta["omitted_files"] >= 1
    assert len(diff_text) <= 4_000
    assert diff_text.count("diff --git ") == meta["files"] - meta["omitted_files"]


# ── VER-02: combined-tree verification before project_root moves ────────────

def test_ver02_combined_tree_failure_blocks_landing_and_reopens_the_scope(env):
    base, conn, repo, base_sha, scope, bus_root, lane_a, wt_a, _br = _judge_worktree_fixture(env, "ver02")
    (wt_a / "src" / "contract.py").write_text("def slug(v):\n    return v.lower()\n", encoding="utf-8")
    _commit_all(wt_a, "lowercase")
    lane_b, wt_b, _brb = _lane(conn, scope, repo, bus_root, base_sha, "lane-b", "cs_b")
    (wt_b / "tests" / "test_contract.py").write_text(_CONTRACT_TEST, encoding="utf-8")
    _commit_all(wt_b, "contract test")

    # The scope's own oracle, exactly as the preflight would have persisted it.
    oracle_cmd = f'"{sys.executable}" -m pytest -q'
    conn.execute(
        "UPDATE scopes SET oracle_manifest_json=? WHERE scope_id=?",
        (
            json.dumps(
                {
                    "toolchain": {
                        "commands": [oracle_cmd],
                        "command_details": [{"name": "pytest", "command": oracle_cmd, "source": "test"}],
                    }
                }
            ),
            scope,
        ),
    )
    conn.commit()

    for lane, step_id, wtp, branch in (
        ("lane-a", lane_a, wt_a, _br),
        ("lane-b", lane_b, wt_b, _brb),
    ):
        queued = loop_driver.enqueue_and_rebase_worktree(
            conn, scope, step_id, lane, branch, str(wtp), str(repo), str(bus_root), base_sha
        )
        assert queued["state"] in ("merged", "queued"), queued

    # Every lane is submitted; the repair chain needs the scope to have no live lane.
    conn.execute("UPDATE steps SET status='done' WHERE scope_id=?", (scope,))
    conn.commit()
    head_before = _git(repo, "rev-parse", "HEAD").stdout.strip()

    res = loop_driver.integrate_scope_worktrees(conn, scope, bus_root=str(bus_root), project_root=str(repo))

    assert res["ok"] is False, res
    assert res["applied"] is False
    assert res["error_code"] == "integration_test_failed", res
    assert res["integration_failed"] is True
    assert res["integration_test"]["ok"] is False
    assert res["integration_test"]["returncode"] != 0
    assert "test_contract" in res["integration_test"]["stdout_tail"] + res["integration_test"]["stderr_tail"]

    # project_root was never mutated: no fast-forward, no unmerged bytes.
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == head_before
    assert not (repo / "tests" / "test_contract.py").exists()
    assert "v.lower()" not in (repo / "src" / "contract.py").read_text(encoding="utf-8")

    # Integration evidence is bound to the integrate tree it actually tested.
    row = conn.execute(
        "SELECT git_tree_sha, meta_json FROM artifacts WHERE scope_id=? AND type='evidence'"
        " AND name LIKE 'integration-evidence%' ORDER BY id DESC LIMIT 1",
        (scope,),
    ).fetchone()
    assert row is not None, "no integration evidence recorded"
    assert str(row["git_tree_sha"]).strip()
    meta = json.loads(row["meta_json"])
    assert meta["kind"] == "integration_evidence"
    assert meta["ok"] is False
    assert meta["integrate_commit_sha"]
    assert meta["returncode"] != 0

    # The failure is persisted on the scope, the scope is open again, and the existing
    # @refinery → @verifier chain was seeded from the unlanded rows.
    sc = bus.scope_get(conn, scope)
    doc = json.loads(sc["oracle_manifest_json"])
    assert doc["integration_test_failed"]["returncode"] != 0
    assert doc["integration_test_failed"]["command"] == oracle_cmd
    assert str(sc["state"]) == "open"
    roles = [str(r["role_profile"]) for r in conn.execute(
        "SELECT role_profile FROM steps WHERE scope_id=?", (scope,)
    ).fetchall()]
    assert "refinery" in roles
    assert roles.count("verifier") >= 1
    rows = bus.merge_queue_list(conn, scope)
    assert any(str(r["state"]) == "conflict" for r in rows)
    assert all(str(r["state"]) != "applied" for r in rows)


def test_ver02_clean_combination_lands_and_records_integration_evidence(env):
    base, conn, repo, base_sha, scope, bus_root, lane_a, wt_a, br_a = _judge_worktree_fixture(env, "ver02ok")
    # Two disjoint lanes: each alone is green, and together they are still green.
    (wt_a / "src" / "contract.py").write_text("def slug(v):\n    return v.strip()\n", encoding="utf-8")
    _commit_all(wt_a, "strip")
    lane_b, wt_b, br_b = _lane(conn, scope, repo, bus_root, base_sha, "lane-b", "cs_b")
    (wt_b / "tests" / "test_extra.py").write_text("def test_extra():\n    assert True\n", encoding="utf-8")
    _commit_all(wt_b, "extra test")

    oracle_cmd = f'"{sys.executable}" -m pytest -q'
    conn.execute(
        "UPDATE scopes SET oracle_manifest_json=? WHERE scope_id=?",
        (json.dumps({"toolchain": {"command_details": [{"name": "pytest", "command": oracle_cmd}]}}), scope),
    )
    conn.commit()
    for lane, step_id, wtp, branch in (("lane-a", lane_a, wt_a, br_a), ("lane-b", lane_b, wt_b, br_b)):
        loop_driver.enqueue_and_rebase_worktree(
            conn, scope, step_id, lane, branch, str(wtp), str(repo), str(bus_root), base_sha
        )
    conn.execute("UPDATE steps SET status='done' WHERE scope_id=?", (scope,))
    conn.commit()

    res = loop_driver.integrate_scope_worktrees(conn, scope, bus_root=str(bus_root), project_root=str(repo))
    assert res["ok"] is True, res
    assert res["applied"] is True
    assert res["integration_test"]["ok"] is True
    assert res["integration_test"]["command"] == oracle_cmd
    # The combined bytes really landed.
    assert "return v.strip()" in (repo / "src" / "contract.py").read_text(encoding="utf-8")
    assert (repo / "tests" / "test_extra.py").is_file()
    row = conn.execute(
        "SELECT git_tree_sha, meta_json FROM artifacts WHERE scope_id=? AND type='evidence'"
        " AND name LIKE 'integration-evidence%' ORDER BY id DESC LIMIT 1",
        (scope,),
    ).fetchone()
    assert row is not None and str(row["git_tree_sha"]).strip()
    meta = json.loads(row["meta_json"])
    assert meta["ok"] is True and meta["integration_branch"].endswith("/integrate")


def test_ver02_gate_decision_matrix(env, monkeypatch):
    base, conn, repo, base_sha, scope, bus_root, lane_a, wt_a, br_a = _judge_worktree_fixture(env, "ver02m")
    (wt_a / "src" / "contract.py").write_text("def slug(v):\n    return v.strip()\n", encoding="utf-8")
    _commit_all(wt_a, "strip")
    lane_b, wt_b, br_b = _lane(conn, scope, repo, bus_root, base_sha, "lane-b", "cs_b")
    (wt_b / "tests" / "test_extra.py").write_text("def test_extra():\n    assert True\n", encoding="utf-8")
    _commit_all(wt_b, "extra")

    monkeypatch.setattr(bus, "compute_git_tree_sha", lambda cwd="": "TREESHA")
    item_a = {"branch_name": br_a, "step_id": lane_a}
    item_b = {"branch_name": br_b, "step_id": lane_b}

    single = loop_driver._combined_tree_needs_run(conn, scope, str(repo), str(repo), [item_a])
    assert single["run"] is True
    assert single["reason"] == "tree_differs_from_evidenced_lane"

    bus.artifact_add(
        conn, scope, "coder", "evidence:lane-a", type_value="evidence",
        body="ok", meta={"valid": True}, step_id=lane_a, git_tree_sha="TREESHA",
    )
    already = loop_driver._combined_tree_needs_run(conn, scope, str(repo), str(repo), [item_a])
    assert already["run"] is False
    assert already["reason"] == "single_lane_tree_already_evidenced"

    multi = loop_driver._combined_tree_needs_run(conn, scope, str(repo), str(repo), [item_a, item_b])
    assert multi["run"] is True
    assert multi["reason"] == "multiple_writers"
    assert set(multi["branches"]) == {br_a, br_b}


def test_ver02_no_tests_collected_never_blocks_a_landing(env):
    """A repo whose runner collects zero tests proves nothing — it must not block a close."""
    base, conn, _db = env
    repo = base / "repo-ver02notests"
    _init_repo(repo)
    scope = "sw-ver02notests"
    _open_scope(conn, scope, repo, _git(repo, "rev-parse", "HEAD").stdout.strip(), "owner_nt")
    run = {"returncode": 5, "stdout_tail": "no tests ran in 0.01s", "stderr_tail": ""}
    assert loop_driver._looks_like_no_tests(run, f'"{sys.executable}" -m pytest -q') is True
    assert loop_driver._looks_like_no_tests({"returncode": 1, "stdout_tail": "1 failed"}, "pytest") is False
