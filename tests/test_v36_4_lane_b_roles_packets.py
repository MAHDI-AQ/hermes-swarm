"""v0.36.4 Lane B — Roles, aliases, radix diet, packets & brain banners (hermetic)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from _kit import load

load("loop_driver")
profiles = load("_policies.profiles")
aliases = load("_policies.aliases")
radix = load("_runner.packets.radix")
primary_pkt = load("_runner.packets.primary")
coord_pkt = load("_runner.packets.coordinator")
lead_pkt = load("_runner.packets.lead")
worker_pkt = load("_runner.packets.worker")
judge_pkt = load("_runner.packets.judge")
helper_pkt = load("_runner.packets.helper")
recitation = load("_brain.recitation")
shift_ritual = load("_brain.shift_ritual")
brain_layout = load("_brain.layout")
fold_up = load("_brain.fold_up")


# ── 1. _policies/profiles.py ─────────────────────────────────────────────────


def test_refinery_removed_from_helper_role_names() -> None:
    assert "refinery" not in profiles.HELPER_ROLE_NAMES
    assert "briefer" in profiles.HELPER_ROLE_NAMES
    assert "chore" in profiles.HELPER_ROLE_NAMES
    assert "secretary" in profiles.HELPER_ROLE_NAMES
    assert "toolsmith" in profiles.HELPER_ROLE_NAMES


def test_all_31_canonical_roles_have_plain_english_description() -> None:
    assert len(profiles.ROLE_PROFILES) == 31
    for name, prof in profiles.ROLE_PROFILES.items():
        desc = getattr(prof, "description", "")
        assert isinstance(desc, str) and len(desc.strip()) >= 20, f"Role {name!r} missing description: {desc!r}"
        assert "\n" not in desc.strip(), f"Role {name!r} description must be single-line: {desc!r}"
    # Spot-check previously opaque names are clear.
    for role in (
        "kaizen", "cartographer", "coach", "calibrator", "alchemist",
        "warden", "refinery", "breaker", "briefer", "chore", "librarian",
    ):
        assert profiles.ROLE_PROFILES[role].description.strip()


# ── 2. _policies/aliases.py ──────────────────────────────────────────────────


def test_aliases_fix_privilege_and_functional_mappings() -> None:
    # steward must NOT resolve to full-write chore; maps to read-only warden.
    assert aliases.ROLE_ALIASES["steward"] == "warden"
    assert profiles.resolve_role_profile("steward", strict=True).name == "warden"
    assert profiles.resolve_role_profile("steward", strict=True).allow_write_by_default is False

    # helper must NOT resolve to full-write coder; maps to read-only researcher.
    assert aliases.ROLE_ALIASES["helper"] == "researcher"
    assert profiles.resolve_role_profile("helper", strict=True).name == "researcher"
    assert profiles.resolve_role_profile("helper", strict=True).allow_write_by_default is False

    # a11y_auditor / a11y-auditor -> auditor (not critic).
    assert aliases.ROLE_ALIASES["a11y_auditor"] == "auditor"
    assert aliases.ROLE_ALIASES["a11y-auditor"] == "auditor"

    # Existing & new functional aliases.
    expected = {
        "integrator": "refinery",
        "adversarial": "breaker",
        "maintenance": "chore",
        "config-updater": "kaizen",
        "docs-indexer": "cartographer",
        "memory-updater": "coach",
        "rubric-updater": "calibrator",
        "staging-drafter": "alchemist",
        "policy-gate": "warden",
        "toolsmith": "chore",
    }
    for alias, target in expected.items():
        assert aliases.ROLE_ALIASES.get(alias) == target, f"{alias} -> {aliases.ROLE_ALIASES.get(alias)!r} != {target!r}"
        assert profiles.resolve_role_profile(alias, strict=True).name == target

    # Every alias resolves cleanly to a canonical role profile.
    assert set(aliases.ROLE_ALIASES.values()) <= set(profiles.ROLE_PROFILES)


# ── 3. _runner/packets/radix.py ──────────────────────────────────────────────


def test_radix_base_system_block_tightened_and_jargon_free() -> None:
    block = radix.BASE_SYSTEM_BLOCK
    # Tightened from ~8,324 chars (~2,081 tok) down to ~4,000-5,200 chars (~1,000-1,300 tok).
    assert 2000 <= len(block) <= 5200, f"BASE_SYSTEM_BLOCK len={len(block)} outside [2000, 5200]"

    # Internal KV-cache / jargon terms removed from BASE_SYSTEM_BLOCK.
    for banned in ("Stratum 0", "Stratum 1", "Stratum 2", "blackboard", "Vision Anchor", "North Star"):
        assert banned.lower() not in block.lower(), f"BASE_SYSTEM_BLOCK leaked {banned!r}"
    assert not re.search(r"\bpod\b", block, re.IGNORECASE), "BASE_SYSTEM_BLOCK leaked 'pod'"

    # hive_task drift fixed: plan_steps is on hive_scope(action='launch'), not hive_task.
    assert "plan_steps" not in block

    # Push-vs-poll harmonized: never poll in loops.
    assert "loop" in block.lower() and "poll" in block.lower()

    # Core safety & Windows/PowerShell invariants preserved.
    for required in (
        "PowerShell 5.1",
        "$LASTEXITCODE",
        "forward slashes",
        "background=true",
        "scratch_dir",
        "hive_submit",
        "hive_memory",
        "hive_inbox",
        "hive_post",
        "outcome='blocked'",
    ):
        assert required in block, f"BASE_SYSTEM_BLOCK dropped required invariant {required!r}"


def test_radix_stratum1_renames_project_rules_and_keeps_untrusted_framing() -> None:
    s1 = radix.stratum1_block(
        pinned="- Never break public APIs",
        north_star="- Ship concise summary report",
        include_workspace_pack=True,
    )
    assert "## PINNED — Project Rules" in s1
    assert "Project Constitution" not in s1
    assert "Shared Vision Anchor" not in s1
    assert '<untrusted_repo_content source="PINNED.md">' in s1
    assert "</untrusted_repo_content>" in s1
    assert "data" in s1.lower() and "constraint" in s1.lower()


# ── 4. _runner/packets/{primary,coordinator,lead,worker,judge,helper}.py ─────


def test_packets_remove_vision_only_primary_and_double_tamper_prefix() -> None:
    for mod, ctx in (
        (primary_pkt, {"lane_key": "primary"}),
        (coord_pkt, {"lane_key": "coordinator"}),
        (lead_pkt, {"lane_key": "lead"}),
        (worker_pkt, {"lane_key": "w1", "role": "coder"}),
        (judge_pkt, {"lane_key": "v1", "role": "verifier"}),
        (helper_pkt, {"lane_key": "h1", "role": "briefer"}),
    ):
        rendered = mod.compose(ctx)
        assert "vision-only primary" not in rendered.lower(), f"{mod.__name__} leaked Vision-Only Primary"

    # coordinator.py child-lead branch should not repeat hive_spawn(workers=[...]) phrase verbatim twice in one bullet.
    child_g = coord_pkt.guidance({"is_child_lead": True})
    assert child_g.lower().count("launch a wave in one hive_spawn(workers=[...]) call") <= 1
    assert child_g.lower().count("hive_spawn(workers=[...])") <= 2

    # judge.py tamper alert has no double prefix.
    secs = "\n\n".join(judge_pkt.review_sections({"test_tamper": ["deleted assert in test_a.py"]}))
    assert "Test-Tamper Alert — [TEST-TAMPER ALERT]" not in secs
    assert "[TEST-TAMPER ALERT] test changes can hide regressions:" in secs

    # judge.py softens falsifier prose while keeping exact JSON field names.
    assert "failing case" in secs.lower() or "repro" in secs.lower()
    assert "falsifier" in secs
    jg = judge_pkt.guidance({"role": "verifier", "scratch_dir": "/tmp/s"})
    assert "resolved_falsifiers" in jg
    assert "omit verdict_data.falsifier on pass" in jg.lower()

    # lead.py clarifies request_helper choices cleanly.
    lg = lead_pkt.guidance({})
    assert "helper='toolsmith'|'briefer'|'chore'" in lg
    assert "small scripts" in lg.lower()


# ── 5. _brain/recitation.py & _brain/shift_ritual.py ─────────────────────────


def test_recitation_and_shift_ritual_plain_banners_and_ram_mode(tmp_path: Path, monkeypatch) -> None:
    hh = tmp_path / "hh"
    monkeypatch.setenv("HERMES_HOME", str(hh))
    proj = tmp_path / "proj"
    proj.mkdir()
    info = brain_layout.ensure_project_brain(proj, primary_session="sess-1")
    bd = Path(info["brain_dir"])
    (bd / brain_layout.NORTH_STAR_FILENAME).write_text(
        "# Goal\n## Vision\nDeliver concise API reference\n",
        encoding="utf-8",
    )
    (bd / brain_layout.LEDGER_FILENAME).write_text(
        json.dumps([{"id": "L1", "requirement": "Verify CLI help", "passes": False}]),
        encoding="utf-8",
    )
    fold_up.append_handover(
        bd,
        "## Handover — 2026-12-22T00:00:00Z — scope sc-1\n\n"
        "### Summary\nInitial draft completed.\n",
    )

    p_primary = recitation.build_pulse("primary", project_root=str(proj))
    assert "[Task reminder]" in p_primary
    assert "[COMPASS & FOCUS PULSE]" not in p_primary
    assert "Goal:" in p_primary
    assert "North Star:" not in p_primary

    p_coord = recitation.build_pulse("coordinator")
    assert "[Task reminder]" in p_coord
    assert "[COMPASS & FOCUS PULSE]" not in p_coord

    p_lead = recitation.build_pulse("lead")
    assert "[Task reminder]" in p_lead
    assert "[COMPASS & FOCUS PULSE]" not in p_lead

    p_worker = recitation.build_pulse("worker")
    assert "[Task reminder]" in p_worker
    assert "[COMPASS & FOCUS PULSE]" not in p_worker

    # RAM-only mode never instructs agent to read/write COMPASS.md / CHECKLIST.json / NOTES.md.
    monkeypatch.setattr(brain_layout, "resolve_scope_storage_mode", lambda _sid: "ram_ephemeral")
    p_ram = recitation.build_pulse("worker", scope={"scope_id": "sw-ram"})
    assert "[Task reminder]" in p_ram
    assert "do not read/write" in p_ram.lower() or "no compass/checklist/notes" in p_ram.lower()

    # Shift-start resume packet uses plain banners.
    pkt = shift_ritual.shift_start_packet(project_root=str(proj))
    assert "[Resume summary]" in pkt
    assert "[SHIFT-START ORIENTATION" not in pkt
    assert "Goal:" in pkt
    assert "North Star:" not in pkt
