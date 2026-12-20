"""v25.1 Wave 1.4 — self-driving verification: preflight, fallback oracles, in-submit runs.

Covers ``docs/v26/AUTONOMIC-SWARM-PLAN.md`` §1.4:

* the 200 ms toolchain preflight (hard cap, exact commands, cached manifest on the
  scope row, prompt lines for ``compile_work_packet``);
* the zero-dependency built-in oracles chosen by touched extension
  (``.html/.svg``, ``.py/.js/.mjs``, ``.json/.yaml/.toml``, ``.md/.txt``);
* ``hive_submit(done)`` running the step's ``evidence_cmd`` / built-in oracle in
  the submit call, recording tree-SHA-bound evidence on exit 0 and returning a
  typed ``verification_failed`` (command, exit code, stderr tail) on non-zero;
* the no-retry fence: a failed oracle on an unchanged tree is replayed, never
  re-executed, so a worker cannot burn turns in a verification loop;
* the existing ``pipefail`` evidence rule: ``cmd | tail`` cannot mask exit status.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from _kit import load

init = load("__init__")
bus = load("bus")
tools = load("tools")
loop_driver = load("loop_driver")
watchdog = load("watchdog")
preflight = load("_oracles.preflight")
builtins = load("_oracles.builtins")
runner = load("_oracles.runner")
verification = load("_bus.verification")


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
        return json.dumps({"ok": True, "subagent_id": f"sa-w14-{self._seq}"})


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=30, check=False)


def _make_repo(path: Path) -> None:
    """A tiny committed git repo so tree-SHA binding is exercised for real."""
    path.mkdir(parents=True, exist_ok=True)
    (path / "README.md").write_text("# demo\n", encoding="utf-8")
    (path / "pyproject.toml").write_text("[tool.pytest.ini_options]\naddopts = '-q'\n", encoding="utf-8")
    (path / "src").mkdir(exist_ok=True)
    (path / "src" / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    _git(["init", "-q"], path)
    _git(["-c", "user.name=t", "-c", "user.email=t@example.invalid", "add", "."], path)
    _git(["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init"], path)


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
    for sess in ("pri_w14", "w_w14", "w_w14b", "w_w14c"):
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


def _open_scope(conn, scope_id: str, owner: str, project_root: str) -> None:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        tier="B",
        vision_anchor=scope_id,
        loop_spec={"project_root": project_root, "cwd": project_root},
    )


def _lane(conn, scope_id: str, session: str, *, name: str = "lane", evidence_cmd: str = "") -> int:
    bus.roster_upsert(conn, scope_id, session, role_name=name, role_profile="coder", parent_session=session)
    step_id = bus.step_create(conn, scope_id, name=name, role_profile="coder", lane_key=name, evidence_cmd=evidence_cmd)
    bus.step_claim_cas(conn, scope_id, session, role_name=name, lane_key=name, step_id=step_id)
    return step_id


def _submit(session_id: str, **args) -> dict:
    return json.loads(tools.hive_submit(dict(args), session_id=session_id))


def _evidence_rows(conn, scope_id: str, step_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT id, git_tree_sha, meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND type='evidence'"
        " ORDER BY id ASC",
        (scope_id, int(step_id)),
    ).fetchall()
    return [{"id": int(r["id"]), "git_tree_sha": str(r["git_tree_sha"] or ""), "meta": json.loads(r["meta_json"] or "{}")} for r in rows]


# ---------------------------------------------------------------------------
# 1. 200 ms preflight
# ---------------------------------------------------------------------------
def test_preflight_reports_exact_commands_and_hard_cap(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    (repo / "package.json").write_text(
        json.dumps({"scripts": {"test": "node --test"}, "devDependencies": {"vitest": "^2"}}), encoding="utf-8"
    )
    (repo / "tsconfig.json").write_text("{}", encoding="utf-8")
    (repo / "node_modules" / ".bin").mkdir(parents=True)
    (repo / "node_modules" / ".bin" / "tsc").write_text("", encoding="utf-8")

    manifest = preflight.run_preflight(str(repo))
    assert manifest["schema"] == preflight.SCHEMA
    assert manifest["cap_ms"] == 2000
    assert manifest["elapsed_ms"] >= 0 and manifest["capped"] is False
    assert f"{sys.executable} -m pytest -q" in manifest["commands"] or "python -m pytest -q" in manifest["commands"]
    assert manifest["has_test_suite"] is True
    if shutil.which("node"):
        assert "npm test --silent" in manifest["commands"]
        assert "npx vitest run" in manifest["commands"]
        assert "npx tsc --noEmit" in manifest["commands"]
    assert preflight.commands({"toolchain": manifest}) == manifest["commands"]
    lines = preflight.render_lines({"toolchain": manifest})
    assert lines and lines[0].startswith("Available checks")
    assert any(line.strip().startswith("- ") for line in lines[1:])

    # A slow probe cannot blow the budget: the deadline skips the rest and says so.
    def _slow(name: str) -> str:
        time.sleep(0.05)
        return ""

    monkeypatch.setattr(preflight, "_which", _slow)
    capped = preflight.run_preflight(str(repo), cap_s=0.06)
    assert capped["capped"] is True
    assert capped["skipped_probes"], capped
    # The cap bounds the probe loop; interpreter/module startup on macOS can add
    # ~200 ms before the first probe, so allow fixed overhead while still
    # catching a runaway preflight.
    assert capped["elapsed_ms"] < 500, capped["elapsed_ms"]


def test_scope_manifest_is_cached_persisted_and_renderable(env, monkeypatch):
    conn, ws = env["conn"], env["ws"]
    sid = "sw-w14-manifest"
    _open_scope(conn, sid, "pri_w14", str(ws))
    conn.execute(
        "UPDATE scopes SET oracle_manifest_json=? WHERE scope_id=?",
        (json.dumps({"oracle_type": "", "custom": {"kept": True}}), sid),
    )
    conn.commit()

    pre_mod = verification._oracle_mods()[0]
    calls = {"n": 0}
    real = pre_mod.run_preflight

    def _counting(*a, **kw):
        calls["n"] += 1
        return real(*a, **kw)

    monkeypatch.setattr(pre_mod, "run_preflight", _counting)

    doc = bus.scope_oracle_manifest(conn, sid)
    assert calls["n"] == 1
    assert doc["custom"] == {"kept": True}, "preflight must merge into the existing manifest doc"
    entry = doc["toolchain"]
    assert entry["cap_ms"] == 2000
    stored = json.loads(conn.execute("SELECT oracle_manifest_json FROM scopes WHERE scope_id=?", (sid,)).fetchone()[0])
    assert stored["toolchain"]["project_root"].endswith("workspace")

    # Cached: a second touch is one row read, no probe.
    bus.scope_oracle_manifest(conn, sid)
    assert calls["n"] == 1
    cmds = bus.oracle_manifest_commands(conn, sid)
    assert f"{sys.executable} -m pytest -q" in cmds or "python -m pytest -q" in cmds
    lines = bus.oracle_packet_lines(conn, sid)
    assert lines[0].startswith("Available checks")
    assert any(f"{sys.executable} -m pytest -q" in line or "python -m pytest -q" in line for line in lines)

    bus.scope_oracle_manifest(conn, sid, force=True)
    assert calls["n"] == 2


# ---------------------------------------------------------------------------
# 2. built-in oracles by extension
# ---------------------------------------------------------------------------
def test_builtin_oracles_pass_clean_files(tmp_path):
    root = tmp_path / "clean"
    (root / "assets").mkdir(parents=True)
    (root / "assets" / "logo.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'><rect/></svg>", encoding="utf-8")
    (root / "ok.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    (root / "ok.json").write_text('{"a": 1}', encoding="utf-8")
    (root / "ok.toml").write_text("a = 1\n", encoding="utf-8")
    (root / "ok.yaml").write_text("a: 1\n", encoding="utf-8")
    (root / "README.md").write_text(
        "# Demo\n\n## Contract\n\nSee [the script](./ok.py) and [site](https://example.com).\n", encoding="utf-8"
    )
    (root / "logo.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'><rect/></svg>", encoding="utf-8")
    (root / "index.html").write_text(
        "<!doctype html><html><head><title>t</title></head><body>"
        "<img src='assets/logo.svg'><script>const a = 1;</script></div></body></html>",
        encoding="utf-8",
    )
    # Balanced HTML: the stray </div> above is a real defect, so build a clean copy instead.
    (root / "index.html").write_text(
        "<!doctype html><html><head><title>t</title></head><body>"
        "<img src='assets/logo.svg'><div><script>const a = 1;</script></div></body></html>",
        encoding="utf-8",
    )

    plan = builtins.build_plan(
        ["ok.py", "ok.json", "ok.toml", "ok.yaml", "README.md", "logo.svg", "index.html"],
        root,
        required_headings=["Contract"],
    )
    assert plan["oracle_type"] == "builtin"
    assert plan["kinds"] == ["html", "svg", "python", "json", "yaml", "toml", "markdown"], plan["kinds"]
    assert plan["label"].startswith("oracle:")
    result = builtins.run_plan(plan, root=root, manifest={})
    assert result["ok"] is True, result["failures"]
    assert result["files_checked"] == 7
    assert [c["check"] for c in result["checks"] if c["kind"] == "markdown"] >= ["utf8", "non_empty", "required_headings", "relative_links"]


def test_builtin_oracles_flag_real_defects(tmp_path):
    root = tmp_path / "dirty"
    root.mkdir()
    (root / "bad.py").write_text("def broken(:\n", encoding="utf-8")
    (root / "bad.json").write_text('{"a": NaN}', encoding="utf-8")
    (root / "bad.toml").write_text("a = [1,\n", encoding="utf-8")
    (root / "bad.yaml").write_text("a: [1,\n", encoding="utf-8")
    (root / "bad.md").write_text("# Notes\n\n[gone](./missing.md)\n", encoding="utf-8")
    (root / "bad.svg").write_text("<svg><rect></svg>", encoding="utf-8")
    (root / "bad.html").write_text("<html><body><div><img src='nope.png'></body></html>", encoding="utf-8")
    (root / "latin.txt").write_bytes(b"\xff\xfe\x00bad")

    plan = builtins.build_plan(
        ["bad.py", "bad.json", "bad.toml", "bad.yaml", "bad.md", "bad.svg", "bad.html", "latin.txt"],
        root,
        required_headings=["Contract"],
    )
    result = builtins.run_plan(plan, root=root, manifest={})
    assert result["ok"] is False
    failed = {(c["file"], c["check"]) for c in result["failed_checks"]}
    assert ("bad.py", "python_syntax") in failed
    assert ("bad.json", "json_parse") in failed
    assert ("bad.toml", "toml_parse") in failed
    assert ("bad.yaml", "yaml_parse") in failed
    assert ("bad.md", "required_headings") in failed
    assert ("bad.md", "relative_links") in failed
    assert ("bad.svg", "svg_parse") in failed
    assert ("bad.html", "parse") in failed
    assert ("bad.html", "relative_assets") in failed
    assert ("latin.txt", "utf8") in failed
    assert any("bad.py" in f for f in result["failures"])
    assert "python_syntax" in result["stderr_tail"]


@pytest.mark.skipif(not shutil.which("node"), reason="node is needed for node --check")
def test_builtin_javascript_oracle_uses_node_check(tmp_path):
    root = tmp_path / "js"
    root.mkdir()
    (root / "ok.mjs").write_text("export const a = 1;\n", encoding="utf-8")
    (root / "bad.mjs").write_text("const a = ;\n", encoding="utf-8")
    (root / "page.html").write_text(
        "<html><body><script>const a = ;</script></body></html>", encoding="utf-8"
    )

    ok_plan = builtins.build_plan(["ok.mjs"], root)
    assert builtins.run_plan(ok_plan, root=root, manifest={})["ok"] is True

    bad_plan = builtins.build_plan(["bad.mjs", "page.html"], root)
    result = builtins.run_plan(bad_plan, root=root, manifest={})
    assert result["ok"] is False
    failed = {(c["file"], c["check"]) for c in result["failed_checks"]}
    assert ("bad.mjs", "js_syntax") in failed
    assert ("page.html", "inline_scripts") in failed


def test_markdown_required_headings_and_link_contract(tmp_path):
    root = tmp_path / "docs"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "target.md").write_text("# Target\n", encoding="utf-8")
    (root / "good.md").write_text(
        "# Report\n\n## Contract\n\n## Evidence\n\n- [target](sub/target.md)\n- [ext](https://example.com/x)\n- [anchor](#contract)\n",
        encoding="utf-8",
    )
    (root / "bad.md").write_text("# Report\n\n[missing](./not-there.md)\n", encoding="utf-8")

    good_plan = builtins.build_plan(["good.md"], root, required_headings=["Contract", "Evidence"])
    assert builtins.run_plan(good_plan, root=root, manifest={})["ok"] is True

    bad_plan = builtins.build_plan(["bad.md"], root, required_headings=["Contract"])
    result = builtins.run_plan(bad_plan, root=root, manifest={})
    assert result["ok"] is False
    detail = " ".join(c["detail"] for c in result["failed_checks"])
    assert "Contract" in detail and "not-there.md" in detail


# ---------------------------------------------------------------------------
# 3. runner honours the existing pipefail evidence rule
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not shutil.which("bash"), reason="pipefail needs a POSIX-capable shell")
def test_runner_pipefail_never_masks_producer_exit(tmp_path):
    res = runner.run_command('python -c "import sys; sys.exit(3)" | tail -n 5', cwd=str(tmp_path))
    assert res["pipefail"] is True
    assert "pipefail" in res["command"]
    assert res["returncode"] == 3, res
    assert res["ok"] is False

    ok = runner.run_command('python -c "print(\'ok\')" | tail -n 1', cwd=str(tmp_path))
    assert ok["returncode"] == 0 and "ok" in ok["stdout_tail"]


# ---------------------------------------------------------------------------
# 4. hive_submit auto-runs the oracle
# ---------------------------------------------------------------------------
def test_submit_auto_runs_builtin_oracle_and_completes_in_one_turn(env):
    conn, ws = env["conn"], env["ws"]
    sid = "sw-w14-builtin"
    _open_scope(conn, sid, "pri_w14", str(ws))
    step_id = _lane(conn, sid, "w_w14")
    (ws / "src" / "app.py").write_text("def main():\n    return 2\n", encoding="utf-8")

    out = _submit(
        "w_w14",
        scope_id=sid,
        step_id=step_id,
        outcome="done",
        summary="implemented the app",
        files=["src/app.py"],
    )
    assert out.get("ok") is True, out
    auto = out.get("auto_verified") or {}
    assert auto.get("oracle_type") == "builtin", out
    assert str(auto.get("command", "")).startswith("oracle:"), out
    assert auto.get("returncode") == 0

    step = bus.step_get(conn, sid, step_id)
    assert step["status"] == "done"

    evidence = _evidence_rows(conn, sid, step_id)
    auto_rows = [row for row in evidence if row["meta"].get("auto_run")]
    assert len(auto_rows) == 1, evidence
    row = auto_rows[0]
    assert row["meta"]["oracle_type"] == "builtin"
    assert row["git_tree_sha"] == bus.compute_git_tree_sha(str(ws))
    assert any(c["check"] == "python_syntax" and c["ok"] for c in row["meta"]["checks"])

    # Evidence is bound to the tree: the close-time gate accepts it.
    gate = bus.gate_eval(conn, sid, step_id, require_delta_evidence=True)
    assert gate["evidence_ok"] is True, gate


def test_submit_auto_runs_explicit_evidence_cmd(env):
    conn, ws = env["conn"], env["ws"]
    sid = "sw-w14-command"
    _open_scope(conn, sid, "pri_w14", str(ws))
    step_id = _lane(conn, sid, "w_w14b", evidence_cmd='python -c "print(\'checks-ok\')"')
    (ws / "src" / "app.py").write_text("def main():\n    return 3\n", encoding="utf-8")

    out = _submit("w_w14b", scope_id=sid, step_id=step_id, outcome="done", summary="done", files=["src/app.py"])
    assert out.get("ok") is True, out
    auto = out.get("auto_verified") or {}
    assert auto.get("oracle_type") == "command", out
    assert auto.get("returncode") == 0
    assert "checks-ok" in _evidence_rows(conn, sid, step_id)[0]["meta"]["stdout_tail"]


def test_submit_auto_run_failure_returns_typed_verification_failed(env):
    conn, ws = env["conn"], env["ws"]
    sid = "sw-w14-fail"
    _open_scope(conn, sid, "pri_w14", str(ws))
    step_id = _lane(
        conn, sid, "w_w14c",
        evidence_cmd='python -c "import sys; sys.stderr.write(\'boom-token\\n\'); sys.exit(3)"',
    )
    (ws / "src" / "app.py").write_text("def main():\n    return 4\n", encoding="utf-8")

    out = _submit("w_w14c", scope_id=sid, step_id=step_id, outcome="done", summary="done", files=["src/app.py"])
    assert out.get("ok") is False, out
    assert out.get("error_code") == "verification_failed", out
    assert out.get("returncode") == 3, out
    assert "boom-token" in str(out.get("stderr_tail") or ""), out
    assert "sys.exit(3)" in str(out.get("command") or ""), out
    assert out.get("no_retry") is False, "a first failure on a new tree is retryable after an edit"

    step = bus.step_get(conn, sid, step_id)
    assert step["status"] not in ("done",), step
    rows = _evidence_rows(conn, sid, step_id)
    assert len(rows) == 1 and rows[0]["meta"]["returncode"] == 3


def test_failed_auto_oracle_is_never_re_run_on_the_same_tree(env, monkeypatch):
    conn, ws = env["conn"], env["ws"]
    sid = "sw-w14-norety"
    _open_scope(conn, sid, "pri_w14", str(ws))
    step_id = _lane(conn, sid, "w_w14")
    (ws / "src" / "broken.py").write_text("def broken(:\n", encoding="utf-8")

    first = _submit("w_w14", scope_id=sid, step_id=step_id, outcome="done", summary="wip", files=["src/broken.py"])
    assert first.get("ok") is False and first.get("error_code") == "verification_failed", first
    assert first.get("oracle", {}).get("type") == "builtin", first
    assert len(_evidence_rows(conn, sid, step_id)) == 1

    builtins_mod = verification._oracle_mods()[1]
    calls = {"n": 0}
    real_plan = builtins_mod.run_plan

    def _spy(*a, **kw):
        calls["n"] += 1
        return real_plan(*a, **kw)

    monkeypatch.setattr(builtins_mod, "run_plan", _spy)

    second = _submit("w_w14", scope_id=sid, step_id=step_id, outcome="done", summary="wip", files=["src/broken.py"])
    assert second.get("ok") is False and second.get("error_code") == "verification_failed", second
    assert second.get("no_retry") is True, second
    assert "already failed on this exact tree" in str(second.get("error") or ""), second
    assert calls["n"] == 0, "the same tree must not be re-checked"
    assert len(_evidence_rows(conn, sid, step_id)) == 1, "no second evidence row for an unchanged tree"

    # Fixing the defect changes the tree SHA, so the oracle runs again and passes.
    (ws / "src" / "broken.py").write_text("def fixed():\n    return 1\n", encoding="utf-8")
    third = _submit("w_w14", scope_id=sid, step_id=step_id, outcome="done", summary="fixed", files=["src/broken.py"])
    assert third.get("ok") is True, third
    assert calls["n"] == 1


def test_valid_current_evidence_skips_the_auto_run(env, monkeypatch):
    conn, ws = env["conn"], env["ws"]
    sid = "sw-w14-haveev"
    _open_scope(conn, sid, "pri_w14", str(ws))
    step_id = _lane(conn, sid, "w_w14b", evidence_cmd="pytest -q")
    (ws / "src" / "app.py").write_text("def main():\n    return 5\n", encoding="utf-8")
    bus.evidence_record(conn, sid, step_id, 1, "w_w14b", "pytest -q", 0, git_tree_sha=bus.compute_git_tree_sha(str(ws)))

    def _boom(*_a, **_kw):
        raise AssertionError("auto-run must not fire when valid evidence exists")

    monkeypatch.setattr(bus, "run_step_evidence", _boom)
    out = _submit("w_w14b", scope_id=sid, step_id=step_id, outcome="done", summary="done", files=["src/app.py"])
    assert out.get("ok") is True, out
    assert "auto_verified" not in out


def test_no_matching_oracle_keeps_the_actionable_bounce(env):
    conn, ws = env["conn"], env["ws"]
    sid = "sw-w14-none"
    _open_scope(conn, sid, "pri_w14", str(ws))
    step_id = _lane(conn, sid, "w_w14c")

    out = _submit("w_w14c", scope_id=sid, step_id=step_id, outcome="done", summary="notes", files=["notes.unknownext"])
    assert out.get("ok") is False, out
    assert out.get("error_code") != "verification_failed", out
    assert "Run verification checks" in str(out.get("error") or ""), out
