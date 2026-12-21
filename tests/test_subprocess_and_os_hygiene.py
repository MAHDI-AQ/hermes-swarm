"""Permanent Slop Radar #5: Windows, Shell, Encoding & Subprocess Hygiene Gate."""
from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import path_utils


def _tracked_non_test_py() -> list[Path]:
    out = subprocess.check_output(
        ["git", "-C", str(REPO_ROOT), "ls-files", "*.py"],
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    paths: list[Path] = []
    for line in out.splitlines():
        rel = line.strip()
        if not rel or rel.startswith("tests/"):
            continue
        p = REPO_ROOT / rel
        if p.is_file():
            paths.append(p)
    return paths


def test_zero_subprocess_text_missing_encoding_and_errors() -> None:
    """Every subprocess.(run|Popen|check_output|check_call|call)(..., text=True) sets encoding & errors."""
    violations: list[str] = []
    for path in _tracked_non_test_py():
        rel = path.relative_to(REPO_ROOT).as_posix()
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if not isinstance(node.func, ast.Attribute) or node.func.attr not in (
                "run", "Popen", "check_output", "check_call", "call",
            ):
                continue
            kws = {kw.arg: kw.value for kw in node.keywords if kw.arg is not None}
            has_star = any(kw.arg is None for kw in node.keywords)
            if has_star:
                continue
            is_text = (
                (isinstance(kws.get("text"), ast.Constant) and kws["text"].value is True)
                or (isinstance(kws.get("universal_newlines"), ast.Constant) and kws["universal_newlines"].value is True)
            )
            if is_text and ("encoding" not in kws or "errors" not in kws):
                violations.append(f"{rel}:{node.lineno}")
    assert not violations, f"subprocess text=True missing encoding/errors: {violations}"


def test_zero_raw_text_open_or_write_text_missing_encoding() -> None:
    """Every non-binary built-in open() and Path.write_text() specifies encoding=."""
    violations: list[str] = []
    for path in _tracked_non_test_py():
        rel = path.relative_to(REPO_ROOT).as_posix()
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            kws = {kw.arg: kw.value for kw in node.keywords if kw.arg is not None}
            has_star = any(kw.arg is None for kw in node.keywords)
            if has_star:
                continue
            if isinstance(node.func, ast.Name) and node.func.id == "open":
                mode_node = node.args[1] if len(node.args) >= 2 else kws.get("mode")
                is_bin = isinstance(mode_node, ast.Constant) and isinstance(mode_node.value, str) and "b" in mode_node.value
                if not is_bin and "encoding" not in kws:
                    violations.append(f"open:{rel}:{node.lineno}")
            elif isinstance(node.func, ast.Attribute) and node.func.attr == "write_text":
                if "encoding" not in kws:
                    violations.append(f"write_text:{rel}:{node.lineno}")
    assert not violations, f"Text I/O missing encoding=: {violations}"


def test_zero_unguarded_os_kill_zero_on_windows() -> None:
    """Any os.kill(..., 0) must live in a file that explicitly guards os.name == 'nt'."""
    violations: list[str] = []
    for path in _tracked_non_test_py():
        rel = path.relative_to(REPO_ROOT).as_posix()
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "os"
                and node.func.attr == "kill"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value == 0
            ):
                if 'os.name == "nt"' not in src and "os.name == 'nt'" not in src and "os.name != \"nt\"" not in src and "os.name != 'nt'" not in src:
                    violations.append(f"{rel}:{node.lineno}")
    assert not violations, f"Unguarded os.kill(pid, 0) missing NT check: {violations}"


def test_win32_handle_apis_declare_void_p_restype() -> None:
    """Files calling OpenProcess/CreateJobObjectW/CreateToolhelp32Snapshot must set c_void_p restype."""
    handle_apis = ("OpenProcess", "CreateJobObjectW", "CreateToolhelp32Snapshot")
    violations: list[str] = []
    for path in _tracked_non_test_py():
        rel = path.relative_to(REPO_ROOT).as_posix()
        src = path.read_text(encoding="utf-8")
        for api in handle_apis:
            if f".{api}(" in src:
                if "c_void_p" not in src or "restype" not in src:
                    violations.append(f"{rel}:{api}")
    assert not violations, f"Win32 handle API missing c_void_p restype: {violations}"


def test_netstat_parsing_is_locale_agnostic() -> None:
    """Windows netstat parsing must not rely exclusively on the English word 'LISTENING'."""
    common_src = (REPO_ROOT / "_tools" / "common.py").read_text(encoding="utf-8")
    assert 'parts[3].upper() != "LISTENING"' not in common_src
    if "netstat" in common_src:
        assert re.search(r'foreign_tail\[1\]\s*==\s*["\']0["\']|Get-NetTCPConnection', common_src), (
            "_tools/common.py netstat parser lacks a language-agnostic LISTENING check"
        )


def test_git_env_scrubbing_contract(monkeypatch, tmp_path: Path) -> None:
    """Canonical scrubbed_git_env strips every repo-redirecting GIT_* variable."""
    bad_vars = (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_PREFIX",
        "GIT_SUPER_PREFIX",
    )
    for var in bad_vars:
        monkeypatch.setenv(var, str(tmp_path / var.lower()))
    env = path_utils.scrubbed_git_env()
    for var in bad_vars:
        assert var not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_OPTIONAL_LOCKS"] == "0"
    git_exec = REPO_ROOT / "_runner" / "git_exec.py"
    if git_exec.is_file():
        from _runner import git_exec as _ge
        ge_env = _ge.scrubbed_git_env()
        for var in bad_vars:
            assert var not in ge_env


def test_safe_tempdir_never_returns_repo_root(monkeypatch, tmp_path: Path) -> None:
    """safe_tempdir() refuses TMP/TEMP/TMPDIR pointing inside <REPO_ROOT>."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hh"))
    monkeypatch.setenv("TMP", str(REPO_ROOT))
    monkeypatch.setenv("TEMP", str(REPO_ROOT))
    monkeypatch.setenv("TMPDIR", str(REPO_ROOT))
    td = path_utils.safe_tempdir("radar-")
    assert td.is_dir()
    assert not path_utils.is_within_root(td, REPO_ROOT, resolve_symlinks=True)


def test_cli_scripts_survive_ascii_c_locale() -> None:
    """Every maintained CLI script runs under PYTHONUTF8=0 PYTHONIOENCODING=ascii LC_ALL=C."""
    env = {**os.environ, "PYTHONUTF8": "0", "PYTHONIOENCODING": "ascii", "LC_ALL": "C"}
    for script, args in (
        ("verify_doc_truth.py", []),
        ("check_tool_namespaces.py", ["--help"]),
        ("bump_version.py", ["--check"]),
        ("dev-link.py", ["--help"]),
        ("rollback.py", ["--help"]),
        ("audit_score.py", ["--help"]),
    ):
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / script), *args],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        assert "UnicodeEncodeError" not in proc.stderr, f"{script} codec crash: {proc.stderr}"
        assert "UnicodeDecodeError" not in proc.stderr, f"{script} codec crash: {proc.stderr}"
        assert "Traceback" not in proc.stderr, f"{script} traceback: {proc.stderr}"
        if script != "verify_doc_truth.py":
            assert proc.returncode == 0, f"{script} exited {proc.returncode}: {proc.stderr}"
        else:
            assert proc.returncode in (0, 1)
