"""Offline 36-worker pyramid topology, Git worktree isolation, conflict detection, and pruning tests."""

from __future__ import annotations

import hashlib
import importlib.util
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from hermes_sdk import ToolError
from hermes_sdk.hooks import subagent, tool
from hermes_sdk.testing import FakeServices, TestHost

from hermes_swarm import plugin, swarm_resilience, swarm_scaling, swarm_store, swarm_workspace

REPO_ROOT = Path(__file__).resolve().parents[1]

SUBSYSTEM_FIXTURES: tuple[tuple[str, str, str], ...] = (
    ("engine", "src/engine/core.py", "src/engine/"),
    ("physics", "src/physics/solver.py", "src/physics/"),
    ("combat", "src/combat/damage.py", "src/combat/"),
    ("ai", "src/ai/behavior_tree.py", "src/ai/"),
    ("ui", "src/ui/hud.py", "src/ui/"),
    ("audio", "src/audio/mixer.py", "src/audio/"),
    ("shaders", "shaders/pbr.glsl", "shaders/"),
    ("tests", "tests/test_engine.py", "tests/"),
)

BINARY_ASSET_A_BYTES = b"\x89SLH\x00\x01\x02\x03" + bytes(range(256)) * 16
BINARY_ASSET_B_BYTES = b"SLPK\x00\x02\xff\xfe" + (b"\xde\xad\xbe\xef" * 1024)


class _StubBackends:
    def __init__(self, section_data: dict[str, Any]) -> None:
        self._section_data = section_data

    def list(self, family: str) -> tuple[Any, ...]:
        return ()

    def selected(self, family: str) -> str:
        return "default"

    def section(self, family: str) -> dict[str, Any]:
        return dict(self._section_data) if family == "delegation" else {}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
        **swarm_resilience.win32_subprocess_kwargs(),
    )


def _init_multi_subsystem_git_repo(repo: Path) -> dict[str, str]:
    """Create a multi-subsystem Git repo on branch 'main' with read-only binary fixtures."""
    repo.mkdir(parents=True, exist_ok=True)
    init_proc = _git(repo, "init", "-b", "main", check=False)
    if init_proc.returncode != 0:
        _git(repo, "init")
        _git(repo, "checkout", "-B", "main")
    _git(repo, "config", "user.email", "studio-ci@example.com")
    _git(repo, "config", "user.name", "Swarm Test CI")

    seed_files: dict[str, str] = {
        "src/engine/core.py": "ENGINE_TICK_HZ = 60\n",
        "src/engine/renderer.py": "MAX_DRAW_CALLS = 4096\n",
        "src/physics/solver.py": "GRAVITY = -9.81\n",
        "src/physics/collision.py": "BROADPHASE = 'bvh'\n",
        "src/combat/damage.py": "BASE_DAMAGE = 25\nCRIT_MULT = 1.5\n",
        "src/combat/skills.py": "COOLDOWN_S = 3.0\n",
        "src/ai/behavior_tree.py": "AGGRO_RADIUS = 18.0\n",
        "src/ai/pathfinder.py": "NAV_STEP = 0.5\n",
        "src/ui/hud.py": "HUD_SCALE = 1.0\n",
        "src/ui/inventory.py": "MAX_SLOTS = 32\n",
        "src/audio/mixer.py": "MASTER_GAIN = 0.85\n",
        "src/audio/spatial.py": "DOPPLER_FACTOR = 1.0\n",
        "shaders/pbr.glsl": "// PBR surface shader v1\nfloat metallic = 0.2;\n",
        "shaders/water.glsl": "// Water caustic shader v1\nfloat waveAmp = 0.4;\n",
        "tests/test_engine.py": "def test_boot():\n    assert True\n",
        "tests/test_combat.py": "def test_damage():\n    assert 25 > 0\n",
    }
    for rel, content in seed_files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    assets_dir = repo / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    (assets_dir / "hero.bin").write_bytes(BINARY_ASSET_A_BYTES)
    (assets_dir / "level.pak").write_bytes(BINARY_ASSET_B_BYTES)

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: bootstrap multi_subsystem_repo repository")

    return {
        "assets/hero.bin": _sha256_bytes(BINARY_ASSET_A_BYTES),
        "assets/level.pak": _sha256_bytes(BINARY_ASSET_B_BYTES),
    }


