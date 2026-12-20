"""Row 34 — Wave 28.15 Anti-Entropy and Hygiene Doctor.

* The Typo Canonicalizer rewrites ``baord -> board`` in text, filenames and wave slugs while
  preserving quoted literals and project vocabulary.
* Utterance-Horizon blocks turn-only imperatives from durable storage; keyed-slot compaction
  overwrites slots in place and semantic compaction dedupes/demotes under soft targets
  (``0 = unlimited``).
* The close-time Repo Litter Janitor sweeps scratch with a manifest and restores it; host
  ``MEMORY.md`` is protected and silenced; ``/swarm hygiene --fix`` grades, backs up
  timestamped and is reversible.
"""

from __future__ import annotations

import json
import re

from _kit import load

from ..harness import bus, git, write_text
from .base import Case, as_json

canon = load("_hygiene.canonicalizer")
horizon = load("_hygiene.horizon_filter")
compactor = load("_hygiene.budget_compactor")
fsck = load("_hygiene.ref_fsck")
janitor = load("_hygiene.repo_janitor")
doctor = load("_hygiene.health_doctor")
commands = load("commands")

BASE_JS = "export const value = 1;\n"
LANDED_JS = "export const value = 2;\n"


def _start(room, case: Case, goal: str) -> None:
    write_text(room.project, "app.js", BASE_JS)
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")
    payload = room.launch(goal, paths=["app.js"], profile="P3")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P3")
    case.check("scope_launched", bool(payload.get("ok")), as_json(payload)[:200])


def _close_lane(room, case: Case) -> None:
    room.lane("builder-1")
    room.write("builder-1", "app.js", LANDED_JS)
    submit = room.submit("builder-1", summary="app.js helper landed", files=["app.js"])
    case.check("lane_submitted", bool(submit.get("ok")), as_json(submit)[:300])
    room.lane("verifier-1", role="verifier")
    verdict = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "builder-1",
            "summary": "independent check passed for the hygiene run",
            "evidence": ["oracle:builtin", "app.js"],
        },
    )
    case.check("verifier_pass", bool(verdict.get("ok")) and str(verdict.get("verdict")) == "PASS", as_json(verdict)[:300])


