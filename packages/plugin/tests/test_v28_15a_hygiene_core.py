"""Wave 28.15A — Anti-Entropy Hygiene Core verification.

Hermetic tests: throwaway ``HERMES_HOME``/project/data dirs, zero LLM/network
calls.

| behaviour | test |
|---|---|
| misspelled tokens canonicalize (`baord→board`, etc), literals stay quoted | ``test_canonicalizer_typos_case_and_literal_quotes`` |
| project vocab + typo scan ignores ordinary words and respects collisions | ``test_project_vocabulary_and_typo_scan`` |
| ephemeral turn commands persist at 0%; durable requires 3 scopes or explicit | ``test_utterance_horizon_classifier_gates_persistence`` |
| keyed slots overwrite in place without unbounded growth | ``test_keyed_slots_overwrite_in_place`` |
| soft targets (+ 0 = unlimited) trigger MERGE/SUPERSEDE/DEMOTE + wiki archive | ``test_soft_targets_compaction_and_unlimited`` |
| host MEMORY.md quarantine, host-memory suppression, protected-file guard | ``test_host_memory_quarantine_and_worker_write_guard`` |
| dead-path fsck quarantines rules/lines; valid refs survive | ``test_dead_path_fsck_quarantines_and_keeps_live_refs`` |
| 45-day decay boundary and custom windows | ``test_45_day_decay_boundary`` |
| close-time repo janitor sweeps scratch to archived_scratch and restores | ``test_repo_janitor_sweep_archive_manifest_and_restore`` |
| `/swarm hygiene` grades A-F, backs up timestamped, fixes reversibly, MEMORY untouched | ``test_hygiene_doctor_grade_backup_fix_and_restore`` |
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from _kit import load

canon = load("_hygiene.canonicalizer")
horizon = load("_hygiene.horizon_filter")
compactor = load("_hygiene.budget_compactor")
fsck = load("_hygiene.ref_fsck")
janitor = load("_hygiene.repo_janitor")
doctor = load("_hygiene.health_doctor")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    data_root = tmp_path / "plugin-data"
    data_root.mkdir(parents=True, exist_ok=True)
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(data_root))
    (project / ".swarm").mkdir(parents=True, exist_ok=True)
    (home / "swarm").mkdir(parents=True, exist_ok=True)
    return {"home": home, "data": data_root, "project": project, "tmp": tmp_path}


# ── canonicalizer ───────────────────────────────────────────────────────────
def test_canonicalizer_typos_case_and_literal_quotes():
    vocab = canon.build_vocabulary()
    for bad, good in (
        ("baord", "board"),
        ("messagin", "messaging"),
        ("overhuail", "overhaul"),
        ("profuct", "product"),
    ):
        assert canon.canonicalize_token(bad, vocab) == good
    # Case style preserved.
    assert canon.canonicalize_token("Baord", vocab) == "Board"
    assert canon.canonicalize_token("BAORD", vocab) == "BOARD"

    text = 'Fix the baord and messagin layer, keep "baord" and `profuct` literal.'
    fixed = canon.canonicalize_text(text, vocab)
    assert "Fix the board and messaging layer" in fixed
    assert '"baord"' in fixed and "`profuct`" in fixed

    # Entire literal value or literal=True is never rewritten.
    assert canon.canonicalize_text('"baord"', vocab) == '"baord"'
    assert canon.canonicalize_text("baord", vocab, literal=True) == "baord"

    # Ordinary English words and unrelated tokens are untouched.
    for word in ("broad", "bored", "produce", "lessons", "qwertyuiop"):
        assert canon.canonicalize_token(word, vocab) == word

    report = canon.canonicalize_text_report("repair the baord", vocab)
    assert report["changed"] and report["canonical"] == "repair the board"
    assert {"from": "baord", "to": "board"} in report["replacements"]

    assert canon.canonicalize_filename("baord_state.py", vocab) == "board_state.py"
    assert canon.canonicalize_filename("BaordState.py", vocab) == "BoardState.py"
    assert canon.canonicalize_slug("wave/28-baord-fix", vocab) == "wave/28-board-fix"
    # Collision avoidance: never overwrite an existing canonical sibling.
    assert (
        canon.canonicalize_filename("baord.py", vocab, existing_names=["board.py", "baord.py"])
        == "baord.py"
    )


def test_project_vocabulary_and_typo_scan(env):
    project = env["project"]
    (project / "src").mkdir()
    (project / "src" / "baord.py").write_text("x = 1\n", encoding="utf-8")
    (project / "docs").mkdir()
    (project / "docs" / "overhuail-plan.md").write_text("# plan\n", encoding="utf-8")
    (project / "src" / "board_view.py").write_text("y = 2\n", encoding="utf-8")
    (project / ".swarm" / "wiki").mkdir(parents=True)
    (project / ".swarm" / "wiki" / "LESSONS.md").write_text("# lessons\n", encoding="utf-8")

    vocab = canon.build_vocabulary(project, extra_terms=["project", "board_view"])
    assert "board_view" in vocab or "board" in vocab
    assert "baord" not in vocab  # typos are not enshrined as project vocabulary

    findings = canon.scan_project_typos(project, vocabulary=vocab)
    pairs = {(Path(f["path"]).name, f["canonical"]) for f in findings}
    assert ("baord.py", "board.py") in pairs
    assert ("overhuail-plan.md", "overhaul-plan.md") in pairs
    names = {Path(f["path"]).name for f in findings}
    assert "LESSONS.md" not in names
    assert "board_view.py" not in names


# ── utterance horizon ───────────────────────────────────────────────────────
def test_utterance_horizon_classifier_gates_persistence():
    for text in ("skip tests right now", "shorter", "just this once, skip tests"):
        res = horizon.classify_directive(text)
        assert res["horizon"] == horizon.EPHEMERAL_TURN, text
        assert res["should_persist"] is False

    scoped = horizon.classify_directive("Use pnpm in this scope")
    assert scoped["horizon"] == horizon.SCOPE_LOCAL
    assert scoped["should_persist"] is False
    assert horizon.classify_directive("For now run only unit tests")["horizon"] == horizon.SCOPE_LOCAL

    candidate = horizon.classify_directive("I prefer pnpm for installs", closed_scopes=1)
    assert candidate["horizon"] == horizon.DURABLE_CANDIDATE
    assert candidate["should_persist"] is False
    assert candidate["support_count"] == 1

    promoted = horizon.classify_directive("I prefer pnpm for installs", closed_scopes=3)
    assert promoted["horizon"] == horizon.DURABLE_CANDIDATE
    assert promoted["should_persist"] is True
    rule = promoted["normalized_rule"]
    assert "\n" not in rule and rule.endswith(".") and "please" not in rule.lower()

    explicit = horizon.classify_directive("From now on, please use pnpm")
    assert explicit["horizon"] == horizon.DURABLE_CANDIDATE
    assert explicit["explicit"] is True
    assert explicit["should_persist"] is True
    assert explicit["normalized_rule"].lower().startswith("always use pnpm")

    # History evidence across three distinct closed scopes also promotes.
    hist = [
        {"scope_id": "s1", "text": "I prefer pnpm for installs"},
        {"scope_id": "s2", "text": "I prefer pnpm for installs"},
        {"scope_id": "s3", "text": "I prefer pnpm for installs"},
    ]
    by_history = horizon.classify_directive("I prefer pnpm for installs", history=hist)
    assert by_history["should_persist"] is True

    batch = horizon.filter_directives(
        [
            "skip tests right now",
            "Use pnpm in this scope",
            "Always use pnpm",
            {"text": "I prefer pytest -x", "closed_scopes": 1},
        ]
    )
    assert batch["persisted_rules"] == ["Always use pnpm."]
    assert batch["counts"][horizon.EPHEMERAL_TURN] == 1
    assert batch["counts"][horizon.SCOPE_LOCAL] == 1
    assert len(batch["discarded"]) == 3


# ── keyed slots / soft targets / host quarantine ───────────────────────────
def test_keyed_slots_overwrite_in_place(env):
    assert set(compactor.SLOT_KEYS) == {
        "package_manager",
        "test_cmd",
        "tone",
        "interaction_mode",
        "orchestration_mode",
    }
    slots = {}
    for value in ("npm", "yarn", "pnpm", "pnpm@10", "pnpm"):
        slots = compactor.upsert_slot(slots, "packageManager", value)
    assert slots["package_manager"] == "pnpm"
    assert compactor.render_slots(slots) == "- package_manager: pnpm\n"

    text = "# Prefs\n\n- package_manager: npm\n- tone: crisp\n"
    for value in ("yarn", "bun", "pnpm"):
        text = compactor.upsert_keyed_line(text, "package_manager", value)
    assert text.count("package_manager:") == 1
    assert "- package_manager: pnpm" in text
    assert "- tone: crisp" in text
    assert len(text.splitlines()) == 4

    target = env["home"] / "swarm" / "prefs.md"
    for idx in range(6):
        res = compactor.overwrite_slot_in_file(target, "test_cmd", f"pytest -q {idx}")
        assert res["ok"]
    final = compactor.load_slots_file(target)
    assert final["test_cmd"] == "pytest -q 5"
    assert len(target.read_text(encoding="utf-8").splitlines()) == 1
    assert compactor.parse_slots("- **package_manager**: pnpm\n- test-cmd=pytest\n") == {
        "package_manager": "pnpm",
        "test_cmd": "pytest",
    }


def test_soft_targets_compaction_and_unlimited(env):
    assert compactor.resolve_soft_target("pinned") == 50
    assert compactor.resolve_soft_target("taste") == 35
    assert compactor.resolve_soft_target("role_memory") == 30
    assert compactor.resolve_soft_target("pinned", config={"pinned_soft_lines": 0}) == 0
    assert compactor.is_over_soft_target(100, 0) is False
    assert compactor.is_over_soft_target(51, 50) is True

    long_text = "\n".join(f"- line {i}" for i in range(80)) + "\n"
    unlimited = compactor.compact_text(long_text, target=0)
    assert unlimited["changed"] is False
    assert unlimited["lines_after"] == 80

    lines = [
        "# Rules",
        "- [PINNED] Never force push",
        "Run tests before commit",
        "Run tests before commit",
        "Run tests before commit please",
        "Prefer concise answers",
        "Prefer concise answers",
        "Prefer short replies now",
    ]
    result = compactor.compact_text("\n".join(lines) + "\n", target=4)
    assert result["lines_after"] <= 4
    assert result["over_target"] is False
    assert result["changed"] is True
    actions = {a["action"] for a in result["actions"]}
    assert {"SUPERSEDE", "MERGE", "DEMOTE"} <= actions
    assert "[PINNED] Never force push" in result["text"]
    assert result["demoted"]

    profile = env["project"] / ".swarm" / "PINNED.md"
    profile.write_text(
        "# PINNED\n" + "\n".join(f"- rule {i} with enough words" for i in range(60)) + "\n",
        encoding="utf-8",
    )
    wiki = env["project"] / ".swarm" / "wiki" / "LESSONS.md"
    wiki.parent.mkdir(parents=True, exist_ok=True)
    applied = compactor.apply_soft_target(
        profile, kind="pinned", wiki_archive_path=wiki
    )
    assert applied["wrote"] is True
    assert applied["lines_after"] <= 50
    assert wiki.is_file() and "Demoted preferences" in wiki.read_text(encoding="utf-8")

    # 0 = unlimited leaves an oversized file untouched.
    profile.write_text("\n".join(f"- row {i}" for i in range(90)) + "\n", encoding="utf-8")
    unlimited_apply = compactor.apply_soft_target(profile, kind="pinned", target=0)
    assert unlimited_apply["changed"] is False
    assert len(profile.read_text(encoding="utf-8").splitlines()) == 90


def test_host_memory_quarantine_and_worker_write_guard(env):
    home: Path = env["home"]
    project: Path = env["project"]
    memory = home / "MEMORY.md"
    memory.write_text("# Host memory\nkeep me\n", encoding="utf-8")
    before = memory.read_text(encoding="utf-8")

    assert compactor.is_host_memory_path(memory, hermes_home=home)
    assert compactor.is_host_memory_path(home / "memory.md", hermes_home=home)

    guard = compactor.check_write_guard(memory, hermes_home=home, requested=True)
    assert guard["allowed"] is False and guard["blocked"] is True
    assert guard["target_kind"] == "host_memory"
    assert memory.read_text(encoding="utf-8") == before

    assert compactor.suppress_host_auto_memory(is_child_turn=True, swarmed=True) is True
    assert compactor.suppress_host_auto_memory(is_child_turn=False, swarmed=True) is False
    assert compactor.suppress_host_auto_memory(is_child_turn=True, swarmed=False) is False
    assert compactor.suppress_host_auto_memory(is_child_turn=True, swarmed=True, role="primary") is False

    for name in ("AGENTS.md", "CLAUDE.md", ".cursorrules"):
        target = project / name
        target.write_text("original\n", encoding="utf-8")
        blocked = compactor.check_write_guard(
            target, project_root=project, hermes_home=home, requested=False, role="worker"
        )
        assert blocked["blocked"] is True
        assert blocked["target_kind"] == "protected_repo_file"
        allowed = compactor.check_write_guard(
            target, project_root=project, hermes_home=home, requested=True, role="worker"
        )
        assert allowed["allowed"] is True
        primary = compactor.check_write_guard(
            target, project_root=project, hermes_home=home, requested=False, role="primary"
        )
        assert primary["allowed"] is True

    skill = home / "skills" / "custom" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# skill\n", encoding="utf-8")
    assert compactor.check_write_guard(
        skill, hermes_home=home, requested=False, role="worker"
    )["blocked"] is True
    assert compactor.check_write_guard(
        skill, hermes_home=home, requested=True, role="worker"
    )["allowed"] is True
    assert compactor.check_write_guard(
        project / "src" / "app.py", project_root=project, hermes_home=home, role="worker"
    )["allowed"] is True


# ── dead-path fsck & decay ──────────────────────────────────────────────────
def test_dead_path_fsck_quarantines_and_keeps_live_refs(env):
    project: Path = env["project"]
    live = project / "src" / "alive.py"
    live.parent.mkdir(parents=True)
    live.write_text("print('ok')\n", encoding="utf-8")
    doc = project / ".swarm" / "wiki" / "LESSONS.md"
    doc.parent.mkdir(parents=True)
    original = (
        "# Lessons\n"
        "Keep `src/alive.py` in mind.\n"
        "Use `src/deleted.py` for auth.\n"
        "Wave 28.15 mentions no file.\n"
        "See https://example.com/missing.md and notes.\n"
    )
    doc.write_text(original, encoding="utf-8")

    refs = fsck.extract_path_refs("Wave 28.15 and Linux 6.8")
    assert refs == []
    assert fsck.extract_path_refs("See https://example.com/a.md") == []
    assert fsck.extract_path_refs("Keep `src/alive.py`") == ["src/alive.py"]

    dry = fsck.fsck_markdown_file(doc, project_root=project, apply=False)
    assert dry["dead_count"] == 1
    assert dry["dead_lines"][0]["dead_refs"] == ["src/deleted.py"]
    assert doc.read_text(encoding="utf-8") == original

    rules = [
        {"id": "ok", "rule": "Use `src/alive.py`", "refs": ["src/alive.py"]},
        {"id": "dead", "rule": "Use `src/deleted.py`", "refs": ["src/deleted.py"]},
        {"id": "plain", "rule": "Prefer concise answers"},
    ]
    split = fsck.quarantine_dead_rules(
        rules, project_root=project, quarantine_dir=env["data"] / "q"
    )
    assert split["kept_count"] == 2 and split["dead_count"] == 1
    assert split["dead"][0]["id"] == "dead"
    assert Path(split["quarantined_path"]).is_file()
    qlines = Path(split["quarantined_path"]).read_text(encoding="utf-8").strip().splitlines()
    assert len(qlines) == 1 and json.loads(qlines[0])["id"] == "dead"

    fixed = fsck.fsck_markdown_file(
        doc, project_root=project, quarantine_dir=env["data"] / "q2", apply=True
    )
    assert fixed["changed"] is True
    assert fixed["dead_count"] == 1
    assert Path(fixed["quarantined_path"]).is_file()
    new_text = doc.read_text(encoding="utf-8")
    assert "src/deleted.py" not in new_text
    assert "src/alive.py" in new_text
    assert "Wave 28.15" in new_text


def test_45_day_decay_boundary():
    now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
    fresh = (now - timedelta(days=44)).isoformat()
    stale = (now - timedelta(days=46)).isoformat()
    edge = (now - timedelta(days=45)).isoformat()
    assert fsck.is_expired(fresh, now=now) is False
    assert fsck.is_expired(stale, now=now) is True
    assert fsck.is_expired(edge, now=now) is True
    assert fsck.is_expired(None, now=now) is False

    items = [
        {"id": "fresh", "created_at": fresh},
        {"id": "stale", "created_at": stale},
        {"id": "no_ts", "text": "legacy"},
        {"id": "epoch", "ts": (now - timedelta(days=60)).timestamp()},
    ]
    decayed = fsck.apply_decay(items, now=now)
    assert decayed["expired_count"] == 2
    assert {row["id"] for row in decayed["expired"]} == {"stale", "epoch"}
    assert {row["id"] for row in decayed["kept"]} == {"fresh", "no_ts"}

    custom = fsck.apply_decay(items, days=40, now=now)
    assert {row["id"] for row in custom["expired"]} == {"fresh", "stale", "epoch"}
    assert fsck.DEFAULT_DECAY_DAYS == 45


# ── repo janitor ────────────────────────────────────────────────────────────
def test_repo_janitor_sweep_archive_manifest_and_restore(env, monkeypatch):
    project: Path = env["project"]
    data: Path = env["data"]
    (project / "src").mkdir()
    (project / "src" / "main.py").write_text("main\n", encoding="utf-8")
    (project / "README.md").write_text("# readme\n", encoding="utf-8")
    (project / ".swarm" / "PINNED.md").write_text("# pinned\n", encoding="utf-8")
    (project / "tmp_scratch.txt").write_text("scratch\n", encoding="utf-8")
    (project / "probe_thing.py").write_text("probe\n", encoding="utf-8")
    (project / "debug_log.md").write_text("debug\n", encoding="utf-8")
    (project / "notes.md").write_text("stray notes\n", encoding="utf-8")
    (project / "old.bak").write_text("backup\n", encoding="utf-8")
    (project / "tmp_dir").mkdir()
    (project / "tmp_dir" / "inside.txt").write_text("inside\n", encoding="utf-8")
    (project / "src" / "debug_nested.txt").write_text("nested\n", encoding="utf-8")
    (project / ".swarm" / "notes.md").write_text("protected\n", encoding="utf-8")

    # Simulate a git worktree with git-tracked notes.md: tracked files are never moved.
    (project / ".git").mkdir(exist_ok=True)
    monkeypatch.setattr(janitor, "_git_tracked", lambda _root: {"notes.md"})
    dry = janitor.sweep_scratch(
        project, owner="owner-1", scope_id="scope-9", data_dir=data, dry_run=True
    )
    assert dry["dry_run"] is True and dry["swept_count"] > 0
    assert not dry["manifest_path"]
    assert (project / "tmp_scratch.txt").exists()

    result = janitor.sweep_scratch(
        project, owner="owner-1", scope_id="scope-9", data_dir=data
    )
    assert result["ok"] is True
    archive_dir = data / "sessions" / "owner-1" / "archived_scratch" / "scope-9"
    assert Path(result["archived_dir"]) == archive_dir
    manifest_path = Path(result["manifest_path"])
    assert manifest_path == archive_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["swept_count"] == result["swept_count"] >= 6
    moved_rels = {item["relative"] for item in result["moved"]}
    assert {"tmp_scratch.txt", "probe_thing.py", "debug_log.md", "old.bak", "tmp_dir"} <= moved_rels
    assert "src/debug_nested.txt" in moved_rels
    # Tracked notes.md and protected .swarm/notes.md were skipped.
    assert (project / "notes.md").exists()
    assert (project / ".swarm" / "notes.md").exists()
    assert "notes.md" in result["skipped_tracked"]
    # Normal files untouched.
    assert (project / "src" / "main.py").exists()
    assert (project / "README.md").exists()
    assert (project / ".swarm" / "PINNED.md").exists()
    assert (project / "tmp_scratch.txt").exists() is False
    assert (project / "tmp_dir").exists() is False
    assert (archive_dir / "tmp_scratch.txt").read_text(encoding="utf-8") == "scratch\n"
    assert (archive_dir / "tmp_dir" / "inside.txt").read_text(encoding="utf-8") == "inside\n"

    restored = janitor.restore_sweep(manifest_path)
    assert restored["ok"] is True
    assert restored["restored_count"] == result["swept_count"]
    assert (project / "tmp_scratch.txt").read_text(encoding="utf-8") == "scratch\n"
    assert (project / "tmp_dir" / "inside.txt").read_text(encoding="utf-8") == "inside\n"
    assert (project / "src" / "debug_nested.txt").exists()


# ── health doctor ───────────────────────────────────────────────────────────
def test_hygiene_doctor_grade_backup_fix_and_restore(env):
    home: Path = env["home"]
    project: Path = env["project"]
    (project / ".git").mkdir(exist_ok=True)
    memory = home / "MEMORY.md"
    memory.write_text("# Host memory\ndo not touch\n", encoding="utf-8")
    agents = project / "AGENTS.md"
    agents.write_text("# Agents\nkeep\n", encoding="utf-8")
    (home / "swarm" / "taste.md").write_text("# taste\nshort\n", encoding="utf-8")
    (project / ".swarm" / "PINNED.md").write_text(
        "# PINNED\n- rule 0 keep this short\n",
        encoding="utf-8",
    )
    (project / "src").mkdir()
    (project / "src" / "main.py").write_text("print('ok')\n", encoding="utf-8")

    clean = doctor.scan_hygiene(project, hermes_home=home)
    assert clean["grade"] == "A" and clean["score"] == 100, clean["findings"]
    assert clean["findings"] == []

    # Dirty the project: typo filename, litter, dead ref, soft-target overflow.
    typo = project / "baord.md"
    typo.write_text("typo content\n", encoding="utf-8")
    (project / "tmp_scratch.txt").write_text("scratch\n", encoding="utf-8")
    pinned = project / ".swarm" / "PINNED.md"
    pinned.write_text(
        "# PINNED\nUse src/gone.py for auth.\n"
        + "\n".join(f"- rule {i} keep this short" for i in range(60))
        + "\n",
        encoding="utf-8",
    )
    dirty = doctor.scan_hygiene(project, hermes_home=home)
    codes = set(dirty["counts"])
    assert {"typo_filename", "scratch_litter", "dead_ref", "soft_target_exceeded"} <= codes
    assert dirty["score"] < 90 and dirty["grade"] != "A"

    # Dry run: grade only, no backup directory written.
    dry = doctor.run_hygiene(project, hermes_home=home, apply=False)
    assert dry["applied"] is False and dry["grade"] == dirty["grade"]
    assert not (home / ".hermes-swarm-backups").exists()
    assert "Hygiene:" in doctor.format_report(dry)

    fixed = doctor.run_hygiene(project, hermes_home=home, apply=True, scope_id="hyg")
    assert fixed["applied"] is True
    backup_dir = Path(fixed["backup_dir"])
    assert backup_dir.parent == home / ".hermes-swarm-backups"
    assert re.fullmatch(r"hygiene-\d{8}T\d{6}Z", backup_dir.name)
    assert (backup_dir / "manifest.json").is_file()
    manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    originals = {entry["original_path"] for entry in manifest["entries"]}
    assert str(typo) in originals
    assert str(pinned) in originals
    assert (backup_dir / "project" / "baord.md").read_text(encoding="utf-8") == "typo content\n"

    # Fixes applied: typo renamed, litter swept, dead ref quarantined, memory compacted.
    assert not typo.exists()
    assert (project / "board.md").read_text(encoding="utf-8") == "typo content\n"
    assert not (project / "tmp_scratch.txt").exists()
    pinned_text = pinned.read_text(encoding="utf-8")
    assert "src/gone.py" not in pinned_text
    assert len(pinned_text.splitlines()) <= 50
    assert fixed["backup_dir"]
    assert fixed["score"] > dirty["score"]
    assert fixed["grade"] in {"A", "B"}
    # Host MEMORY.md and root AGENTS.md are untouched.
    assert memory.read_text(encoding="utf-8") == "# Host memory\ndo not touch\n"
    assert agents.read_text(encoding="utf-8") == "# Agents\nkeep\n"

    # Reversible: restore the backup -> original typo/docs return, canonical gone.
    restored = doctor.restore_backup(backup_dir)
    assert restored["ok"] is True and restored["restored_count"] >= 2
    assert typo.read_text(encoding="utf-8") == "typo content\n"
    assert not (project / "board.md").exists()
    assert "src/gone.py" in pinned.read_text(encoding="utf-8")
    assert len(pinned.read_text(encoding="utf-8").splitlines()) > 50
    assert memory.read_text(encoding="utf-8") == "# Host memory\ndo not touch\n"


def test_hygiene_modules_fail_safe_on_missing_inputs(env):
    assert canon.canonicalize_text("", None) == ""
    assert canon.canonicalize_token(None) == ""
    assert horizon.classify_directive("")["should_persist"] is False
    assert horizon.classify_directive(None)["horizon"] == horizon.EPHEMERAL_TURN
    assert compactor.compact_text("", target=5)["changed"] is False
    assert compactor.overwrite_slot_in_file(env["tmp"] / "x.md", "", "")["ok"] is False
    assert fsck.fsck_references([], project_root=env["tmp"])["dead_count"] == 0
    assert fsck.apply_decay([], now="not-a-timestamp")["kept_count"] == 0
    missing = janitor.sweep_scratch(env["tmp"] / "does-not-exist", data_dir=env["data"])
    assert missing["ok"] is False and missing["swept_count"] == 0
    report = doctor.run_hygiene(None, hermes_home=env["home"])
    assert report["ok"] is True and report["grade"] in {"A", "B", "C", "D", "F"}