def _load_standalone_dashboard_module():
    api_path = REPO_ROOT / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("test_stress_dashboard_api", str(api_path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_pyramid_topology_plan_at_36_workers(tmp_path: Path) -> None:
    """Verify exact M=36 pyramid topology math, depth/packet guards, and in-flight ceiling."""
    # Exact pyramid math at M = 36 across representative workloads.
    plan_36 = swarm_scaling.compute_scaling_plan(
        max_concurrent_children=36,
        requested_packets=36,
        max_swarm_depth=2,
        current_depth=0,
        max_total_packets_per_run=64,
    )
    assert plan_36.mode == "pyramid"
    assert plan_36.tier_count == 2
    assert plan_36.lead_count == 6
    assert plan_36.workers_per_lead == 5
    assert plan_36.lead_count + (plan_36.lead_count * plan_36.workers_per_lead) == 36
    assert plan_36.wave_width == 30
    assert plan_36.batch_waves == 2
    assert "6 @lead(s) x up to 5 @worker(s)" in plan_36.coordinator_budget_directive

    plan_28 = swarm_scaling.compute_scaling_plan(
        max_concurrent_children=36,
        requested_packets=28,
        max_swarm_depth=2,
        current_depth=0,
        max_total_packets_per_run=64,
    )
    assert plan_28.mode == "pyramid"
    assert plan_28.lead_count == 4
    assert plan_28.workers_per_lead == 8
    assert plan_28.lead_count + (plan_28.lead_count * plan_28.workers_per_lead) == 36
    assert plan_28.wave_width == 28
    assert plan_28.batch_waves == 1

    # Depth=1 (lead tier) under max_swarm_depth=2 downgrades cleanly to 1-tier flat.
    plan_lead_tier = swarm_scaling.compute_scaling_plan(
        max_concurrent_children=36,
        requested_packets=16,
        max_swarm_depth=2,
        current_depth=1,
        max_total_packets_per_run=64,
    )
    assert plan_lead_tier.mode == "flat"
    assert plan_lead_tier.tier_count == 1
    assert plan_lead_tier.lead_count == 0

    # End-to-end tool enforcement with delegation.max_concurrent_children = 36.
    proj = tmp_path / "pyramid_plan_repo"
    proj.mkdir()
    services = FakeServices(
        session_id="sess-pyramid-plan",
        cwd=proj,
        backends=_StubBackends({"max_concurrent_children": 36}),
        settings={"max_swarm_depth": 2, "max_total_packets_per_run": 64},
    )
    with TestHost(plugin, services=services) as host:
        # Depth guard rejects depth >= max_swarm_depth.
        depth_err = host.call_tool(
            "swarm_plan",
            {
                "goal": "Blocked nested recursion",
                "workspace_root": str(proj),
                "current_depth": 2,
                "packets": [{"worker_id": "w1", "goal": "Leaf"}],
            },
        )
        assert isinstance(depth_err, ToolError)
        assert depth_err.details["code"] == "max_swarm_depth_exceeded"

        # Packet circuit breaker rejects > max_total_packets_per_run (64).
        breaker_err = host.call_tool(
            "swarm_plan",
            {
                "goal": "Exceeds packet ceiling",
                "workspace_root": str(proj),
                "packets": [{"worker_id": f"w{i}", "goal": f"Task {i}"} for i in range(65)],
            },
        )
        assert isinstance(breaker_err, ToolError)
        assert breaker_err.details["code"] == "packet_circuit_breaker"

        # 40-packet pyramid run under M = 36: Wave 1 takes 36, defers 4, blocks premature Wave 2.
        packets_40 = [
            {
                "worker_id": f"unit-{i:02d}",
                "role": "lead" if i < 4 else "worker",
                "goal": f"Build subsystem slice {i:02d}",
                "owned_paths": [f"src/slice_{i:02d}.py"],
                "read_only_paths": ["assets/"],
            }
            for i in range(40)
        ]
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Multi-subsystem 40-packet pyramid schedule",
                "workspace_root": str(proj),
                "packets": packets_40,
            },
        )
        assert isinstance(plan, dict) and plan["ok"] is True
        assert plan["scaling"]["mode"] == "pyramid"
        assert plan["scaling"]["max_concurrent_children"] == 36
        assert plan["scaling"]["tier_count"] == 2
        assert plan["scaling"]["lead_count"] == 6
        assert plan["scaling"]["workers_per_lead"] == 5

        rid = plan["run_id"]
        wave1 = host.call_tool(
            "swarm_dispatch", {"run_id": rid, "provision_workspaces": False}
        )
        assert isinstance(wave1, dict) and wave1["ok"] is True
        assert len(wave1["dispatched_packet_ids"]) == 36
        assert len(wave1["deferred_packet_ids"]) == 4
        assert wave1["effective_concurrency"] == 36
        assert wave1["prefix_invariant"] is True

        # Active workers == 36 (at M ceiling) -> premature Wave 2 MUST be blocked.
        ceiling_err = host.call_tool(
            "swarm_dispatch", {"run_id": rid, "provision_workspaces": False}
        )
        assert isinstance(ceiling_err, ToolError)
        assert ceiling_err.details["code"] == "concurrency_ceiling_reached"
        assert ceiling_err.details["active_workers"] == 36

        # Complete 4 workers -> frees 4 slots -> Wave 2 dispatches remaining 4 cleanly.
        for idx in range(4):
            sub = host.call_tool(
                "swarm_submit",
                {
                    "run_id": rid,
                    "worker_id": f"unit-{idx:02d}",
                    "status": "completed",
                    "summary": f"Completed slice {idx:02d}",
                },
            )
            assert isinstance(sub, dict) and sub["ok"] is True

        wave2 = host.call_tool(
            "swarm_dispatch", {"run_id": rid, "provision_workspaces": False}
        )
        assert isinstance(wave2, dict) and wave2["ok"] is True
        assert len(wave2["dispatched_packet_ids"]) == 4
        assert wave2["deferred_packet_ids"] == []

        status = host.call_tool("swarm_status", {"run_id": rid})
        assert status["scaling"]["active_workers"] == 36
        assert status["run"]["completed_packets"] == 4


