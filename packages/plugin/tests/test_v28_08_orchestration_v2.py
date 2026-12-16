"""Wave 28.8 Orchestration 2.0 focused tests.

Covers:
  * additive schema v11 (``workstreams`` table) migration from v10, idempotent;
  * coupling-aware topology law: Solo-Turbo / P4-Ring (1 builder + 3 read-only scouts/critics) / wide P7-P16;
  * first-class workstreams: bound desk/channel/staging branch, board slice + ``Land Workstream Now``;
  * contract gate: ``approved`` reactions on ``kind='contract'`` artifacts unlock shared-interface edits;
  * independent workstream partial harvest (``/swarm land --workstream <slug>``);
  * Shared Turn-0 Workspace Context Pack: determinism, budget, mounts into Stratum 1,
    and >=35% duplicate ``read_file``/``rg`` call reduction;
  * Open Bounty Board racing with instant sibling cancellation via EVENT_HUB;
  * post-wave @chore pit crew (formatters/autofixers on touched files, debug print cleanup, parity) + ``/swarm chore``;
  * desktop first-class workstream UI + rebuilt bundle.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from _kit import load

bus = load("bus")
tools = load("tools")
init = load("__init__")
loop_driver = load("loop_driver")
store_schema = load("store_schema")
commands = load("commands")
board_state = load("board_state")
event_hub = load("event_hub")
profiles = load("_bus.profiles")
shared_context = load("_runner.shared_context")
work_packet_mod = load("_runner.work_packet")
chore_crew = load("_runner.chore_crew")
bounty = load("_protocols.bounty_board")
outer_loop = load("_runner.outer_loop")

PLUGIN_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = PLUGIN_DIR.parent.parent


class _FakeCtx:
    def __init__(self) -> None:
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []

    def register_tool(self, *, name, toolset, schema, handler):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def register_delegation_provider(self, provider):
        pass

    def on_unload(self, fn):
        pass

    def inject_message(self, content, *, session_key=""):
        self.injected.append((session_key, content))
        return True


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx()
    init.register(ctx)
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx
    conn = bus.connect(db, pooled=False)
    root = f"sw_orch_{uuid.uuid4().hex[:8]}"
    yield SimpleNamespace(home=tmp_path, db=db, conn=conn, ctx=ctx, root=root)
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    try:
        bus.close_pooled(db)
    except Exception:
        pass


def _seed(env, *, goal="Orchestration 2.0", loop_spec=None):
    conn, root = env.conn, env.root
    bus.scope_open(
        conn,
        root_swarm_id=root,
        owner_session="owner1",
        tier="B",
        vision_anchor=goal,
        scope_id=root,
        loop_spec=loop_spec,
    )
    bus.roster_upsert(conn, root, "owner1", role_name="coordinator", role_profile="coordinator", parent_session="owner1")
    bus.roster_upsert(conn, root, "w1", role_name="backend", role_profile="coder", parent_session="owner1")
    bus.roster_upsert(conn, root, "w2", role_name="qa", role_profile="verifier", parent_session="owner1")
    return root


# ── schema v11 ───────────────────────────────────────────────────────────────


def test_schema_v11_workstreams_additive_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    conn = bus.connect(db)
    try:
        bus.scope_open(conn, root_swarm_id="sw_ws_up", owner_session="owner_v10", tier="B", vision_anchor="v11", scope_id="sw_ws_up")
        bus.post_msg(conn, "sw_ws_up", "owner_v10", "owner", "info", "pre-v11 row")
    finally:
        bus.close_pooled(db)
    raw = sqlite3.connect(db)
    raw.execute("DROP TABLE IF EXISTS workstreams")
    raw.execute("PRAGMA user_version = 10")
    raw.commit()
    raw.close()

    upgraded = bus.connect(db)
    try:
        assert int(upgraded.execute("PRAGMA user_version").fetchone()[0]) == store_schema.SCHEMA_VERSION == 11
        tables = {str(r[0]) for r in upgraded.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "workstreams" in tables
        assert set(store_schema.V11_TABLES) <= tables
        assert set(store_schema.V11_TABLES) <= set(store_schema.ALL_TABLES)
        assert len(store_schema.ALL_TABLES) == 24
        cols = {str(r[1]) for r in upgraded.execute("PRAGMA table_info(workstreams)").fetchall()}
        assert {
            "ws_id", "scope_id", "slug", "title", "lead_session", "owned_globs_json", "integrate_branch",
            "contract_ids_json", "state", "verified", "health_json", "created_ts", "updated_ts",
        } <= cols
        assert upgraded.execute("SELECT body FROM messages WHERE scope_id='sw_ws_up'").fetchone()[0] == "pre-v11 row"
        store_schema.ensure_schema(upgraded)
        assert int(upgraded.execute("PRAGMA user_version").fetchone()[0]) == 11
        assert upgraded.execute("SELECT COUNT(*) FROM workstreams").fetchone()[0] == 0
        assert upgraded.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    finally:
        bus.close_pooled(db)


# ── coupling-aware topology law ──────────────────────────────────────────────


def test_coupling_aware_topology_solo_p4_wide():
    trivial = profiles.coupling_topology("Fix a typo in README.md", paths=["README.md"])
    assert trivial["law"] == "solo_turbo"
    assert trivial["topology"] == "Solo-Turbo"
    assert trivial["seats"] == 1
    assert trivial["single_writer"] is True

    seq = profiles.coupling_topology(
        "Migrate the state machine sequentially: each step depends on the previous; "
        "one after another then pass the result before moving on through lexer parser ast and compiler pipeline.",
        paths=["packages/plugin/lexer.py", "packages/plugin/parser.py", "packages/plugin/evaluator.py", "packages/plugin/codegen.py"],
    )
    assert seq["law"] == "p4_ring", seq
    assert seq["topology"] == "P4-Ring"
    assert seq["seats"] == 4
    comp = seq["composition"]
    builders = [c for c in comp if not c.get("read_only")]
    scouts = [c for c in comp if c.get("read_only")]
    assert len(builders) == 1 and builders[0]["count"] == 1 and builders[0]["continuous"] is True
    assert sum(int(c["count"]) for c in scouts) == 3
    assert seq["read_only_scouts"] == 3
    assert seq["single_writer"] is True

    wide = profiles.coupling_topology(
        "Build independent parallel workstreams across modules and packages: auth, ui, api, docs, cli, storage "
        "each module independent, every surface, end-to-end.",
        paths=[
            "packages/auth/a.py", "packages/ui/b.js", "packages/api/c.py",
            "packages/cli/d.py", "packages/docs/e.md", "services/storage/f.py",
        ],
    )
    assert wide["law"] == "wide", wide
    assert wide["profile"] in ("P7", "P9", "P12", "P16")
    assert wide["seats"] >= 7
    assert wide["workstreams"] >= 2
    assert wide["fanout_width"] >= 2

    # Deterministic: identical inputs produce the identical law.
    again = profiles.coupling_topology(
        "Build independent parallel workstreams across modules and packages: auth, ui, api, docs, cli, storage "
        "each module independent, every surface, end-to-end.",
        paths=[
            "packages/auth/a.py", "packages/ui/b.js", "packages/api/c.py",
            "packages/cli/d.py", "packages/docs/e.md", "services/storage/f.py",
        ],
    )
    assert again == wide
    assert profiles.select_topology is profiles.coupling_topology


# ── first-class workstreams + board slice ────────────────────────────────────


def test_first_class_workstreams_bindings_and_board_slice(env):
    _seed(env)
    root, conn = env.root, env.conn
    ui = bus.workstream_create(
        conn, root, "ui",
        title="UI & Design",
        lead_session="w1",
        owned_globs=["packages/desktop/**"],
        health={"note": "healthy"},
    )
    assert ui["ok"] is True
    assert ui["channel"] == "ws:ui" and ui["channel_handle"] == "#ws:ui"
    assert ui["staging_branch"] == f"swarm/{root}/ws/ui"
    assert f"missions/{root}/workstreams/ui" in ui["mission_dir"]
    assert ui["owned_globs"] == ["packages/desktop/**"]
    api = bus.workstream_create(conn, root, "api", title="API", owned_globs=["packages/plugin/**"])
    assert api["ok"] is True
    lst = bus.workstream_list(conn, root)
    assert [w["slug"] for w in lst] == ["ui", "api"]
    assert bus.workstream_update(conn, root, "ui", state="active")["state"] == "active"

    st_id = bus.step_create(
        conn, root, name="build-ui", role_profile="coder",
        work_packet={"objective": "Build the workstream UI", "workstream": "ui", "allowed_paths": ["packages/desktop/**"]},
    )
    bus.step_mark_done(conn, root, st_id, status="done")

    payload = board_state.state_payload(conn, root, viewer="owner1", scope_id=root)
    recs = payload.get("workstream_records") or []
    assert [r["slug"] for r in recs] == ["ui", "api"]
    ui_rec = next(r for r in recs if r["slug"] == "ui")
    assert ui_rec["channel"] == "ws:ui"
    assert ui_rec["integrate_branch"] == f"swarm/{root}/ws/ui"
    assert ui_rec["owned_globs"] == ["packages/desktop/**"]
    assert ui_rec["land_action"]["label"] == "Land Workstream Now"
    assert ui_rec["land_action"]["command"] == "/swarm land --workstream ui"
    assert ui_rec["step_ids"] == [st_id]
    assert ui_rec["step_counts"]["done"] == 1
    assert payload["overview"]["workstream_records"][0]["slug"] == "ui"
    assert payload["counts"]["workstream_records"] == 2


# ── approved-reaction contract gate ──────────────────────────────────────────


def test_contract_gate_requires_approved_reaction_before_shared_edits(env):
    _seed(env)
    root, conn = env.root, env.conn
    msg_id = int(bus.post_msg(
        conn, root, "owner1", "coordinator", "contract",
        "Shared API contract: field names locked",
        channel="ws:ui",
    ))
    ws = bus.workstream_create(
        conn, root, "ui", title="UI", owned_globs=["packages/desktop/ui/**"],
        contract_ids=[msg_id], health={"shared_interfaces": ["packages/shared/**"]},
    )
    assert ws["state"] == "contract_pending"
    assert ws["contract_gate"]["unlocked"] is False
    assert ws["contract_gate"]["pending_count"] == 1
    # A shared-interface edit is locked until the contract has an approved reaction.
    blocked = bus.workstream_check_edit(conn, root, "ui", "packages/shared/contract.py")
    assert blocked["allowed"] is False and blocked["error_code"] == "contract_gate_locked"
    # Non-shared owned paths remain editable.
    assert bus.workstream_check_edit(conn, root, "ui", "packages/desktop/ui/panel.js")["allowed"] is True

    # Author approving their own contract does not count.
    bus.react_to_message(conn, root, msg_id, "approved", "owner1")
    gate_self = bus.workstream_contract_gate(conn, root, "ui")
    assert gate_self["unlocked"] is False

    # A peer `approved` reaction unlocks the gate and moves the workstream to active.
    bus.react_to_message(conn, root, msg_id, "approved", "w2")
    refreshed = bus.workstream_get(conn, root, "ui")
    assert refreshed["contract_gate"]["unlocked"] is True
    assert refreshed["state"] == "active"
    assert bus.workstream_check_edit(conn, root, "ui", "packages/shared/contract.py")["allowed"] is True

    # A veto relocks it immediately.
    bus.react_to_message(conn, root, msg_id, "veto", "w1")
    relocked = bus.workstream_get(conn, root, "ui")
    assert relocked["contract_gate"]["unlocked"] is False
    assert bus.workstream_check_edit(conn, root, "ui", "packages/shared/contract.py")["allowed"] is False


# ── workstream partial harvest ───────────────────────────────────────────────


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True, encoding="utf-8", errors="replace"
    )


def _init_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    assert _git(repo, "init", "-q").returncode == 0
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    assert _git(repo, "commit", "-q", "-m", "base").returncode == 0
    return (_git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout or "").strip()


def _commit_on_branch(repo: Path, base_branch: str, branch: str, files: dict[str, str], message: str) -> str:
    assert _git(repo, "checkout", "-q", "-b", branch).returncode == 0
    for rel, body in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    _git(repo, "add", ".")
    assert _git(repo, "commit", "-q", "-m", message).returncode == 0
    sha = (_git(repo, "rev-parse", "HEAD").stdout or "").strip()
    assert _git(repo, "checkout", "-q", base_branch).returncode == 0
    return sha


def test_workstream_partial_harvest_lands_independently(env, tmp_path, monkeypatch):
    _seed(env)
    root, conn = env.root, env.conn
    repo = tmp_path / "repo"
    base_branch = _init_repo(repo)
    conn.execute("UPDATE scopes SET loop_spec_json=? WHERE scope_id=?", (json.dumps({"project_root": str(repo)}), root))
    conn.commit()
    bus.workstream_create(conn, root, "ui", title="UI", owned_globs=["ui/**"])
    bus.workstream_create(conn, root, "api", title="API", owned_globs=["api/**"])
    ui_branch = f"swarm/{root}/ws/ui"
    api_branch = f"swarm/{root}/ws/api"
    _commit_on_branch(repo, base_branch, ui_branch, {"ui/panel.js": "export const Panel = () => null\n"}, "ui work")
    _commit_on_branch(repo, base_branch, api_branch, {"api/route.py": "def route(): return 'ok'\n"}, "api work")

    res = bus.workstream_land(conn, root, "ui", project_root=str(repo), actor_session="owner1")
    assert res["ok"] is True, res
    assert res["landed_count"] == 1
    assert res["landed"][0]["branch"] == ui_branch
    assert (repo / "ui" / "panel.js").exists()
    assert not (repo / "api" / "route.py").exists(), "other workstream branch must stay unmerged"
    assert res["scope_stays_open"] is True
    assert (bus.scope_get(conn, root) or {}).get("state") == "open"
    ui_rec = bus.workstream_get(conn, root, "ui")
    assert ui_rec["state"] == "landed" and ui_rec["verified"] is True
    assert bus.workstream_get(conn, root, "api")["state"] != "landed"
    man = conn.execute("SELECT body FROM artifacts WHERE scope_id=? AND name='workstream_land:ui'", (root,)).fetchone()
    assert man is not None and json.loads(man[0])["workstream"] == "ui"

    # `/swarm land --workstream api` lands only the remaining workstream.
    monkeypatch.setattr(commands, "_reversibility_conn", lambda session, scope_ref="": (conn, False, root, ""))
    text = commands._land_text(env.ctx, "owner1", "--workstream api")
    assert "Land Workstream" in text and "api" in text, text
    assert "other workstreams and the scope stay open" in text
    assert (repo / "api" / "route.py").exists()
    assert bus.workstream_get(conn, root, "api")["state"] == "landed"


def test_workstream_land_refuses_while_contract_gate_locked(env, tmp_path):
    _seed(env)
    root, conn = env.root, env.conn
    repo = tmp_path / "repo2"
    base_branch = _init_repo(repo)
    msg_id = int(bus.post_msg(conn, root, "owner1", "coordinator", "contract", "Shared schema", channel="ws:ui"))
    bus.workstream_create(conn, root, "ui", owned_globs=["ui/**"], contract_ids=[msg_id])
    branch = f"swarm/{root}/ws/ui"
    _commit_on_branch(repo, base_branch, branch, {"ui/a.js": "export const a = 1\n"}, "ui work")
    res = bus.workstream_land(conn, root, "ui", project_root=str(repo))
    assert res["ok"] is False and res["error_code"] == "contract_gate_locked"
    assert not (repo / "ui" / "a.js").exists()
    bus.react_to_message(conn, root, msg_id, "approved", "w2")
    res2 = bus.workstream_land(conn, root, "ui", project_root=str(repo))
    assert res2["ok"] is True and res2["landed_count"] == 1
    assert (repo / "ui" / "a.js").exists()


# ── Shared Turn-0 Workspace Context Pack ─────────────────────────────────────


def _make_context_project(tmp_path: Path) -> Path:
    proj = tmp_path / "ctxproj"
    (proj / "src").mkdir(parents=True)
    (proj / "docs").mkdir(parents=True)
    (proj / ".swarm" / "brain" / "domains").mkdir(parents=True)
    (proj / "src" / "alpha.py").write_text(
        "def alpha_handler(value):\n    return value + 1\n\nclass AlphaEngine:\n    def run(self):\n        return alpha_handler(1)\n",
        encoding="utf-8",
    )
    (proj / "src" / "beta.py").write_text(
        "def beta_handler(items):\n    return [x for x in items if x]\n",
        encoding="utf-8",
    )
    (proj / "docs" / "guide.md").write_text("# Guide\n\n## Alpha usage\n\nCall alpha_handler.\n", encoding="utf-8")
    (proj / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\ntestpaths = ['tests']\n\n[tool.ruff]\nline-length = 100\n",
        encoding="utf-8",
    )
    (proj / ".swarm" / "brain" / "domains" / "core.md").write_text(
        "# Core domain brief\n\nalpha_handler owns the core arithmetic path.\n", encoding="utf-8"
    )
    return proj


def test_shared_turn_zero_context_pack_deterministic_budgeted_and_mounted(env, tmp_path):
    proj = _make_context_project(tmp_path)
    pack = shared_context.build_shared_context_pack(
        "scope-ctx", str(proj), ["src/alpha.py", "src/beta.py"], budget_chars=4000, use_cache=False
    )
    assert pack["used_chars"] <= pack["budget_chars"]
    assert pack["used_chars"] == len(pack["text"])
    assert "src/alpha.py" in pack["tree"]
    assert pack["excerpts"]["src/alpha.py"].startswith("def alpha_handler")
    assert "fn:alpha_handler" in pack["symbols"]["src/alpha.py"]
    assert pack["domain_briefs"][0]["name"] == "core.md"
    assert "pytest" in pack["toolchain"]["tools"] and "ruff" in pack["toolchain"]["tools"]
    assert shared_context.PACK_HEADING.startswith("Shared Turn-0 Workspace Context Pack")
    # Zero volatile tokens: deterministic across rebuilds and independent of clock.
    pack2 = shared_context.build_shared_context_pack(
        "scope-ctx", str(proj), ["src/alpha.py", "src/beta.py"], budget_chars=4000, use_cache=False
    )
    assert pack2["text"] == pack["text"]
    assert pack["analysis_ts"] == 0.0
    # RAM cache returns the same pack object content.
    cached_a = shared_context.build_shared_context_pack("scope-ctx", str(proj), ["src/alpha.py", "src/beta.py"], budget_chars=4000)
    cached_b = shared_context.build_shared_context_pack("scope-ctx", str(proj), ["src/alpha.py", "src/beta.py"], budget_chars=4000)
    assert cached_a["text"] == cached_b["text"]
    # Tight budget truncates honestly.
    (proj / "src" / "big.py").write_text(
        "def big_fn():\n    return '" + ("x" * 2000) + "'\n", encoding="utf-8"
    )
    small = shared_context.build_shared_context_pack("scope-small", str(proj), ["src/big.py"], budget_chars=600, use_cache=False)
    assert small["truncated"] is True and small["used_chars"] <= 600

    # Pack is mounted into Stratum 1 of compiled work packets, identical across teammates.
    root = _seed(env, goal="Shared context packet test", loop_spec={"project_root": str(proj)})
    conn = env.conn
    st_a = bus.step_create(
        conn, root, name="lane-a", role_profile="coder",
        work_packet={"objective": "Edit alpha", "allowed_paths": ["src/alpha.py"]},
    )
    st_b = bus.step_create(
        conn, root, name="lane-b", role_profile="verifier",
        work_packet={"objective": "Independently judge alpha", "review_paths": ["src/alpha.py", "src/beta.py"]},
    )
    sec_a = shared_context.packet_section(conn, root, str(proj), shared_context.scope_target_paths(conn, root), budget_chars=8000)
    pkt_a = work_packet_mod.compile_work_packet(conn, root, st_a)
    pkt_b = work_packet_mod.compile_work_packet(conn, root, st_b)
    assert shared_context.PACK_HEADING in pkt_a
    assert "alpha_handler" in pkt_a
    assert sec_a and sec_a in pkt_a and sec_a in pkt_b


def test_shared_context_cuts_duplicate_read_and_rg_calls_by_at_least_35_pct(tmp_path):
    proj = _make_context_project(tmp_path)
    pack = shared_context.build_shared_context_pack(
        "scope-reads", str(proj), ["src/alpha.py", "src/beta.py"], budget_chars=4000, use_cache=False
    )
    cache = shared_context.ScoutReadCache("scope-reads", pack)
    sessions = ["t1", "t2", "t3", "t4"]
    calls = [
        ("read_file", {"path": "src/alpha.py"}),
        ("read_file", {"path": "src/beta.py"}),
        ("rg", {"pattern": "alpha_handler", "path": "src"}),
    ]
    executed: list[str] = []

    def _executor():
        executed.append("disk")
        return "disk"

    for sess in sessions:
        for tool, args in calls:
            res = cache.execute(sess, tool, args, _executor)
            assert res["source"] == "pack", res
            assert res["covered"] is True

    total = len(sessions) * len(calls)
    assert total == 12
    assert cache.stats["calls_total"] == total
    assert cache.stats["executed"] == 0 and executed == []
    assert cache.stats["served_from_pack"] == total
    # 3 unique targets read by 4 sessions -> 9 duplicate (tool,target) calls avoided (75%).
    assert cache.stats["duplicate_calls_avoided"] == 9
    assert cache.reduction_pct(naive_calls=total) >= 35.0
    assert cache.covered("read_file", {"path": "src/alpha.py"}) is True
    assert cache.covered("rg", {"pattern": "nonexistent_symbol_xyz"}) is False


# ── Open Bounty Board racing ─────────────────────────────────────────────────


def test_open_bounty_races_and_instantly_cancels_siblings(env):
    _seed(env)
    root, conn = env.root, env.conn
    opened = bounty.open_bounty(
        conn, root, "find auth token verifier",
        strategies=["direct_scan", "symbol_search", "dependency_trace"],
        created_by="owner1",
        evidence_cmd="pytest -q",
    )
    assert opened["ok"] is True, opened
    assert 2 <= opened["racer_count"] <= 4
    assert opened["race_group"].startswith("bounty:")
    steps = opened["steps"]
    assert len(steps) == 3
    assert len({s["strategy"] for s in steps}) == 3
    step_rows = {int(s["step_id"]): s for s in bus.step_list(conn, root)}
    for s in steps:
        row = step_rows[int(s["step_id"])]
        assert row["race_group"] == opened["race_group"]
        pkt = json.loads(row["work_packet_json"])
        assert pkt["read_only"] is True and pkt["bounty_id"] == opened["bounty_id"]
    # Simulate active racer sessions.
    for idx, s in enumerate(steps):
        conn.execute(
            "UPDATE steps SET child_session=?, status='active' WHERE scope_id=? AND step_id=?",
            (f"racer-{idx}", root, int(s["step_id"])),
        )
    conn.commit()

    hub = event_hub.EVENT_HUB
    sub_id, sync_ev = hub.subscribe_sync(root, event_types={"step.cancelled", "bounty.cancelled"})
    cancelled_hook: list[tuple[str, str]] = []
    winner = steps[0]["step_id"]
    res = bounty.claim_bounty_proof(
        conn, root, opened["bounty_id"], winner,
        "src/auth.py:10 verify_token() proves it",
        verified=True,
        by_session="racer-0",
        canceller=lambda scope_id, cs, item: cancelled_hook.append((scope_id, cs)),
    )
    hub.unsubscribe_sync(sub_id)
    assert res["ok"] is True and res["accepted"] is True, res
    assert res["state"] == "won" and res["winner_step_id"] == winner
    assert res["cancelled_count"] == 2
    assert res["instant"] is True
    assert sync_ev.is_set(), "EVENT_HUB must wake subscribers immediately"
    assert sorted(cs for _, cs in cancelled_hook) == ["racer-1", "racer-2"]
    live = {int(s["step_id"]): str(s["status"]) for s in bus.step_list(conn, root)}
    assert live[winner] == "done"
    for s in steps[1:]:
        assert live[int(s["step_id"])] == "skipped"
    state = bounty.bounty_state(conn, root, opened["bounty_id"])
    assert state["state"] == "won" and state["cancelled_count"] == 2
    assert [b["bounty_id"] for b in bounty.bounty_board(conn, root)] == [opened["bounty_id"]]
    # A second proof is ignored — the bounty already has a winner.
    again = bounty.claim_bounty_proof(conn, root, opened["bounty_id"], steps[1]["step_id"], "late proof")
    assert again["ok"] is True and again.get("already_closed") is True and again["cancelled_count"] == 0


def test_bounty_hook_is_noop_for_non_bounty_race_group(env):
    _seed(env)
    root, conn = env.root, env.conn
    st = bus.step_create(conn, root, name="plain-race", role_profile="researcher", race_group="ordinary")
    res = bounty.bounty_on_step_completed(conn, root, st, "ordinary")
    assert res == {"ok": True, "bounty": False}


def test_post_wave_outer_loop_runs_chore_sweep_and_records_it(env, tmp_path):
    proj = tmp_path / "waveproj"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "app.py").write_text(
        "def run():\n    print('DEBUG value', 1)\n    return 1\n", encoding="utf-8"
    )
    root = _seed(env, goal="Post-wave chore sweep", loop_spec={"project_root": str(proj)})
    conn = env.conn
    st = bus.step_create(
        conn, root, name="research-lane", role_profile="researcher",
        work_packet={"objective": "research", "project_root": str(proj)},
    )
    bus.step_mark_done(conn, root, st, status="done")
    res = outer_loop.on_step_completed(env.ctx, conn, root, st)
    assert res.get("ok") is True, res
    # The chore sweep ran at post-wave and removed the debug print (or recorded parity).
    assert "DEBUG value" not in (proj / "src" / "app.py").read_text(encoding="utf-8")
    assert isinstance(res.get("chore"), dict)
    assert res["chore"]["debug_prints_removed"] >= 1


# ── @chore pit crew ──────────────────────────────────────────────────────────


def _make_chore_project(tmp_path: Path) -> Path:
    proj = tmp_path / "choreproj"
    (proj / "src").mkdir(parents=True)
    (proj / "pyproject.toml").write_text("[tool.ruff]\nline-length = 100\n", encoding="utf-8")
    (proj / "package.json").write_text(json.dumps({"devDependencies": {"prettier": "^3.0.0"}}), encoding="utf-8")
    (proj / "src" / "a.py").write_text(
        "def add(x, y):\n    print('DEBUG add', x, y)\n    result = x + y\n    print(result)\n    return result\n",
        encoding="utf-8",
    )
    (proj / "src" / "b.js").write_text(
        "export function add(x, y) {\n  console.log('debug add', x, y);\n  debugger;\n  return x + y;\n}\n",
        encoding="utf-8",
    )
    return proj


def test_chore_sweep_formats_touched_files_cleans_debug_and_checks_parity(tmp_path):
    proj = _make_chore_project(tmp_path)
    which = lambda tool: f"/fake/bin/{tool}" if tool in ("ruff", "prettier") else ""
    specs = chore_crew.detect_formatters(str(proj), ["src/a.py", "src/b.js"], which_fn=which)
    by_name = {s["name"]: s for s in specs}
    assert "ruff" in by_name and "ruff-check-fix" in by_name and "prettier" in by_name
    assert by_name["ruff"]["files"] == ["src/a.py"]
    assert by_name["prettier"]["files"] == ["src/b.js"]

    ran_cmds: list[list[str]] = []

    def fake_runner(cmd, cwd, timeout=60):
        ran_cmds.append(list(cmd))
        return 0, "ok", ""

    res = chore_crew.run_chore_sweep(
        str(proj), ["src/a.py", "src/b.js"], runner=fake_runner, which_fn=which, timeout=10
    )
    assert res["ran"], res
    tools_ran = {r["tool"] for r in res["ran"]}
    assert {"ruff", "ruff-check-fix", "prettier"} <= tools_ran
    ruff_cmd = next(r["cmd"] for r in res["ran"] if r["tool"] == "ruff")
    assert ruff_cmd[:2] == ["ruff", "format"] and "src/a.py" in ruff_cmd
    assert "src/b.js" not in ruff_cmd
    prettier_cmd = next(r["cmd"] for r in res["ran"] if r["tool"] == "prettier")
    assert prettier_cmd[0] == "prettier" and "--write" in prettier_cmd and "src/b.js" in prettier_cmd
    # Debug prints removed; legitimate print preserved.
    py_after = (proj / "src" / "a.py").read_text(encoding="utf-8")
    assert "DEBUG add" not in py_after
    assert "print(result)" in py_after
    js_after = (proj / "src" / "b.js").read_text(encoding="utf-8")
    assert "console.log('debug add'" not in js_after
    assert "debugger" not in js_after
    assert res["debug_cleanup"]["removed_count"] == 3
    assert res["parity"]["ok"] is True
    assert res["ok"] is True


def test_chore_parity_detects_broken_exports_and_i18n_drift(tmp_path):
    proj = tmp_path / "parityproj"
    (proj / "locales").mkdir(parents=True)
    (proj / "bad.py").write_text('__all__ = ["present_fn", "missing_fn"]\n\ndef present_fn():\n    return 1\n', encoding="utf-8")
    (proj / "locales" / "en.json").write_text(json.dumps({"title": "Hi", "save": "Save"}), encoding="utf-8")
    (proj / "locales" / "ar.json").write_text(json.dumps({"title": "مرحبا"}), encoding="utf-8")
    report = chore_crew.check_export_i18n_parity(str(proj), ["bad.py"])
    assert report["ok"] is False
    assert any("missing_fn" in e for e in report["export_errors"])
    assert any("save" in e and "ar.json" in e for e in report["i18n_errors"])

    # /swarm chore modes render and stay non-destructive by default.
    modes = ("deps-upgrade", "dead-code-prune", "lint-debt", "docs-sync", "changelog-prep")
    for mode in modes:
        out = chore_crew.chore_mode(mode, str(proj), dry_run=True, which_fn=lambda t: "")
        assert out["ok"] is True
        assert out["mode"] == mode and out["dry_run"] is True
        assert f"Chore · {mode}" in out["text"]
    assert chore_crew.chore_mode("nope", str(proj))["ok"] is False
    cmd_text = commands._chore_text(None, "sess", "docs-sync")
    assert "Chore · docs-sync" in cmd_text


# ── desktop workstream UI + bundle ───────────────────────────────────────────


def test_desktop_workstream_ui_and_rebuilt_bundle_contract():
    src = (REPO_ROOT / "packages" / "desktop" / "src" / "07b-overview-workstreams.js").read_text(encoding="utf-8")
    panels = (REPO_ROOT / "packages" / "desktop" / "src" / "07c-overview-panels.js").read_text(encoding="utf-8")
    bundle = (REPO_ROOT / "packages" / "desktop" / "plugin.js").read_text(encoding="utf-8")
    for needle in ("FirstClassWorkstreamsPanel", "Land Workstream Now", "data-ws-land", "workstream_records", "contract_gate", "#ws:"):
        assert needle in src, f"missing UI contract: {needle}"
    assert "FirstClassWorkstreamsPanel" in panels
    routes_write = (PLUGIN_DIR / "dashboard" / "routes_write.py").read_text(encoding="utf-8")
    assert "land_workstream" in routes_write and "workstream_land" in routes_write
    for needle in ("Land Workstream Now", "data-ws-land", "data-ws-contract-gate", "land_workstream"):
        assert needle in bundle, f"rebuilt plugin.js missing: {needle}"
    assert "node --check" not in bundle
