"""Red-Before-Green unit tests for scripts/github_ops_audit.py."""

from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "github_ops_audit.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("github_ops_audit", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None, f"missing script: {SCRIPT_PATH}"
    mod = importlib.util.module_from_spec(spec)
    sys.modules["github_ops_audit"] = mod
    spec.loader.exec_module(mod)
    return mod


def _base_clean_fixture() -> dict[str, Any]:
    return {
        "repo": {
            "full_name": "example-org/example-repo",
            "default_branch": "main",
            "delete_branch_on_merge": True,
            "has_wiki": False,
            "has_issues": True,
            "has_discussions": False,
            "private": False,
            "archived": False,
        },
        "branches": [
            {"name": "main", "protected": True},
        ],
        "tags": [
            {"name": "v1.0.0", "commit": {"sha": "a" * 40}},
        ],
        "releases": [
            {"tag_name": "v1.0.0", "name": "v1.0.0", "draft": False, "prerelease": False},
        ],
        "rulesets": [],
        "default_branch_protection": {
            "required_status_checks": {"strict": True, "contexts": ["test"]},
            "allow_force_pushes": {"enabled": False},
            "allow_deletions": {"enabled": False},
        },
        "open_pulls": [],
        "open_issues": [],
        "workflow_runs": [
            {
                "id": 1002,
                "name": "CI",
                "head_branch": "main",
                "head_sha": "b" * 40,
                "status": "completed",
                "conclusion": "success",
                "created_at": "2026-01-02T12:00:00Z",
            },
            {
                "id": 1001,
                "name": "CI",
                "head_branch": "main",
                "head_sha": "a" * 40,
                "status": "completed",
                "conclusion": "failure",
                "created_at": "2026-01-01T12:00:00Z",
            },
        ],
    }


def _write_fixture(tmp_path: Path, data: dict[str, Any], name: str = "fixture.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )


def test_script_exists_and_parses_python_311_ast() -> None:
    assert SCRIPT_PATH.is_file(), "scripts/github_ops_audit.py must exist"
    source = SCRIPT_PATH.read_text(encoding="utf-8")
    ast.parse(source, filename=str(SCRIPT_PATH), feature_version=(3, 11))


def test_clean_repo_zero_findings_strict_exit_0(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path, _base_clean_fixture())
    res = _run_cli("--offline-fixture", str(fixture), "--json", "--strict")
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    assert payload["repo"] == "example-org/example-repo"
    assert payload["findings"] == []
    assert payload["blocking_count"] == 0


def test_clean_repo_protected_by_active_ruleset(tmp_path: Path) -> None:
    data = _base_clean_fixture()
    data["default_branch_protection"] = None
    data["branches"] = [{"name": "main", "protected": False}]
    data["rulesets"] = [
        {
            "id": 42,
            "name": "protect-main",
            "target": "branch",
            "enforcement": "active",
            "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
            "rules": [
                {"type": "deletion"},
                {"type": "non_fast_forward"},
                {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "test"}]}},
            ],
        }
    ]
    fixture = _write_fixture(tmp_path, data)
    res = _run_cli("--offline-fixture", str(fixture), "--json", "--strict")
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    assert payload["findings"] == []


def test_missing_delete_branch_on_merge_advisory_vs_strict(tmp_path: Path) -> None:
    data = _base_clean_fixture()
    data["repo"]["delete_branch_on_merge"] = False
    fixture = _write_fixture(tmp_path, data)

    adv = _run_cli("--offline-fixture", str(fixture), "--json")
    assert adv.returncode == 0, adv.stderr
    payload = json.loads(adv.stdout)
    ids = {f["id"] for f in payload["findings"]}
    assert "delete_branch_on_merge" in ids
    assert any("delete_branch_on_merge=true" in cmd for cmd in payload["remediations"])

    strict = _run_cli("--offline-fixture", str(fixture), "--json", "--strict")
    assert strict.returncode == 1


def test_has_wiki_enabled_is_info_advisory(tmp_path: Path) -> None:
    data = _base_clean_fixture()
    data["repo"]["has_wiki"] = True
    fixture = _write_fixture(tmp_path, data)

    res = _run_cli("--offline-fixture", str(fixture), "--json", "--strict")
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    wiki_findings = [f for f in payload["findings"] if f["id"] == "has_wiki_enabled"]
    assert len(wiki_findings) == 1
    assert wiki_findings[0]["severity"] == "info"
    assert any("has_wiki=false" in cmd for cmd in payload["remediations"])


def test_unprotected_default_branch_flagged(tmp_path: Path) -> None:
    data = _base_clean_fixture()
    data["default_branch_protection"] = None
    data["rulesets"] = []
    data["branches"] = [{"name": "main", "protected": False}]
    fixture = _write_fixture(tmp_path, data)

    res = _run_cli("--offline-fixture", str(fixture), "--json", "--strict")
    assert res.returncode == 1
    payload = json.loads(res.stdout)
    ids = {f["id"] for f in payload["findings"]}
    assert "default_branch_protection" in ids
    assert any("rulesets" in cmd or "protection" in cmd for cmd in payload["remediations"])


