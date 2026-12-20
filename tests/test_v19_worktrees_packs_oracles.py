"""v19.0.0 Git Worktrees, 11 DomainPacks, 4-Tier Guardrails, SHA-256 Audit Chain, Oracle Custody & Tournaments Suite."""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

PLUGIN_DIR = pathlib.Path(__file__).resolve().parents[1]
DESKTOP_DIR = PLUGIN_DIR / "desktop"
HERMES_AGENT_DIR = next(
    (p for p in [PLUGIN_DIR.parent / "hermes-agent", pathlib.Path.home() / "AppData/Local/hermes/hermes-agent"] if (p / "hermes_cli").is_dir()),
    None,
)


class _DummyCtx:
    def __init__(self, session_id: str = "sess_v19_pri", cwd: pathlib.Path | None = None) -> None:
        self.session_id = session_id
        self.cwd = str(cwd or pathlib.Path.cwd())
        self.tools: list[dict] = []
        self.hooks: dict[str, list] = {}
        self.commands: dict[str, dict] = {}
        self.middlewares: dict[str, list] = {}

    def register_tool(self, *, name, description="", parameters=None, handler=None, schema=None, **_kw):
        self.tools.append({"name": name, "description": description, "parameters": parameters, "schema": schema, "handler": handler})

    def register_hook(self, event, fn):
        self.hooks.setdefault(event, []).append(fn)

    def register_command(self, name, handler, description="", args_usage="", **_kw):
        self.commands[name] = {"handler": handler, "description": description, "args_usage": args_usage}

    def register_middleware(self, kind, fn, **_kw):
        self.middlewares.setdefault(kind, []).append(fn)

    def register_skill(self, *_a, **_kw):
        return None


def _call_tool(ctx: _DummyCtx, name: str, args: dict, session_id: str | None = None) -> dict:
    for t in ctx.tools:
        if t["name"] == name:
            raw = t["handler"](args, session_id=session_id or ctx.session_id)
            return json.loads(raw) if isinstance(raw, str) else raw
    raise KeyError(f"Tool not registered: {name}")


@pytest.fixture()
def v19_env(tmp_path, monkeypatch):
    from _kit import load as _kit_load; init = _kit_load("__init__")
    from _kit import load as _kit_load; bus = _kit_load("bus"); loop_driver = _kit_load("loop_driver"); tools = _kit_load("tools"); watchdog = _kit_load("watchdog")

    local_app = tmp_path / "LocalAppData"
    hh_dir = local_app / "hermes"
    hh_dir.mkdir(parents=True, exist_ok=True)
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("HERMES_HOME", str(hh_dir))
    monkeypatch.setenv("HERMES_SESSION_ID", "sess_v19_pri")
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SESSION_KEY", raising=False)
    monkeypatch.chdir(ws_dir)
    loop_driver.reset_runtime_for_start()
    ctx = _DummyCtx("sess_v19_pri", cwd=ws_dir)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    yield hh_dir, ws_dir, ctx
    watchdog.stop(timeout_s=2.0)
    bus.close_pooled(bus.db_path_for_owner("sess_v19_pri"))


