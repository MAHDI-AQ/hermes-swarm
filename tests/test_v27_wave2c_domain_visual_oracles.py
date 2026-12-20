"""v27 Wave 2.5 — executable DomainPack knowledge oracles + first-class visual QA.

Covers ``docs/consultation/v27.md`` §2.5 (``PROJ-06``, ``VER-10``, ``VER-05``,
``SILENT-03``):

* every non-software DomainPack declares machine-readable ``verification_oracles``
  (``executable``) that ``_oracles/builtins.py`` actually executes at submit time:
  citation count, reference format & local resolution, markdown table shape and
  numeric total consistency, required contract sections;
* the pack reaches the oracle through the scope row (``oracle_manifest_json``),
  written by ``hive_scope`` from the pack's own ``oracle_manifest``, and a step
  that touched only documents runs those oracles through ``run_step_evidence``
  (the exact path ``hive_submit(done)`` uses);
* ``require_visual_qa`` has a real reader (``_policies.config``) and a built-in
  headless-Chromium helper (``_oracles/visual.py``) that renders a local HTML page
  or dev-server URL, fails on uncaught console/page errors, captures before/after
  screenshots, and populates ``base_url`` / ``prev_url`` attachment metadata —
  skipping gracefully on a host with neither Chromium nor Playwright.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from _kit import load

init = load("__init__")
bus = load("bus")
tools = load("tools")
loop_driver = load("loop_driver")
watchdog = load("watchdog")
builtins = load("_oracles.builtins")
visual = load("_oracles.visual")
domain_packs = load("domain_packs")
policies_config = load("_policies.config")

REPORT = """# Cohort review

## Summary

