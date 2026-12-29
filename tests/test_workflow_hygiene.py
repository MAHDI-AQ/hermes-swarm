"""Red-Before-Green tests for scripts/check_workflows.py and .github/workflows/ci.yml."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
CHECK_SCRIPT = REPO_ROOT / "scripts" / "check_workflows.py"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"

CLEAN_CI_WORKFLOW = """\
name: CI

on:
  push:
    branches: [main]
  pull_request:
  workflow_dispatch:

permissions:
  contents: read

concurrency:
  group: ci-${{ github.ref }}-${{ github.event_name }}
  cancel-in-progress: true

jobs:
  test:
    name: ${{ matrix.os }} · python ${{ matrix.python }}
    runs-on: ${{ matrix.os }}
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0
      - uses: actions/setup-python@v7
        with:
          python-version: "3.11"
      - uses: actions/setup-node@v7
        with:
          node-version: "22"
      - name: Version lockstep
        run: python scripts/bump_version.py --check
      - name: Doc truth
        run: python scripts/verify_doc_truth.py
      - name: Tree hygiene
        run: python scripts/check_tree_hygiene.py
      - name: Workflow hygiene
        run: python scripts/check_workflows.py
      - name: Desktop surface tests
        run: node desktop-src/surface.test.mjs
      - name: Test suite
        run: python -m pytest tests -q --tb=short