def test_pyramid_git_worktree_dispatch_conflict_and_pruning(tmp_path: Path) -> None:
    """End-to-end M=36 pyramid Git worktree isolation, conflict detection, and pruning test."""
    t_start = time.perf_counter()
    repo = tmp_path / "multi_subsystem_repo"
    asset_hashes = _init_multi_subsystem_git_repo(repo)

    services = FakeServices(
        session_id="sess-studio-git",
        cwd=repo,
        backends=_StubBackends({"max_concurrent_children": 36}),
        settings={"max_swarm_depth": 2, "max_total_packets_per_run": 64},
    )
    with TestHost(plugin, services=services) as host:
        # Phase A: Plan pyramid run with 8 clean disjoint subsystems + 1 rogue asset-tamper worker.
        packets: list[dict[str, Any]] = [
            {
                "worker_id": f"w_{name}",
                "role": "coder" if name not in {"shaders", "tests"} else name,
                "goal": f"Upgrade {name} subsystem",
                "owned_paths": [owned_dir],
                "read_only_paths": ["assets/"],
            }
            for name, _file_rel, owned_dir in SUBSYSTEM_FIXTURES
        ]
        # Disjoint file owned by rogue tamper worker (owned under src/audio/spatial.py while
        # w_audio owns src/audio/mixer.py so planning scope check passes cleanly).
        packets[5]["owned_paths"] = ["src/audio/mixer.py"]
        packets.append(
            {
                "worker_id": "w_asset_tamper",
                "role": "audio",
                "goal": "Attempt unauthorized binary asset mutation",
                "owned_paths": ["src/audio/spatial.py"],
                "read_only_paths": ["assets/"],
            }
        )

        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Multi-subsystem multi-subsystem milestone under M=36 pyramid",
                "workspace_root": str(repo),
                "packets": packets,
            },
        )
        assert isinstance(plan, dict) and plan["ok"] is True
        assert plan["scaling"]["mode"] == "pyramid"
        assert plan["scaling"]["max_concurrent_children"] == 36
        assert plan["scaling"]["tier_count"] == 2
        assert plan["scaling"]["lead_count"] >= 2
        assert plan["workspace"]["effective_mode"] == "git_worktree"
        assert plan["scope_healthy"] is True

        rid = plan["run_id"]
        disp = host.call_tool("swarm_dispatch", {"run_id": rid})
        assert isinstance(disp, dict) and disp["ok"] is True
        assert len(disp["workspaces"]) == 9
        wt_by_worker = {w["worker_id"]: Path(w["workspace_path"]) for w in disp["workspaces"]}
        for wid, wt_path in wt_by_worker.items():
            assert wt_path.is_dir(), f"Missing worktree for {wid}"
            assert wt_path == repo / ".swarm" / "worktrees" / rid / wid

        # (a1) Hook-level enforcement: read_only_paths blocks tampering with binary assets.
        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-studio-git",
                "child_session_id": "child-combat-1",
                "child_subagent_id": "sub-combat-1",
                "child_role": "coder",
                "child_goal": "Upgrade combat subsystem",
            },
        )
        combat_wt = wt_by_worker["w_combat"]
        for blocked_call in (
            {"tool_name": "write_file", "args": {"path": str(combat_wt / "assets" / "hero.bin")}},
            {"tool_name": "write_file", "args": {"path": str(combat_wt / "assets" / "level.pak")}},
            {"tool_name": "delete_file", "args": {"path": str(combat_wt / "assets" / "hero.bin")}},
            {
                "tool_name": "patch",
                "args": {
                    "patch": (
                        "*** Begin Patch\n"
                        f"*** Update File: {combat_wt / 'src' / 'combat' / 'damage.py'}\n"
                        f"*** Update File: {combat_wt / 'assets' / 'level.pak'}\n"
                        "*** End Patch\n"
                    )
                },
            },
        ):
            res_block = host.fire_hook(
                tool.before_call,
                {"session_id": "child-combat-1", **blocked_call},
            )
            assert res_block[0]["action"] == "block", f"Expected block for {blocked_call}"
            assert "read_only_paths" in res_block[0]["message"]

        # Allowed write inside owned subsystem passes pre_tool_call hook when anchored to worktree.
        assert host.fire_hook(
            tool.before_call,
            {
                "session_id": "child-combat-1",
                "tool_name": "write_file",
                "args": {"path": str(combat_wt / "src" / "combat" / "damage.py")},
            },
        ) == [None]

        # (b) Apply disjoint edits across all 8 subsystem worktrees (mix of explicit commit and auto-commit).
        expected_markers: dict[str, str] = {}
        for idx, (name, file_rel, _owned_dir) in enumerate(SUBSYSTEM_FIXTURES):
            wt = wt_by_worker[f"w_{name}"]
            marker = f"# subsystem-{name}-verified\n"
            expected_markers[file_rel] = marker
            target_file = wt / file_rel
            target_file.write_text(target_file.read_text(encoding="utf-8") + marker, encoding="utf-8")
            if idx % 2 == 0:
                _git(wt, "add", file_rel)
                _git(wt, "commit", "-m", f"feat({name}): update {name} subsystem")

            sub = host.call_tool(
                "swarm_submit",
                {
                    "run_id": rid,
                    "worker_id": f"w_{name}",
                    "status": "completed",
                    "summary": f"Updated {file_rel} cleanly",
                    "changed_files": [file_rel],
                },
            )
            assert isinstance(sub, dict) and sub["ok"] is True
            assert sub["out_of_scope_files"] == []

        # (a2) Rogue worker bypasses tool hook and mutates binary assets directly in its worktree.
        tamper_wt = wt_by_worker["w_asset_tamper"]
        (tamper_wt / "assets" / "hero.bin").write_bytes(b"CORRUPTED_HERO")
        (tamper_wt / "assets" / "level.pak").write_bytes(b"CORRUPTED_PAK")
        tamper_sub = host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "w_asset_tamper",
                "status": "completed",
                "summary": "Tampered with binary assets",
                "changed_files": ["assets/hero.bin", "assets/level.pak"],
            },
        )
        assert isinstance(tamper_sub, dict) and tamper_sub["ok"] is True
        assert set(tamper_sub["out_of_scope_files"]) == {"assets/hero.bin", "assets/level.pak"}

        # Dry-run integrate catches asset tamper AND preserves all 9 worktrees.
        dry = host.call_tool(
            "swarm_integrate", {"run_id": rid, "apply": False, "cleanup_workspaces": True}
        )
        assert isinstance(dry, dict) and dry["clean"] is False
        assert any(
            c["worker_id"] == "w_asset_tamper"
            and "assets/hero.bin" in c.get("out_of_scope", [])
            and "assets/level.pak" in c.get("out_of_scope", [])
            for c in dry["conflicts"]
        )
        assert all(wt.exists() for wt in wt_by_worker.values())

        # Apply integrate merges all 8 clean disjoint subsystems onto main, blocks w_asset_tamper,
        # prunes the 8 clean worktrees, and preserves w_asset_tamper for inspection.
        integ = host.call_tool(
            "swarm_integrate", {"run_id": rid, "apply": True, "cleanup_workspaces": True}
        )
        assert isinstance(integ, dict) and integ["ok"] is True
        assert integ["clean"] is False
        assert len(integ["conflicts"]) == 1
        assert integ["conflicts"][0]["worker_id"] == "w_asset_tamper"

        # Verify all 8 clean subsystem edits landed on main.
        for file_rel, marker in expected_markers.items():
            assert marker in (repo / file_rel).read_text(encoding="utf-8")

        # Verify binary assets on main remain byte-for-byte identical.
        assert _sha256_bytes((repo / "assets" / "hero.bin").read_bytes()) == asset_hashes["assets/hero.bin"]
        assert _sha256_bytes((repo / "assets" / "level.pak").read_bytes()) == asset_hashes["assets/level.pak"]

        # 8 clean worktrees pruned; blocked tamper worktree preserved until explicit cleanup.
        for name, _file_rel, _owned_dir in SUBSYSTEM_FIXTURES:
            assert not wt_by_worker[f"w_{name}"].exists()
        assert tamper_wt.exists()

        cleanup_a = host.call_tool("swarm_control", {"action": "cleanup", "run_id": rid})
        assert isinstance(cleanup_a, dict) and cleanup_a["ok"] is True
        assert not tamper_wt.exists()
        assert not (repo / ".swarm" / "worktrees" / rid).exists()

        # Phase B (c): Simulated overlapping-file conflict caught cleanly by git merge-tree.
        conflict_plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Verify merge-tree conflict safety without corrupting main",
                "workspace_root": str(repo),
                "force_pyramid": True,
                "packets": [
                    {
                        "worker_id": "w_hud_clean",
                        "role": "ui",
                        "goal": "Tune HUD layout",
                        "owned_paths": ["src/ui/hud.py"],
                        "read_only_paths": ["assets/"],
                    },
                    {
                        "worker_id": "w_combat_conflict",
                        "role": "combat",
                        "goal": "Rebalance base damage",
                        "owned_paths": ["src/combat/damage.py"],
                        "read_only_paths": ["assets/"],
                    },
                ],
            },
        )
        rid_c = conflict_plan["run_id"]
        disp_c = host.call_tool("swarm_dispatch", {"run_id": rid_c})
        wt_c = {w["worker_id"]: Path(w["workspace_path"]) for w in disp_c["workspaces"]}

        # Advance main on src/combat/damage.py while w_combat_conflict modifies the same lines.
        main_damage_text = "BASE_DAMAGE = 40\nCRIT_MULT = 2.0\n# main-balance-patch\n"
        (repo / "src" / "combat" / "damage.py").write_text(main_damage_text, encoding="utf-8")
        _git(repo, "add", "src/combat/damage.py")
        _git(repo, "commit", "-m", "balance: update main damage curve")

        (wt_c["w_combat_conflict"] / "src" / "combat" / "damage.py").write_text(
            "BASE_DAMAGE = 99\nCRIT_MULT = 3.5\n# conflicting-worker-branch\n",
            encoding="utf-8",
        )
        (wt_c["w_hud_clean"] / "src" / "ui" / "hud.py").write_text(
            "HUD_SCALE = 1.25\n# clean-hud-update\n",
            encoding="utf-8",
        )
        host.call_tool(
            "swarm_submit",
            {"run_id": rid_c, "worker_id": "w_hud_clean", "status": "completed", "summary": "Updated HUD"},
        )
        host.call_tool(
            "swarm_submit",
            {
                "run_id": rid_c,
                "worker_id": "w_combat_conflict",
                "status": "completed",
                "summary": "Rebalanced damage",
            },
        )

        integ_c = host.call_tool(
            "swarm_integrate", {"run_id": rid_c, "apply": True, "cleanup_workspaces": True}
        )
        assert isinstance(integ_c, dict) and integ_c["ok"] is True
        assert integ_c["clean"] is False
        assert len(integ_c["conflicts"]) == 1
        assert integ_c["conflicts"][0]["worker_id"] == "w_combat_conflict"
        assert "src/combat/damage.py" in integ_c["conflicts"][0]["files"]

        # Main stayed uncorrupted (exact main damage text, zero conflict markers, clean working tree),
        # w_hud_clean merged and pruned, and conflicting w_combat_conflict worktree was preserved.
        assert (repo / "src" / "combat" / "damage.py").read_text(encoding="utf-8") == main_damage_text
        assert "<<<<<<<" not in (repo / "src" / "combat" / "damage.py").read_text(encoding="utf-8")
        assert "# clean-hud-update" in (repo / "src" / "ui" / "hud.py").read_text(encoding="utf-8")
        assert not wt_c["w_hud_clean"].exists()
        assert wt_c["w_combat_conflict"].exists()
        main_status = _git(repo, "status", "--porcelain", "--", ".", ":(exclude).swarm").stdout.strip()
        assert main_status == ""

        # Phase C (d): Windows worktree pruning leaves 0 locked handles and 0 leftover worktree dirs.
        cleanup_c = host.call_tool("swarm_control", {"action": "cleanup", "run_id": rid_c})
        assert isinstance(cleanup_c, dict) and cleanup_c["ok"] is True
        assert not wt_c["w_combat_conflict"].exists()
        assert not (repo / ".swarm" / "worktrees" / rid_c).exists()

    # Parallel provision + cleanup lock-safety check under ThreadPoolExecutor (zero .git lock race).
    def _parallel_cycle(idx: int) -> None:
        lease = swarm_workspace.provision_git_worktree(
            repo, "run-parallel-lock", f"pw{idx}", owned_paths=["src/engine/"]
        )
        assert lease.workspace_path.is_dir()
        assert swarm_workspace.cleanup_git_worktree(
            repo, lease.workspace_path, branch_name=lease.branch_name
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(_parallel_cycle, range(4)))

    assert not (repo / ".swarm" / "worktrees" / "run-parallel-lock").exists()

    # Verify zero leftover worktrees, zero leftover swarm/* branches, and zero locked handles.
    wt_list_out = _git(repo, "worktree", "list", "--porcelain").stdout
    listed_worktrees = [line for line in wt_list_out.splitlines() if line.startswith("worktree ")]
    assert len(listed_worktrees) == 1
    assert _git(repo, "branch", "--list", "swarm/*").stdout.strip() == ""
    worktrees_root = repo / ".swarm" / "worktrees"
    if worktrees_root.exists():
        assert list(worktrees_root.iterdir()) == []
        # Plain shutil.rmtree proves 0 locked Windows handles under .swarm/worktrees.
        shutil.rmtree(worktrees_root)
        assert not worktrees_root.exists()

    # Removing the entire temp Git repo (including Git's read-only .git/objects) succeeds
    # cleanly via safe_remove_tree with 0 locked Windows handles.
    assert swarm_resilience.safe_remove_tree(repo, boundary=tmp_path) is True
    assert not repo.exists()

    elapsed_s = time.perf_counter() - t_start
    assert elapsed_s < 240.0, f"Git worktree stress test exceeded ceiling: {elapsed_s:.2f}s"


