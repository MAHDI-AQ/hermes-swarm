"""v21.0.0 Worktree CWD-Safe Shell, Venv Read-Only QA, Auto-Handback, 3-Tier QA & Zero-Turn Integration Suite."""
from __future__ import annotations

import json
import pathlib
import subprocess
import time

import pytest

PLUGIN_DIR = pathlib.Path(__file__).resolve().parents[1]
DESKTOP_DIR = PLUGIN_DIR / "desktop"


class _DummyCtx:
    def __init__(self, session_id: str = "sess_v21_pri", cwd: pathlib.Path | None = None) -> None:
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
def v21_env(tmp_path, monkeypatch):
    from _kit import load as _kit_load; init = _kit_load("__init__")
    from _kit import load as _kit_load; bus = _kit_load("bus"); loop_driver = _kit_load("loop_driver"); tools = _kit_load("tools"); watchdog = _kit_load("watchdog")

    local_app = tmp_path / "LocalAppData"
    hh_dir = local_app / "hermes"
    hh_dir.mkdir(parents=True, exist_ok=True)
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("HERMES_HOME", str(hh_dir))
    monkeypatch.setenv("HERMES_SESSION_ID", "sess_v21_pri")
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SESSION_KEY", raising=False)
    monkeypatch.chdir(ws_dir)
    loop_driver.reset_runtime_for_start()
    ctx = _DummyCtx("sess_v21_pri", cwd=ws_dir)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    yield hh_dir, ws_dir, ctx
    watchdog.stop(timeout_s=2.0)
    bus.close_pooled(bus.db_path_for_owner("sess_v21_pri"))


