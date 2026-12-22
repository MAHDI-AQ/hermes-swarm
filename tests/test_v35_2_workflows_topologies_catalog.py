"""v0.35.2 Lane F6 reality tests — shipped workflows, topology aliases, catalog & packet/ref parity."""

from __future__ import annotations

import pathlib
import sys

import pytest
import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from _bus import steps_dag
from _policies import feature_catalog
from _protocols import topologies
from _runner.packets import judge, primary


def _read(rel: str) -> str:
    return (REPO_ROOT / rel).read_text(encoding="utf-8", errors="replace")


def test_all_shipped_workflow_yamls_load_and_appear_in_catalog(tmp_path: pathlib.Path) -> None:
    wf_dir = REPO_ROOT / "skills" / "swarm" / "workflows"
    disk_stems = sorted(p.stem for p in wf_dir.glob("*.yaml"))
    assert len(disk_stems) == 7

    catalog = {row["name"]: row for row in steps_dag.workflow_catalog()}
    for stem in disk_stems:
        assert stem in catalog, f"shipped workflow {stem!r} missing from workflow_catalog()"
        assert catalog[stem]["source"].replace("\\", "/").endswith(f"skills/swarm/workflows/{stem}.yaml")
        tpl = steps_dag.load_workflow(stem)
        assert tpl is not None and tpl["name"] == stem and tpl["steps"], stem

    # Repo-level .swarm/workflows/<name>.yaml override still wins over shipped recipe.
    override_dir = tmp_path / ".swarm" / "workflows"
    override_dir.mkdir(parents=True)
    (override_dir / "fix-ci.yaml").write_text(
        "name: fix-ci\n"
        "title: Repo Fix CI Override\n"
        "topology: sequential\n"
        "steps:\n"
        "  - name: custom\n"
        "    role: coder\n",
        encoding="utf-8",
    )
    overridden = steps_dag.load_workflow("fix-ci", project_root=str(tmp_path))
    assert overridden is not None
    assert overridden["title"] == "Repo Fix CI Override"
    assert [s["name"] for s in overridden["steps"]] == ["custom"]


def test_plugin_default_topology_choices_and_presets_resolve_cleanly() -> None:
    manifest = yaml.safe_load(_read("plugin.yaml"))
    choices = list(manifest["config_schema"]["default_topology"]["choices"])
    expected_map = {
        "hub_spoke": "hierarchical",
        "workstream_pods": "hierarchical",
        "pipeline": "sequential",
        "adversarial": "generator_critic",
        "research_council": "group_chat",
        "managed": "magentic",
        "triad": "generator_critic",
        "minimal": "solo",
    }
    for choice in choices:
        if choice == "auto":
            # Never raises UnknownTopologyError; select_topology handles dynamic choice.
            assert topologies.normalize_topology("auto", strict=True) in topologies.TOPOLOGIES
            assert topologies.select_topology(explicit="auto", task_count=3)["topology"] == "parallel"
            continue
        resolved = topologies.normalize_topology(choice, strict=True)
        assert resolved == expected_map[choice], (choice, resolved)
        assert topologies.is_topology(choice) is True


def test_feature_catalog_matches_shipped_workflows_commands_and_packs() -> None:
    idx = feature_catalog.FEATURE_INDEX

    # 7 shipped workflow YAMLs are stable and point at skills/swarm/workflows/*.yaml.
    for wf_path in sorted((REPO_ROOT / "skills" / "swarm" / "workflows").glob("*.yaml")):
        entry = idx[f"workflow:{wf_path.stem}"]
        assert entry["status"] == "stable", wf_path.stem
        assert f"skills/swarm/workflows/{wf_path.stem}.yaml" in entry["invocation"]

    # 3 formerly-stale planned commands + 6 missing live commands are stable.
    for cmd in ("say", "suggest", "init", "save-workflow", "learn-voice", "split", "watch-pr", "onboard", "import-memory"):
        assert f"command:{cmd}" in idx, cmd
        assert idx[f"command:{cmd}"]["status"] == "stable", cmd

    # Unshipped ideation workflows remain honestly tagged planned.
    for ghost in ("council", "delphi", "premortem", "takes", "crunch", "interview", "focus-group", "multiverse", "dissect"):
        assert idx[f"workflow:{ghost}"]["status"] == "planned", ghost

    # All 12 shipped packs/*.swarmpack files are catalogued as stable.
    pack_stems = sorted(p.stem for p in (REPO_ROOT / "packs").glob("*.swarmpack"))
    assert len(pack_stems) == 12
    for stem in pack_stems:
        entry = idx[f"swarmpack:{stem}"]
        assert entry["status"] == "stable", stem
        assert entry["invocation"] == f"packs/{stem}.swarmpack"

    # Every entry maps to a valid intent.
    for entry in feature_catalog.all_features():
        assert entry["intent"] in feature_catalog.INTENT_IDS


def test_primary_judge_packets_and_reference_cards_aligned() -> None:
    prim = primary.guidance({})
    assert "coordinator_opt_in=True" in prim
    assert "review_paths" in prim

    jg = judge.guidance({"role": "verifier", "scratch_dir": "/tmp/s"})
    assert "Omit verdict_data.falsifier on PASS" in jg
    assert len(jg) <= 1000
    jsecs = "\n".join(judge.review_sections({"role": "verifier"}))
    # Single SSOT: falsifier omit-on-PASS lives in judge.guidance() (not duplicated in review_sections).
    assert "Omit verdict_data.falsifier on PASS" not in jsecs
    # EL-02 preserved for warden
    assert "only in /tmp/s" not in judge.guidance({"role": "warden", "scratch_dir": "/tmp/s"})

    ref02 = _read("skills/swarm/references/02-file-brain-and-long-horizon.md")
    assert "ram-ephemeral" in ref02.lower()

    ref07 = _read("skills/swarm/references/07-verification-rubrics-and-documents.md")
    assert "`PENDING`" not in ref07
    assert "`needs_info`" in ref07 and "`blocked`" in ref07
    assert "verdict_data.falsifier" in ref07

    ref10 = _read("skills/swarm/references/10-surfaces-cli-ui-and-gateways.md")
    assert "status|eval|history|hygiene|packs|evolution|open-ui" in ref10
