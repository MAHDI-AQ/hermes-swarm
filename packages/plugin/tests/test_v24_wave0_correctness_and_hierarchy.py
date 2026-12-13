"""Wave 0.1 production correctness, confinement, playbooks, config, lifecycle, and fractal hierarchy tests."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest
import yaml

from _kit import PLUGIN_DIR, load

init = load("__init__")
bus = load("bus")
tools = load("tools")
commands = load("commands")
playbooks = load("playbooks")
policies = load("policies")
runtime_state = load("runtime_state")
loop_driver = load("loop_driver")
watchdog = load("watchdog")


class _DummyCtx:
    def __init__(self, session_id: str = "sess_w01_pri", cwd: Path | None = None) -> None:
        self.session_id = session_id
        self.cwd = str(cwd or Path.cwd())
        self.tools: list[dict] = []
        self.hooks: dict[str, list] = {}
        self.commands: dict[str, dict] = {}
        self.cards: list[dict] = []
        self.cfg: dict = {}
        self._seq: int = 0
        self.dispatched: list[tuple[str, dict, str]] = []

    def register_tool(self, *, name, description="", parameters=None, handler=None, schema=None, **_kw):
        self.tools.append({"name": name, "description": description, "parameters": parameters, "schema": schema, "handler": handler})

    def register_hook(self, event, fn):
        self.hooks.setdefault(event, []).append(fn)

    def register_command(self, name, handler, description="", args_usage="", **_kw):
        self.commands[name] = {"handler": handler, "description": description, "args_usage": args_usage}

    def register_skill(self, *_a, **_kw):
        return None

    def post_card(self, **kw):
        self.cards.append(kw)

    def session_cwd(self) -> str:
        return self.cwd

    def get_config(self, key: str, default=None):
        return self.cfg.get(key, default)

    def inject_message(self, session_id: str, text: str, **_kw) -> bool:
        return True

    def dispatch_tool(self, name: str, args: dict | None = None, *, session_id: str = "") -> str:
        payload = dict(args or {})
        self.dispatched.append((name, payload, session_id))
        self._seq += 1
        seq = self._seq
        if name == "delegate_task":
            tasks = payload.get("tasks") or []
            if len(tasks) > 1:
                return json.dumps([{"ok": True, "subagent_id": f"w01-sa-{seq}-{k}"} for k in range(len(tasks))])
            return json.dumps({"ok": True, "subagent_id": f"w01-sa-{seq}"})
        if name in tools.TOOL_HANDLERS:
            return tools.TOOL_HANDLERS[name](payload, session_id=session_id)
        return json.dumps({"ok": False, "error": f"unknown tool {name}"})


@pytest.fixture()
def w01_env(tmp_path, monkeypatch):
    hh_dir = tmp_path / "LocalAppData" / "hermes"
    hh_dir.mkdir(parents=True, exist_ok=True)
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    (hh_dir / "config.yaml").write_text("plugins:\n  enabled:\n    - hermes-swarm\n", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(hh_dir.parent))
    monkeypatch.setenv("HERMES_HOME", str(hh_dir))
    monkeypatch.delenv("HERMES_SWARM_DB", raising=False)
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.chdir(ws_dir)

    runtime_state._RUNTIME_CONFIG.update(runtime_state._RUNTIME_CONFIG_DEFAULTS)
    loop_driver.reset_runtime_for_start()
    ctx = _DummyCtx(cwd=ws_dir)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    monkeypatch.setattr(tools, "get_ctx", lambda: ctx)
    yield hh_dir, ws_dir, ctx
    watchdog.stop(timeout_s=2.0)
    runtime_state._RUNTIME_CONFIG.update(runtime_state._RUNTIME_CONFIG_DEFAULTS)


def _bind_member(ctx: _DummyCtx, owner_sid: str, parent_sid: str, scope_id: str, name: str) -> str:
    dbp = bus.db_path_for_owner(owner_sid)
    conn = bus.connect(dbp)
    try:
        target = None
        for r in bus.roster_list(conn, scope_id):
            if r.get("role_name") == name or r.get("lane_key") == name:
                target = r
                break
        assert target is not None, f"member {name!r} not found in scope {scope_id!r}"
        sub_id = str(target.get("subagent_id") or "")
        cur_cs = str(target.get("child_session") or "")
        if not cur_cs or cur_cs.startswith(("pending:", "pending-", "spawning:")):
            ctx._seq += 1
            real_cs = f"sess_w01_{name}_{ctx._seq}"
            bus.close_pooled(dbp)
            for fn in ctx.hooks.get("subagent_start", []):
                fn(
                    parent_session_id=parent_sid,
                    child_session_id=real_cs,
                    child_subagent_id=sub_id,
                    child_goal=str(target.get("goal") or ""),
                )
            return real_cs
        return cur_cs
    finally:
        bus.close_pooled(dbp)


def _open_with_coord(ctx: _DummyCtx, pri: str, scope_id: str, goal: str = "Wave 0.1") -> str:
    runtime_state.mark_swarm_opt_in(pri, slash_or_skill=True, user_armed=True)
    op = json.loads(tools.hive_scope({"action": "open", "scope_id": scope_id, "goal": goal}, session_id=pri))
    assert op["ok"] is True, op
    sp = json.loads(
        tools.hive_spawn(
            {"scope_id": scope_id, "role": "coordinator", "name": "coordinator", "brief": f"Coordinate {goal}"},
            session_id=pri,
        )
    )
    assert sp["ok"] is True, sp
    return _bind_member(ctx, pri, pri, scope_id, "coordinator")


def _spawn_lane(ctx: _DummyCtx, pri: str, coord_sid: str, scope_id: str, *, role: str, name: str, brief: str, **extra) -> tuple[dict, str]:
    payload = {"scope_id": scope_id, "role": role, "name": name, "brief": brief, **extra}
    res = json.loads(tools.hive_spawn(payload, session_id=coord_sid))
    assert res["ok"] is True, res
    cs = _bind_member(ctx, pri, coord_sid, scope_id, name)
    return res, cs


def _git_init_repo(repo_dir: Path, files: dict[str, str]) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True, capture_output=True)
    for rel, body in files.items():
        p = repo_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo_dir, check=True, capture_output=True, text=True).stdout.strip()


# ---------------------------------------------------------------------------
# 1. NC-1: hive_task(action="reparent") keyword-only depends_on
# ---------------------------------------------------------------------------
def test_nc1_hive_task_reparent_passes_depends_on_keyword(w01_env):
    _, _, ctx = w01_env
    pri = "sess_nc1_pri"
    coord_sid = _open_with_coord(ctx, pri, "sw-nc1", "Reparent test")

    pl = json.loads(
        tools.hive_task(
            {
                "action": "plan_steps",
                "scope_id": "sw-nc1",
                "steps": [
                    {"title": "Step A", "role": "coder", "brief": "First"},
                    {"title": "Step B", "role": "coder", "brief": "Second"},
                ],
            },
            session_id=coord_sid,
        )
    )
    assert pl["ok"] is True and len(pl["planned"]) == 2
    s1 = pl["planned"][0]["step_id"]
    s2 = pl["planned"][1]["step_id"]

    rp = json.loads(
        tools.hive_task(
            {"action": "reparent", "scope_id": "sw-nc1", "step_id": s2, "depends_on": [s1]},
            session_id=coord_sid,
        )
    )
    assert rp["ok"] is True, rp
    assert rp["depends_on"] == [s1]

    dbp = bus.db_path_for_owner(pri)
    conn = bus.connect(dbp)
    try:
        st2 = bus.step_get(conn, "sw-nc1", s2)
        assert json.loads(st2["depends_on_json"]) == [s1]
    finally:
        bus.close_pooled(dbp)

    # Cycle rejected cleanly
    cyc = json.loads(
        tools.hive_task(
            {"action": "reparent", "scope_id": "sw-nc1", "step_id": s1, "depends_on": [s2]},
            session_id=coord_sid,
        )
    )
    assert cyc["ok"] is False and cyc.get("error_code") == "dag_cycle"


# ---------------------------------------------------------------------------
# 2. NC-23: hive_scope(fork) without from_seq & morning_digest max_epochs=0
# ---------------------------------------------------------------------------
def test_nc23_fork_without_from_seq_and_morning_digest_unlimited(w01_env):
    _, _, ctx = w01_env
    pri = "sess_nc23_pri"
    coord_sid = _open_with_coord(ctx, pri, "sw-nc23", "Fork & digest")

    dbp = bus.db_path_for_owner(pri)
    conn = bus.connect(dbp)
    try:
        ev_seq = bus.event_append(conn, "sw-nc23", "checkpoint.test", actor=coord_sid, payload={"note": "v1"})
        assert ev_seq >= 1
    finally:
        bus.close_pooled(dbp)

    # Omitting from_seq must query events.seq (NOT nonexistent messages.seq)
    fk = json.loads(
        tools.hive_scope(
            {"action": "fork", "scope_id": "sw-nc23", "goal": "Forked branch", "steer_note": "try alt path"},
            session_id=coord_sid,
        )
    )
    assert fk["ok"] is True, fk
    assert fk["from_seq"] >= ev_seq
    assert fk["scope_id"] != "sw-nc23"

    # Morning digest renders "unlimited" when max_epochs == 0
    conn = bus.connect(dbp)
    try:
        camp = bus.campaign_open(conn, scope_id="sw-nc23", owner_session=pri, goal="Overnight", mode="bounded", max_epochs=0)
        conn.execute("UPDATE campaigns SET max_epochs = 0 WHERE campaign_id = ?", (camp["campaign_id"],))
        conn.commit()
        dig = tools.generate_morning_digest(conn, camp["campaign_id"], ctx=ctx)
        assert dig["ok"] is True, dig
        assert "/ unlimited" in dig["digest"]
        assert "/ 1 |" not in dig["digest"]
    finally:
        bus.close_pooled(dbp)


# ---------------------------------------------------------------------------
# 3. NC-25: _read_artifact_bytes confinement & _ingest_attachments error propagation
# ---------------------------------------------------------------------------
def test_nc25_artifact_read_confinement_and_ingest_error_propagation(w01_env, tmp_path, monkeypatch):
    _, ws_dir, ctx = w01_env
    pri = "sess_nc25_pri"
    coord_sid = _open_with_coord(ctx, pri, "sw-nc25", "Artifact confinement")

    outside_secret = tmp_path / "outside_host_secret.txt"
    outside_secret.write_text("TOP_SECRET_OUTSIDE_DATA", encoding="utf-8")

    env_secret = ws_dir / ".env"
    env_secret.write_text("API_KEY=super_secret_token\n", encoding="utf-8")

    legit_file = ws_dir / "report.txt"
    legit_file.write_text("CONFINED_LEGIT_CONTENT\nline2\n", encoding="utf-8")

    def _art_row(conn_, aid: int) -> dict:
        r = conn_.execute("SELECT * FROM artifacts WHERE id = ?", (aid,)).fetchone()
        assert r is not None
        return dict(r)

    dbp = bus.db_path_for_owner(pri)
    conn = bus.connect(dbp)
    try:
        # Artifact pointing to arbitrary outside host path -> MUST NOT read outside file
        a_out = bus.artifact_add(
            conn,
            "sw-nc25",
            coord_sid,
            "evil_outside",
            type_value="file",
            body="inline-fallback",
            meta={"path": str(outside_secret)},
        )
        raw_b, inline_b = tools._read_artifact_bytes(conn, _art_row(conn, a_out["id"]), owner_session=pri, root_id="sw-nc25", ctx=ctx)
        assert raw_b is None
        assert inline_b == "inline-fallback"

        # Artifact pointing to .env inside workspace -> MUST NOT read sensitive file
        a_env = bus.artifact_add(
            conn,
            "sw-nc25",
            coord_sid,
            "evil_env",
            type_value="file",
            body="env-fallback",
            meta={"path": str(env_secret)},
        )
        raw_env, inline_env = tools._read_artifact_bytes(conn, _art_row(conn, a_env["id"]), owner_session=pri, root_id="sw-nc25", ctx=ctx)
        assert raw_env is None
        assert inline_env == "env-fallback"

        # Legitimate confined file inside project_root -> allowed
        a_ok = bus.artifact_add(
            conn,
            "sw-nc25",
            coord_sid,
            "legit_report",
            type_value="file",
            body="ignored-inline",
            meta={"path": str(legit_file)},
        )
        raw_ok, _ = tools._read_artifact_bytes(conn, _art_row(conn, a_ok["id"]), owner_session=pri, root_id="sw-nc25", ctx=ctx)
        assert raw_ok is not None and b"CONFINED_LEGIT_CONTENT" in raw_ok

        # CAS blob URI -> allowed
        blob_desc = bus.blob_store_bytes(b"CAS_BLOB_PAYLOAD", "sw-nc25", db_path=dbp, owner_session=pri)
        a_cas = bus.artifact_add(
            conn,
            "sw-nc25",
            coord_sid,
            "cas_doc",
            type_value="report",
            body="",
            uri=blob_desc["uri"],
            sha256=blob_desc["sha256"],
            meta={"uri": blob_desc["uri"]},
        )
        raw_cas, _ = tools._read_artifact_bytes(conn, _art_row(conn, a_cas["id"]), owner_session=pri, root_id="sw-nc25", ctx=ctx)
        assert raw_cas == b"CAS_BLOB_PAYLOAD"
    finally:
        bus.close_pooled(dbp)

    # _ingest_attachments must NOT silently swallow bus.artifact_add failures
    def _boom(*_a, **_kw):
        raise RuntimeError("simulated disk full")

    monkeypatch.setattr(bus, "artifact_add", _boom)
    pub_fail = json.loads(
        tools.hive_artifact(
            {"action": "publish", "scope_id": "sw-nc25", "name": "broken.txt", "content": "hello"},
            session_id=coord_sid,
        )
    )
    assert pub_fail["ok"] is False
    assert "simulated disk full" in str(pub_fail.get("error") or "")


# ---------------------------------------------------------------------------
# 4. B-05 + NC-6: playbooks WAL, canonical path, legacy tuple healing, mining
# ---------------------------------------------------------------------------
def test_b05_nc6_playbooks_wal_path_healing_and_close_mining(w01_env):
    hh_dir, _, ctx = w01_env
    bus_root = hh_dir / "plugin-data" / "swarm-bus"
    part_dir = bus_root / "sessions" / "owner_deadbeef"
    part_dir.mkdir(parents=True, exist_ok=True)

    # Canonical path collapses partition paths to <bus_root>/playbooks.db
    assert playbooks.resolve_playbooks_db_path(part_dir) == bus_root / "playbooks.db"
    assert playbooks.resolve_playbooks_db_path(part_dir / "swarm.db") == bus_root / "playbooks.db"
    assert playbooks.resolve_playbooks_db_path() == bus_root / "playbooks.db"

    pb_path = playbooks.resolve_playbooks_db_path(bus_root)
    c_pb = playbooks._connect_pb(pb_path)
    try:
        jm = str(c_pb.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        sm = int(c_pb.execute("PRAGMA synchronous").fetchone()[0])
        assert jm == "wal"
        assert sm == 1  # NORMAL
        now = time.time()
        c_pb.execute(
            "INSERT INTO playbook_rules(domain, stack_tags_json, trigger_pattern, guidance, status, confidence, success_runs, uses, regressions, created_ts, updated_ts)"
            " VALUES('software', '[\"python\"]', 'retry:coder', ?, 'active', 0.8, 3, 0, 0, ?, ?)",
            ("(True, 'Run pytest before submit')", now, now),
        )
        c_pb.commit()
    finally:
        c_pb.close()

    # Auto-clean legacy tuple-stringified guidance on read & self-heal DB
    selected = playbooks.select_active_rules(pb_path, "software", stack_tags=["python"])
    assert len(selected) == 1
    assert selected[0]["guidance"] == "Run pytest before submit"
    c_chk = sqlite3.connect(str(pb_path))
    try:
        stored_g = c_chk.execute("SELECT guidance FROM playbook_rules LIMIT 1").fetchone()[0]
        assert stored_g == "Run pytest before submit"
    finally:
        c_chk.close()

    # Post-close mining writes cleanly unpacked guidance to <bus_root>/playbooks.db (never sessions/<owner>/)
    pri = "sess_pb_mine_pri"
    coord_sid = _open_with_coord(ctx, pri, "sw-pb-mine", "Playbook mining")
    ctx.cfg["playbooks_opt_in"] = True
    runtime_state._RUNTIME_CONFIG["playbooks_opt_in"] = True
    _, cod_sid = _spawn_lane(ctx, pri, coord_sid, "sw-pb-mine", role="coder", name="cod-pb", brief="Build")
    dbp = bus.db_path_for_owner(pri)
    conn = bus.connect(dbp)
    try:
        conn.execute(
            "UPDATE steps SET attempt = 2, status = 'done' WHERE scope_id = ? AND child_session = ?",
            ("sw-pb-mine", cod_sid),
        )
        conn.commit()
    finally:
        bus.close_pooled(dbp)

    cl = json.loads(tools.hive_scope({"action": "close", "scope_id": "sw-pb-mine", "force": True, "summary": "done"}, session_id=pri))
    assert cl["ok"] is True, cl
    assert not (dbp.parent / "playbooks.db").exists()
    c_chk2 = sqlite3.connect(str(pb_path))
    try:
        rows = [r[0] for r in c_chk2.execute("SELECT guidance FROM playbook_rules WHERE trigger_pattern='retry:coder'").fetchall()]
        assert any("cod-pb" in r and not r.startswith("(True,") for r in rows), rows
    finally:
        c_chk2.close()


# ---------------------------------------------------------------------------
# 5. B-06: hive_task(cancel) status='skipped' + cancelled=True + active runner stop
# ---------------------------------------------------------------------------
def test_b06_hive_task_cancel_status_fallback_and_runner_stop(w01_env, monkeypatch):
    _, _, ctx = w01_env
    pri = "sess_b06_pri"
    coord_sid = _open_with_coord(ctx, pri, "sw-b06", "Cancel test")
    sp1, c1_sid = _spawn_lane(ctx, pri, coord_sid, "sw-b06", role="coder", name="cod-b06-1", brief="Work 1")
    sp2, c2_sid = _spawn_lane(ctx, pri, coord_sid, "sw-b06", role="coder", name="cod-b06-2", brief="Work 2")

    cancelled_calls: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        loop_driver,
        "cancel_active_runner",
        lambda sid, cs, reason="cancelled": (cancelled_calls.append((sid, cs, reason)) or True),
    )

    # Normal bus.step_cancel path on active step
    res1 = json.loads(
        tools.hive_task({"action": "cancel", "scope_id": "sw-b06", "step_id": sp1["step_id"], "reason": "obsolete"}, session_id=coord_sid)
    )
    assert res1["ok"] is True, res1
    assert res1["status"] == "skipped" and res1["cancelled"] is True
    assert ("sw-b06", c1_sid, "cancel") in cancelled_calls

    # Fallback SQL path when bus.step_cancel is unavailable
    monkeypatch.setattr(bus, "step_cancel", None)
    res2 = json.loads(
        tools.hive_task({"action": "cancel", "scope_id": "sw-b06", "step_id": sp2["step_id"], "reason": "fallback stop"}, session_id=coord_sid)
    )
    assert res2["ok"] is True, res2
    assert res2["status"] == "skipped" and res2["cancelled"] is True
    assert ("sw-b06", c2_sid, "cancel") in cancelled_calls

    dbp = bus.db_path_for_owner(pri)
    conn = bus.connect(dbp)
    try:
        st2 = bus.step_get(conn, "sw-b06", sp2["step_id"])
        assert st2["status"] == "skipped"
        pkt2 = json.loads(st2["work_packet_json"] or "{}")
        assert pkt2.get("cancelled") is True
    finally:
        bus.close_pooled(dbp)


# ---------------------------------------------------------------------------
# 6. B-09: hive_artifact(annotate) synthesizes anchor from line_start/line_end
# ---------------------------------------------------------------------------
def test_b09_artifact_annotate_synthesizes_anchor_from_lines(w01_env):
    _, _, ctx = w01_env
    pri = "sess_b09_pri"
    coord_sid = _open_with_coord(ctx, pri, "sw-b09", "Annotate lines")
    pub = json.loads(
        tools.hive_artifact(
            {"action": "publish", "scope_id": "sw-b09", "name": "notes.txt", "content": "a\nb\nc\nd\ne\nf\n"},
            session_id=coord_sid,
        )
    )
    assert pub["ok"] is True

    a1 = json.loads(tools.hive_artifact({"action": "annotate", "scope_id": "sw-b09", "name": "notes.txt", "body": "single line", "line_start": 3}, session_id=pri))
    assert a1["ok"] is True and a1["anchor"] == {"ref": "L3"}

    a2 = json.loads(tools.hive_artifact({"action": "annotate", "scope_id": "sw-b09", "name": "notes.txt", "body": "range", "line_start": 2, "line_end": 5}, session_id=pri))
    assert a2["ok"] is True and a2["anchor"] == {"line_range": [2, 5]}

    a3 = json.loads(tools.hive_artifact({"action": "annotate", "scope_id": "sw-b09", "name": "notes.txt", "body": "alias range", "start_line": 4, "end_line": 6}, session_id=pri))
    assert a3["ok"] is True and a3["anchor"] == {"line_range": [4, 6]}


# ---------------------------------------------------------------------------
# 7. B-10 + NC-8b: default_epoch_cap=0, /swarm-replay auth, plugin.yaml choices
# ---------------------------------------------------------------------------
def test_b10_nc8b_epoch_cap_replay_auth_and_yaml_choices(w01_env, tmp_path, monkeypatch):
    _, _, ctx = w01_env
    pri = "sess_b10_pri"
    _open_with_coord(ctx, pri, "sw-b10", "Config & replay")

    # default_epoch_cap=0 preserved as unlimited in /swarm-goal AND campaign_open
    runtime_state._RUNTIME_CONFIG["default_epoch_cap"] = 0
    monkeypatch.setattr(runtime_state, "get_runtime_config", lambda refresh=False: dict(runtime_state._RUNTIME_CONFIG))

    goal_handler = commands._make_swarm_goal_handler(ctx)
    # v27 UX-03: a running swarm is re-aimed in place, so a campaign is now opt-in via
    # --rounds. The cap semantics (0 = unlimited, inherited default) are what this test pins.
    out_goal = goal_handler("--rounds 0 Run unbounded nightly loop", session_id=pri)
    assert "opened campaign" in out_goal
    last_camp_call = [d for d in ctx.dispatched if d[0] == "hive_scope" and d[1].get("action") == "campaign_open"][-1]
    assert last_camp_call[1]["max_epochs"] == 0

    # campaign_open omitting max_epochs inherits default_epoch_cap=0 (and default_epoch_cap=12, not hardcoded 5!)
    seen_max_epochs: list[int] = []
    orig_camp_open = bus.campaign_open

    def _spy_camp_open(*a, **kw):
        seen_max_epochs.append(int(kw.get("max_epochs")))
        return orig_camp_open(*a, **kw)

    monkeypatch.setattr(bus, "campaign_open", _spy_camp_open)
    camp_0 = json.loads(tools.hive_scope({"action": "campaign_open", "scope_id": "sw-b10", "goal": "Unbounded"}, session_id=pri))
    assert camp_0["ok"] is True, camp_0
    assert seen_max_epochs[-1] == 0

    runtime_state._RUNTIME_CONFIG["default_epoch_cap"] = 12
    camp_12 = json.loads(tools.hive_scope({"action": "campaign_open", "scope_id": "sw-b10", "goal": "Bounded 12"}, session_id=pri))
    assert camp_12["ok"] is True, camp_12
    assert seen_max_epochs[-1] == 12
    assert int(camp_12["campaign"]["max_epochs"]) == 12

    # /swarm-replay rejects unauthorized explicit scope_arg on central DB
    central_db = tmp_path / "central_replay.db"
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(central_db))
    c_cen = bus.connect(central_db)
    try:
        bus.scope_open(c_cen, scope_id="sw-secret-replay", root_swarm_id="sw-secret-replay", owner_session="sess_alice", vision_anchor={"goal": "Alice only"})
        ev_s = bus.event_append(c_cen, "sw-secret-replay", "test.ev", actor="sess_alice")
    finally:
        c_cen.close()

    replay_handler = commands._make_swarm_replay_handler(ctx)
    denied_txt = replay_handler(f"sw-secret-replay:{ev_s}", session_id="sess_bob_intruder")
    assert "not authorized" in denied_txt.lower(), denied_txt
    ok_txt = replay_handler(f"sw-secret-replay:{ev_s}", session_id="sess_alice")
    assert "hermes-swarm replay sw-secret-replay" in ok_txt, ok_txt

    # plugin.yaml config_schema choices synced with policies.CONFIG_CHOICES
    manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    cfg_schema = manifest["config_schema"]
    assert set(cfg_schema["activation_mode"]["choices"]) == set(policies.CONFIG_CHOICES["activation_mode"])
    assert "off" in cfg_schema["activation_mode"]["choices"]
    assert set(cfg_schema["default_topology"]["choices"]) == set(policies.CONFIG_CHOICES["default_topology"])
    assert {"minimal", "managed", "triad"} <= set(cfg_schema["default_topology"]["choices"])
    assert set(cfg_schema["mascot_motion"]["choices"]) == set(policies.CONFIG_CHOICES["mascot_motion"])
    assert set(cfg_schema["default_members_density"]["choices"]) == set(policies.CONFIG_CHOICES["default_members_density"])


# ---------------------------------------------------------------------------
# 8. NC-12, NC-13, NC-16, NC-18, NC-24, NC-27: Lifecycle, Worktrees, Tier-3 & Fractal Hierarchy
# ---------------------------------------------------------------------------
def test_nc24_coordinator_cannot_self_approve_tier3(w01_env):
    _, _, ctx = w01_env
    pri = "sess_nc24_pri"
    coord_sid = _open_with_coord(ctx, pri, "sw-nc24", "Tier 3 auth")
    dbp = bus.db_path_for_owner(pri)
    conn = bus.connect(dbp)
    try:
        pa = bus.pending_action_enqueue(
            conn,
            "sw-nc24",
            actor_session=coord_sid,
            tool_name="terminal",
            args_json=json.dumps({"command": "git push origin main"}),
            reason="git_push",
        )
        aid = int(pa["id"])
    finally:
        bus.close_pooled(dbp)

    # @coordinator MUST be rejected
    bad = json.loads(tools.hive_scope({"action": "approval_resolve", "scope_id": "sw-nc24", "approval_id": aid, "status": "approved"}, session_id=coord_sid))
    assert bad["ok"] is False and bad.get("error_code") == "unauthorized"

    # A bare root-owner session is the agent's own session: refused without host attestation.
    bare = json.loads(tools.hive_scope({"action": "approval_resolve", "scope_id": "sw-nc24", "approval_id": aid, "status": "approved"}, session_id=pri))
    assert bare["ok"] is False and bare.get("error_code") == "unauthorized"

    # Human/host-attested approval succeeds exactly once.
    conn = bus.connect(dbp)
    try:
        bus.host_approval_attest(conn, aid, decision="approved", actor_session="host-human", role="owner")
    finally:
        bus.close_pooled(dbp)
    good = json.loads(tools.hive_scope({"action": "approval_resolve", "scope_id": "sw-nc24", "approval_id": aid, "status": "approved"}, session_id=pri))
    assert good["ok"] is True, good
    again = json.loads(tools.hive_scope({"action": "approval_resolve", "scope_id": "sw-nc24", "approval_id": aid, "status": "approved"}, session_id=pri))
    assert again["ok"] is False and again.get("error_code") == "already_resolved"


def test_nc12_nc16_cancel_skips_handback_and_clean_close_parks_not_retires(w01_env, monkeypatch):
    _, _, ctx = w01_env
    pri_c = "sess_nc12_pri"
    coord_c = _open_with_coord(ctx, pri_c, "sw-nc12", "Cancel no handback")
    _spawn_lane(ctx, pri_c, coord_c, "sw-nc12", role="coder", name="cod-nc12", brief="Dirty work")

    hb_calls: list[str] = []
    monkeypatch.setattr(tools, "_handback_scope_worktrees", lambda conn, sid: hb_calls.append(sid))
    can = json.loads(tools.hive_scope({"action": "cancel", "scope_id": "sw-nc12", "summary": "abort"}, session_id=pri_c))
    assert can["ok"] is True and can["cancelled"] is True
    assert hb_calls == []

    # Clean close passes mark_intentional="park_close" (never "retire")
    pri_cl = "sess_nc16_pri"
    coord_cl = _open_with_coord(ctx, pri_cl, "sw-nc16", "Clean close park")
    _, cod_cl = _spawn_lane(ctx, pri_cl, coord_cl, "sw-nc16", role="coder", name="cod-nc16", brief="Done work")
    dbp = bus.db_path_for_owner(pri_cl)
    conn = bus.connect(dbp)
    try:
        conn.execute("UPDATE steps SET status = 'done' WHERE scope_id = ? AND child_session = ?", ("sw-nc16", cod_cl))
        conn.commit()
    finally:
        bus.close_pooled(dbp)

    cancel_marks: list[str] = []
    orig_cancel = loop_driver.cancel_scope_runners

    def _spy_cancel(scope_id, reason="scope_closed", *, mark_intentional="", **kw):
        cancel_marks.append(mark_intentional)
        return orig_cancel(scope_id, reason=reason, mark_intentional=mark_intentional, **kw)

    monkeypatch.setattr(loop_driver, "cancel_scope_runners", _spy_cancel)
    cl_res = json.loads(tools.hive_scope({"action": "close", "scope_id": "sw-nc16", "force": True, "summary": "all done"}, session_id=pri_cl))
    assert cl_res["ok"] is True, cl_res
    assert "park_close" in cancel_marks and "retire" not in cancel_marks

    conn = bus.connect(dbp)
    try:
        m_cod = bus.member_row(conn, "sw-nc16", cod_cl)
        assert str(m_cod["state"]) in ("dormant", "standby")
    finally:
        bus.close_pooled(dbp)


def test_nc13_warm_reassignment_preserves_and_reprovisions_worktree(w01_env, tmp_path):
    _, _, ctx = w01_env
    repo_dir = tmp_path / "wt_wave2_repo"
    base_sha = _git_init_repo(repo_dir, {"app.py": "x = 1\n"})
    pri = "sess_nc13_pri"
    runtime_state.mark_swarm_opt_in(pri, slash_or_skill=True, user_armed=True)
    op = json.loads(tools.hive_scope({"action": "open", "scope_id": "sw-nc13", "goal": "WT continuity", "project_root": str(repo_dir)}, session_id=pri))
    assert op["ok"] is True
    sp_c = json.loads(tools.hive_spawn({"scope_id": "sw-nc13", "role": "coordinator", "name": "coordinator", "brief": "Lead"}, session_id=pri))
    assert sp_c["ok"] is True
    coord_sid = _bind_member(ctx, pri, pri, "sw-nc13", "coordinator")

    sp1, cod_sid = _spawn_lane(
        ctx, pri, coord_sid, "sw-nc13",
        role="coder", name="cod-wt", brief="Wave 1", isolation_mode="worktree",
    )
    dbp = bus.db_path_for_owner(pri)
    conn = bus.connect(dbp)
    try:
        st1 = bus.step_get(conn, "sw-nc13", sp1["step_id"])
        pkt1 = json.loads(st1["work_packet_json"] or "{}")
        wt1 = pkt1.get("worktree_path") or ""
        br1 = pkt1.get("branch_name") or ""
        assert wt1 and os.path.isdir(wt1) and br1
        conn.execute("UPDATE roster SET worktree_path = ?, state = 'waiting' WHERE scope_id = ? AND child_session = ?", (wt1, "sw-nc13", cod_sid))
        conn.execute("UPDATE steps SET status = 'done' WHERE scope_id = ? AND step_id = ?", ("sw-nc13", sp1["step_id"]))
        conn.commit()
    finally:
        bus.close_pooled(dbp)

    # Wave 2 warm reassignment preserves live (worktree_path, branch_name, base_sha)
    sp2 = json.loads(
        tools.hive_spawn({"scope_id": "sw-nc13", "role": "coder", "name": "cod-wt", "brief": "Wave 2"}, session_id=coord_sid)
    )
    assert sp2["ok"] is True and sp2.get("warm_reassigned") is True, sp2
    conn = bus.connect(dbp)
    try:
        st2 = bus.step_get(conn, "sw-nc13", sp2["step_id"])
        pkt2 = json.loads(st2["work_packet_json"] or "{}")
        assert pkt2.get("worktree_path") == wt1
        assert pkt2.get("branch_name") == br1
        assert pkt2.get("base_sha") == base_sha

        # Simulate deleted worktree on disk (e.g. after close -> reopen): Wave 3 must re-provision cleanly!
        loop_driver.cleanup_scope_worktrees(str(repo_dir), tools._bus_root_for_conn(conn), "sw-nc13")
        assert not os.path.isdir(wt1)
        conn.execute("UPDATE roster SET state = 'waiting' WHERE scope_id = ? AND child_session = ?", ("sw-nc13", cod_sid))
        conn.execute("UPDATE steps SET status = 'done' WHERE scope_id = ? AND step_id = ?", ("sw-nc13", sp2["step_id"]))
        conn.commit()
    finally:
        bus.close_pooled(dbp)

    sp3 = json.loads(
        tools.hive_spawn({"scope_id": "sw-nc13", "role": "coder", "name": "cod-wt", "brief": "Wave 3 reprovision"}, session_id=coord_sid)
    )
    assert sp3["ok"] is True and sp3.get("warm_reassigned") is True, sp3
    conn = bus.connect(dbp)
    try:
        st3 = bus.step_get(conn, "sw-nc13", sp3["step_id"])
        pkt3 = json.loads(st3["work_packet_json"] or "{}")
        assert pkt3.get("worktree_path") and os.path.isdir(pkt3["worktree_path"])
        assert pkt3.get("branch_name")
    finally:
        bus.close_pooled(dbp)


def test_nc18_hive_spawn_warm_revives_retired_lane_and_respects_fresh(w01_env):
    _, _, ctx = w01_env
    pri = "sess_nc18_pri"
    coord_sid = _open_with_coord(ctx, pri, "sw-nc18", "Retiree revival")
    sp1, cod_sid = _spawn_lane(ctx, pri, coord_sid, "sw-nc18", role="coder", name="cod-rev", brief="Pass 1")

    dbp = bus.db_path_for_owner(pri)
    conn = bus.connect(dbp)
    try:
        conn.execute("UPDATE steps SET status = 'done' WHERE scope_id = ? AND step_id = ?", ("sw-nc18", sp1["step_id"]))
        conn.execute("UPDATE roster SET state = 'retired', tip_session_id = ? WHERE scope_id = ? AND child_session = ?", (cod_sid, "sw-nc18", cod_sid))
        conn.commit()
    finally:
        bus.close_pooled(dbp)

    # Default (fresh=False) revives the retired session in place with ZERO duplicate ghost roster rows
    sp_rev = json.loads(
        tools.hive_spawn({"scope_id": "sw-nc18", "role": "coder", "name": "cod-rev", "brief": "Pass 2 revived"}, session_id=coord_sid)
    )
    assert sp_rev["ok"] is True and sp_rev.get("revived") is True and sp_rev.get("warm_reassigned") is True, sp_rev

    conn = bus.connect(dbp)
    try:
        rows = [r for r in bus.roster_list(conn, "sw-nc18") if r.get("role_name") == "cod-rev"]
        assert len(rows) == 1
        assert rows[0]["child_session"] == cod_sid
        assert rows[0]["state"] != "retired"

        # Retire again and test fresh=True opts into a clean clone
        conn.execute("UPDATE steps SET status = 'done' WHERE scope_id = ? AND step_id = ?", ("sw-nc18", sp_rev["step_id"]))
        conn.execute("UPDATE roster SET state = 'retired' WHERE scope_id = ? AND child_session = ?", ("sw-nc18", cod_sid))
        conn.commit()
    finally:
        bus.close_pooled(dbp)

    sp_fresh = json.loads(
        tools.hive_spawn({"scope_id": "sw-nc18", "role": "coder", "name": "cod-rev", "brief": "Fresh clone", "fresh": True}, session_id=coord_sid)
    )
    assert sp_fresh["ok"] is True and not sp_fresh.get("revived"), sp_fresh
    conn = bus.connect(dbp)
    try:
        rows2 = [r for r in bus.roster_list(conn, "sw-nc18") if r.get("role_name") == "cod-rev"]
        assert len(rows2) == 2
    finally:
        bus.close_pooled(dbp)


def test_nc27_fractal_rollup_qa_gate_latest_coord_and_reopen(w01_env, monkeypatch):
    _, _, ctx = w01_env
    pri = "sess_nc27_pri"
    coord_old = _open_with_coord(ctx, pri, "sw-nc27-root", "Fractal hierarchy")

    # Add a newer replacement @coordinator in root to verify latest-coordinator ordering (NC-27e)
    dbp = bus.db_path_for_owner(pri)
    conn = bus.connect(dbp)
    coord_new = "sess_nc27_coord_new"
    try:
        bus.roster_upsert(conn, "sw-nc27-root", coord_new, role_profile="coordinator", role_name="coordinator-v2", state="waiting")
        conn.execute("UPDATE roster SET started_ts = 100.0 WHERE scope_id = ? AND child_session = ?", ("sw-nc27-root", coord_old))
        conn.execute("UPDATE roster SET started_ts = 200.0 WHERE scope_id = ? AND child_session = ?", ("sw-nc27-root", coord_new))
        conn.commit()
        latest = tools._latest_scope_coordinator(conn, "sw-nc27-root")
        assert latest is not None and latest["child_session"] == coord_new
    finally:
        bus.close_pooled(dbp)

    # Open child pod under root owned by coord_new, with a @lead and a writer @coder
    op_child = json.loads(
        tools.hive_scope({"action": "open", "scope_id": "sw-nc27-pod", "parent_scope_id": "sw-nc27-root", "goal": "Sub-pod"}, session_id=coord_new)
    )
    assert op_child["ok"] is True, op_child
    _, lead_sid = _spawn_lane(ctx, pri, coord_new, "sw-nc27-pod", role="lead", name="pod-lead", brief="Lead pod")
    sp_pod_cod, pod_cod_sid = _spawn_lane(ctx, pri, lead_sid, "sw-nc27-pod", role="coder", name="pod-coder", brief="Write code")

    conn = bus.connect(dbp)
    try:
        conn.execute("UPDATE steps SET status = 'done' WHERE scope_id = ? AND step_id = ?", ("sw-nc27-pod", sp_pod_cod["step_id"]))
        conn.commit()
    finally:
        bus.close_pooled(dbp)

    # Spy on notify_owner_or_wake during child-pod close rollup: MUST wake coord_new (NOT Primary!)
    notified: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        loop_driver,
        "notify_owner_or_wake",
        lambda conn_, root_id_, sid_, target_, msg_, **kw: (notified.append((sid_, target_, kw.get("audience", ""))) or {"ok": True}),
    )

    cl_pod = json.loads(
        tools.hive_scope({"action": "close", "scope_id": "sw-nc27-pod", "force": True, "summary": "Pod done"}, session_id=lead_sid)
    )
    assert cl_pod["ok"] is True, cl_pod
    assert any(t == coord_new and aud == "coordinator" for _, t, aud in notified), notified
    assert not any(t == pri for _, t, _ in notified), notified

    # NC-27b: Root close without force MUST fail independent QA gate because child pod had unverified writer step!
    cl_root_no_qa = json.loads(
        tools.hive_scope({"action": "close", "scope_id": "sw-nc27-root", "summary": "Skip QA"}, session_id=pri)
    )
    assert cl_root_no_qa["ok"] is False
    assert "independent verification" in str(cl_root_no_qa.get("error") or "").lower()

    # NC-27d: Root @coordinator can reopen the closed child pod directly; leaf worker cannot!
    reopen_leaf_deny = json.loads(
        tools.hive_scope({"action": "reopen", "scope_id": "sw-nc27-pod", "reason": "leaf try"}, session_id=pod_cod_sid)
    )
    assert reopen_leaf_deny["ok"] is False

    reopen_by_coord = json.loads(
        tools.hive_scope({"action": "reopen", "scope_id": "sw-nc27-pod", "reason": "Add tests"}, session_id=coord_new)
    )
    assert reopen_by_coord["ok"] is True and reopen_by_coord["state"] == "open", reopen_by_coord

    # Close root (force) -> closes child pod too -> root reopen(include_children=True) reopens BOTH root and child pod!
    cl_root_force = json.loads(
        tools.hive_scope({"action": "close", "scope_id": "sw-nc27-root", "force": True, "summary": "close tree"}, session_id=pri)
    )
    assert cl_root_force["ok"] is True, cl_root_force

    reopen_tree = json.loads(
        tools.hive_scope({"action": "reopen", "scope_id": "sw-nc27-root", "include_children": True, "reason": "reopen all"}, session_id=pri)
    )
    assert reopen_tree["ok"] is True and "sw-nc27-pod" in (reopen_tree.get("reopened_children") or []), reopen_tree
    conn = bus.connect(dbp)
    try:
        assert bus.scope_get(conn, "sw-nc27-root")["state"] == "open"
        assert bus.scope_get(conn, "sw-nc27-pod")["state"] == "open"
    finally:
        bus.close_pooled(dbp)
