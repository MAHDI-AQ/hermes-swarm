"""Wave 2B — single-pass Visual QA, screenshot artifact persistence, and oracle precision.

Hermetic tests (tmp dirs, zero network, zero LLM calls, zero personal paths):
1. Single-pass Visual QA: ``builtins.run_plan`` skips ``_console_pass`` when ``visual.py`` runs.
2. Screenshot persistence: ``_oracles.glue`` writes real ``screenshot`` / ``visual_diff``
   artifact rows (with SHA-256, mime_type, byte_size, Lightbox URLs) and enforces root confinement.
3. ``visual.py`` scope namespacing, baseline render caching, and fail-safe handling.
4. ``prose_math.py`` strips inline backticks, dates, year ranges, and ratio/unit false positives
   while preserving real defect catches; ``builtins.run_plan`` hard-fails only on analytical packs
   or explicit opt-in (advisory on plain software runs).
5. ``anti_slop.py`` protects inline backticks, trims ``utilize`` / ``in order to`` from default
   rules (preserving them in ``STRICT_EXTRA_RULES``), and avoids mangling untouched technical lines.
6. ``rubric_gen.py`` avoids false domain triggers on game/code tasks, ignores clean no-op strings
   in ``evolve_rubric``, fixes the ``str(None)`` truthy bug in ``evaluate_rubric``, and reuses a
   Turn-0 rubric from ``manifest`` / ``plan`` instead of regenerating post-hoc.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

from _kit import load

bus = load("bus")
builtins = load("_oracles.builtins")
visual = load("_oracles.visual")
glue = load("_oracles.glue")
prose_math = load("_oracles.prose_math")
anti_slop = load("_oracles.anti_slop")
rubric_gen = load("_oracles.rubric_gen")

# Minimal valid 1x1 PNG bytes (synthetic fixture).
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc`\x00\x00\x00"
    b"\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)


# ---------------------------------------------------------------------------
# 1. Single-pass Visual QA in builtins.run_plan
# ---------------------------------------------------------------------------
def test_builtins_run_plan_skips_redundant_console_pass_when_visual_active(tmp_path, monkeypatch):
    page = tmp_path / "index.html"
    page.write_text("<!doctype html><html><head><title>App</title></head><body><h1>Hi</h1></body></html>", encoding="utf-8")

    console_calls: list[str] = []
    visual_calls: list[dict] = []

    def _fake_console(browser, abs_p, *, timeout_s):
        console_calls.append(str(abs_p))
        return True, ""

    def _fake_visual(target=None, **kwargs):
        visual_calls.append({"target": target, **kwargs})
        return {
            "ok": True,
            "skipped": False,
            "degraded": False,
            "backend": "fake-chrome",
            "url": page.as_uri(),
            "after_url": page.as_uri(),
            "screenshots": {"before": "", "after": ""},
            "errors": [],
            "resource_errors": [],
            "attachment": {},
        }

    monkeypatch.setattr(builtins, "_console_pass", _fake_console)
    monkeypatch.setattr(visual, "run_visual_qa", _fake_visual)

    plan = builtins.build_plan(["index.html"], tmp_path)
    res = builtins.run_plan(
        plan,
        root=tmp_path,
        manifest={"require_visual_qa": True},
        browser="fake-chrome",
    )
    assert res["ok"] is True
    assert len(visual_calls) == 1
    assert console_calls == [], "visual.py already runs console checks — _console_pass must not duplicate it"

    # When require_visual_qa=False, _check_html keeps its console fallback intact.
    console_calls.clear()
    visual_calls.clear()
    res_off = builtins.run_plan(
        plan,
        root=tmp_path,
        manifest={"require_visual_qa": False},
        browser="fake-chrome",
    )
    assert res_off["ok"] is True
    assert visual_calls == []
    assert len(console_calls) == 1


# ---------------------------------------------------------------------------
# 2. visual.py scope namespacing, baseline cache & fail-safe
# ---------------------------------------------------------------------------
def test_visual_out_dir_namespaces_scope_and_blocks_traversal(tmp_path):
    base = tmp_path / "visual-root"
    scoped = visual._out_dir(str(base), {}, scope_id="../escape/scope 1")
    assert scoped.resolve().relative_to(base.resolve())
    assert ".." not in scoped.parts
    assert scoped.is_dir()


def test_visual_attachment_meta_sets_type_and_handles_errors(tmp_path, monkeypatch):
    after_shot = tmp_path / "after.png"
    before_shot = tmp_path / "before.png"
    after_shot.write_bytes(_TINY_PNG)
    before_shot.write_bytes(_TINY_PNG)

    meta_single = visual.attachment_meta({"screenshots": {"after": str(after_shot), "before": ""}, "url": "file:///a"})
    assert meta_single["type"] == "screenshot"

    meta_diff = visual.attachment_meta({
        "screenshots": {"after": str(after_shot), "before": str(before_shot)},
        "url": "file:///a",
        "base_url": before_shot.as_uri(),
    })
    assert meta_diff["type"] == "visual_diff"

    # Fail-safe: run_visual_qa never raises even if detect explodes.
    def _boom(*_a, **_kw):
        raise RuntimeError("browser probe exploded")

    monkeypatch.setattr(visual, "detect", _boom)
    safe = visual.run_visual_qa(tmp_path / "missing.html")
    assert safe["ok"] is True and safe["skipped"] is True and safe["degraded"] is True
    assert "browser probe exploded" in safe["reason"]


def test_visual_reuses_cached_baseline_screenshot_on_unchanged_head(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    page = repo / "index.html"
    page.write_text("<!doctype html><html><body><h1>v1</h1></body></html>", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=str(repo), capture_output=True, timeout=30)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "add", "."],
                   cwd=str(repo), capture_output=True, timeout=30)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init"],
                   cwd=str(repo), capture_output=True, timeout=30)
    page.write_text("<!doctype html><html><body><h1>v2</h1></body></html>", encoding="utf-8")

    renders: list[str] = []

    def _fake_render(_target, shot: Path, _backends, *, timeout_s):
        renders.append(shot.name)
        shot.write_bytes(_TINY_PNG)
        return {"ok": True, "errors": [], "resource_errors": [], "fatal": "", "backend": "fake"}

    monkeypatch.setattr(visual, "detect", lambda *_a, **_kw: {
        "available": True, "backend": "fake", "binary": "", "backends": [{"backend": "fake", "binary": ""}], "reason": "",
    })
    monkeypatch.setattr(visual, "_render", _fake_render)

    out_dir = tmp_path / "shots"
    first = visual.run_visual_qa(page, root=str(repo), out_dir=str(out_dir))
    assert first["ok"] is True and first["screenshots"]["before"]
    assert len(renders) == 2  # after + before baseline

    renders.clear()
    second = visual.run_visual_qa(page, root=str(repo), out_dir=str(out_dir))
    assert second["ok"] is True and second["before_cached"] is True
    assert len(renders) == 1  # only after rendered; unchanged baseline reused


# ---------------------------------------------------------------------------
# 3. glue.py screenshot / visual_diff artifact persistence
# ---------------------------------------------------------------------------
def _make_bus_conn(tmp_path: Path) -> tuple[Path, sqlite3.Connection]:
    db = tmp_path / "swarm.db"
    conn = bus.connect(db)
    bus.scope_open(conn, root_swarm_id="sw-vis-1", owner_session="owner-1", tier="B", vision_anchor="vis")
    bus.roster_upsert(conn, "sw-vis-1", "worker-1", role_name="maker", role_profile="maker", parent_session="owner-1")
    step_id = bus.step_create(conn, "sw-vis-1", name="ui", role_profile="maker", lane_key="ui")
    conn.commit()
    return db, conn, step_id


def test_glue_persists_screenshot_and_visual_diff_artifacts(tmp_path, monkeypatch):
    home = tmp_path / "home"
    shots = home / "plugin-data" / "swarm-visual" / "sw-vis-1"
    shots.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    after = shots / "index-after.png"
    before = shots / "index-before.png"
    after.write_bytes(_TINY_PNG)
    before.write_bytes(_TINY_PNG)

    db, conn, step_id = _make_bus_conn(tmp_path)
    try:
        # 1) After-only -> type='screenshot'
        ids_single = glue._persist_visual_artifacts(
            conn, bus, "sw-vis-1", step_id, 1, "worker-1",
            {
                "required": True, "ok": True, "skipped": False, "backend": "chrome-cli",
                "url": "file:///index.html", "after_url": "file:///index.html",
                "screenshots": {"before": "", "after": str(after)},
                "errors": [], "resource_errors": [],
            },
            "sha-1",
        )
        assert len(ids_single) == 1
        row = conn.execute("SELECT type, mime_type, byte_size, sha256, uri, meta_json FROM artifacts WHERE id=?",
                           (ids_single[0],)).fetchone()
        assert row["type"] == "screenshot"
        assert row["mime_type"] == "image/png"
        assert row["byte_size"] == len(_TINY_PNG)
        assert len(row["sha256"]) == 64
        assert row["uri"].startswith("file:")

        # 2) Before + after -> type='visual_diff'
        ids_diff = glue._persist_visual_artifacts(
            conn, bus, "sw-vis-1", step_id, 1, "worker-1",
            {
                "required": True, "ok": True, "skipped": False, "backend": "chrome-cli",
                "url": "file:///index.html", "after_url": "file:///index.html",
                "base_url": before.as_uri(), "prev_url": before.as_uri(),
                "screenshots": {"before": str(before), "after": str(after)},
                "errors": [], "resource_errors": [],
            },
            "sha-2",
        )
        assert len(ids_diff) == 1
        row2 = conn.execute("SELECT type, meta_json FROM artifacts WHERE id=?", (ids_diff[0],)).fetchone()
        assert row2["type"] == "visual_diff"
        meta2 = json.loads(row2["meta_json"])
        assert meta2["base_url"] == before.as_uri()
        assert meta2["after_path"] == str(after.resolve())

        # 3) Path outside allowed roots is rejected (no arbitrary host file leakage).
        monkeypatch.setattr(glue, "_allowed_visual_roots", lambda: [shots.resolve()])
        outside = tmp_path / "secret.png"
        outside.write_bytes(_TINY_PNG)
        ids_blocked = glue._persist_visual_artifacts(
            conn, bus, "sw-vis-1", step_id, 1, "worker-1",
            {"skipped": False, "screenshots": {"after": str(outside)}},
            "sha-3",
        )
        assert ids_blocked == []

        # 4) Evidence record stores visual summary and artifact IDs.
        ev = glue._record(
            conn, bus, "sw-vis-1", step_id, 1, "worker-1",
            {
                "command": "oracle:builtin", "returncode": 0, "oracle_type": "builtin",
                "visual": {"required": True, "ok": True, "skipped": False, "backend": "chrome-cli",
                           "screenshots": {"after": str(after)}, "base_url": before.as_uri()},
            },
            "sha-2",
            visual_artifact_ids=ids_diff,
        )
        ev_row = conn.execute("SELECT meta_json FROM artifacts WHERE id=?", (ev["id"],)).fetchone()
        ev_meta = json.loads(ev_row["meta_json"])
        assert ev_meta["visual_artifact_ids"] == ids_diff
        assert ev_meta["visual"]["backend"] == "chrome-cli"
    finally:
        bus.close_pooled(db)


# ---------------------------------------------------------------------------
# 4. prose_math.py false positives & advisory vs hard-fail gating
# ---------------------------------------------------------------------------
def test_prose_math_ignores_inline_code_dates_ranges_and_ratios():
    clean_tech = (
        "Use `calc(100% - 20% = 50%)` and `a + b = 99` for layout math.\n"
        "Set `width: 60%` and `height: 80%` on the split container.\n"
        "Released on 2026-04-12 = 1 and reviewed on 04/12/2026.\n"
        "The cycle 2024-2025 is 12% higher than baseline.\n"
        "Viewport 1920x1080 is 16:9 and sprite 16x16 equals 2x scale.\n"
    )
    res = prose_math.check_prose(clean_tech)
    assert res["ok"] is True, res["findings"]


def test_prose_math_still_catches_real_arithmetic_and_percentage_errors():
    assert prose_math.check_prose("Total items: 12 + 30 = 45.")["ok"] is False
    assert prose_math.check_prose("Twelve items: 12 plus 30 equals 45.")["ok"] is False
    assert prose_math.check_prose("Housing is 60% of spend and food is 48%, totaling 108% of the budget.")["ok"] is False
    assert prose_math.check_prose("Housing: 60%\nFood: 48%\nTotal: 108%\n")["ok"] is False


def test_builtins_prose_math_advisory_on_software_and_hard_fail_on_analytical(tmp_path):
    readme = tmp_path / "README.md"
    readme.write_text("# App\n\nScore is 12 + 30 = 45.\n", encoding="utf-8")

    plan_sw = builtins.build_plan(["README.md"], tmp_path, posture="executable_oracle")
    res_sw = builtins.run_plan(plan_sw, root=tmp_path, manifest={"domain_pack": "software"})
    assert res_sw["ok"] is True, "prose_math must be advisory on default software runs"
    pm_check = next(c for c in res_sw["checks"] if c["check"] == "prose_math")
    assert pm_check["detail"].startswith("advisory:")

    res_sci = builtins.run_plan(plan_sw, root=tmp_path, manifest={"domain_pack": "science.lit"})
    assert res_sci["ok"] is False
    assert any(c["check"] == "prose_math" for c in res_sci["failed_checks"])

    res_opt = builtins.run_plan(plan_sw, root=tmp_path, manifest={"prose_math": True})
    assert res_opt["ok"] is False
    assert any(c["check"] == "prose_math" for c in res_opt["failed_checks"])


# ---------------------------------------------------------------------------
# 5. anti_slop.py inline code protection & trimmed default rules
# ---------------------------------------------------------------------------
def test_anti_slop_protects_inline_code_and_trims_common_words():
    rule_ids = {r["id"] for r in anti_slop.default_rules()}
    assert "utilize" not in rule_ids
    assert "in_order_to" not in rule_ids
    strict_ids = {r[0] for r in anti_slop.STRICT_EXTRA_RULES}
    assert {"utilize", "in_order_to"} <= strict_ids

    tech_doc = (
        "We utilize fast buffers in order to hit 60fps.\n"
        "Call `delve into` or `cutting-edge` or `It's important to note that` in tests.\n"
        "- fps: 60\n"
    )
    scanned = anti_slop.scan(tech_doc)
    assert scanned["ok"] is True, scanned["findings"]
    stripped = anti_slop.strip_slop(tech_doc)
    assert stripped["changed"] is False
    assert stripped["cleaned"] == tech_doc
    assert "- fps: 60" in stripped["cleaned"]

    # Real LLM slop outside backticks is still caught and stripped.
    sloppy = "It's important to note that we delve into the renderer."
    assert anti_slop.scan(sloppy)["ok"] is False
    cleaned = anti_slop.strip_slop(sloppy)
    assert cleaned["changed"] is True
    assert "delve into" not in cleaned["cleaned"]


# ---------------------------------------------------------------------------
# 6. rubric_gen.py domain precision, clean evolution & Turn-0 reuse
# ---------------------------------------------------------------------------
def test_rubric_gen_avoids_false_domain_triggers_on_game_and_code_tasks():
    game_task = (
        "Build HTML5 game RICOCHET CORE with total score, wall slide mechanic, "
        "player heading angle, source code, and deep copy state."
    )
    rubric = rubric_gen.generate_rubric(game_task, "dynamic_rubric")
    assert rubric["ok"] is True
    keys = {c["key"] for c in rubric["criteria"]}
    assert "data_formulas" not in keys
    assert "document_structure" not in keys
    assert "slide_density" not in keys
    assert "prose_quality" not in keys
    assert "source_grounding" not in keys

    # Real spreadsheet task still picks data_formulas.
    sheet = rubric_gen.generate_rubric("Build quarterly Excel workbook with live formulas", "dynamic_rubric")
    assert "data_formulas" in {c["key"] for c in sheet["criteria"]}

    # Typo fix in fact_source_check falsifier.
    fsc = rubric_gen.generate_rubric("Fact-check the claim", "fact_source_check")
    assert all("unbaged" not in c["falsifier"] for c in fsc["criteria"])


def test_rubric_gen_clean_evolution_and_evaluate_fix():
    rubric = rubric_gen.generate_rubric("Build API endpoint", "dynamic_rubric")
    evolved = rubric_gen.evolve_rubric(rubric, failures=["ok", "passed", "0 failures", "all checks passed"])
    assert evolved["version"] == 1
    assert len(evolved["criteria"]) == 4

    # evaluate_rubric must NOT mark criteria satisfied when evidence is empty and no item['evidence'] exists.
    evaluated = rubric_gen.evaluate_rubric(rubric, evidence=(), failures=())
    assert all(r["status"] == "unverified" for r in evaluated["results"])


def test_builtins_run_plan_reuses_turn0_rubric_from_manifest(tmp_path):
    doc = tmp_path / "note.md"
    doc.write_text("# Note\n\nAll good.\n", encoding="utf-8")
    turn0 = rubric_gen.generate_rubric("Write release note", "dynamic_rubric")
    plan = builtins.build_plan(["note.md"], tmp_path, posture="dynamic_rubric")
    res = builtins.run_plan(plan, root=tmp_path, manifest={"rubric": turn0})
    assert res["ok"] is True
    assert res["rubric"]["id"] == turn0["id"]
    rubric_chk = next(c for c in res["checks"] if c["check"] == "rubric_criteria")
    assert "reused" in rubric_chk["detail"]
