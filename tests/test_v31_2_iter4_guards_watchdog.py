"""Iteration 4B Lane D1 verification: RT-05, RT-06, RT-11 (iac_guard), CRASH-07, OS-04/05/09."""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import subprocess
import types
from pathlib import Path
from unittest.mock import patch

import pytest

from _kit import load as _kit_load

iac_guard = _kit_load("_devops.iac_guard")
shell_lex = _kit_load("_guard.shell_lex")
root_latch = _kit_load("_guard.root_latch")
ssh_devbox = _kit_load("_devops.ssh_devbox")
wd_service = _kit_load("_watchdog.service")
wd_nudges = _kit_load("_watchdog.nudges")
wd_retention = _kit_load("_watchdog.retention")


def _encode_ps(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


# ── RT-05: _devops/iac_guard.py classification bypasses ──────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "echo $(terraform apply)",
        'powershell -Command "terraform apply"',
        'bash -c "kubectl apply -f manifest.yaml"',
        'python -c "subprocess.run([\'terraform\', \'apply\'])"',
        "az --subscription show group delete -n example-rg",
        "kubectl --server get delete ns example-ns",
        "aws s3 rm --recursive s3://example-bucket --dry-run",
        "t^e^r^r^a^f^o^r^m apply",
        "helm repo add example https://example.com/charts",
        "kubectl apply -f x.yaml --dry-run=server",
    ],
)
def test_rt05_iac_guard_blocks_all_ten_bypasses(command: str) -> None:
    res = iac_guard.classify_command(command)
    assert res["decision"] == "outbox", f"expected outbox for {command!r}, got {res}"
    assert res["requires_approval"] is True
    assert res["allowed"] is False


@pytest.mark.parametrize(
    "command",
    [
        "echo `terraform apply`",
        "t`e`r`r`a`f`o`r`m apply",
        'cmd /c "terraform apply"',
        'sh -lc "helm upgrade api chart"',
        'eval "kubectl delete pod web-0"',
        'node -e "require(\'child_process\').execSync(\'kubectl delete pod x\')"',
        "az --weird-flag show group delete -n example-rg",
        "kubectl -s https://k8s.example.com --token tok delete ns example-ns",
        "terraform a^p^p^l^y",
        "helm repo remove example",
    ],
)
def test_rt05_iac_guard_blocks_variant_wrappers(command: str) -> None:
    res = iac_guard.classify_command(command)
    assert res["decision"] == "outbox", f"expected outbox for {command!r}, got {res}"


def test_rt05_iac_guard_decodes_ps_encoded_command() -> None:
    blob = _encode_ps("terraform apply -auto-approve")
    res = iac_guard.classify_command(f"powershell -NoProfile -enc:{blob}")
    assert res["decision"] == "outbox", res


def test_rt05_iac_guard_preserves_legitimate_reads_and_dry_runs() -> None:
    assert iac_guard.classify_command("echo 'terraform apply'")["decision"] == "pass"
    assert iac_guard.classify_command('python -c "print(\'terraform apply\')"')["decision"] == "pass"
    assert iac_guard.classify_command("kubectl apply -f k8s.yaml --dry-run=client")["decision"] == "allow"
    assert iac_guard.classify_command("kubectl -s https://k8s.example.com --token tok get pods")["decision"] == "allow"
    assert iac_guard.classify_command("az --subscription sub-1 vm list -o table")["decision"] == "allow"
    assert iac_guard.classify_command("aws cloudformation create-stack --stack-name x --dry-run")["decision"] == "allow"
    assert iac_guard.classify_command("aws s3 rm --recursive s3://example-bucket --dryrun")["decision"] == "allow"
    assert iac_guard.classify_command("helm repo list")["decision"] == "allow"


# ── RT-11: iac_guard outbox staging filename sanitization & symlink guard ────