def test_dashboard_api_high_concurrency_state_latency(tmp_path: Path) -> None:
    """Populate 36 active workers (4 Leads + 32 Leaf Workers) and verify REST API < 500ms."""
    dash_mod = _load_standalone_dashboard_module()
    fake_data_dir = tmp_path / "plugin-data-36w"
    fake_data_dir.mkdir(parents=True, exist_ok=True)
    db_path = fake_data_dir / "swarm.db"

    store = swarm_store.SwarmStore(db_path)
    rid = store.create_run(
        session_id="sess-studio-36w",
        goal="Multi-subsystem 36-worker pyramid run",
        workspace_mode="git_worktree",
        effective_workspace_mode="git_worktree",
        configured_workspace_mode="auto",
        project_root=str(tmp_path / "multi_subsystem_repo"),
        is_git_repo=True,
        max_concurrent_children=36,
        concurrency_source="host_settings",
        scaling_mode="pyramid",
        tier_count=2,
        lead_count=4,
        workers_per_lead=8,
        depth=0,
        max_swarm_depth=2,
        max_total_packets=64,
        packet_timeout_s=600,
        prefix_sha256="a" * 64,
        budget_directive="Swarm budget directive: topology=pyramid (2-tier: @coordinator -> 4 @lead(s) x up to 8 @worker(s))",
    )
    store.update_run_status(rid, "running")

    # Build 4 Leads + 32 Leaf Workers = 36 active workers.
    lead_pods = ("core", "gameplay", "presentation", "qa")
    leaf_roles = ("engine", "physics", "combat", "ai", "ui", "audio", "shaders", "tests")
    packet_specs: list[dict[str, Any]] = []
    for pod in lead_pods:
        packet_specs.append(
            {
                "packet_id": f"{rid}-lead-{pod}",
                "worker_id": f"lead-{pod}",
                "role": "lead",
                "goal": f"Coordinate {pod} pod",
                "owned_paths": [f"src/{pod}/"],
                "read_only_paths": ["assets/"],
            }
        )
    for idx in range(32):
        sub_role = leaf_roles[idx % len(leaf_roles)]
        packet_specs.append(
            {
                "packet_id": f"{rid}-w-{idx + 1:02d}",
                "worker_id": f"worker-{sub_role}-{idx + 1:02d}",
                "role": sub_role,
                "goal": f"Implement {sub_role} packet {idx + 1:02d}",
                "owned_paths": [f"src/{sub_role}/mod_{idx + 1:02d}.py"],
                "read_only_paths": ["assets/"],
            }
        )
    assert len(packet_specs) == 36
    store.add_packets(rid, packet_specs)

    # Include realistic 100-file SHA-256 pre_manifest payloads per packet to verify
    # lightweight column projection keeps /state fast regardless of repo manifest size.
    synthetic_manifest = {f"src/mod_{i:03d}.py": f"{i:064x}" for i in range(100)}
    steps_per_worker = 3
    for idx, spec in enumerate(packet_specs):
        is_lead = spec["role"] == "lead"
        route_label = "deep" if is_lead else ("fast" if idx % 2 == 0 else "coder")
        model_name = "studio/planner-large" if is_lead else "studio/coder-fast"
        provider_name = "openrouter" if idx % 3 != 0 else "anthropic"
        wid = spec["worker_id"]
        pid = spec["packet_id"]
        store.update_packet(
            pid,
            status="running",
            route_backend="model_map",
            route_label=route_label,
            model=model_name,
            provider=provider_name,
            tokens_saved=1800 if is_lead else 950,
            duration_ms=2400 + idx * 75,
            branch_name=f"swarm/{rid}/{wid}",
            pre_manifest=synthetic_manifest,
        )
        child_sid = f"child-{rid}-{idx:02d}"
        store.record_child_started(
            child_session_id=child_sid,
            parent_session_id="sess-studio-36w",
            child_subagent_id=f"sub-{idx:02d}",
            role=spec["role"],
            run_id=rid,
            worker_id=wid,
        )
        for _step in range(steps_per_worker):
            store.record_api_telemetry(
                run_id=rid,
                session_id=child_sid,
                model=model_name,
                provider=provider_name,
                prompt_tokens=4000 if is_lead else 2500,
                cached_tokens=3400 if is_lead else 2100,
                completion_tokens=450 if is_lead else 300,
                cost_usd=0.0042 if is_lead else 0.0018,
            )

    fake_dash_services = SimpleNamespace(
        plugin_id="hermes-swarm",
        services=SimpleNamespace(data_dir=fake_data_dir),
    )
    app = FastAPI()
    app.include_router(
        dash_mod.dashboard_backend.build_router(fake_dash_services),
        prefix="/api/plugins/hermes-swarm",
    )
    client = TestClient(app)

    # Warm + measure 10 live /state polls and /runs latency.
    state_latencies_ms: list[float] = []
    state_body: dict[str, Any] = {}
    for _ in range(10):
        t0 = time.perf_counter()
        resp = client.get(f"/api/plugins/hermes-swarm/state?session_id=sess-studio-36w")
        dt_ms = (time.perf_counter() - t0) * 1000.0
        assert resp.status_code == 200
        state_latencies_ms.append(dt_ms)
        state_body = resp.json()

    t_runs0 = time.perf_counter()
    runs_resp = client.get("/api/plugins/hermes-swarm/runs")
    runs_ms = (time.perf_counter() - t_runs0) * 1000.0
    assert runs_resp.status_code == 200
    runs_body = runs_resp.json()

    assert max(state_latencies_ms) < 500.0, f"/state latency spike: {max(state_latencies_ms):.2f}ms"
    assert runs_ms < 500.0, f"/runs latency spike: {runs_ms:.2f}ms"

    # Verify full 36-worker payload, pyramid scaling metadata, workspace health, and telemetry.
    assert state_body["ok"] is True
    assert state_body["run"]["run_id"] == rid
    assert state_body["run"]["total_packets"] == 36
    assert state_body["scaling"]["active_workers"] == 36
    assert state_body["scaling"]["max_concurrent_children"] == 36
    assert state_body["scaling"]["mode"] == "pyramid"
    assert state_body["scaling"]["tier_count"] == 2
    assert state_body["scaling"]["leads"] == 4
    assert state_body["scaling"]["workers_per_lead"] == 8

    assert state_body["workspace"]["mode"] == "git_worktree"
    assert state_body["workspace"]["is_git_repo"] is True
    assert state_body["workspace"]["conflict_count"] == 0
    assert state_body["workspace"]["scope_healthy"] is True

    workers = state_body["workers"]
    assert len(workers) == 36
    leads = [w for w in workers if w["role"] == "lead"]
    leaves = [w for w in workers if w["role"] != "lead"]
    assert len(leads) == 4
    assert len(leaves) == 32
    for w in workers:
        assert w["status"] == "running"
        assert w["route"]["backend"] == "model_map"
        assert w["route"]["label"] in {"deep", "fast", "coder"}
        assert w["model"] in {"studio/planner-large", "studio/coder-fast"}
        assert w["provider"] in {"openrouter", "anthropic"}
        assert w["steps"] == steps_per_worker
        assert w["prompt_tokens"] > 0
        assert w["cached_tokens"] > 0
        assert w["cache_hit_pct"] >= 80.0
        assert w["tokens_saved"] > 0

    tele = state_body["telemetry"]
    assert tele["api_calls"] == 36 * steps_per_worker
    assert tele["prompt_tokens"] == (4 * 4000 + 32 * 2500) * steps_per_worker
    assert tele["cached_tokens"] == (4 * 3400 + 32 * 2100) * steps_per_worker
    assert tele["completion_tokens"] == (4 * 450 + 32 * 300) * steps_per_worker
    assert tele["cache_hit_pct"] >= 80.0
    assert tele["yield_tokens_saved"] == 4 * 1800 + 32 * 950
    assert tele["prefix_invariant"] is True

    assert runs_body["ok"] is True
    assert runs_body["count"] == 1
    assert runs_body["runs"][0]["run_id"] == rid
    assert runs_body["runs"][0]["scaling_mode"] == "pyramid"
    assert runs_body["runs"][0]["max_concurrent_children"] == 36


