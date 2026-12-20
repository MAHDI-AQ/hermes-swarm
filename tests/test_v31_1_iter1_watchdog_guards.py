"""Iteration 1D Lane 1 tests: Watchdogs, Guards, IaC Guard & Role Policies.

Covers INV-A1..A3, INV-A7, INV-C1 (policy half), INV-S2, INV-S14, and Watchdog BUG-09/10/14.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from pathlib import Path

import pytest

from _kit import load

bus = load("bus")
wd_state = load("_watchdog.state")
wd_discovery = load("_watchdog.discovery")
wd_sweep = load("_watchdog.sweep")
wd_nudges = load("_watchdog.nudges")
wd_service = load("_watchdog.service")
iac_guard = load("_devops.iac_guard")
profiles = load("_policies.profiles")
capability = load("_policies.capability")
storage_paths = load("_guard.storage_paths")
shell_lex = load("_guard.shell_lex")


def _open_scope_db(tmp_path: Path, monkeypatch, project_root: str, *, scope_id: str = "sw-l1", loop_spec: dict | None = None):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hh"))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(tmp_path / "swarm.db"))
    db = str(tmp_path / "swarm.db")
    conn = bus.connect(db)
    spec = {"explicit": True, "project_root": project_root, **(loop_spec or {})}
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session="sess-owner",
        tier="B",
        vision_anchor="test lane 1",
        scope_id=scope_id,
        loop_spec=spec,
    )
    return db, conn


# ---------------------------------------------------------------------------
# INV-A1 & INV-A2: LIFE2-07 greenfield vs vanished + restore auto-resume
# ---------------------------------------------------------------------------


def test_life207_greenfield_subfolder_does_not_pause(tmp_path, monkeypatch):
    missing_gf = tmp_path / "repo" / "ricochet-core"
    db, conn = _open_scope_db(tmp_path, monkeypatch, str(missing_gf))
    try:
        scope = bus.scope_get(conn, "sw-l1")
        now = time.time()
        # Even past scope_grace_s, a folder never observed on disk must NOT pause.
        res = wd_discovery.enforce_workspace_present(
            conn, scope, scope, scope_id="sw-l1", root_id="sw-l1", now_ts=now
        )
        assert res is None
        spec = json.loads(bus.scope_get(conn, "sw-l1")["loop_spec_json"])
        assert not spec.get("suspended")
        wd_st = bus.scope_watchdog_state_get(conn, "sw-l1") or {}
        assert "workspace_missing" not in wd_st
    finally:
        bus.close_pooled(db)


def test_life207_midflight_delete_pauses_and_restore_auto_resumes(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    proj.mkdir()
    db, conn = _open_scope_db(tmp_path, monkeypatch, str(proj))
    try:
        step_id = bus.step_create(conn, "sw-l1", name="coder-1", role_profile="coder")
        # Pass 1: root observed -> stamps root_ever_seen_ts.
        scope = bus.scope_get(conn, "sw-l1")
        assert wd_discovery.enforce_workspace_present(
            conn, scope, scope, scope_id="sw-l1", root_id="sw-l1", now_ts=time.time()
        ) is None
        wd_st = bus.scope_watchdog_state_get(conn, "sw-l1") or {}
        assert float(wd_st.get("root_ever_seen_ts") or 0.0) > 0.0

        # Pass 2: delete folder mid-flight -> MUST pause via LIFE2-07.
        shutil.rmtree(proj)
        scope = bus.scope_get(conn, "sw-l1")
        paused = wd_discovery.enforce_workspace_present(
            conn, scope, scope, scope_id="sw-l1", root_id="sw-l1", now_ts=time.time()
        )
        assert paused is not None and paused["skip"] is True
        assert paused["action"]["reason"] == "paused_workspace_missing"
        spec = json.loads(bus.scope_get(conn, "sw-l1")["loop_spec_json"])
        assert spec.get("suspended") is True
        assert spec.get("suspended_by") == "watchdog"

        # Pass 3: recreate folder -> sweep MUST NOT skip before recovery; auto-resumes!
        proj.mkdir()
        scope = bus.scope_get(conn, "sw-l1")
        acts = wd_sweep._run_scope(
            conn, scope, scope, ctx=None, now_ts=time.time(), rt={}, act_map={}, mono_ages=False
        )
        assert any(a.get("reason") == "workspace_restored" and a.get("resumed") is True for a in acts), acts
        spec_after = json.loads(bus.scope_get(conn, "sw-l1")["loop_spec_json"])
        assert not spec_after.get("suspended")
        assert bus.scope_watchdog_state_get(conn, "sw-l1").get("workspace_missing") is None

        # Negative control: user_stopped=True must NEVER auto-resume on folder restore.
        bus.scope_patch_loop_spec(conn, "sw-l1", {
            "suspended": True,
            "suspended_by": "watchdog",
            "suspend_reason": "paused_workspace_missing",
            "user_stopped": True,
        })
        scope_u = bus.scope_get(conn, "sw-l1")
        assert wd_discovery._is_watchdog_workspace_pause(scope_u) is False
        assert wd_discovery.enforce_workspace_present(
            conn, scope_u, scope_u, scope_id="sw-l1", root_id="sw-l1", now_ts=time.time()
        ) is None
        spec_u = json.loads(bus.scope_get(conn, "sw-l1")["loop_spec_json"])
        assert spec_u.get("suspended") is True
        _ = step_id
    finally:
        bus.close_pooled(db)


def test_life207_runs_after_scope_grace_window(tmp_path, monkeypatch):
    proj = tmp_path / "vanished"
    proj.mkdir()
    db, conn = _open_scope_db(tmp_path, monkeypatch, str(proj))
    try:
        # Stamp root_ever_seen_ts, then delete right after launch (still within grace).
        scope = bus.scope_get(conn, "sw-l1")
        wd_discovery.enforce_workspace_present(
            conn, scope, scope, scope_id="sw-l1", root_id="sw-l1", now_ts=time.time()
        )
        shutil.rmtree(proj)
        scope = bus.scope_get(conn, "sw-l1")
        acts = wd_sweep._run_scope(
            conn, scope, scope, ctx=None, now_ts=float(scope["created_ts"]) + 1.0, rt={}, act_map={}, mono_ages=False
        )
        assert acts == []
        spec = json.loads(bus.scope_get(conn, "sw-l1")["loop_spec_json"])
        assert not spec.get("suspended")
    finally:
        bus.close_pooled(db)


# ---------------------------------------------------------------------------
# INV-A3: _budget_save epoch rollover preserves unrelated watchdog state keys
# ---------------------------------------------------------------------------


def test_watchdog_epoch_rollover_preserves_state_keys(tmp_path, monkeypatch):
    proj = tmp_path / "p"
    proj.mkdir()
    db, conn = _open_scope_db(tmp_path, monkeypatch, str(proj))
    try:
        bus.scope_watchdog_state_set(
            conn,
            "sw-l1",
            {
                "epoch": "old-epoch",
                "targets": {"old-t": {"count": 2}},
                "muted": False,
                "root_ever_seen_ts": 1234.5,
                "workspace_missing": {"root": str(proj)},
                "frozen_notified": ["1"],
                "campaign_epoch": 3,
                "boot_recovery_prompt": 99.0,
                "paused_msg_id": 42,
            },
        )
        wd_state._budget_save(conn, "sw-l1", "new-epoch", "t1", {"count": 1})
        st = bus.scope_watchdog_state_get(conn, "sw-l1")
        assert st["epoch"] == wd_state._epoch_token("new-epoch")
        assert st["targets"] == {"t1": {"count": 1}}
        assert st["root_ever_seen_ts"] == 1234.5
        assert st["workspace_missing"] == {"root": str(proj)}
        assert st["frozen_notified"] == ["1"]
        assert st["campaign_epoch"] == 3
        assert st["boot_recovery_prompt"] == 99.0
        assert st["paused_msg_id"] == 42
    finally:
        bus.close_pooled(db)


# ---------------------------------------------------------------------------
# INV-A7: _delivery_ok does not burn nudge budget on suppressed wakes
# ---------------------------------------------------------------------------


def test_delivery_ok_rejects_suppressed_deferred_deduped_queued():
    ok, rsn = wd_nudges._delivery_ok({"ok": True, "woke": False, "deferred_cooldown": True})
    assert ok is False and "deferred_cooldown" in rsn

    ok2, rsn2 = wd_nudges._delivery_ok({"ok": True, "woke": False, "deduped": True})
    assert ok2 is False and "deduped" in rsn2

    ok3, rsn3 = wd_nudges._delivery_ok({"ok": True, "woke": False, "queued": True})
    assert ok3 is False and "queued" in rsn3

    # Real delivery still counts as delivered.
    assert wd_nudges._delivery_ok({"ok": True, "woke": True}) == (True, "")
    assert wd_nudges._delivery_ok({"ok": True, "woke": False, "steered": True}) == (True, "")


def test_scan_gateway_lease_scopes_handles_special_uri_chars(tmp_path):
    weird = tmp_path / "proj#1%2"
    weird.mkdir()
    db_file = weird / "swarm.db"
    c = sqlite3.connect(str(db_file))
    c.execute("CREATE TABLE scopes (scope_id TEXT, root_swarm_id TEXT, owner_session TEXT, state TEXT, closed_ts REAL)")
    c.execute("CREATE TABLE steps (scope_id TEXT, status TEXT)")
    c.execute("CREATE TABLE roster (scope_id TEXT, state TEXT)")
    c.execute("INSERT INTO scopes VALUES ('sw-u', 'sw-u', 's', 'open', NULL)")
    c.execute("INSERT INTO steps VALUES ('sw-u', 'pending')")
    c.commit()
    c.close()

    found = wd_service._scan_gateway_lease_scopes([str(db_file)])
    assert any(r["scope_id"] == "sw-u" for r in found)


# ---------------------------------------------------------------------------
# INV-S2: IaC guard fixes (Ansible -C/-c, --dry-run=none/false, Windows)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cmd",
    [
        "ansible-playbook site.yml -c ssh",
        "ansible all -m shell -a 'rm -rf /tmp/x' -c local",
        "kubectl apply -f app.yaml --dry-run=none",
        "kubectl delete deploy web --dry-run=false",
        "helm upgrade rel chart --dry-run=false",
        "gcloud compute instances delete vm1 --dry-run=false",
        "aws ec2 terminate-instances --instance-ids i-123 --dry-run=false",
        "echo preview & terraform apply -auto-approve",
        r'cd "C:\infra\" && terraform apply -auto-approve',
        "az.cmd group delete -n prod",
        "gcloud.cmd run deploy svc",
        "terraform.cmd apply -auto-approve",
        "terraform.bat destroy",
        "kubectl.ps1 apply -f prod.yaml",
    ],
)
def test_iac_guard_blocks_bypasses(cmd, monkeypatch):
    if r"C:\infra" in cmd:
        monkeypatch.setattr(os, "name", "nt")
    res = iac_guard.classify_command(cmd)
    assert res["decision"] == "outbox", (cmd, res)


@pytest.mark.parametrize(
    "cmd",
    [
        "ansible-playbook site.yml -C",
        "ansible-playbook site.yml --check",
        "kubectl apply -f app.yaml --dry-run=client",
        "kubectl apply -f app.yaml --dry-run=server",
        "helm upgrade rel chart --dry-run",
        "helm upgrade rel chart --dry-run=true",
        "terraform plan",
    ],
)
def test_iac_guard_allows_real_dry_runs(cmd):
    res = iac_guard.classify_command(cmd)
    assert res["decision"] == "allow", (cmd, res)


# ---------------------------------------------------------------------------
# INV-C1 (policy half) & INV-S14: profiles, capability, storage_paths, shell_lex
# ---------------------------------------------------------------------------


def test_warden_allow_scratch_write_false_and_unknown_role_fail_closed():
    warden = profiles.resolve_role_profile("warden", strict=True)
    assert warden.allow_scratch_write is False
    assert warden.can_write_scratch is False

    verifier = profiles.resolve_role_profile("verifier", strict=True)
    assert verifier.allow_scratch_write is True
    assert verifier.can_write_scratch is True

    typo = profiles.resolve_role_profile("verifer", strict=False)
    assert typo.allow_write_by_default is False
    assert typo.allow_mutating_shell_by_default is False


def test_tool_verb_verdict_and_json_args_coercion():
    assert capability.tool_verb_verdict("run_tests_and_delete") == ("mutating", "delete")
    assert capability.tool_verb_verdict("run_tests") == ("read", "tests")
    assert capability.tool_verb_verdict("cluster_destroy") == ("mutating", "destroy")
    assert capability.tool_verb_verdict("service_rollback") == ("mutating", "rollback")
    assert capability.tool_verb_verdict("pod_drain") == ("mutating", "drain")
    assert capability.tool_verb_verdict("fs_unlink") == ("mutating", "unlink")

    assert capability.is_workspace_write_entry(
        {"name": "custom_mutate", "args": json.dumps({"path": "src/app.py", "content": "x = 1"})}
    ) is True


def test_storage_paths_scratch_spoof_and_cold_enc_prefilter(tmp_path):
    scratch = tmp_path / "scratch" / "coder"
    scratch.mkdir(parents=True)
    # Bare word "coder" in command must NOT count as referencing the scratch directory.
    assert storage_paths._cmd_mentions_own_scratch("echo hello coder world", [scratch]) is False
    assert storage_paths._cmd_mentions_own_scratch(f"python {scratch.as_posix()}/probe.py", [scratch]) is True

    # Benign flags containing -enc/-ec substrings must NOT trigger cold guard scan.
    assert storage_paths._needs_cold_guard_scan("terminal", {"command": "grep -exclude=*.log foo bar"}) is False
    assert storage_paths._needs_cold_guard_scan("terminal", {"command": "python -encoding utf-8 app.py"}) is False
    assert storage_paths._needs_cold_guard_scan("terminal", {"command": "powershell -enc AAAA"}) is True


def test_shell_lex_windows_trailing_backslash_and_backtick_escapes(monkeypatch):
    monkeypatch.setattr(os, "name", "nt")
    segs = shell_lex._split_shell_segments_outside_quotes(r'dir "C:\repo\dir\" && echo ok')
    assert segs == [r'dir "C:\repo\dir\"', "echo ok"]
    assert shell_lex._opaque_backtick('Write-Host "line1`nline2"') is False
    assert shell_lex._opaque_backtick("echo `whoami`") is True


def test_el13_iac_outbox_uses_plugin_data_state_not_plugins_dir(tmp_path, monkeypatch):
    hh = tmp_path / "hh"
    clean_proj = tmp_path / "clean_repo"
    clean_proj.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hh))
    outbox = iac_guard._resolve_outbox_dir(clean_proj)
    norm = str(outbox).replace("\\", "/").lower()
    assert "plugin-data/hermes-swarm/state/" in norm, norm
    assert "/plugins/hermes-swarm/state/" not in norm, norm


def test_watchdog_s4_prefetches_unread_mentions_once_per_scope(tmp_path, monkeypatch):
    proj = tmp_path / "s4proj"
    proj.mkdir()
    db, conn = _open_scope_db(tmp_path, monkeypatch, str(proj), scope_id="sw-s4")
    try:
        for i in range(6):
            cs = f"sess-w-{i}"
            bus.roster_upsert(conn, "sw-s4", cs, role_name=f"coder-{i}", role_profile="coder", state="waiting")
            conn.execute("UPDATE roster SET last_seen_ts=? WHERE scope_id='sw-s4' AND child_session=?", (time.time() - 600, cs))
        conn.commit()
        calls = 0
        orig = bus.unread_mentions_for

        def _counting(*a, **kw):
            nonlocal calls
            calls += 1
            return orig(*a, **kw)

        monkeypatch.setattr(bus, "unread_mentions_for", _counting)
        wd_sweep._run_scope(
            conn,
            bus.scope_get(conn, "sw-s4"),
            bus.scope_get(conn, "sw-s4"),
            ctx=None,
            now_ts=time.time() + 600,
            rt={},
            act_map={},
            mono_ages=False,
        )
        assert calls == 0, f"expected prefetched SQL query (0 per-member calls), got {calls}"
    finally:
        bus.close_pooled(db)

