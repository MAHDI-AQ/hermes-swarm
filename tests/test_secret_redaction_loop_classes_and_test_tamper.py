"""Tests for universal secret redaction, multi-class spin loops, and test-file tamper guard."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from hermes_sdk.hooks import ToolBlock, subagent, tool, turn
from hermes_sdk.testing import FakePolicy, FakeRedaction, FakeServices, TestHost

from hermes_swarm import (
    plugin,
    swarm_resilience,
    swarm_retro,
    swarm_store,
    swarm_verify,
    swarm_workspace,
)


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(["init", "-b", "main"], repo)
    _git(["config", "user.email", "test@example.com"], repo)
    _git(["config", "user.name", "Test User"], repo)
    (repo / "src").mkdir(exist_ok=True)
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "tests" / "test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    _git(["add", "."], repo)
    _git(["commit", "-m", "initial commit"], repo)


def _extract_directive_text(result: object) -> str:
    if result is None:
        return ""
    if isinstance(result, list):
        parts: list[str] = []
        for item in result:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("context") or item.get("message") or item))
            else:
                parts.append(str(getattr(item, "text", item)))
        return "\n".join(parts)
    if isinstance(result, dict):
        return str(result.get("text") or result.get("context") or result.get("message") or result)
    return str(getattr(result, "text", result))


def _has_tool_block(result: object, needle: str = "") -> bool:
    items = result if isinstance(result, list) else [result]
    for item in items:
        msg = ""
        if isinstance(item, ToolBlock):
            msg = item.message
        elif isinstance(item, dict) and item.get("action") == "block":
            msg = str(item.get("message") or "")
        else:
            continue
        if not needle or needle.lower() in msg.lower():
            return True
    return False


def test_redact_secrets_and_values_scrubs_credentials_without_false_positives() -> None:
    pem = "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEowIBAAKCAQEA12345\n-----END RSA PRIVATE KEY-----"
    sample = (
        f"pem={pem} "
        "anthropic=" + "sk-ant-" + "api03-abcdefghijklmnopqrstuvwx "
        "gh=" + "ghp_" + "1234567890abcdefghijklmnopqrstuv "
        "aws=" + "AKIA" + "IOSFODNN7EXAMPLE "
        "google=" + "AIza" + "SyA1234567890abcdefghijklmnop "
        "slack=" + "xoxb-" + "1234567890-abcdef123456 "
        "Authorization: Bearer abcdefghijklmnopqrstuvwx1234 "
        "api_key=super_secret_value_123 "
        "commit=a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2 "
        "token_count=500 "
        "status=completed"
    )
    scrubbed = swarm_resilience.redact_secrets(sample)
    assert "MIIEowIBAAKCAQEA12345" not in scrubbed
    assert "sk-ant-api03-" not in scrubbed
    assert "ghp_1234567890" not in scrubbed
    assert "AKIAIOSFODNN7EXAMPLE" not in scrubbed
    assert "AIzaSyA1234567890" not in scrubbed
    assert "xoxb-1234567890" not in scrubbed
    assert "abcdefghijklmnopqrstuvwx1234" not in scrubbed
    assert "super_secret_value_123" not in scrubbed
    assert "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2" in scrubbed
    assert "token_count=500" in scrubbed
    assert "status=completed" in scrubbed
    assert "api_key=<redacted>" in scrubbed

    nested = swarm_resilience.redact_value(
        {
            "summary": "ok",
            "nested": ["Bearer abcdefghijklmnopqrstuvwx1234", {"password": "my-secret-password"}],
            "count": 42,
        }
    )
    assert nested["nested"][0] == "Bearer <redacted>"
    assert nested["nested"][1]["password"] == "<redacted>"
    assert nested["count"] == 42


def test_persisted_outputs_redact_secrets_end_to_end(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    fake_secret = "sk-ant-" + "api03-SECRETTOKEN1234567890abcdef"
    fake_gh = "ghp_" + "SECRETGITHUBTOKEN1234567890abcdef"

    services = FakeServices(session_id="sess-redact", cwd=repo)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": f"Update app without leaking {fake_secret}",
                "workspace_root": str(repo),
                "packets": [
                    {
                        "worker_id": "w1",
                        "role": "coder",
                        "goal": "Update src/app.py",
                        "owned_paths": ["src/app.py"],
                    }
                ],
            },
        )
        rid = plan["run_id"]
        store = swarm_store.get_store(services)
        host.call_tool("swarm_dispatch", {"run_id": rid})
        wt_path = Path(store.get_packet(rid, "w1")["workspace_path"])
        (wt_path / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")

        sub = host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "w1",
                "status": "completed",
                "summary": f"Updated app using {fake_secret}",
                "detailed_report": f"Command output leaked token={fake_gh}",
                "risks_or_blockers": [f"Rotate api_key={fake_secret}"],
                "outbox_actions": [
                    {
                        "action_type": "notify",
                        "summary": f"Send alert with {fake_secret}",
                        "payload": {"auth": f"Bearer {fake_gh}"},
                    }
                ],
            },
        )
        assert sub["ok"] is True
        report_file = repo / sub["result"]["artifact_report_path"]
        report_text = report_file.read_text(encoding="utf-8")
        assert fake_secret not in report_text
        assert fake_gh not in report_text
        assert "<redacted>" in report_text

        outbox = store.list_outbox_items(rid)
        assert len(outbox) == 1
        assert fake_secret not in outbox[0]["summary"]
        assert fake_gh not in json.dumps(outbox[0]["payload"])

        integ = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True})
        assert integ["ok"] is True
        handover_text = (repo / ".swarm" / "artifacts" / rid / "HANDOVER.md").read_text(encoding="utf-8")
        assert fake_secret not in handover_text
        if integ.get("proof_capsule_path"):
            capsule_text = (repo / integ["proof_capsule_path"]).read_text(encoding="utf-8")
            assert fake_secret not in capsule_text

        _git(["checkout", "-b", "branch-secret"], repo)
        (repo / "src" / "app.py").write_text(f"API_KEY = '{fake_secret}'\n", encoding="utf-8")
        _git(["add", "src/app.py"], repo)
        _git(["commit", "--no-verify", "-m", "add secret line"], repo)
        _git(["checkout", "main"], repo)
        patch_rel = swarm_workspace.write_conflict_patch(
            repo, rid, "w-sec", "main", "branch-secret", ["src/app.py"]
        )
        patch_text = (repo / patch_rel).read_text(encoding="utf-8")
        assert fake_secret not in patch_text
        assert "<redacted>" in patch_text


def test_multi_class_spin_detector_cycle_near_repeat_and_stagnation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    services = FakeServices(session_id="sess-spin-v102", cwd=repo)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Spin loop classification checks",
                "workspace_root": str(repo),
                "packets": [
                    {"worker_id": "w_cyc", "role": "coder", "goal": "Cycle test", "owned_paths": ["src/app.py"]},
                    {"worker_id": "w_near", "role": "coder", "goal": "Near test", "owned_paths": ["src/app.py"]},
                    {"worker_id": "w_stag", "role": "coder", "goal": "Stag test", "owned_paths": ["src/app.py"]},
                ],
            },
        )
        rid = plan["run_id"]
        store = swarm_store.get_store(services)
        pid_by_wid = {p["worker_id"]: p["packet_id"] for p in store.list_packets(rid)}

        # 1. Period-2 cycle: A, B, A, B -> nudge; A, B -> hard ToolBlock.
        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-spin-v102",
                "child_session_id": "c-cyc",
                "child_subagent_id": "s1",
                "child_role": "coder",
                "child_goal": f"[pkt:{pid_by_wid['w_cyc']}] cycle",
            },
        )
        seq_ab = [
            ("pytest tests/a.py", "AssertionError alpha failure"),
            ("pytest tests/b.py", "RuntimeError beta failure"),
        ]
        for _ in range(2):
            for cmd, err in seq_ab:
                host.fire_hook(
                    tool.finished,
                    {"session_id": "c-cyc", "tool_name": "terminal", "args": {"command": cmd}, "result": {"ok": False, "error": err}},
                )
        row_cyc = store.get_child_session("c-cyc")
        assert row_cyc["spin_kind"] == "cycle"
        assert row_cyc["repeat_fp_count"] == 2
        nudge = _extract_directive_text(
            host.fire_hook(turn.before_start, {"session_id": "c-cyc", "user_message": "go", "conversation_history": [], "is_first_turn": False})
        )
        assert "Cyclic Error Loop" in nudge

        # Third cycle triggers hard ToolBlock.
        for cmd, err in seq_ab:
            host.fire_hook(
                tool.finished,
                {"session_id": "c-cyc", "tool_name": "terminal", "args": {"command": cmd}, "result": {"ok": False, "error": err}},
            )
        blk = host.fire_hook(
            tool.before_call,
            {"session_id": "c-cyc", "tool_name": "terminal", "args": {"command": "pytest"}},
        )
        assert _has_tool_block(blk, "cycle")

        # 2. Near-repeat (Jaccard >= 0.85 with slightly varied token).
        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-spin-v102",
                "child_session_id": "c-near",
                "child_subagent_id": "s2",
                "child_role": "coder",
                "child_goal": f"[pkt:{pid_by_wid['w_near']}] near",
            },
        )
        base_err = "ModuleNotFoundError missing dependency package alpha beta gamma delta epsilon zeta"
        for idx in range(3):
            err = f"{base_err} variant{idx}"
            host.fire_hook(
                tool.finished,
                {
                    "session_id": "c-near",
                    "tool_name": "terminal",
                    "args": {"command": "pytest src/app.py"},
                    "result": {"ok": False, "error": err},
                },
            )
        row_near = store.get_child_session("c-near")
        assert row_near["spin_kind"] == "near_repeat"
        assert row_near["repeat_fp_count"] == 3
        near_nudge = _extract_directive_text(
            host.fire_hook(turn.before_start, {"session_id": "c-near", "user_message": "go", "conversation_history": [], "is_first_turn": False})
        )
        assert "Near-Duplicate" in near_nudge

        # 3. Stagnation: 12 consecutive non-write calls trigger advisory nudge; write resets it.
        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-spin-v102",
                "child_session_id": "c-stag",
                "child_subagent_id": "s3",
                "child_role": "coder",
                "child_goal": f"[pkt:{pid_by_wid['w_stag']}] stag",
            },
        )
        for _ in range(12):
            host.fire_hook(
                tool.finished,
                {"session_id": "c-stag", "tool_name": "read_file", "args": {"path": "src/app.py"}, "result": {"ok": True}},
            )
        row_stag = store.get_child_session("c-stag")
        assert row_stag["spin_kind"] == "stagnation"
        assert row_stag["stagnation_steps"] == 12
        stag_nudge = _extract_directive_text(
            host.fire_hook(turn.before_start, {"session_id": "c-stag", "user_message": "go", "conversation_history": [], "is_first_turn": False})
        )
        assert "No File Progress" in stag_nudge
        host.fire_hook(
            tool.finished,
            {"session_id": "c-stag", "tool_name": "edit_file", "args": {"path": "src/app.py"}, "result": {"ok": True}},
        )
        row_reset = store.get_child_session("c-stag")
        assert row_reset["stagnation_steps"] == 0
        assert row_reset["spin_kind"] == ""


def test_protected_test_file_tamper_guard_by_posture_and_ownership(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    assert swarm_verify.is_protected_test_tamper("tests/test_app.py", ["."], "strict", "work") is not None
    assert swarm_verify.is_protected_test_tamper("src/app.spec.ts", ["**/*"], "adversarial", "work") is not None
    assert swarm_verify.is_protected_test_tamper("tests/test_app.py", ["tests/"], "strict", "work") is None
    assert swarm_verify.is_protected_test_tamper("tests/test_app.py", ["."], "standard", "work") is None
    assert swarm_verify.is_protected_test_tamper("src/app.py", ["."], "strict", "work") is None

    services = FakeServices(session_id="sess-tamper", cwd=repo)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Strict posture test tamper guard",
                "workspace_root": str(repo),
                "posture": "strict",
                "packets": [
                    {"worker_id": "w_broad", "role": "coder", "goal": "Edit src only", "owned_paths": ["."]},
                    {"worker_id": "w_test", "role": "tester", "goal": "Edit tests", "owned_paths": ["tests/"]},
                ],
            },
        )
        rid = plan["run_id"]
        store = swarm_store.get_store(services)
        host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})
        pid_by_wid = {p["worker_id"]: p["packet_id"] for p in store.list_packets(rid)}

        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-tamper",
                "child_session_id": "c-broad",
                "child_subagent_id": "s1",
                "child_role": "coder",
                "child_goal": f"[pkt:{pid_by_wid['w_broad']}] broad",
            },
        )
        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-tamper",
                "child_session_id": "c-test",
                "child_subagent_id": "s2",
                "child_role": "tester",
                "child_goal": f"[pkt:{pid_by_wid['w_test']}] tests",
            },
        )

        blocked = host.fire_hook(
            tool.before_call,
            {"session_id": "c-broad", "tool_name": "edit_file", "args": {"path": "tests/test_app.py"}},
        )
        assert _has_tool_block(blocked, "tamper guard")

        allowed_src = host.fire_hook(
            tool.before_call,
            {"session_id": "c-broad", "tool_name": "edit_file", "args": {"path": "src/app.py"}},
        )
        assert not _has_tool_block(allowed_src)

        allowed_test = host.fire_hook(
            tool.before_call,
            {"session_id": "c-test", "tool_name": "edit_file", "args": {"path": "tests/test_app.py"}},
        )
        assert not _has_tool_block(allowed_test)


def test_sdk_first_redaction_uses_services_and_falls_back(tmp_path: Path) -> None:
    custom_secret = "opaque-profile-marker-9f8e7d6c5b"
    fake_sk = "sk-ant-" + "api03-FALLBACKTOKEN1234567890abcd"
    services = FakeServices(
        session_id="sess-sdk-redact",
        cwd=tmp_path,
        redaction=FakeRedaction(registered=[custom_secret]),
    )
    scrubbed = swarm_resilience.redact_secrets(
        f"note={custom_secret} key={fake_sk}",
        services=services,
    )
    assert custom_secret not in scrubbed
    assert fake_sk not in scrubbed
    assert "note=<redacted>" in scrubbed
    assert "key=<redacted>" in scrubbed

    nested = swarm_resilience.redact_value(
        {"msg": f"leaked {custom_secret}", "password": "pw-value", "items": [custom_secret]},
        services=services,
    )
    assert nested["msg"] == "leaked <redacted>"
    assert nested["password"] == "<redacted>"
    assert nested["items"] == ["<redacted>"]

    class _BrokenRedaction:
        def redact(self, text: str) -> str:
            raise RuntimeError("boom")

        def redact_value(self, value: object) -> object:
            raise RuntimeError("boom")

    class _BrokenServices:
        redaction = _BrokenRedaction()

    fallback = swarm_resilience.redact_secrets(f"key={fake_sk}", services=_BrokenServices())
    assert fake_sk not in fallback
    assert "<redacted>" in fallback
    fallback_val = swarm_resilience.redact_value(
        {"secret": "supersecret", "note": fake_sk},
        services=_BrokenServices(),
    )
    assert fallback_val["secret"] == "<redacted>"
    assert fake_sk not in fallback_val["note"]


def test_sdk_redaction_threaded_through_submit_outbox_handover_and_capsule(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    custom_secret = "internal-custom-credential-44aabbcc"
    services = FakeServices(
        session_id="sess-sdk-e2e",
        cwd=repo,
        redaction=FakeRedaction(registered=[custom_secret]),
    )
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": f"Deliver feature avoiding {custom_secret}",
                "workspace_root": str(repo),
                "packets": [
                    {
                        "worker_id": "w1",
                        "role": "coder",
                        "goal": "Update src/app.py",
                        "owned_paths": ["src/app.py"],
                    }
                ],
            },
        )
        rid = plan["run_id"]
        store = swarm_store.get_store(services)
        host.call_tool("swarm_dispatch", {"run_id": rid})
        wt_path = Path(store.get_packet(rid, "w1")["workspace_path"])
        (wt_path / "src" / "app.py").write_text("VALUE = 3\n", encoding="utf-8")

        sub = host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "w1",
                "status": "failed",
                "summary": f"Failed with {custom_secret}",
                "detailed_report": f"Trace contained {custom_secret}",
                "risks_or_blockers": [f"Rotate {custom_secret}"],
                "outbox_actions": [
                    {
                        "action_type": "notify",
                        "summary": f"Ping about {custom_secret}",
                        "payload": {"blob": f"val={custom_secret}"},
                    }
                ],
            },
        )
        assert sub["ok"] is True
        assert custom_secret not in sub["result"]["summary"]
        assert "<redacted>" in sub["result"]["summary"]
        report_text = (repo / sub["result"]["artifact_report_path"]).read_text(encoding="utf-8")
        assert custom_secret not in report_text
        assert "<redacted>" in report_text

        outbox = store.list_outbox_items(rid)
        assert len(outbox) == 1
        assert custom_secret not in outbox[0]["summary"]
        assert custom_secret not in json.dumps(outbox[0]["payload"])

        handover_text = (repo / ".swarm" / "artifacts" / rid / "HANDOVER.md").read_text(encoding="utf-8")
        assert custom_secret not in handover_text
        assert "<redacted>" in handover_text


def test_read_landmines_context_uses_sanitize_memory_context(tmp_path: Path, monkeypatch) -> None:
    landmines = tmp_path / ".swarm" / "LANDMINES.md"
    landmines.parent.mkdir(parents=True, exist_ok=True)
    fake_sk = "sk-ant-" + "api03-abcdefghijklmnopqrstuvwx"
    landmines.write_text(
        f"Avoid https://deploy:s3cr3tpass@example.com/hook and watch for {fake_sk}\n",
        encoding="utf-8",
    )
    out = swarm_retro.read_landmines_context(tmp_path)
    assert out.startswith("Project Landmines (advisory):\n")
    assert "s3cr3tpass" not in out
    assert "abcdefghijklmnopqrstuvwx" not in out

    import hermes_sdk.context as sdk_ctx

    seen: list[str] = []

    def _fake_sanitize(raw: str) -> str:
        seen.append(raw)
        return raw.replace("INJECTION_MARKER", "[neutralized]")

    monkeypatch.setattr(sdk_ctx, "sanitize_memory_context", _fake_sanitize)
    landmines.write_text("Note: INJECTION_MARKER keep builds deterministic", encoding="utf-8")
    sanitized = swarm_retro.read_landmines_context(tmp_path)
    assert seen == ["Note: INJECTION_MARKER keep builds deterministic"]
    assert "INJECTION_MARKER" not in sanitized
    assert "[neutralized]" in sanitized


def test_host_write_policy_blocks_child_edit_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / "src" / "other.py").write_text("OTHER = 1\n", encoding="utf-8")
    _git(["add", "src/other.py"], repo)
    _git(["commit", "-m", "add other"], repo)

    denied_target = str((repo / "src" / "app.py").resolve())
    services = FakeServices(
        session_id="sess-policy",
        cwd=repo,
        policy=FakePolicy(denied_writes={denied_target}),
    )
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Respect host write policy",
                "workspace_root": str(repo),
                "packets": [
                    {
                        "worker_id": "w_pol",
                        "role": "coder",
                        "goal": "Edit src files",
                        "owned_paths": ["src/"],
                    }
                ],
            },
        )
        rid = plan["run_id"]
        store = swarm_store.get_store(services)
        host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})
        pid = store.list_packets(rid)[0]["packet_id"]

        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-policy",
                "child_session_id": "c-pol",
                "child_subagent_id": "sp1",
                "child_role": "coder",
                "child_goal": f"[pkt:{pid}] edit",
            },
        )

        blocked = host.fire_hook(
            tool.before_call,
            {"session_id": "c-pol", "tool_name": "edit_file", "args": {"path": "src/app.py"}},
        )
        assert _has_tool_block(blocked, "Host write policy denied")

        allowed = host.fire_hook(
            tool.before_call,
            {"session_id": "c-pol", "tool_name": "edit_file", "args": {"path": "src/other.py"}},
        )
        assert not _has_tool_block(allowed)