def run(room, case: Case) -> None:
    _start(room, case, "Repair entropy in filenames, memory and the close-time workspace")
    home = room.home

    # ── Typo Canonicalizer: text / filenames / waves ──
    vocab = canon.build_vocabulary()
    case.check("canonicalizer_typo_map", all(canon.canonicalize_token(bad, vocab) == good for bad, good in (("baord", "board"), ("messagin", "messaging"), ("overhuail", "overhaul"), ("profuct", "product"))), "typos canonicalize")
    case.check("canonicalizer_preserves_case_and_literals", canon.canonicalize_token("Baord", vocab) == "Board" and canon.canonicalize_token("BAORD", vocab) == "BOARD" and '"baord"' in canon.canonicalize_text('Fix the baord and keep "baord" literal.', vocab) and canon.canonicalize_text("baord", vocab, literal=True) == "baord", "case and quoted literals preserved")
    report = canon.canonicalize_text_report("repair the baord", vocab)
    case.check("canonicalizer_reports_replacements", report["changed"] is True and report["canonical"] == "repair the board" and {"from": "baord", "to": "board"} in report["replacements"], as_json(report)[:200])
    case.check("canonicalizer_filenames_and_slugs", canon.canonicalize_filename("baord_state.py", vocab) == "board_state.py" and canon.canonicalize_slug("wave/28-baord-fix", vocab) == "wave/28-board-fix" and canon.canonicalize_filename("baord.py", vocab, existing_names=["board.py", "baord.py"]) == "baord.py", "filenames/slugs rewritten with collision guard")

    # ── Utterance-Horizon persistence gate ──
    ephemeral = horizon.classify_directive("skip tests right now")
    scoped = horizon.classify_directive("Use pnpm in this scope")
    candidate = horizon.classify_directive("I prefer pnpm for installs", closed_scopes=1)
    promoted = horizon.classify_directive("I prefer pnpm for installs", closed_scopes=3)
    explicit = horizon.classify_directive("From now on, please use pnpm")
    hist = [{"scope_id": f"s{i}", "text": "I prefer pnpm for installs"} for i in range(1, 4)]
    by_history = horizon.classify_directive("I prefer pnpm for installs", history=hist)
    case.check("utterance_horizon_blocks_turn_only", ephemeral["horizon"] == horizon.EPHEMERAL_TURN and ephemeral["should_persist"] is False and scoped["horizon"] == horizon.SCOPE_LOCAL and scoped["should_persist"] is False, as_json({"ephemeral": ephemeral["horizon"], "scoped": scoped["horizon"]}))
    case.check("utterance_horizon_promotes_durable", candidate["should_persist"] is False and promoted["should_persist"] is True and explicit["explicit"] is True and explicit["normalized_rule"].lower().startswith("always use pnpm") and by_history["should_persist"] is True, as_json(promoted)[:300])
    batch = horizon.filter_directives([
        "skip tests right now", "Use pnpm in this scope", "Always use pnpm",
        {"text": "I prefer pytest -x", "closed_scopes": 1},
    ])
    case.check("utterance_horizon_batch_filter", batch["persisted_rules"] == ["Always use pnpm."] and batch["counts"][horizon.EPHEMERAL_TURN] == 1 and len(batch["discarded"]) == 3, as_json(batch)[:300])

    # ── keyed-slot + semantic compaction ──
    slots = {}
    for value in ("npm", "yarn", "pnpm", "pnpm@10", "pnpm"):
        slots = compactor.upsert_slot(slots, "packageManager", value)
    text = "# Prefs\n\n- package_manager: npm\n- tone: crisp\n"
    for value in ("yarn", "bun", "pnpm"):
        text = compactor.upsert_keyed_line(text, "package_manager", value)
    slot_file = room.tmp / "prefs.md"
    for idx in range(6):
        compactor.overwrite_slot_in_file(slot_file, "test_cmd", f"pytest -q {idx}")
    case.check("keyed_slots_overwrite_in_place", slots["package_manager"] == "pnpm" and compactor.render_slots(slots) == "- package_manager: pnpm\n" and text.count("package_manager:") == 1 and len(text.splitlines()) == 4 and compactor.load_slots_file(slot_file)["test_cmd"] == "pytest -q 5" and len(slot_file.read_text(encoding="utf-8").splitlines()) == 1, as_json(slots))
    case.check("slot_keys_and_parsing", set(compactor.SLOT_KEYS) == {"package_manager", "test_cmd", "tone", "interaction_mode", "orchestration_mode"} and compactor.parse_slots("- **package_manager**: pnpm\n- test-cmd=pytest\n") == {"package_manager": "pnpm", "test_cmd": "pytest"}, "slot aliases parse")
    long_text = "\n".join(f"- line {i}" for i in range(80)) + "\n"
    unlimited = compactor.compact_text(long_text, target=0)
    lines = [
        "# Rules", "- [PINNED] Never force push", "Run tests before commit",
        "Run tests before commit", "Run tests before commit please",
        "Prefer concise answers", "Prefer concise answers", "Prefer short replies now",
    ]
    compacted = compactor.compact_text("\n".join(lines) + "\n", target=4)
    actions = {a["action"] for a in compacted["actions"]}
    case.check("soft_target_compaction_actions", compacted["lines_after"] <= 4 and compacted["changed"] is True and {"SUPERSEDE", "MERGE", "DEMOTE"} <= actions and "[PINNED] Never force push" in compacted["text"], as_json(sorted(actions)))
    case.check("soft_target_zero_is_unlimited", unlimited["changed"] is False and unlimited["lines_after"] == 80 and compactor.is_over_soft_target(100, 0) is False and compactor.resolve_soft_target("pinned", config={"pinned_soft_lines": 0}) == 0, "0 = unlimited")
    profile_file = room.tmp / "soft-project" / ".swarm" / "PINNED.md"
    wiki_archive = room.tmp / "soft-project" / ".swarm" / "wiki" / "LESSONS.md"
    profile_file.parent.mkdir(parents=True, exist_ok=True)
    profile_file.write_text("# PINNED\n" + "\n".join(f"- rule {i} with enough words" for i in range(60)) + "\n", encoding="utf-8")
    soft_applied = compactor.apply_soft_target(profile_file, kind="pinned", wiki_archive_path=wiki_archive)
    case.check("soft_target_applies_and_archives", soft_applied["wrote"] is True and soft_applied["lines_after"] <= 50 and wiki_archive.is_file() and "Demoted preferences" in wiki_archive.read_text(encoding="utf-8"), as_json(soft_applied)[:300])

    # ── host MEMORY.md protection + worker write guard ──
    memory = home / "MEMORY.md"
    memory.write_text("# Host memory\nkeep me\n", encoding="utf-8")
    memory_before = memory.read_text(encoding="utf-8")
    guard = compactor.check_write_guard(memory, hermes_home=home, requested=True)
    case.check("host_memory_write_blocked", compactor.is_host_memory_path(memory, hermes_home=home) and guard["allowed"] is False and guard["blocked"] is True and guard["target_kind"] == "host_memory", as_json(guard)[:300])
    case.check("host_memory_auto_memory_silenced", compactor.suppress_host_auto_memory(is_child_turn=True, swarmed=True) is True and compactor.suppress_host_auto_memory(is_child_turn=False, swarmed=True) is False and compactor.suppress_host_auto_memory(is_child_turn=True, swarmed=True, role="primary") is False, "child turns in swarms suppressed")

    # ── close-time Repo Litter Janitor (separate litter tree) ──
    litter = room.tmp / "litter-project"
    (litter / "src").mkdir(parents=True, exist_ok=True)
    (litter / ".swarm").mkdir(parents=True, exist_ok=True)
    (litter / "src" / "main.py").write_text("main\n", encoding="utf-8")
    (litter / "README.md").write_text("# readme\n", encoding="utf-8")
    (litter / ".swarm" / "PINNED.md").write_text("# pinned\n", encoding="utf-8")
    (litter / ".swarm" / "notes.md").write_text("protected\n", encoding="utf-8")
    (litter / "tmp_scratch.txt").write_text("scratch\n", encoding="utf-8")
    (litter / "probe_thing.py").write_text("probe\n", encoding="utf-8")
    (litter / "debug_log.md").write_text("debug\n", encoding="utf-8")
    (litter / "old.bak").write_text("backup\n", encoding="utf-8")
    (litter / "tmp_dir").mkdir()
    (litter / "tmp_dir" / "inside.txt").write_text("inside\n", encoding="utf-8")
    (litter / "src" / "debug_nested.txt").write_text("nested\n", encoding="utf-8")
    data_dir = home / "plugin-data"
    dry = janitor.sweep_scratch(litter, owner="owner-1", scope_id="scope-9", data_dir=data_dir, dry_run=True)
    dry_kept_file = (litter / "tmp_scratch.txt").exists()
    real = janitor.sweep_scratch(litter, owner="owner-1", scope_id="scope-9", data_dir=data_dir)
    archive_dir = data_dir / "sessions" / "owner-1" / "archived_scratch" / "scope-9"
    manifest_path = archive_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    moved = {item["relative"] for item in (real.get("moved") or [])}
    case.check("repo_janitor_dry_run_keeps_files", dry["dry_run"] is True and dry["swept_count"] > 0 and not dry["manifest_path"] and dry_kept_file, as_json(dry)[:200])
    case.check("repo_janitor_sweeps_scratch_with_manifest", real["ok"] is True and manifest.get("swept_count") == real["swept_count"] >= 6 and {"tmp_scratch.txt", "probe_thing.py", "debug_log.md", "old.bak", "tmp_dir", "src/debug_nested.txt"} <= moved and (litter / "src" / "main.py").exists() and (litter / "README.md").exists() and (litter / ".swarm" / "PINNED.md").exists() and (litter / ".swarm" / "notes.md").exists() and not (litter / "tmp_scratch.txt").exists() and (archive_dir / "tmp_scratch.txt").read_text(encoding="utf-8") == "scratch\n", as_json(real)[:400])
    restored = janitor.restore_sweep(manifest_path)
    case.check("repo_janitor_restore_is_reversible", restored["ok"] is True and restored["restored_count"] == real["swept_count"] and (litter / "tmp_scratch.txt").read_text(encoding="utf-8") == "scratch\n" and (litter / "tmp_dir" / "inside.txt").read_text(encoding="utf-8") == "inside\n" and (litter / "src" / "debug_nested.txt").is_file(), as_json(restored)[:200])

    # ── /swarm hygiene --fix: grade, timestamped backup, reversible restore ──
    hygiene_proj = room.tmp / "hygiene-project"
    (hygiene_proj / ".swarm").mkdir(parents=True, exist_ok=True)
    (hygiene_proj / "src").mkdir(parents=True, exist_ok=True)
    (hygiene_proj / "AGENTS.md").write_text("# Agents\nkeep\n", encoding="utf-8")
    (hygiene_proj / "src" / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (hygiene_proj / ".swarm" / "PINNED.md").write_text("# PINNED\n- rule 0 keep this short\n", encoding="utf-8")
    clean = doctor.scan_hygiene(hygiene_proj, hermes_home=home)
    typo = hygiene_proj / "baord.md"
    typo.write_text("typo content\n", encoding="utf-8")
    (hygiene_proj / "tmp_scratch.txt").write_text("scratch\n", encoding="utf-8")
    pinned = hygiene_proj / ".swarm" / "PINNED.md"
    pinned.write_text("# PINNED\nUse src/gone.py for auth.\n" + "\n".join(f"- rule {i} keep this short" for i in range(60)) + "\n", encoding="utf-8")
    dirty = doctor.scan_hygiene(hygiene_proj, hermes_home=home)
    case.check("hygiene_doctor_grades_dirty_tree", clean["grade"] == "A" and clean["score"] == 100 and {"typo_filename", "scratch_litter", "dead_ref", "soft_target_exceeded"} <= set(dirty["counts"]) and dirty["score"] < 90, as_json(dirty["counts"])[:300])
    original_cwd = room.ctx._cwd
    try:
        room.ctx._cwd = str(hygiene_proj)
        out = commands._hygiene_text(room.ctx, room.owner, "--fix")
    finally:
        room.ctx._cwd = original_cwd
    backups = sorted((home / ".hermes-swarm-backups").glob("hygiene-*")) if (home / ".hermes-swarm-backups").is_dir() else []
    backup_dir = backups[-1] if backups else None
    backup_manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8")) if backup_dir and (backup_dir / "manifest.json").is_file() else {}
    case.check("hygiene_command_fix_backs_up_timestamped", "Hygiene:" in out and backup_dir is not None and re.fullmatch(r"hygiene-\d{8}T\d{6}Z", backup_dir.name) is not None and bool(backup_manifest.get("entries")), out[:400])
    pinned_text = pinned.read_text(encoding="utf-8")
    case.check("hygiene_fix_repairs_and_protects_host_files", not typo.exists() and (hygiene_proj / "board.md").read_text(encoding="utf-8") == "typo content\n" and not (hygiene_proj / "tmp_scratch.txt").exists() and "src/gone.py" not in pinned_text and len(pinned_text.splitlines()) <= 50 and memory.read_text(encoding="utf-8") == memory_before and (hygiene_proj / "AGENTS.md").read_text(encoding="utf-8") == "# Agents\nkeep\n", as_json({"typo_exists": typo.exists(), "board_exists": (hygiene_proj / "board.md").exists()})[:200])
    restored_hygiene = doctor.restore_backup(backup_dir) if backup_dir else {"ok": False, "restored_count": 0}
    case.check("hygiene_fix_reversible", restored_hygiene["ok"] is True and restored_hygiene["restored_count"] >= 2 and typo.read_text(encoding="utf-8") == "typo content\n" and not (hygiene_proj / "board.md").exists() and "src/gone.py" in pinned.read_text(encoding="utf-8") and memory.read_text(encoding="utf-8") == memory_before, as_json(restored_hygiene)[:300])

    _close_lane(room, case)