def test_v21_lockstep_and_worktree_cwd_safe_and_venv_readonly(v21_env):
    from _kit import load as _kit_load; init = _kit_load("__init__")
    from _kit import load as _kit_load; bus = _kit_load("bus"); loop_driver = _kit_load("loop_driver")

    hh_dir, ws_dir, ctx = v21_env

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

    # 2. Worktree CWD-safe shell guard
    subprocess.run(["git", "init"], cwd=ws_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=ws_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=ws_dir, check=True, capture_output=True)
    (ws_dir / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=ws_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=ws_dir, check=True, capture_output=True)
    base_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ws_dir, check=True, capture_output=True, text=True).stdout.strip()

    bus_root = hh_dir / "plugin-data" / "swarm-bus"
    wt = loop_driver.provision_worker_worktree(ws_dir, bus_root, "sw-v21-wt", "coder-1", base_sha)
    wt_path = pathlib.Path(wt["worktree_path"])

    _call_tool(ctx, "hive_scope", {"action": "open", "scope_id": "sw-v21-wt", "vision_anchor": "V21 WT", "force": True})
    db = bus.db_path_for_owner("sess_v21_pri")
    conn = bus.connect(db)
    try:
        st_c = bus.step_create(conn, "sw-v21-wt", "coder-1", role_profile="coder")
        conn.execute("UPDATE steps SET status='active', child_session='sess_v21_c1' WHERE scope_id=? AND step_id=?", ("sw-v21-wt", st_c))
        conn.commit()
        bus.roster_upsert(conn, "sw-v21-wt", "sess_v21_c1", role_name="coder-1", role_profile="coder", state="active")
        conn.execute("UPDATE roster SET worktree_path=? WHERE scope_id=? AND child_session=?", (str(wt_path), "sw-v21-wt", "sess_v21_c1"))
        conn.commit()

        st_v = bus.step_create(conn, "sw-v21-wt", "verifier-1", role_profile="verifier")
        conn.execute("UPDATE steps SET status='active', child_session='sess_v21_v1' WHERE scope_id=? AND step_id=?", ("sw-v21-wt", st_v))
        conn.commit()
        bus.roster_upsert(conn, "sw-v21-wt", "sess_v21_v1", role_name="verifier-1", role_profile="verifier", state="active")
        conn.commit()
    finally:
        bus.close_pooled(db)

    pre_hook = ctx.hooks["pre_tool_call"][0]
    # Allowed inside worktree_path: git commit & pytest
    assert pre_hook(tool_name="terminal", args={"command": "git commit -m wip", "workdir": str(wt_path)}, session_id="sess_v21_c1") is None
    assert pre_hook(tool_name="terminal", args={"command": "pytest -q", "workdir": str(wt_path)}, session_id="sess_v21_c1") is None
    # Blocked: project_root commit, redirect escaping to project_root, git push (Tier-3 approve)
    blk_root = pre_hook(tool_name="terminal", args={"command": "git commit -m wip", "workdir": str(ws_dir)}, session_id="sess_v21_c1")
    assert blk_root is not None and blk_root["action"] == "block"
    blk_esc = pre_hook(tool_name="terminal", args={"command": f"echo hi > {ws_dir / 'evil.py'}", "workdir": str(wt_path)}, session_id="sess_v21_c1")
    assert blk_esc is not None and blk_esc["action"] == "block"
    gate_push = pre_hook(tool_name="terminal", args={"command": "git push origin swarm/sw-v21-wt/coder-1", "workdir": str(wt_path)}, session_id="sess_v21_c1")
    assert gate_push is not None and gate_push["action"] == "approve"

    # 3. Project-venv read-only QA execution on verifier/critic/auditor
    own_scratch = bus_root / "sessions" / "sess_v21_pri" / "scratch" / "sw-v21-wt" / "verifier-1"
    own_scratch.mkdir(parents=True, exist_ok=True)
    foreign_scratch = bus_root / "sessions" / "sess_v21_pri" / "scratch" / "sw-v21-wt" / "coder-1"
    foreign_scratch.mkdir(parents=True, exist_ok=True)

    assert init._entry_is_scratch_confined(
        "terminal",
        {"command": f".venv/Scripts/python.exe -m pytest -o cache_dir={own_scratch}"},
        [own_scratch],
        is_write=False,
        is_shell=True,
        is_exec=False,
        scratch_dir=str(own_scratch),
        base_cwd=str(ws_dir),
        project_root=str(ws_dir),
    ) is True
    assert init._entry_is_scratch_confined(
        "terminal",
        {"command": "pip install evilpkg"},
        [own_scratch],
        is_write=False,
        is_shell=True,
        is_exec=False,
        scratch_dir=str(own_scratch),
        base_cwd=str(ws_dir),
        project_root=str(ws_dir),
    ) is False
    assert init._entry_is_scratch_confined(
        "terminal",
        {"command": f".venv/Scripts/python.exe -m pytest -o cache_dir={foreign_scratch}"},
        [own_scratch],
        is_write=False,
        is_shell=True,
        is_exec=False,
        scratch_dir=str(own_scratch),
        base_cwd=str(ws_dir),
        project_root=str(ws_dir),
    ) is False