Earlier cohorts report the same effect (Smith, 2020) and a second trial confirms it
[1]. A third study publishes a DOI: doi:10.1234/abcd.5678, and the raw extract is
linked [here](https://example.org/data).

## Method

Screened per the registered protocol.

## Findings

| Metric | 2023 | 2024 | Total |
| --- | --- | --- | --- |
| Revenue | 10 | 15 | 25 |
| Cost | 4 | 6 | 10 |

## Limitations

Small sample.

## References

- [1] Smith, J. (2020). A study of things. doi:10.1000/xyz123
- [2] Doe, A. (2021). Another study. https://example.org/paper
"""


def _write(root: Path, name: str, text: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _run(root: Path, files: list[str], manifest: dict | None = None, **kwargs) -> dict:
    plan = builtins.build_plan(files, str(root))
    return builtins.run_plan(plan, root=str(root), manifest=manifest or {}, **kwargs)


def _checks(result: dict, *, kind: str | None = None) -> dict[str, dict]:
    return {
        check["check"]: check
        for check in result["checks"]
        if kind is None or check.get("kind") == kind
    }


# ---------------------------------------------------------------------------
# 1. DomainPack manifests declare executable oracles (PROJ-06)
# ---------------------------------------------------------------------------
def test_every_non_software_pack_declares_executable_oracles():
    packs = {pack["id"]: pack for pack in domain_packs.list_domain_packs()}
    assert "science.lit" in packs and "quant.ml" in packs and "creative.studio" in packs
    for pack_id, pack in packs.items():
        # The pack names itself in the manifest the scope row persists.
        assert pack["oracle_manifest"]["domain_pack"] == pack_id
        specs = [spec["id"] for spec in domain_packs.oracle_specs(pack)]
        if pack_id == "software":
            assert specs == [], "the software pack keeps its existing code checks only"
            continue
        assert specs, f"{pack_id} declares no executable oracle"
        assert set(specs) <= domain_packs.ORACLE_CHECK_IDS, (pack_id, specs)

    research = [spec["id"] for spec in domain_packs.oracle_specs(packs["science.lit"])]
    assert {"citations", "references", "sections"} <= set(research)
    writing = [spec["id"] for spec in domain_packs.oracle_specs(packs["creative.studio"])]
    assert "sections" in writing
    data = [spec["id"] for spec in domain_packs.oracle_specs(packs["quant.ml"])]
    assert "tables" in data


def test_oracle_specs_are_normalized_and_unknown_ids_are_dropped():
    specs = domain_packs.oracle_specs(
        override=["citations", {"id": "nonsense"}, {"id": "citations", "min_citations": 2}]
    )
    assert specs == [{"id": "citations"}], specs
    assert domain_packs.oracle_specs({"verification_oracles": {"executable": [{"id": "TABLES"}]}}) == [{"id": "tables"}]


def test_pack_resolution_reads_the_scope_manifest_and_honours_an_override():
    pack_id, specs = builtins.resolve_pack_specs({"domain_pack": "science.lit"}, {})
    assert pack_id == "science.lit"
    assert {"citations", "references", "sections"} <= {spec["id"] for spec in specs}

    # Nested form (a DomainPack's own oracle_manifest document) resolves too.
    nested = builtins.resolve_pack_specs({"oracle_manifest": {"domain_pack": "quant.ml"}}, {})
    assert nested[0] == "quant.ml" and [s["id"] for s in nested[1]] == ["tables", "sections"]

    override_id, override_specs = builtins.resolve_pack_specs(
        {"domain_pack": "science.lit", "oracle_specs": [{"id": "sections", "headings": ["Only"]}]}, {}
    )
    assert override_id == "science.lit"
    assert override_specs == [{"id": "sections", "headings": ["Only"]}]
    assert builtins.resolve_pack_specs({}, {}) == ("", [])


# ---------------------------------------------------------------------------
# 2. knowledge oracles actually run
# ---------------------------------------------------------------------------
def test_research_report_passes_every_declared_oracle(tmp_path):
    _write(tmp_path, "report.md", REPORT)
    result = _run(tmp_path, ["report.md"], {"domain_pack": "science.lit"})
    assert result["ok"] is True, result["failures"]
    names = set(_checks(result, kind="pack"))
    assert {"citation_count", "reference_format", "reference_resolution", "required_sections"} <= names
    # Tables are the data-pack oracle; the research pack must not impose them.
    assert "table_shape" not in names
    assert all(check["ok"] for check in result["checks"] if check["kind"] == "pack")
    assert result["pack_checks"] == ["citations", "references", "sections"]
    assert result["domain_pack"] == "science.lit"


def test_research_report_without_citations_fails_the_typed_check(tmp_path):
    text = REPORT.replace("(Smith, 2020)", "").replace("[1]", "").replace(
        "doi:10.1234/abcd.5678", ""
    ).replace("[here](https://example.org/data)", "here")
    _write(tmp_path, "report.md", text)
    result = _run(tmp_path, ["report.md"], {"domain_pack": "science.lit"})
    citations = _checks(result, kind="pack")["citation_count"]
    assert citations["ok"] is False
    assert citations["minimum"] == 3
    assert result["ok"] is False
    assert any("citation_count" in failure for failure in result["failures"]), result["failures"]


def test_reference_format_and_local_resolution(tmp_path):
    manifest = {"oracle_specs": [{"id": "references", "require_section": True}]}

    _write(tmp_path, "no_target.md", "# R\n\n## References\n\n- [1] see the appendix\n")
    bad = _run(tmp_path, ["no_target.md"], manifest)
    assert _checks(bad, kind="pack")["reference_format"]["ok"] is False
    assert "name no URL" in _checks(bad, kind="pack")["reference_format"]["detail"]

    _write(tmp_path, "missing_local.md", "# R\n\n## References\n\n- [1] Local note (docs/missing.md)\n")
    missing = _run(tmp_path, ["missing_local.md"], manifest)
    resolution = _checks(missing, kind="pack")["reference_resolution"]
    assert resolution["ok"] is False and "missing local reference" in resolution["detail"]

    _write(tmp_path, "docs/notes.md", "# Notes\n")
    _write(tmp_path, "present_local.md", "# R\n\n## References\n\n- [1] Local note (docs/notes.md)\n")
    present = _run(tmp_path, ["present_local.md"], manifest)
    assert _checks(present, kind="pack")["reference_resolution"]["ok"] is True
    assert present["ok"] is True, present["failures"]


def test_markdown_table_shape_and_numeric_totals(tmp_path):
    manifest = {"oracle_specs": [{"id": "tables"}]}

    _write(
        tmp_path,
        "ragged.md",
        "# T\n\n| A | B |\n| --- | --- |\n| 1 | 2 | 3 |\n",
    )
    ragged = _run(tmp_path, ["ragged.md"], manifest)
    shape = _checks(ragged, kind="pack")["table_shape"]
    assert shape["ok"] is False and "do not have" in shape["detail"]

    _write(
        tmp_path,
        "wrong_total.md",
        "# T\n\n| Item | Amount | Total |\n| --- | --- | --- |\n| a | 10 | 99 |\n| b | 5 | 99 |\n| Total | 15 | 99 |\n",
    )
    wrong = _run(tmp_path, ["wrong_total.md"], manifest)
    numeric = _checks(wrong, kind="pack")["table_numeric_consistency"]
    assert numeric["ok"] is False and "totals" in numeric["detail"]

    _write(
        tmp_path,
        "good.md",
        "# T\n\n| Item | Amount |\n| --- | --- |\n| a | 10 |\n| b | 5 |\n| Total | 15 |\n",
    )
    good = _run(tmp_path, ["good.md"], manifest)
    assert _checks(good, kind="pack")["table_shape"]["ok"] is True
    assert _checks(good, kind="pack")["table_numeric_consistency"]["ok"] is True


def test_required_sections_come_from_the_pack(tmp_path):
    _write(tmp_path, "brief.md", "# Brief\n\n## Summary\n\nGood.\n\n## Recommendation\n\nDo it.\n")
    result = _run(tmp_path, ["brief.md"], {"domain_pack": "strategy.product"})
    sections = _checks(result, kind="pack")["required_sections"]
    assert sections["ok"] is False
    assert "Risks" in sections["detail"]
    assert result["ok"] is False


def test_software_pack_keeps_document_checks_but_adds_no_domain_oracle(tmp_path):
    _write(tmp_path, "notes.md", "# Notes\n\nBody.\n")
    result = _run(tmp_path, ["notes.md"], {"domain_pack": "software"})
    assert result["pack_checks"] == []
    assert "citation_count" not in _checks(result)
    assert _checks(result)["non_empty"]["ok"] is True
    assert result["ok"] is True


def test_a_crashed_oracle_is_advisory_not_a_failed_submit(tmp_path, monkeypatch):
    _write(tmp_path, "report.md", REPORT)

    def _boom(*_a, **_kw):
        raise RuntimeError("oracle exploded")

    monkeypatch.setattr(builtins, "_run_citations", _boom)
    result = _run(tmp_path, ["report.md"], {"domain_pack": "science.lit"})
    advisory = _checks(result)["citations_advisory"]
    assert advisory["ok"] is True and "oracle exploded" in advisory["detail"]
    assert result["degraded"] is True


# ---------------------------------------------------------------------------
# 3. the config key has a real reader (SILENT-03)
# ---------------------------------------------------------------------------
def test_require_visual_qa_reads_config_and_falls_back_to_the_default(monkeypatch):
    assert policies_config.CONFIG_DEFAULTS["require_visual_qa"] is True
    assert policies_config.require_visual_qa() is True

    monkeypatch.setattr(policies_config, "runtime_config_doc", lambda: {"require_visual_qa": "false"})
    assert policies_config.require_visual_qa() is False

    monkeypatch.setattr(policies_config, "runtime_config_doc", lambda: {"require_visual_qa": "maybe"})
    assert policies_config.require_visual_qa() is True

    monkeypatch.setattr(policies_config, "runtime_config_doc", lambda: {})
    assert policies_config.require_visual_qa(default=False) is False
    assert builtins.visual_qa_gate(None, False) is False
    assert builtins.visual_qa_gate({"require_visual_qa": "false"}, None) is False
    assert builtins.visual_qa_gate({"require_visual_qa": True}, None) is True


def test_visual_gate_reads_the_live_runtime_config(monkeypatch):
    """The parsed ``require_visual_qa`` key, not a hardcoded default, decides the gate."""
    state = load("_hooks.state")
    monkeypatch.setitem(state._RUNTIME_CONFIG, "require_visual_qa", False)
    assert policies_config.runtime_config_doc().get("require_visual_qa") is False
    assert policies_config.require_visual_qa() is False
    assert builtins.visual_qa_gate({}) is False
    monkeypatch.setitem(state._RUNTIME_CONFIG, "require_visual_qa", True)
    assert builtins.visual_qa_gate({}) is True


# ---------------------------------------------------------------------------
# 4. visual QA helper (VER-10 / VER-05)
# ---------------------------------------------------------------------------
def _no_browser(monkeypatch) -> None:
    monkeypatch.setattr(visual, "_playwright_ready", lambda: False)
    monkeypatch.setattr(visual, "_BINARY_PATHS", ())
    if hasattr(visual, "_ms_playwright_bins"):
        monkeypatch.setattr(visual, "_ms_playwright_bins", lambda _env=None: [])
    monkeypatch.setattr(visual.shutil, "which", lambda *_a, **_kw: None)


def test_visual_helper_skips_gracefully_without_a_browser(tmp_path, monkeypatch):
    page = _write(tmp_path, "page.html", "<!doctype html><html><body><h1>hi</h1></body></html>")
    _no_browser(monkeypatch)
    result = visual.run_visual_qa(page, out_dir=str(tmp_path / "shots"))
    assert result["ok"] is True
    assert result["skipped"] is True and result["degraded"] is True
    assert "no headless Chromium" in result["reason"]
    for key in ("base_url", "prev_url", "after_url", "screenshots", "attachment"):
        assert key in result
    assert visual.attachment_meta(result) == {}, "nothing to attach when nothing was rendered"

    # The same gate keeps a web step submittable on a browser-less host.
    _write(tmp_path, "page.html", "<!doctype html><html><body><h1>hi</h1></body></html>")
    result = _run(tmp_path, ["page.html"], {"require_visual_qa": True})
    assert result["ok"] is True
    assert _checks(result)["visual_qa"]["ok"] is True
    assert _checks(result)["visual_qa"]["detail"].startswith("skipped")
    assert result["degraded"] is True


def test_visual_target_resolution_prefers_html_then_a_dev_server():
    assert visual.resolve_target(paths=["nope.txt"])["skipped"] is True
    target = visual.resolve_target(url="http://127.0.0.1:9/")
    assert target["skipped"] is True and "not accepting connections" in target["reason"]
    assert visual.resolve_target(paths=[])["reason"].startswith("no HTML file")


def test_require_visual_qa_off_means_no_visual_check(tmp_path, monkeypatch):
    _no_browser(monkeypatch)
    _write(tmp_path, "page.html", "<!doctype html><html><body><h1>hi</h1></body></html>")
    result = _run(tmp_path, ["page.html"], {"require_visual_qa": False})
    assert "visual_qa" not in _checks(result)
    assert result["visual"]["reason"] == "require_visual_qa=false"
    assert result["ok"] is True


def test_visual_helper_renders_and_compares_when_a_browser_exists(tmp_path):
    detected = visual.detect()
    if not detected.get("available"):
        pytest.skip("no headless Chromium/Playwright on this host")
    repo = tmp_path / "repo"
    repo.mkdir()
    page = _write(repo, "page.html", "<!doctype html><html><body><h1>before</h1></body></html>")
    subprocess.run(["git", "init", "-q"], cwd=str(repo), capture_output=True, timeout=30)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "add", "."],
                   cwd=str(repo), capture_output=True, timeout=30)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init"],
                   cwd=str(repo), capture_output=True, timeout=30)
    page.write_text("<!doctype html><html><body><h1>after</h1></body></html>", encoding="utf-8")

    result = visual.run_visual_qa(page, root=str(repo), out_dir=str(tmp_path / "shots"), timeout_s=60)
    if result.get("fatal") and not result.get("errors"):
        pytest.skip(f"headless browser could not start here: {result['fatal']}")
    assert result["skipped"] is False
    assert result["ok"] is True, result.get("errors")
    after = Path(result["screenshots"]["after"])
    assert after.is_file() and after.stat().st_size > 0
    assert result["screenshots"]["before"], "the committed baseline should render a before screenshot"
    assert result["base_url"] == result["prev_url"] and result["base_url"].startswith("file:")
    attachment = visual.attachment_meta(result)
    assert attachment["path"] == str(after)
    assert attachment["base_url"] and attachment["prev_url"] == attachment["base_url"]
    assert attachment["after_url"].startswith("file:")


def test_visual_helper_fails_on_an_uncaught_page_error(tmp_path):
    if not visual.detect().get("available"):
        pytest.skip("no headless Chromium/Playwright on this host")
    page = _write(
        tmp_path,
        "boom.html",
        "<!doctype html><html><body><script>throw new Error('boom-page');</script></body></html>",
    )
    result = visual.run_visual_qa(page, out_dir=str(tmp_path / "shots"), timeout_s=60)
    if result.get("fatal") and not result.get("errors"):
        pytest.skip(f"headless browser could not start here: {result['fatal']}")
    assert result["skipped"] is False
    assert result["ok"] is False
    assert any("Uncaught" in error or "boom-page" in error for error in result["errors"]), result


def test_visual_helper_reports_a_missing_asset_as_a_warning_not_a_failure(tmp_path):
    if not visual.detect().get("available"):
        pytest.skip("no headless Chromium/Playwright on this host")
    page = _write(
        tmp_path,
        "asset.html",
        '<!doctype html><html><body><img src="missing.png" alt="x"><h1>ok</h1></body></html>',
    )
    result = visual.run_visual_qa(page, out_dir=str(tmp_path / "shots"), timeout_s=60)
    if result.get("fatal") and not result.get("errors"):
        pytest.skip(f"headless browser could not start here: {result['fatal']}")
    # A missing local asset is the HTML oracle's job; the visual gate stays about
    # uncaught console/page errors so a network-less dev server is not blocked.
    assert result["ok"] is True, result.get("errors")
    assert result["errors"] == []


def test_visual_qa_gate_blocks_a_broken_web_step_when_required(tmp_path, monkeypatch):
    if not visual.detect().get("available"):
        pytest.skip("no headless Chromium/Playwright on this host")
    monkeypatch.setenv("HERMES_SWARM_VISUAL_DIR", str(tmp_path / "shots"))
    _write(
        tmp_path,
        "page.html",
        "<!doctype html><html><body><script>throw new Error('boom-page');</script></body></html>",
    )
    result = _run(tmp_path, ["page.html"], {"require_visual_qa": True})
    if result["visual"].get("reason") and result["visual"]["skipped"]:
        pytest.skip(f"headless browser could not start here: {result['visual'].get('reason')}")
    assert result["ok"] is False
    assert _checks(result)["visual_qa"]["ok"] is False
    assert result["visual"]["required"] is True


# ---------------------------------------------------------------------------
# 5. the hive_submit path executes the pack oracles (wiring, not just units)
# ---------------------------------------------------------------------------
class _Ctx:
    """Minimal PluginContext stand-in: registers handlers, fakes spawns/wakes."""

    def __init__(self, cwd: Path | None = None) -> None:
        self._cwd = str(cwd or "")
        self.config: dict[str, str] = {"claims_enforce": "refuse"}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self._seq = 0

    def session_cwd(self) -> str:
        return self._cwd

    def get_config(self, key, default=None):
        return self.config.get(key, default)

    def register_tool(self, *, name, toolset="", schema=None, handler=None, **_kw):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def register_delegation_provider(self, provider):
        return None

    def on_unload(self, fn):
        return None

    def inject_message(self, content, *, session_key="", **_kw):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self._seq += 1
        return json.dumps({"ok": True, "subagent_id": f"sa-w2c-{self._seq}"})


def _make_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "README.md").write_text("# demo\n", encoding="utf-8")
    (path / "src").mkdir(exist_ok=True)
    (path / "src" / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    for args in (["init", "-q"],
                 ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "add", "."],
                 ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init"]):
        subprocess.run(["git", *args], cwd=str(path), capture_output=True, timeout=30)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    for var in ("HERMES_SWARM_DB", "HERMES_SWARM_DB_PATH", "HERMES_SWARM_BUS_DB"):
        monkeypatch.delenv(var, raising=False)
    ws = tmp_path / "workspace"
    _make_repo(ws)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)

    loop_driver.reset_runtime_for_start()
    watchdog.reset_state_for_tests()
    ctx = _Ctx(cwd=ws)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    init._PLUGIN_CTX = ctx  # noqa: SLF001 - mirrors the host lifecycle
    for sess in ("pri_w2c", "w_w2c"):
        init.mark_swarm_opt_in(sess)
    conn = bus.connect(db)
    try:
        yield {"db": db, "conn": conn, "ctx": ctx, "ws": ws}
    finally:
        watchdog.stop(timeout_s=1.0)
        watchdog.reset_state_for_tests()
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        tools.set_ctx(None)
        watchdog.set_plugin_ctx(None)
        init._PLUGIN_CTX = None  # noqa: SLF001
        bus.close_pooled(db)


def _lane(conn, scope_id: str, session: str, *, name: str = "lane") -> int:
    bus.roster_upsert(conn, scope_id, session, role_name=name, role_profile="researcher", parent_session=session)
    step_id = bus.step_create(conn, scope_id, name=name, role_profile="researcher", lane_key=name)
    bus.step_claim_cas(conn, scope_id, session, role_name=name, lane_key=name, step_id=step_id)
    return step_id


def test_hive_scope_persists_the_pack_oracle_manifest(env):
    conn, ws = env["conn"], env["ws"]
    sid = "sw-w2c-scope"
    payload = json.loads(tools.hive_scope(
        {"action": "open", "goal": "synthesize the evidence", "scope_id": sid,
         "cwd": str(ws), "domain_pack": "science.lit"},
        session_id="pri_w2c",
    ))
    assert payload.get("ok") is True, payload
    row = conn.execute("SELECT domain_pack, oracle_manifest_json FROM scopes WHERE scope_id=?", (sid,)).fetchone()
    assert row["domain_pack"] == "science.lit"
    doc = json.loads(row["oracle_manifest_json"])
    assert doc["domain_pack"] == "science.lit", doc
    assert "toolchain" in doc, "the preflight still merges under its own key"


def test_run_step_evidence_executes_the_pack_oracles(env):
    conn, ws = env["conn"], env["ws"]
    sid = "sw-w2c-evidence"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="pri_w2c", tier="B",
                   vision_anchor=sid, loop_spec={"project_root": str(ws), "cwd": str(ws)})
    conn.execute("UPDATE scopes SET domain_pack=?, oracle_manifest_json=? WHERE scope_id=?",
                 ("science.lit", json.dumps({"domain_pack": "science.lit"}), sid))
    conn.commit()
    step_id = _lane(conn, sid, "w_w2c")
    _write(ws, "report.md", REPORT)

    step = bus.step_get(conn, sid, step_id)
    result = bus.run_step_evidence(
        conn, sid, step, cwd=str(ws), producer_session="w_w2c",
        files_changed=["report.md"],
    )
    assert result.get("ok") is True, result
    assert result.get("oracle_type") == "builtin"
    names = {check["check"] for check in result.get("checks") or []}
    assert {"citation_count", "reference_format", "required_sections"} <= names, names

    row = conn.execute(
        "SELECT meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND type='evidence'"
        " ORDER BY id DESC LIMIT 1", (sid, step_id),
    ).fetchone()
    meta = json.loads(row["meta_json"])
    assert meta["returncode"] == 0 and meta["auto_run"] is True
    assert any(check["check"] == "citation_count" for check in meta["checks"])


def test_run_step_evidence_fails_a_citation_free_research_report(env):
    conn, ws = env["conn"], env["ws"]
    sid = "sw-w2c-evidence-fail"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="pri_w2c", tier="B",
                   vision_anchor=sid, loop_spec={"project_root": str(ws), "cwd": str(ws)})
    conn.execute("UPDATE scopes SET domain_pack=?, oracle_manifest_json=? WHERE scope_id=?",
                 ("science.lit", json.dumps({"domain_pack": "science.lit"}), sid))
    conn.commit()
    step_id = _lane(conn, sid, "w_w2c")
    _write(ws, "report.md", "# Report\n\n## Summary\n\nNo sources at all.\n")

    step = bus.step_get(conn, sid, step_id)
    result = bus.run_step_evidence(
        conn, sid, step, cwd=str(ws), producer_session="w_w2c", files_changed=["report.md"],
    )
    assert result.get("ok") is False
    assert result.get("error_code") == "verification_failed"
    assert any("citation_count" in str(failure) for failure in result.get("failures") or []), result