def test_partial_branch_protection_missing_checks_and_allowing_force_push(tmp_path: Path) -> None:
    data = _base_clean_fixture()
    data["default_branch_protection"] = {
        "required_status_checks": None,
        "allow_force_pushes": {"enabled": True},
        "allow_deletions": {"enabled": False},
    }
    fixture = _write_fixture(tmp_path, data)

    res = _run_cli("--offline-fixture", str(fixture), "--json", "--strict")
    assert res.returncode == 1
    payload = json.loads(res.stdout)
    bp = [f for f in payload["findings"] if f["id"] == "default_branch_protection"]
    assert len(bp) == 1
    assert "required_status_checks" in bp[0]["message"]
    assert "force-push" in bp[0]["message"]


def test_active_branch_count_over_five_flagged(tmp_path: Path) -> None:
    data = _base_clean_fixture()
    data["branches"] = [{"name": "main", "protected": True}] + [
        {"name": f"feat/branch-{i}", "protected": False} for i in range(1, 6)
    ]
    assert len(data["branches"]) == 6
    fixture = _write_fixture(tmp_path, data)

    res = _run_cli("--offline-fixture", str(fixture), "--json", "--strict")
    assert res.returncode == 1
    payload = json.loads(res.stdout)
    ids = {f["id"] for f in payload["findings"]}
    assert "active_branch_count" in ids


def test_semver_tag_missing_github_release_and_draft_ignored(tmp_path: Path) -> None:
    data = _base_clean_fixture()
    data["tags"] = [
        {"name": "v1.0.0", "commit": {"sha": "a" * 40}},
        {"name": "v1.0.1", "commit": {"sha": "b" * 40}},
        {"name": "v1.0.2", "commit": {"sha": "c" * 40}},
    ]
    data["releases"] = [
        {"tag_name": "v1.0.0", "draft": False, "prerelease": False},
        {"tag_name": "v1.0.1", "draft": True, "prerelease": False},
    ]
    fixture = _write_fixture(tmp_path, data)

    res = _run_cli("--offline-fixture", str(fixture), "--json", "--strict")
    assert res.returncode == 1
    payload = json.loads(res.stdout)
    rel_findings = [f for f in payload["findings"] if f["id"] == "missing_github_release"]
    assert len(rel_findings) == 1
    assert "v1.0.1" in rel_findings[0]["message"]
    assert "v1.0.2" in rel_findings[0]["message"]
    assert "v1.0.0" not in rel_findings[0]["message"]
    assert any("gh release create v1.0.2" in cmd for cmd in payload["remediations"])


def test_latest_main_ci_failure_flagged(tmp_path: Path) -> None:
    data = _base_clean_fixture()
    data["workflow_runs"] = [
        {
            "id": 2002,
            "name": "CI",
            "head_branch": "main",
            "head_sha": "d" * 40,
            "status": "completed",
            "conclusion": "failure",
            "created_at": "2026-01-03T12:00:00Z",
        },
        {
            "id": 2001,
            "name": "CI",
            "head_branch": "main",
            "head_sha": "c" * 40,
            "status": "completed",
            "conclusion": "success",
            "created_at": "2026-01-02T12:00:00Z",
        },
    ]
    fixture = _write_fixture(tmp_path, data)

    res = _run_cli("--offline-fixture", str(fixture), "--json", "--strict")
    assert res.returncode == 1
    payload = json.loads(res.stdout)
    ids = {f["id"] for f in payload["findings"]}
    assert "recent_ci_failure" in ids


def test_invalid_inputs_exit_2(tmp_path: Path) -> None:
    assert _run_cli("--offline-fixture", str(tmp_path / "does-not-exist.json")).returncode == 2
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    assert _run_cli("--offline-fixture", str(bad_json)).returncode == 2
    assert _run_cli("--repo", "not-a-valid-repo").returncode == 2
    assert _run_cli("--repo", "-evil/repo").returncode == 2
    assert _run_cli().returncode == 2


def test_live_gh_api_calls_are_strictly_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_module()
    seen_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen_cmds.append(list(cmd))
        endpoint = cmd[-1]
        if endpoint.endswith("/protection"):
            return subprocess.CompletedProcess(cmd, 1, "", "HTTP 404")
        if endpoint.endswith("/rulesets"):
            return subprocess.CompletedProcess(cmd, 0, "[]", "")
        if endpoint.endswith("/branches"):
            return subprocess.CompletedProcess(cmd, 0, '[{"name":"main","protected":false}]', "")
        if endpoint.endswith("/tags"):
            return subprocess.CompletedProcess(cmd, 0, "[]", "")
        if endpoint.endswith("/releases"):
            return subprocess.CompletedProcess(cmd, 0, "[]", "")
        if "pulls?state=open" in endpoint:
            return subprocess.CompletedProcess(cmd, 0, "[]", "")
        if "issues?state=open" in endpoint:
            return subprocess.CompletedProcess(cmd, 0, "[]", "")
        if "actions/runs" in endpoint:
            return subprocess.CompletedProcess(cmd, 0, '{"workflow_runs":[]}', "")
        return subprocess.CompletedProcess(
            cmd,
            0,
            json.dumps(
                {
                    "full_name": "example-org/example-repo",
                    "default_branch": "main",
                    "delete_branch_on_merge": True,
                    "has_wiki": False,
                }
            ),
            "",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    snapshot = mod.fetch_live_snapshot("example-org/example-repo")
    assert snapshot["repo"]["full_name"] == "example-org/example-repo"
    assert seen_cmds, "expected gh api read-only calls"
    forbidden = {"-X", "--method", "-f", "-F", "--raw-field", "--field", "--input"}
    for cmd in seen_cmds:
        assert cmd[:2] == ["gh", "api"]
        assert not (forbidden & set(cmd)), f"mutation flag detected in {cmd}"