"""


def _write_workflow(root: Path, filename: str, content: str) -> Path:
    wf_dir = root / ".github" / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    path = wf_dir / filename
    path.write_text(content, encoding="utf-8", newline="\n")
    return path


def _run_checker(root: Path, *, block_yaml: bool = False) -> subprocess.CompletedProcess[str]:
    assert CHECK_SCRIPT.is_file(), f"missing script: {CHECK_SCRIPT}"
    if block_yaml:
        code = (
            "import runpy, sys\n"
            "sys.modules['yaml'] = None\n"
            f"sys.argv = [{str(CHECK_SCRIPT)!r}, '--root', {str(root)!r}]\n"
            "try:\n"
            f"    runpy.run_path({str(CHECK_SCRIPT)!r}, run_name='__main__')\n"
            "except SystemExit as exc:\n"
            "    raise SystemExit(exc.code)\n"
        )
        cmd = [sys.executable, "-c", code]
    else:
        cmd = [sys.executable, str(CHECK_SCRIPT), "--root", str(root)]
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=30)


def _combined(res: subprocess.CompletedProcess[str]) -> str:
    return (res.stdout + "\n" + res.stderr).strip()


def test_script_exists_and_is_python_311_valid() -> None:
    assert CHECK_SCRIPT.is_file(), "scripts/check_workflows.py must exist"
    source = CHECK_SCRIPT.read_text(encoding="utf-8")
    ast.parse(source, filename=str(CHECK_SCRIPT), feature_version=(3, 11))


def test_missing_root_and_missing_workflows_return_exit_2(tmp_path: Path) -> None:
    missing_root = tmp_path / "does-not-exist"
    assert _run_checker(missing_root).returncode == 2

    empty_root = tmp_path / "empty-repo"
    empty_root.mkdir()
    assert _run_checker(empty_root).returncode == 2

    empty_wf_dir = tmp_path / "empty-wf-dir"
    (empty_wf_dir / ".github" / "workflows").mkdir(parents=True)
    assert _run_checker(empty_wf_dir).returncode == 2


@pytest.mark.parametrize("block_yaml", [False, True], ids=["default-parser", "stdlib-fallback"])
def test_clean_workflow_passes_without_git(tmp_path: Path, block_yaml: bool) -> None:
    assert not (tmp_path / ".git").exists()
    _write_workflow(tmp_path, "ci.yml", CLEAN_CI_WORKFLOW)
    res = _run_checker(tmp_path, block_yaml=block_yaml)
    assert res.returncode == 0, _combined(res)


@pytest.mark.parametrize("block_yaml", [False, True], ids=["default-parser", "stdlib-fallback"])
def test_rejects_write_all_permissions_top_level(tmp_path: Path, block_yaml: bool) -> None:
    bad = CLEAN_CI_WORKFLOW.replace("permissions:\n  contents: read", "permissions: write-all")
    _write_workflow(tmp_path, "ci.yml", bad)
    res = _run_checker(tmp_path, block_yaml=block_yaml)
    assert res.returncode == 1, _combined(res)
    assert "write-all" in _combined(res).lower()


def test_rejects_write_all_permissions_job_level(tmp_path: Path) -> None:
    bad = CLEAN_CI_WORKFLOW.replace(
        "    timeout-minutes: 30\n",
        "    timeout-minutes: 30\n    permissions: write-all\n",
    )
    _write_workflow(tmp_path, "ci.yml", bad)
    res = _run_checker(tmp_path)
    assert res.returncode == 1, _combined(res)
    assert "write-all" in _combined(res).lower()


def test_rejects_missing_permissions(tmp_path: Path) -> None:
    bad = CLEAN_CI_WORKFLOW.replace("permissions:\n  contents: read\n\n", "")
    _write_workflow(tmp_path, "ci.yml", bad)
    res = _run_checker(tmp_path)
    assert res.returncode == 1, _combined(res)
    assert "permissions" in _combined(res).lower()


def test_rejects_overbroad_read_all_and_ci_write_scope(tmp_path: Path) -> None:
    bad_read_all = CLEAN_CI_WORKFLOW.replace("permissions:\n  contents: read", "permissions: read-all")
    _write_workflow(tmp_path, "ci.yml", bad_read_all)
    res = _run_checker(tmp_path)
    assert res.returncode == 1, _combined(res)
    assert "read-all" in _combined(res).lower()

    bad_write = CLEAN_CI_WORKFLOW.replace("contents: read", "contents: write")
    _write_workflow(tmp_path, "ci.yml", bad_write)
    res2 = _run_checker(tmp_path)
    assert res2.returncode == 1, _combined(res2)
    assert "write" in _combined(res2).lower()


@pytest.mark.parametrize("block_yaml", [False, True], ids=["default-parser", "stdlib-fallback"])
def test_rejects_missing_timeout_minutes(tmp_path: Path, block_yaml: bool) -> None:
    bad = CLEAN_CI_WORKFLOW.replace("    timeout-minutes: 30\n", "")
    _write_workflow(tmp_path, "ci.yml", bad)
    res = _run_checker(tmp_path, block_yaml=block_yaml)
    assert res.returncode == 1, _combined(res)
    assert "timeout-minutes" in _combined(res).lower()


def test_rejects_invalid_timeout_minutes(tmp_path: Path) -> None:
    for invalid in ("0", "-10", '"30"'):
        bad = CLEAN_CI_WORKFLOW.replace("timeout-minutes: 30", f"timeout-minutes: {invalid}")
        _write_workflow(tmp_path, "ci.yml", bad)
        res = _run_checker(tmp_path)
        assert res.returncode == 1, f"expected fail for timeout-minutes: {invalid}\n{_combined(res)}"


@pytest.mark.parametrize("block_yaml", [False, True], ids=["default-parser", "stdlib-fallback"])
def test_rejects_missing_concurrency_on_push_pr_workflow(tmp_path: Path, block_yaml: bool) -> None:
    bad = CLEAN_CI_WORKFLOW.replace(
        "concurrency:\n  group: ci-${{ github.ref }}-${{ github.event_name }}\n  cancel-in-progress: true\n\n",
        "",
    )
    _write_workflow(tmp_path, "ci.yml", bad)
    res = _run_checker(tmp_path, block_yaml=block_yaml)
    assert res.returncode == 1, _combined(res)
    assert "concurrency" in _combined(res).lower()


def test_manual_dispatch_workflow_does_not_require_concurrency(tmp_path: Path) -> None:
    _write_workflow(tmp_path, "ci.yml", CLEAN_CI_WORKFLOW)
    manual = """\
