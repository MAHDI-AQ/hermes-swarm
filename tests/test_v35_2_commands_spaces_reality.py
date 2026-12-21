"""Lane F10 reality-fix tests: commands.py, plugin.yaml, i18n, and _host/acp_worker.py."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import weakref
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import commands  # noqa: E402
from _host import acp_worker  # noqa: E402


class _FakeCtx:
    def __init__(self, cwd: Path):
        self.cwd = str(cwd)
        self.rpcs: dict[str, object] = {}

    def register_rpc(self, name: str, fn: object) -> None:
        self.rpcs[name] = fn


def test_plugin_yaml_declares_auto_janitor_and_marks_reserved_keys() -> None:
    manifest = yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    cfg = manifest["config_schema"]
    assert "auto_janitor_on_close" in cfg
    assert cfg["auto_janitor_on_close"]["type"] == "boolean"
    assert cfg["auto_janitor_on_close"]["default"] is False
    for reserved in ("auto_model_routing", "sandbox_backend"):
        desc = str(cfg[reserved]["description"]).lower()
        assert "reserved" in desc


def test_i18n_green_copy_is_plain_user_language() -> None:
    en = yaml.safe_load((REPO_ROOT / "i18n" / "en.yaml").read_text(encoding="utf-8"))
    ar = yaml.safe_load((REPO_ROOT / "i18n" / "ar.yaml").read_text(encoding="utf-8"))
    assert en["swarm"]["attention"]["green"] == "Ready to land"
    assert "boilerplate" not in json.dumps(en).lower()
    assert ar["swarm"]["attention"]["green"] == "جاهز للدمج"


def test_eval_defaults_receipts_dir_to_external_state_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hermes_home = tmp_path / "hermes-home"
    clean_repo = tmp_path / "clean-repo"
    clean_repo.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    captured: dict[str, object] = {}

    class _FakeEval:
        @staticmethod
        def compare_skill(*args, **kwargs):
            return {"ok": True}

        @staticmethod
        def list_receipts(receipts_dir: str, *, limit: int = 10) -> list[dict[str, object]]:
            captured["receipts_dir"] = receipts_dir
            captured["limit"] = limit
            return []

    monkeypatch.setattr(commands, "_pkg_submodule", lambda pkg, name: _FakeEval if (pkg, name) == ("_oracles", "paired_eval") else None)
    monkeypatch.setattr(commands, "_command_cwd", lambda ctx: clean_repo)

    out = commands._eval_text(_FakeCtx(clean_repo), "sess-f10", "--list")
    expected = hermes_home / "plugin-data" / "hermes-swarm" / "state" / "eval-receipts"
    assert Path(str(captured["receipts_dir"])) == expected
    assert "none in" in out
    assert not (clean_repo / ".swarm").exists()


def test_onboard_import_memory_and_crystallize_respect_topic_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hermes_home = tmp_path / "hermes-home"
    clean_repo = tmp_path / "clean-repo"
    topic_swarm = tmp_path / "space" / ".swarm"
    clean_repo.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    seen_calls: list[tuple[str, dict[str, object]]] = []
    create_flags: list[bool] = []

    class _FakeResolver:
        @staticmethod
        def resolve_space(*, cwd, session_id, conversation_id, create, ctx):
            create_flags.append(bool(create))
            return {
                "ok": True,
                "kind": "topic",
                "space_path": str(topic_swarm.parent),
                "swarm_dir": str(topic_swarm),
            }

    class _FakeWiki:
        @staticmethod
        def build_onboard_brief(**kwargs):
            seen_calls.append(("onboard", dict(kwargs)))
            return {"ok": True, "brief": "Catch-up ready"}

        @staticmethod
        def import_memory(source, **kwargs):
            seen_calls.append(("import", {"source": source, **kwargs}))
            return {"ok": True, "imported": 1, "source": str(source)}

    class _FakeCrystallizer:
        @staticmethod
        def crystallize(name, **kwargs):
            seen_calls.append(("crystallize", {"name": name, **kwargs}))
            return {"ok": True, "name": name, "path": kwargs["out_root"], "files": ["SKILL.md"]}

    monkeypatch.setattr(commands, "_spaces_submodule", lambda name: _FakeResolver if name == "resolver" else None)

    def _fake_pkg(pkg, name):
        if (pkg, name) == ("_spaces", "wiki"):
            return _FakeWiki
        if (pkg, name) == ("_spaces", "crystallizer"):
            return _FakeCrystallizer
        return None

    monkeypatch.setattr(commands, "_pkg_submodule", _fake_pkg)
    monkeypatch.setattr(commands, "_command_cwd", lambda ctx: clean_repo)
    ctx = _FakeCtx(clean_repo)

    assert commands._onboard_text(ctx, "sess-1", "") == "Catch-up ready"
    assert "Imported memory" in commands._import_memory_text(ctx, "sess-1", "notes.md")
    assert "Crystallized skill" in commands._crystallize_text(ctx, "sess-1", "my-skill")

    assert create_flags == [False, False, False]
    by_kind = dict(seen_calls)
    assert Path(str(by_kind["onboard"]["swarm_dir"])) == topic_swarm
    assert "project_root" not in by_kind["onboard"]
    assert Path(str(by_kind["import"]["swarm_dir"])) == topic_swarm
    assert Path(str(by_kind["crystallize"]["out_root"])) == topic_swarm / "skills"
    assert not (clean_repo / ".swarm").exists()


def test_crystallize_without_space_uses_external_state_skills_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hermes_home = tmp_path / "hermes-home"
    clean_repo = tmp_path / "clean-repo"
    clean_repo.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    captured: dict[str, object] = {}

    class _FakeCrystallizer:
        @staticmethod
        def crystallize(name, **kwargs):
            captured.update(kwargs)
            return {"ok": True, "name": name, "path": kwargs["out_root"], "files": ["SKILL.md"]}

    monkeypatch.setattr(commands, "_spaces_submodule", lambda name: None)
    monkeypatch.setattr(commands, "_pkg_submodule", lambda pkg, name: _FakeCrystallizer if (pkg, name) == ("_spaces", "crystallizer") else None)
    monkeypatch.setattr(commands, "_command_cwd", lambda ctx: clean_repo)

    commands._crystallize_text(_FakeCtx(clean_repo), "sess-1", "demo")
    expected = hermes_home / "plugin-data" / "hermes-swarm" / "state" / "skills"
    assert Path(str(captured["out_root"])) == expected
    assert not (clean_repo / ".swarm").exists()


def test_pack_tools_and_approve_surface_quarantine_helpers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clean_repo = tmp_path / "repo"
    clean_repo.mkdir()
    swarm_dir = tmp_path / "ext" / ".swarm"
    create_flags: list[bool] = []
    entries = [{"path": "tools/helper.py", "quarantined": True}]

    class _FakeResolver:
        @staticmethod
        def resolve_space(*, cwd, session_id, conversation_id, create, ctx):
            create_flags.append(bool(create))
            return {"ok": True, "kind": "topic", "space_path": str(swarm_dir.parent), "swarm_dir": str(swarm_dir)}

    class _FakePacks:
        @staticmethod
        def list_quarantined_tools(sdir):
            assert Path(sdir) == swarm_dir
            return list(entries)

        @staticmethod
        def approve_pack_tool(sdir, rel, *, owner_approved=False, approved_by=""):
            assert Path(sdir) == swarm_dir
            assert rel == "tools/helper.py"
            assert owner_approved is True
            assert approved_by == commands._CLI_APPROVER
            return {"ok": True, "approved": True, "quarantined": False, "path": rel}

    def _fake_spaces(name: str):
        if name == "resolver":
            return _FakeResolver
        if name == "packs":
            return _FakePacks
        return None

    monkeypatch.setattr(commands, "_spaces_submodule", _fake_spaces)
    monkeypatch.setattr(commands, "_command_cwd", lambda ctx: clean_repo)
    ctx = _FakeCtx(clean_repo)

    listed = commands._pack_text(ctx, "sess-p", "tools")
    assert "tools/helper.py" in listed
    assert "quarantined" in listed
    approved = commands._pack_text(ctx, "sess-p", "approve tools/helper.py")
    assert "Swarm pack tool approved" in approved
    assert "tools/helper.py" in approved
    assert create_flags == [False, False]


def test_doctor_command_surfaces_host_internals_and_abandoned_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeBridge:
        @staticmethod
        def verify_host_internals(*, force: bool = False):
            return {
                "ok": False,
                "compat": "host_internals_drift",
                "missing": ["private_hook_x"],
                "optional_missing": [],
                "force": force,
            }

    class _FakeCancel:
        @staticmethod
        def abandoned_threads():
            return {"sw-1/sess-a": {"reason": "timeout"}}

    def _fake_pkg(pkg: str, name: str):
        if (pkg, name) == ("_runner", "hermes_bridge"):
            return _FakeBridge
        if (pkg, name) == ("_runner", "cancel_steer"):
            return _FakeCancel
        return None

    monkeypatch.setattr(commands, "_pkg_submodule", _fake_pkg)
    ctx = _FakeCtx(REPO_ROOT)

    text = commands._surface_dispatch(ctx, "sess-d", "doctor")
    assert text is not None
    assert "host_internals_drift" in text
    assert "private_hook_x" in text
    assert "abandoned_threads=1" in text
    assert "sw-1/sess-a" in text

    raw_json = commands._surface_dispatch(ctx, "sess-d", "doctor --refresh --json")
    assert raw_json is not None
    data = json.loads(raw_json)
    assert data["ok"] is False
    assert data["host_internals"]["force"] is True
    assert data["abandoned_count"] == 1

    # Goal starting with "doctor" must NOT be hijacked as a command.
    assert commands._surface_dispatch(ctx, "sess-d", "doctor appointment tracker app") is None


def test_v28_rpc_registered_uses_weakset() -> None:
    assert isinstance(commands._V28_RPC_REGISTERED, weakref.WeakSet)


def test_windows_create_no_window_passed_in_commands_and_acp_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, object]] = []

    def _fake_run(cmd, **kwargs):
        seen.append(dict(kwargs))
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    monkeypatch.setattr(commands.os, "name", "nt")
    monkeypatch.setattr(commands.subprocess, "run", _fake_run)
    monkeypatch.setattr(commands.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)

    commands._pr_github_api_call("GET", "repos/example/repo")
    commands._git_origin_slug(tmp_path)
    assert len(seen) == 2
    assert all(k.get("creationflags") == 0x08000000 for k in seen)

    acp_seen: list[dict[str, object]] = []

    def _fake_acp_run(cmd, **kwargs):
        acp_seen.append(dict(kwargs))
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr(acp_worker.os, "name", "nt")
    monkeypatch.setattr(acp_worker.subprocess, "run", _fake_acp_run)
    monkeypatch.setattr(acp_worker.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)

    res = acp_worker.post_turn_verifier_check(
        cwd=str(tmp_path),
        acceptance_cmd="echo ok",
    )
    assert res["ok"] is True
    assert len(acp_seen) == 1
    assert acp_seen[0].get("creationflags") == 0x08000000