def test_rt11_stage_iac_outbox_sanitizes_traversal_verb(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    (proj / ".swarm").mkdir(parents=True)
    outbox = proj / ".swarm" / "outbox"
    staged = iac_guard.stage_iac_outbox(
        proj,
        {"tool": "aws", "verb": "../../escape/name", "decision": "outbox", "reason": "test"},
        command="aws ../../escape/name",
        plan_diff="diff text",
        now=1_700_000_000.0,
    )
    assert staged["ok"] is True
    json_path = Path(staged["abs_path"]).resolve()
    diff_path = Path(staged["diff_abs_path"]).resolve()
    assert json_path.parent == outbox.resolve()
    assert diff_path.parent == outbox.resolve()
    assert ".." not in json_path.name
    assert "/" not in json_path.name and "\\" not in json_path.name


def test_rt11_stage_iac_outbox_refuses_symlink_target(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    outbox = proj / ".swarm" / "outbox"
    outbox.mkdir(parents=True)
    target = tmp_path / "outside.txt"
    target.write_text("keep", encoding="utf-8")
    digest_cmd = "terraform apply"
    import hashlib

    digest = hashlib.sha256(digest_cmd.encode("utf-8")).hexdigest()[:8]
    link_path = outbox / f"iac-apply-20231114T221320Z-{digest}.json"
    try:
        link_path.symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable without privilege on this host")
    with pytest.raises(ValueError, match="symlink"):
        iac_guard.stage_iac_outbox(
            proj,
            {"tool": "terraform", "verb": "apply", "decision": "outbox", "reason": "test"},
            command=digest_cmd,
            now=1_700_000_000.0,
        )
    assert target.read_text(encoding="utf-8") == "keep"


# ── RT-06: _guard/shell_lex.py encoded command & depth fail-closed ───────────


def test_rt06_decode_ps_encoded_commands_all_forms() -> None:
    payload = "Write-Output 'ok'"
    b64 = _encode_ps(payload)
    forms = {
        "space": f"powershell -enc {b64}",
        "colon": f"powershell -enc:{b64}",
        "caret": f"p^o^w^e^r^s^h^e^l^l -enc {b64}",
        "backtick": f"p`w`s`h -enc {b64}",
    }
    for name, cmd in forms.items():
        decoded = shell_lex._decode_ps_encoded_commands(cmd)
        assert decoded and payload in decoded[0], f"{name} failed: {decoded}"


def test_rt06_nested_shell_depth_fails_closed() -> None:
    deep_benign = 'bash -c "bash -c \'bash -c \\"bash -c \\\\\\"ls\\\\\\"\\"\'"'
    a0 = shell_lex._analyze_shell(deep_benign)
    b0 = shell_lex._shell_inline_bodies(a0)
    a1 = shell_lex._analyze_shell(b0[0]) if b0 else {}
    b1 = shell_lex._shell_inline_bodies(a1) if a1 else []
    a2 = shell_lex._analyze_shell(b1[0]) if b1 else {}
    b2 = shell_lex._shell_inline_bodies(a2) if a2 else []
    a3 = shell_lex._analyze_shell(b2[0]) if b2 else {}
    b3 = shell_lex._shell_inline_bodies(a3) if a3 else []
    assert b0 and b1 and b2 and b3, {"b0": b0, "b1": b1, "b2": b2, "b3": b3}
    assert shell_lex._shell_text_mutation_unresolved(deep_benign) is True


# ── CRASH-07: _watchdog/service.py ensure_shadow_repos non-dict spec ─────────


def test_crash07_ensure_shadow_repos_skips_non_dict_spec_and_continues(tmp_path: Path) -> None:
    good_root = tmp_path / "good_proj"
    good_root.mkdir()
    bus_root = str(tmp_path / "bus")
    os.makedirs(bus_root, exist_ok=True)
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE scopes (scope_id TEXT, state TEXT, closed_ts REAL, loop_spec_json TEXT)"
    )
    conn.execute(
        "INSERT INTO scopes VALUES (?, 'open', NULL, ?)",
        ("s_bad", "[1]"),
    )
    conn.execute(
        "INSERT INTO scopes VALUES (?, 'open', NULL, ?)",
        ("s_good", json.dumps({"project_root": str(good_root)})),
    )

    fake_sg = types.SimpleNamespace(
        is_git_work_tree=lambda _r: False,
        shadow_dir=lambda b, sid: os.path.join(b, "shadow-git", sid),
        ensure_shadow_repo=lambda _r, _b, sid: {"ok": True, "scope_id": sid},
    )
    with patch.object(wd_service, "_shadow_git_module", return_value=fake_sg):
        res = wd_service.ensure_shadow_repos(conn, bus_root, max_scopes=8)

    assert res["ok"] is True
    assert res["skipped"] == 1
    assert res["created"] == ["s_good"]


# ── OS-04 / OS-05 / OS-09: Lane D1 subprocess hardening ──────────────────────


def test_os04_os09_root_latch_run_git_flags(tmp_path: Path) -> None:
    seen: dict = {}

    def _fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with patch.object(root_latch.subprocess, "run", side_effect=_fake_run):
        root_latch._run_git(str(tmp_path), ["status"])

    assert seen["kwargs"]["encoding"] == "utf-8"
    assert seen["kwargs"]["errors"] == "replace"
    if os.name == "nt":
        assert seen["kwargs"]["creationflags"] == subprocess.CREATE_NO_WINDOW


def test_os04_os09_nudges_process_scan_flags() -> None:
    seen: dict = {}

    def _fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(cmd, 0, stdout="line1\n", stderr="")

    with patch.object(wd_nudges.subprocess, "run", side_effect=_fake_run), patch.object(
        wd_nudges.os.path, "isdir", return_value=False
    ):
        lines = wd_nudges._scan_process_cmdlines(timeout_s=1.0)

    assert lines == ["line1"]
    assert seen["kwargs"]["encoding"] == "utf-8"
    assert seen["kwargs"]["errors"] == "replace"
    if os.name == "nt":
        assert seen["kwargs"]["creationflags"] == subprocess.CREATE_NO_WINDOW


def test_os04_os05_os09_retention_run_git_scrubs_git_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_DIR", "/decoy/git/dir")
    monkeypatch.setenv("GIT_WORK_TREE", "/decoy/worktree")
    monkeypatch.setenv("GIT_INDEX_FILE", "/decoy/index")
    seen: dict = {}

    def _fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with patch.object(wd_retention.subprocess, "run", side_effect=_fake_run):
        wd_retention._run_git(str(tmp_path), ["rev-parse", "HEAD"])

    env = seen["kwargs"]["env"]
    assert "GIT_DIR" not in env
    assert "GIT_WORK_TREE" not in env
    assert "GIT_INDEX_FILE" not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_OPTIONAL_LOCKS"] == "0"
    assert seen["kwargs"]["encoding"] == "utf-8"
    assert seen["kwargs"]["errors"] == "replace"
    if os.name == "nt":
        assert seen["kwargs"]["creationflags"] == subprocess.CREATE_NO_WINDOW
        assert "core.longpaths=true" in seen["cmd"]


def test_os04_os09_ssh_devbox_default_runner_flags() -> None:
    seen: dict = {}

    def _fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with patch.object(ssh_devbox.subprocess, "run", side_effect=_fake_run):
        ssh_devbox._default_runner("echo ok", timeout=5)

    assert seen["kwargs"]["encoding"] == "utf-8"
    assert seen["kwargs"]["errors"] == "replace"
    if os.name == "nt":
        assert seen["kwargs"]["creationflags"] == subprocess.CREATE_NO_WINDOW