name: Manual Check
on:
  workflow_dispatch:
permissions:
  contents: read
jobs:
  check:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@v7
      - name: Print notice
        run: echo "::notice::manual ok"
"""
    _write_workflow(tmp_path, "manual.yaml", manual)
    res = _run_checker(tmp_path)
    assert res.returncode == 0, _combined(res)


@pytest.mark.parametrize(
    "deprecated_cmd",
    [
        'echo "::set-output name=foo::bar"',
        'echo "::save-state name=foo::bar"',
        'echo "::set-env name=FOO::bar"',
        'echo "::add-path::/tmp/bin"',
    ],
)
def test_rejects_deprecated_workflow_commands(tmp_path: Path, deprecated_cmd: str) -> None:
    bad = CLEAN_CI_WORKFLOW + f"      - name: Legacy\n        run: {deprecated_cmd}\n"
    _write_workflow(tmp_path, "ci.yml", bad)
    res = _run_checker(tmp_path)
    assert res.returncode == 1, _combined(res)


def test_allows_valid_error_command_and_commented_legacy_command(tmp_path: Path) -> None:
    ok = (
        CLEAN_CI_WORKFLOW
        + "      - name: Annotations\n"
        + "        run: |\n"
        + "          # ::set-output is deprecated\n"
        + '          echo "::error::failure message"\n'
    )
    _write_workflow(tmp_path, "ci.yml", ok)
    res = _run_checker(tmp_path)
    assert res.returncode == 0, _combined(res)


@pytest.mark.parametrize(
    "expr",
    [
        "github.event.issue.title",
        "github.event.issue.body",
        "github.event.pull_request.title",
        "github.event.pull_request.body",
        "github.event.comment.body",
        "github.head_ref",
    ],
)
@pytest.mark.parametrize("block_yaml", [False, True], ids=["default-parser", "stdlib-fallback"])
def test_rejects_untrusted_context_interpolation_in_run(tmp_path: Path, expr: str, block_yaml: bool) -> None:
    bad = (
        CLEAN_CI_WORKFLOW
        + "      - name: Unsafe interpolation\n"
        + "        run: |\n"
        + f'          echo "${{{{ {expr} }}}}"\n'
    )
    _write_workflow(tmp_path, "ci.yml", bad)
    res = _run_checker(tmp_path, block_yaml=block_yaml)
    assert res.returncode == 1, _combined(res)
    assert expr in _combined(res)


def test_allows_untrusted_context_via_env_indirection(tmp_path: Path) -> None:
    safe = (
        CLEAN_CI_WORKFLOW
        + "      - name: Safe env\n"
        + "        env:\n"
        + "          ISSUE_TITLE: ${{ github.event.issue.title }}\n"
        + '        run: echo "$ISSUE_TITLE"\n'
    )
    _write_workflow(tmp_path, "ci.yml", safe)
    res = _run_checker(tmp_path)
    assert res.returncode == 0, _combined(res)


@pytest.mark.parametrize(
    "uses_ref",
    [
        "actions/checkout@v4",
        "actions/checkout@v4.2.2",
        "actions/checkout@v3",
        "actions/setup-python@v5",
        "actions/setup-python@v4",
        "actions/setup-node@v4",
        "actions/setup-node@v3.9.0",
    ],
)
def test_rejects_node20_deprecated_action_majors(tmp_path: Path, uses_ref: str) -> None:
    bad = CLEAN_CI_WORKFLOW + f"      - uses: {uses_ref}\n"
    _write_workflow(tmp_path, "ci.yml", bad)
    res = _run_checker(tmp_path)
    assert res.returncode == 1, _combined(res)
    assert uses_ref.split("@")[0] in _combined(res).lower()


def test_allows_full_sha_pinned_actions(tmp_path: Path) -> None:
    ok = CLEAN_CI_WORKFLOW.replace(
        "actions/checkout@v7",
        "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
    )
    _write_workflow(tmp_path, "ci.yml", ok)
    res = _run_checker(tmp_path)
    assert res.returncode == 0, _combined(res)


@pytest.mark.parametrize(
    "gate_token",
    [
        "bump_version.py --check",
        "verify_doc_truth.py",
        "check_tree_hygiene.py",
        "check_workflows.py",
        "surface.test.mjs",
        "pytest",
    ],
)
def test_rejects_missing_required_ci_gate(tmp_path: Path, gate_token: str) -> None:
    lines = [ln for ln in CLEAN_CI_WORKFLOW.splitlines() if gate_token not in ln]
    bad = "\n".join(lines) + "\n"
    _write_workflow(tmp_path, "ci.yml", bad)
    res = _run_checker(tmp_path)
    assert res.returncode == 1, _combined(res)
    assert gate_token in _combined(res)


def test_rejects_commented_out_required_gate(tmp_path: Path) -> None:
    bad = CLEAN_CI_WORKFLOW.replace(
        "run: python scripts/check_tree_hygiene.py",
        "run: |\n          # python scripts/check_tree_hygiene.py\n          echo skipped",
    )
    _write_workflow(tmp_path, "ci.yml", bad)
    res = _run_checker(tmp_path)
    assert res.returncode == 1, _combined(res)
    assert "check_tree_hygiene.py" in _combined(res)


def test_rejects_invalid_yaml_syntax_in_stdlib_mode(tmp_path: Path) -> None:
    bad = "name: Bad\n\ton:\n  push:\n"
    _write_workflow(tmp_path, "ci.yml", bad)
    res = _run_checker(tmp_path, block_yaml=True)
    assert res.returncode == 1, _combined(res)


def test_rejects_non_mapping_yaml_root(tmp_path: Path) -> None:
    _write_workflow(tmp_path, "ci.yml", "- just\n- a\n- list\n")
    for block_yaml in (False, True):
        res = _run_checker(tmp_path, block_yaml=block_yaml)
        assert res.returncode == 1, _combined(res)


def test_rejects_unclosed_quote_in_stdlib_mode(tmp_path: Path) -> None:
    bad = CLEAN_CI_WORKFLOW.replace("name: CI", 'name: "CI')
    _write_workflow(tmp_path, "ci.yml", bad)
    res = _run_checker(tmp_path, block_yaml=True)
    assert res.returncode == 1, _combined(res)


def test_rejects_duplicate_top_level_key(tmp_path: Path) -> None:
    bad = CLEAN_CI_WORKFLOW + "\npermissions: read-all\n"
    _write_workflow(tmp_path, "ci.yml", bad)
    for block_yaml in (False, True):
        res = _run_checker(tmp_path, block_yaml=block_yaml)
        assert res.returncode == 1, _combined(res)


def test_live_repo_workflows_pass_both_parsers() -> None:
    for block_yaml in (False, True):
        res = _run_checker(REPO_ROOT, block_yaml=block_yaml)
        assert res.returncode == 0, _combined(res)


def test_live_ci_yml_preserves_six_jobs_and_node24_majors() -> None:
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    for deprecated in ("actions/checkout@v4", "actions/setup-python@v5", "actions/setup-node@v4"):
        assert deprecated not in text, f"deprecated Node-20 action still present: {deprecated}"
    assert "actions/checkout@v7" in text
    assert "actions/setup-python@v7" in text
    assert "actions/setup-node@v7" in text
    assert "check_tree_hygiene.py" in text
    assert "check_workflows.py" in text
    assert "host-doctor:" in text
    assert "ubuntu-latest" in text
    assert "macos-latest" in text
    assert "windows-latest" in text
    assert '"3.12"' in text
    assert '"3.13"' in text
    assert "git diff --exit-code -- desktop/plugin.js" in text
    assert "desktop-src/build.mjs" in text
    assert "desktop-src/surface.test.mjs" in text
    assert "ast.parse" in text