def test_v19_lockstep_15_settings_domain_packs_and_refs(v19_env):
    from _kit import load as _kit_load; init = _kit_load("__init__")
    from _kit import load as _kit_load; bus = _kit_load("bus"); domain_packs = _kit_load("domain_packs")

    _hh, _ws, _ctx = v19_env

    # 1. Version lockstep
    ver = init._read_plugin_yaml_version()
    assert init.VERSION == ver and bus.VERSION == ver
    manifest_txt = (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")
    swarm_txt = (PLUGIN_DIR / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")
    coop_txt = (PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md").read_text(encoding="utf-8")
    desktop_js = (DESKTOP_DIR / "plugin.js").read_text(encoding="utf-8")
    assert f'version: "{ver}"' in manifest_txt
    assert f'version: "{ver}"' in swarm_txt
    assert f'version: "{ver}"' in coop_txt
    assert f"PLUGIN_VERSION_FALLBACK = '{ver}'" in desktop_js

    # 2. references/worktrees-and-oracles.md exists & 15 config_schema keys parse cleanly
    ref_p = PLUGIN_DIR / "skills" / "swarm" / "references" / "worktrees-and-oracles.md"
    assert ref_p.is_file() and ref_p.stat().st_size > 200
    if HERMES_AGENT_DIR is not None and str(HERMES_AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(HERMES_AGENT_DIR))
    try:
        from hermes_cli.plugins_manifest import parse_manifest_file
    except ImportError:
        parse_manifest_file = None
    if parse_manifest_file is not None:
        m = parse_manifest_file(PLUGIN_DIR / "plugin.yaml", PLUGIN_DIR, "user", "")
        assert set(m.config_schema.keys()) == set(init._RUNTIME_CONFIG_DEFAULTS.keys())
        assert {"isolation_mode", "tier3_overnight_policy", "oracle_anti_tamper"} <= set(m.config_schema.keys())

    # 3. All 11 built-in DomainPacks + auto_detect_domain_pack
    packs = domain_packs.list_domain_packs()
    pack_ids = {p["id"] for p in packs}
    expected_ids = {
        "software", "science.lit", "quant.ml", "legal.compliance", "strategy.product",
        "creative.studio", "ops.sre", "edu.curriculum", "l10n.global", "hw.engineering", "exec.cos",
    }
    assert expected_ids <= pack_ids
    assert domain_packs.auto_detect_domain_pack("Synthesize clinical trial literature citations")["id"] == "science.lit"
    assert domain_packs.auto_detect_domain_pack("Audit NDA contract compliance clauses")["id"] == "legal.compliance"


def test_v19_git_worktree_secret_filter_merge_queue_and_cleanup(v19_env):
    from _kit import load as _kit_load; bus = _kit_load("bus"); loop_driver = _kit_load("loop_driver")

    hh_dir, ws_dir, ctx = v19_env

    # Initialize real git repo in ws_dir with .env secret & .worktreeinclude
    subprocess.run(["git", "init"], cwd=ws_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=ws_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=ws_dir, check=True, capture_output=True)
    (ws_dir / "app.py").write_text("x = 1\n", encoding="utf-8")
    (ws_dir / ".env").write_text("SECRET=do_not_copy\n", encoding="utf-8")
    (ws_dir / "config.sample.json").write_text('{"ok": true}\n', encoding="utf-8")
    (ws_dir / ".worktreeinclude").write_text(".env\nconfig.sample.json\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py", "config.sample.json", ".worktreeinclude"], cwd=ws_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=ws_dir, check=True, capture_output=True)
    base_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ws_dir, check=True, capture_output=True, text=True).stdout.strip()

    bus_root = hh_dir / "plugin-data" / "swarm-bus"
    wt = loop_driver.provision_worker_worktree(ws_dir, bus_root, "sw-v19-wt", "coder-1", base_sha)
    assert wt["ok"] is True
    wt_path = pathlib.Path(wt["worktree_path"])
    assert wt_path.is_dir()
    assert not (wt_path / ".env").exists()  # secret filtered
    assert (wt_path / "config.sample.json").exists()

    # Commit a change inside worktree & rebase onto integrate branch via merge_queue
    (wt_path / "feature.py").write_text("y = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "feature.py"], cwd=wt_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "feat"], cwd=wt_path, check=True, capture_output=True)

    _call_tool(ctx, "hive_scope", {"action": "open", "scope_id": "sw-v19-wt", "vision_anchor": "WT test", "force": True})
    db = bus.db_path_for_owner("sess_v19_pri")
    conn = bus.connect(db)
    try:
        st_id = bus.step_create(conn, "sw-v19-wt", "coder-1", role_profile="coder")
        rb = loop_driver.enqueue_and_rebase_worktree(
            conn, "sw-v19-wt", st_id, "coder-1", wt["branch_name"], str(wt_path), str(ws_dir), str(bus_root), base_sha
        )
        assert rb["ok"] is True and rb["state"] == "merged"
        mq = bus.merge_queue_list(conn, "sw-v19-wt")
        assert len(mq) == 1 and mq[0]["state"] == "merged"
    finally:
        bus.close_pooled(db)

    cl = loop_driver.cleanup_scope_worktrees(ws_dir, bus_root, "sw-v19-wt")
    assert cl["ok"] is True and not wt_path.exists()


def test_v19_audit_chain_tier3_approvals_oracle_and_tournaments(v19_env):
    from _kit import load as _kit_load; init = _kit_load("__init__")
    from _kit import load as _kit_load; bus = _kit_load("bus"); policies = _kit_load("policies")

    hh_dir, ws_dir, ctx = v19_env
    _call_tool(ctx, "hive_scope", {"action": "open", "scope_id": "sw-v19-gov", "vision_anchor": "Governance", "force": True})
    db = bus.db_path_for_owner("sess_v19_pri")
    conn = bus.connect(db)
    try:
        # 1. Audit chain SHA-256 + receipt + denial spike + SQL tamper detection
        receipt_p = hh_dir / "receipts" / "epoch1.jsonl"
        for i in range(5):
            bus.audit_append(conn, "sw-v19-gov", actor_session="sess_w1", role="coder", event_type="pre_tool_call", tool_name="terminal", decision="block", reason="denied", receipt_path=receipt_p)
        ver_ok = bus.audit_verify(conn, "sw-v19-gov", receipt_path=receipt_p)
        assert ver_ok["verified"] is True and ver_ok["entries"] == 5
        assert "possible_prompt_injection" not in ver_ok["anomalies"]
        assert any("possible_prompt_injection" in str(a) for a in ver_ok["behavioral_alerts"])

        # Tamper with entry #3 in SQL
        conn.execute("UPDATE audit_chain SET reason='tampered' WHERE seq=3")
        conn.commit()
        ver_bad = bus.audit_verify(conn, "sw-v19-gov")
        assert ver_bad["verified"] is False and ver_bad["broken_seq"] == 3

        # Reset chain for API test
        conn.execute("DELETE FROM audit_chain")
        conn.commit()
        bus.audit_append(conn, "sw-v19-gov", actor_session="sess_v19_pri", role="primary", event_type="scope.open", decision="allow")

        # 2. 4-Tier Parameter-Bound Approval Gates: interactive approve vs overnight queue
        entry = [{"name": "terminal", "tool_name": "terminal", "is_shell": True, "cmd": "git push --force origin main", "args_dict": {"command": "git push --force origin main"}, "targets": []}]
        gate_int = init._check_tier3_gate(conn, "sess_v19_pri", (str(db), "sw-v19-gov"), "sw-v19-gov", entry, role_profile="coder")
        assert gate_int is not None and gate_int["action"] == "approve" and gate_int["rule_key"].startswith("swarm:tier3:")

        # Overnight campaign -> fail-closed block + pending_external_actions queue
        bus.campaign_open(conn, scope_id="sw-v19-gov", owner_session="sess_v19_pri", goal="Overnight", mode="overnight")
        gate_ovn = init._check_tier3_gate(conn, "sess_v19_pri", (str(db), "sw-v19-gov"), "sw-v19-gov", entry, role_profile="coder")
        assert gate_ovn is not None and gate_ovn["action"] == "block"
        pending = bus.pending_action_list(conn, "sw-v19-gov", status="pending")
        assert len(pending) == 1
        act_id = pending[0]["id"]

        # 3. Oracle custody anti-tamper guard
        oracle_f = ws_dir / "oracles" / "test_gate.py"
        oracle_f.parent.mkdir(parents=True, exist_ok=True)
        oracle_f.write_text("def test_ok():\n    assert 1 == 1\n", encoding="utf-8")
        sc = bus.scope_get(conn, "sw-v19-gov")
        tamper_msg = init._oracle_tamper_reason(
            conn, sc, "sw-v19-gov", "patch",
            {"path": str(oracle_f), "old_string": "assert 1 == 1", "new_string": "@pytest.mark.skip\n    pass"},
            [str(oracle_f)], is_mut_shell=False, base_cwd=str(ws_dir), project_root=str(ws_dir),
        )
        assert tamper_msg is not None and "oracle" in tamper_msg.lower()

        # 4. Sycophancy guard + citation oracle + adopt_winner + ab_swap + cross-family judge
        st_work = bus.step_create(conn, "sw-v19-gov", "coder-a", role_profile="coder")
        conn.execute("UPDATE steps SET status='done', child_session='sess_c_a' WHERE scope_id=? AND step_id=?", ("sw-v19-gov", st_work))
        conn.commit()
        bus.roster_upsert(conn, "sw-v19-gov", "sess_c_a", role_name="coder-a", role_profile="coder", state="done")
        st_ver = bus.step_create(conn, "sw-v19-gov", "verifier-a", role_profile="verifier")
        conn.execute("UPDATE steps SET status='active', child_session='sess_v_a' WHERE scope_id=? AND step_id=?", ("sw-v19-gov", st_ver))
        conn.commit()
        bus.roster_upsert(conn, "sw-v19-gov", "sess_v_a", role_name="verifier-a", role_profile="verifier", state="active")
        conn.commit()
        syc = _call_tool(ctx, "hive_submit", {"outcome": "pass", "target": str(st_work), "summary": "LGTM"}, session_id="sess_v_a")
        assert syc["ok"] is False and syc["error_code"] == "sycophancy_guard"

        # Citation oracle
        conn.execute("UPDATE scopes SET oracle_manifest_json=? WHERE scope_id=?", (json.dumps({"oracle_type": "citations"}), "sw-v19-gov"))
        conn.commit()
        st_res = bus.step_create(conn, "sw-v19-gov", "res-a", role_profile="researcher")
        conn.execute("UPDATE steps SET status='active', child_session='sess_r_a' WHERE scope_id=? AND step_id=?", ("sw-v19-gov", st_res))
        conn.commit()
        bus.roster_upsert(conn, "sw-v19-gov", "sess_r_a", role_name="res-a", role_profile="researcher", state="active")
        conn.commit()
        cit_fail = _call_tool(ctx, "hive_submit", {"outcome": "done", "summary": "Paper summary", "claims": [{"text": "Claim 1", "source": ""}]}, session_id="sess_r_a")
        assert cit_fail["ok"] is False and cit_fail["error_code"] == "citation_oracle_failed"

        # Tournament adopt_winner
        s_r1 = bus.step_create(conn, "sw-v19-gov", "race-1", role_profile="coder", race_group="rg-auth")
        s_r2 = bus.step_create(conn, "sw-v19-gov", "race-2", role_profile="coder", race_group="rg-auth")
        win = _call_tool(ctx, "hive_task", {"action": "adopt_winner", "scope_id": "sw-v19-gov", "race_group": "rg-auth", "winner_step_id": s_r1})
        assert win["ok"] is True and bus.step_get(conn, "sw-v19-gov", s_r2)["status"] == "skipped"

        # Cross-family judge routing & ab_swap review
        assert policies.infer_model_family("google/gemini-3-pro") == "gemini"
        assert policies.select_cross_family_judge_model("gemini", ["google/gemini-3-pro", "anthropic/claude-sonnet-4"]) == "anthropic/claude-sonnet-4"
        rev = _call_tool(ctx, "hive_review", {"action": "open", "scope_id": "sw-v19-gov", "artifact_ref": "diff:1", "ab_swap": True})
        assert rev["ok"] is True
    finally:
        bus.close_pooled(db)

    # 5. Dashboard GET /audit/verify & POST /approvals/resolve (403 non-owner + 200 owner approve)
    from _kit import load as _kit_load; plugin_api = _kit_load("dashboard.plugin_api")
    app = FastAPI()
    app.include_router(plugin_api.router)
    from _kit import authed_app

    # The gateway authenticates the caller and attaches request.state.session; a bare
    # TestClient has no such seam, so simulate it for authenticated mutations.
    client = TestClient(authed_app(app))

    assert _call_tool(ctx, "hive_scope", {"action": "audit_verify", "scope_id": "sw-v19-gov"})["verified"] is True
    r_aud = client.get("/audit/verify", params={"swarm": "sw-v19-gov", "viewer": "sess_v19_pri"})
    assert r_aud.status_code == 200 and r_aud.json()["verified"] is True

    r_403 = client.post(
        "/approvals/resolve",
        json={"swarm": "sw-v19-gov", "id": act_id, "action": "approve", "viewer": "sess_intruder", "stored_session": "sess_v19_pri"},
        headers={"x-hermes-session": "sess_intruder"},
    )
    assert r_403.status_code == 403

    # SEC-02: the owner may not approve an action it filed itself, so the happy path uses a
    # teammate's queued action (the realistic approver/actor split).
    _c19 = bus.connect(db)
    try:
        teammate_pending = bus.pending_action_enqueue(
            _c19,
            "sw-v19-gov",
            actor_session="sess_v19_worker",
            tool_name="terminal",
            args_json=json.dumps({"command": "git push origin main"}),
            args_sha256="5" * 64,
            tier=3,
            reason="teammate git push",
        )
        teammate_id = int(teammate_pending["id"])
    finally:
        _c19.close()

    r_self = client.post("/approvals/resolve", json={"swarm": "sw-v19-gov", "id": act_id, "action": "approve", "viewer": "sess_v19_pri"})
    assert r_self.status_code == 403 and "self-approval" in r_self.json()["error"]

    r_ok = client.post("/approvals/resolve", json={"swarm": "sw-v19-gov", "id": teammate_id, "action": "approve", "viewer": "sess_v19_pri"})
    assert r_ok.status_code == 200 and r_ok.json()["ok"] is True