def test_v21_handback_integrate_domain_profile_campaign_and_noncode_evidence(v21_env):
    from _kit import load as _kit_load; bus = _kit_load("bus"); loop_driver = _kit_load("loop_driver"); tools = _kit_load("tools")

    hh_dir, ws_dir, ctx = v21_env

    # 1. _infer_domain_profile classifies SWE simulator prompts as software (not ops)
    assert tools._infer_domain_profile(
        "Build RouteSim Python simulator with backend API, frontend UI, pytest and e2e monitor",
        "Keep audit clean",
        "All tests pass",
    ) == "software"

    # 2. Git repo + worktree CAS handback of non-ignored PNG + clean git-only hive_scope(action="integrate")
    subprocess.run(["git", "init"], cwd=ws_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=ws_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=ws_dir, check=True, capture_output=True)
    (ws_dir / ".gitignore").write_text("dist/\n", encoding="utf-8")
    (ws_dir / "base.py").write_text("v = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore", "base.py"], cwd=ws_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=ws_dir, check=True, capture_output=True)
    base_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ws_dir, check=True, capture_output=True, text=True).stdout.strip()

    bus_root = hh_dir / "plugin-data" / "swarm-bus"
    wt = loop_driver.provision_worker_worktree(ws_dir, bus_root, "sw-v21-int", "ui-1", base_sha)
    wt_path = pathlib.Path(wt["worktree_path"])
    (wt_path / "ui.py").write_text("ui = True\n", encoding="utf-8")
    subprocess.run(["git", "add", "ui.py"], cwd=wt_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "ui"], cwd=wt_path, check=True, capture_output=True)
    (wt_path / "artifacts").mkdir(parents=True, exist_ok=True)
    (wt_path / "artifacts" / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    # Ignored build artifacts must NOT be harvested or mirrored
    (wt_path / "dist").mkdir(parents=True, exist_ok=True)
    (wt_path / "dist" / "bundle.js").write_text("ignored\n", encoding="utf-8")

    _call_tool(ctx, "hive_scope", {"action": "open", "scope_id": "sw-v21-int", "vision_anchor": "Integrate", "force": True})
    db = bus.db_path_for_owner("sess_v21_pri")
    conn = bus.connect(db)
    try:
        st_ui = bus.step_create(conn, "sw-v21-int", "ui-1", role_profile="coder")
        handed = loop_driver.collect_worktree_handback_files(conn, "sw-v21-int", st_ui, "ui-1", str(wt_path), time.time() - 60, project_root=str(ws_dir))
        assert any("shot.png" in str(h.get("rel_path") or h.get("path") or "") and str(h.get("uri") or "").startswith("swarm-blob://") for h in handed)
        assert not any("bundle.js" in str(h.get("rel_path") or "") for h in handed)
        # Handback is CAS-only and must NEVER raw-copy uncommitted files onto project_root
        assert not (ws_dir / "artifacts" / "shot.png").exists()
        bus.merge_queue_enqueue(conn, "sw-v21-int", st_ui, "ui-1", wt["branch_name"], base_sha)

        # Campaign pending summary
        camp = bus.campaign_open(conn, scope_id="sw-v21-int", owner_session="sess_v21_pri", goal="E2E", mode="bounded", max_epochs=3)
        bus.backlog_add(conn, camp["campaign_id"], "Epoch 2 task")
        pend = bus.campaign_pending_summary(conn, "sw-v21-int")
        assert pend["pending_backlog_count"] == 1 and "campaign_next_epoch" in pend["next_action"]

        # Non-code briefer hive_submit with wc/attachments evidence
        st_br = bus.step_create(conn, "sw-v21-int", "briefer-1", role_profile="briefer")
        conn.execute("UPDATE steps SET status='active', child_session='sess_v21_br' WHERE scope_id=? AND step_id=?", ("sw-v21-int", st_br))
        conn.commit()
        bus.roster_upsert(conn, "sw-v21-int", "sess_v21_br", role_name="briefer-1", role_profile="briefer", state="active")
        conn.commit()
    finally:
        bus.close_pooled(db)

    int_res = _call_tool(ctx, "hive_scope", {"action": "integrate", "scope_id": "sw-v21-int"})
    assert int_res["ok"] is True
    # Committed worktree branch changes land cleanly on project_root via git merge (not raw shutil.copy2)
    assert (ws_dir / "ui.py").is_file() and (ws_dir / "ui.py").read_text(encoding="utf-8") == "ui = True\n"
    assert not (ws_dir / "dist" / "bundle.js").exists()

    sub_br = _call_tool(ctx, "hive_submit", {"scope_id": "sw-v21-int", "outcome": "done", "evidence": "wc -l brief.md", "summary": "Brief complete"}, session_id="sess_v21_br")
    assert sub_br["ok"] is True