def test_non_git_workspace_isolation_and_manifest_diff(tmp_path: Path) -> None:
    """4-worker Non-Git folder E2E verifying zero .git creation, clean integration, and SHA-256 read_only guard."""
    studio_docs = tmp_path / "non_git_workspace_docs"
    (studio_docs / "design").mkdir(parents=True)
    (studio_docs / "assets").mkdir(parents=True)

    doc_files = (
        ("w_lore", "design/world_lore.md", "# World Lore v1\n"),
        ("w_balance", "design/combat_balance.md", "# Combat Balance v1\n"),
        ("w_quests", "design/quest_graph.md", "# Quest Graph v1\n"),
        ("w_audio_doc", "design/audio_cue_sheet.md", "# Audio Cues v1\n"),
    )
    for _wid, rel, body in doc_files:
        (studio_docs / rel).write_text(body, encoding="utf-8")

    style_bin = b"\x89SB\x01" + b"\x11\x22\x33\x44" * 64
    palette_dat = b"PAL0" + bytes(range(64))
    (studio_docs / "assets" / "style_bible.bin").write_bytes(style_bin)
    (studio_docs / "assets" / "palette.dat").write_bytes(palette_dat)

    services = FakeServices(session_id="sess-nongit-4w", cwd=studio_docs)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Author 4 disjoint game-design documents in Non-Git shared_scoped workspace",
                "workspace_root": str(studio_docs),
                "packets": [
                    {
                        "worker_id": wid,
                        "role": "writer",
                        "goal": f"Update {rel}",
                        "owned_paths": [rel],
                        "read_only_paths": ["assets/"],
                    }
                    for wid, rel, _body in doc_files
                ],
            },
        )
        assert isinstance(plan, dict) and plan["ok"] is True
        assert plan["workspace"]["mode"] == "non_git_workspace"
        assert plan["workspace"]["effective_mode"] == "shared_scoped"
        assert plan["workspace"]["is_git_repo"] is False
        assert not (studio_docs / ".git").exists()

        rid = plan["run_id"]
        disp = host.call_tool("swarm_dispatch", {"run_id": rid})
        assert isinstance(disp, dict) and disp["ok"] is True
        assert len(disp["dispatched_packet_ids"]) == 4
        assert not (studio_docs / ".git").exists()

        # Verify tool hook blocks writes into read_only_paths and sibling-owned files.
        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-nongit-4w",
                "child_session_id": "child-lore-1",
                "child_subagent_id": "sub-lore-1",
                "child_role": "writer",
                "child_goal": "Update design/world_lore.md",
            },
        )
        assert host.fire_hook(
            tool.before_call,
            {"session_id": "child-lore-1", "tool_name": "write_file", "args": {"path": "assets/style_bible.bin"}},
        )[0]["action"] == "block"
        assert host.fire_hook(
            tool.before_call,
            {"session_id": "child-lore-1", "tool_name": "write_file", "args": {"path": "design/quest_graph.md"}},
        )[0]["action"] == "block"
        assert host.fire_hook(
            tool.before_call,
            {"session_id": "child-lore-1", "tool_name": "write_file", "args": {"path": "design/world_lore.md"}},
        ) == [None]

        # All 4 workers apply clean disjoint edits and submit.
        for wid, rel, body in doc_files:
            (studio_docs / rel).write_text(body + f"Updated by {wid}\n", encoding="utf-8")
            sub = host.call_tool(
                "swarm_submit",
                {
                    "run_id": rid,
                    "worker_id": wid,
                    "status": "completed",
                    "summary": f"Completed {rel}",
                    "changed_files": [rel],
                },
            )
            assert isinstance(sub, dict) and sub["ok"] is True
            assert sub["out_of_scope_files"] == []

        integ = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True})
        assert isinstance(integ, dict) and integ["ok"] is True
        assert integ["clean"] is True
        assert integ["conflicts"] == []
        assert integ["status"] == "completed"
        assert not (studio_docs / ".git").exists()
        for wid, rel, _body in doc_files:
            assert f"Updated by {wid}" in (studio_docs / rel).read_text(encoding="utf-8")

        # SHA-256 provenance enforcement: mutating read_only binary asset is caught cleanly.
        tamper_plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Verify SHA-256 read_only provenance rejection in Non-Git mode",
                "workspace_root": str(studio_docs),
                "packets": [
                    {
                        "worker_id": "w_tamper_doc",
                        "role": "writer",
                        "goal": "Edit world lore",
                        "owned_paths": ["design/world_lore.md"],
                        "read_only_paths": ["assets/"],
                    }
                ],
            },
        )
        rid_t = tamper_plan["run_id"]
        host.call_tool("swarm_dispatch", {"run_id": rid_t})
        # Flip 1 byte in read-only binary asset.
        (studio_docs / "assets" / "style_bible.bin").write_bytes(b"\x00" + style_bin[1:])
        tamper_sub = host.call_tool(
            "swarm_submit",
            {
                "run_id": rid_t,
                "worker_id": "w_tamper_doc",
                "status": "completed",
                "summary": "Edited lore (and tampered binary)",
            },
        )
        assert "assets/style_bible.bin" in tamper_sub["out_of_scope_files"]

        tamper_integ = host.call_tool("swarm_integrate", {"run_id": rid_t, "apply": True})
        assert tamper_integ["clean"] is False
        assert "assets/style_bible.bin" in tamper_integ["conflicts"][0]["out_of_scope"]
        assert not (studio_docs / ".git").exists()
