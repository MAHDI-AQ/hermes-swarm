"""v17.0.0 Universal Mission Control, Native Plugin Settings, 32-Agent Pods & Dual-Swarm Forensic Suite.

Exercises every v17.0.0 invariant inside isolated temporary HERMES_HOME sandboxes with zero
mutations to live Hermes stores:
  1. Lockstep 17.0.0 across all manifests/modules/skills/desktop, 8-key config_schema parsing via
     hermes_cli.plugins_manifest, live get_runtime_config(refresh=True), ui_prefs & pod grouping
     metadata in board_state, lean progressive-disclosure skills + references/*.md, and repo hygiene.
  2. Fresh per-run run_subagent_id on _run_worker wakes while preserving saved_sid durable history
     lookup, leaf-only _LEAF_CONCURRENCY_SEM so @coordinator/@lead never starve, and 32-agent pod caps.
  3. Universal domain detection (_infer_domain_profile picking research/writing/planning inside a
     .git repo), non-SWE role policies (allow_scratch_write=True), localization aliases & globs,
     and expanded _COORDINATOR_COORD_GLOBS.
  4. Dual-swarm forensic fixes: hive_scope(action='list') -> status, integer artifact IDs in
     hive_submit attachments, exit-0 verification probe evidence, read-only own-blob heredoc vs
     blob write/foreign blob, SCR+sqlite3 vs swarm_bus.db, eff_cwd & /tmp/ vs traversal, and
     verifier scratch-confined scripts vs pip install/rm -rf/workspace edits.
"""

from __future__ import annotations

import base64
import contextlib
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from _kit import canonical_version, find_hermes_agent_dir, load

init = load("__init__")
bus = load("bus")
tools = load("tools")
schemas = load("schemas")
loop_driver = load("loop_driver")
policies = load("policies")
watchdog = load("watchdog")
board_state = load("board_state")

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO_ROOT
DESKTOP_DIR = REPO_ROOT / "desktop"
HERMES_AGENT_DIR = find_hermes_agent_dir()

_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
)


def _clear_runtime_state() -> None:
    for lock_attr, col_attr in (
        ("LIVE_ACTIVITY_LOCK", "LIVE_ACTIVITY"),
        ("_LIVE_LOCK", "LIVE_ACTIVITY"),
        ("_REARM_LOCK", "_REARM_QUEUE"),
        ("_REARM_LOCK", "_REARM"),
        ("_TERMINAL_LOCK", "_TERMINAL_OUTPUTS"),
        ("_STREAK_LOCK", "_FAILURE_STREAK"),
        ("_STREAK_LOCK", "_CONSEC_ERR"),
        ("_TIP_ALIAS_LOCK", "_TIP_ALIAS_MAP"),
        ("_TIP_ALIAS_LOCK", "_TIP_ALIASES"),
        ("_GIT_SHA_LOCK", "_GIT_SHA_CACHE"),
        ("_SPAWN_CTX_LOCK", "_SPAWN_CONTEXT"),
        ("_NON_SWARM_LOCK", "_NON_SWARM_SEEN"),
        ("_OPT_IN_LOCK", "_LIVE_LLM_SESSIONS"),
        ("_OPT_IN_LOCK", "_SWARM_OPT_IN_SESSIONS"),
        ("_OPT_IN_LOCK", "_SLASH_OPT_IN_SESSIONS"),
        ("_OPT_IN_LOCK", "_OPT_OUT_SESSIONS"),
        ("_OPT_IN_LOCK", "_SWARM_DISCOVERY_SESSIONS"),
        ("_OPT_IN_LOCK", "_TURN_STATUS_ONLY_SESSIONS"),
        ("_OPT_IN_LOCK", "_STICKY_PROMPT_MODE"),
        ("_ROLE_HINT_LOCK", "_ROLE_HINT_QUEUE"),
        ("_REPLAY_LOCK", "_REPLAY_COOLDOWN"),
        ("_SEEN_STEER_LOCK", "_SEEN_STEERS"),
        ("_SEEN_STEER_LOCK", "_FINAL_NOTICES_DELIVERED"),
        ("_RECENT_SWARM_LOCK", "_RECENT_SWARM_SESSIONS"),
        ("_TITLED_PASTE_LOCK", "_TITLED_PASTE_SESSIONS"),
        ("_SESSION_COORDS_LOCK", "_SESSION_COORDS"),
        ("_SESSION_COORDS_LOCK", "_SESSION_KEY_TO_IDS"),
        ("_SETTLE_LOCK", "_SETTLED_TIMERS"),
        ("_TURN_MUT_LOCK", "_TURN_MUTATED"),
    ):
        lock = getattr(init, lock_attr, None)
        coll = getattr(init, col_attr, None)
        if lock is not None and coll is not None:
            with lock:
                coll.clear()


class _V17FakeCtx:
    def __init__(self, cwd: Path, config: dict | None = None):
        self.cwd = str(cwd)
        self._config = dict(config or {})
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []

    def get_config(self) -> dict:
        return dict(self._config)

    def register_tool(self, *, name, description="", parameters=None, handler=None, schema=None, **_kw):
        self.tools.append({"name": name, "description": description, "parameters": parameters, "schema": schema, "handler": handler})

    def register_hook(self, event, fn):
        self.hooks[event] = fn

    def register_command(self, name, fn, description="", **_kw):
        self.commands[name] = (fn, description)

    def register_skill(self, *_a, **_kw):
        return None

    def inject_message(self, session_id: str, text: str, **_kw) -> bool:
        self.injected.append((str(session_id), str(text)))
        return True


@pytest.fixture
def v17_env(tmp_path, monkeypatch):
    local_app = tmp_path / "LocalAppData"
    hh_dir = local_app / "hermes"
    hh_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("HERMES_HOME", str(hh_dir))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SESSION_KEY", raising=False)
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(ws_dir)

    _clear_runtime_state()
    loop_driver.reset_runtime_for_start()
    ctx = _V17FakeCtx(cwd=ws_dir)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)

    yield hh_dir, ws_dir, ctx

    with contextlib.suppress(Exception):
        watchdog.stop(timeout_s=1.0)
    _clear_runtime_state()
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    watchdog.set_plugin_ctx(None)
    init._PLUGIN_CTX = None  # noqa: SLF001
    bus.close_and_checkpoint()


def _bootstrap_root_with_coord(
    ctx: _V17FakeCtx,
    monkeypatch: pytest.MonkeyPatch,
    *,
    owner_sess: str = "sess_v17_pri",
    coord_sess: str = "sess_v17_coord",
    goal: str = "Deliver v17 Mission Control",
) -> tuple[str, Path]:
    ctx.hooks["pre_llm_call"](
        session_id=owner_sess,
        user_message=f"/swarm {goal}",
        system_prompt="",
    )
    opened = json.loads(tools.hive_scope({"action": "open", "goal": goal}, session_id=owner_sess))
    assert opened["ok"] is True
    scope_id = opened["scope_id"]
    db_file = bus.db_path_for_owner(owner_sess)

    orig_spawn_step = loop_driver.spawn_step
    seq_i = [0]

    def _fake_coord_spawn(c, conn, sc_id, step_id, **kw):
        seq_i[0] += 1
        st = loop_driver._step_fetch(conn, sc_id, step_id) or {}  # noqa: SLF001
        ln = str(st.get("lane_key") or st.get("name") or "coordinator")
        role_p = str(kw.get("role_profile") or st.get("role_profile") or "coordinator")
        cs = coord_sess if role_p == "coordinator" else f"sess_{ln}_{step_id}"
        bus.roster_upsert(
            conn, sc_id, cs, subagent_id=f"sa-{seq_i[0]}", role_name=ln,
            role_profile=role_p, goal=str(kw.get("objective") or ""),
            allowed_paths=list(kw.get("allowed_paths") or []), state="active",
        )
        bus.step_claim_cas(conn, sc_id, cs, step_id=int(step_id))
        return {"ok": True, "scope_id": sc_id, "step_id": step_id, "lane_key": ln, "role_profile": role_p, "child_session": cs, "launched": True}

    monkeypatch.setattr(loop_driver, "spawn_step", _fake_coord_spawn)
    try:
        sp = json.loads(
            tools.hive_spawn(
                {"name": "coordinator", "role": "coordinator", "brief": "Plan and verify wave cleanly"},
                session_id=owner_sess,
            )
        )
        assert sp["ok"] is True and sp["launched"] is True
    finally:
        monkeypatch.setattr(loop_driver, "spawn_step", orig_spawn_step)
    return scope_id, db_file


def test_v17_lockstep_config_schema_ui_prefs_and_progressive_skills(v17_env):
    """Covers 17.0.0 lockstep, 8-key config_schema, get_runtime_config, ui_prefs/pod metadata, skills & repo hygiene."""
    hh_dir, _ws_dir, ctx = v17_env

    # 1. Version lockstep
    ver = canonical_version()
    assert init.VERSION == ver and bus.VERSION == ver
    manifest_txt = (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")
    swarm_txt = (PLUGIN_DIR / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")
    coop_txt = (PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md").read_text(encoding="utf-8")
    desktop_js = (DESKTOP_DIR / "plugin.js").read_text(encoding="utf-8")
    assert f'version: "{ver}"' in manifest_txt
    assert f'version: "{ver}"' in swarm_txt
    assert f'version: "{ver}"' in coop_txt
    assert f"PLUGIN_VERSION_FALLBACK = '{ver}'" in desktop_js

    # 2. Lean progressive-disclosure skills + references/*.md
    s_desc, s_fm = init._parse_skill_frontmatter(PLUGIN_DIR / "skills" / "swarm" / "SKILL.md")  # noqa: SLF001
    c_desc, c_fm = init._parse_skill_frontmatter(PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md")  # noqa: SLF001
    # Iter 4B added executable python example lines (L3 lint) keeping SKILL.md ultra-compact (<= 30 lines).
    assert s_fm.get("version") == ver and len(swarm_txt.splitlines()) <= 30 and len(s_desc) == 58
    assert c_fm.get("version") == ver and len(coop_txt.splitlines()) <= 18 and len(c_desc) == 57
    for ref_name in ("topologies.md", "domain-playbooks.md", "qa-and-verification.md"):
        ref_p = PLUGIN_DIR / "skills" / "swarm" / "references" / ref_name
        assert ref_p.is_file() and ref_p.stat().st_size > 200

    # 3. 8-key config_schema parses cleanly via hermes_cli.plugins_manifest & live get_runtime_config(refresh=True)
    expected_keys = {
        "max_concurrent_children", "tree_cap", "default_topology", "qa_gate_mode",
        "require_visual_qa", "mascot_motion", "default_members_density", "collapse_completed_threshold",
    }
    if HERMES_AGENT_DIR is not None and str(HERMES_AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(HERMES_AGENT_DIR))
    try:
        from hermes_cli.plugins_manifest import parse_manifest_file
    except ImportError:
        parse_manifest_file = None
    if parse_manifest_file is not None:
        m = parse_manifest_file(PLUGIN_DIR / "plugin.yaml", PLUGIN_DIR, "user", "")
        assert expected_keys <= set((m.config_schema or {}).keys())

    cfg_yaml = hh_dir / "config.yaml"
    cfg_yaml.write_text(
        "plugins:\n  hermes-swarm:\n    max_concurrent_children: 12\n    mascot_motion: minimal\n    default_members_density: matrix\n    collapse_completed_threshold: 16\n",
        encoding="utf-8",
    )
    live_cfg = init.get_runtime_config(refresh=True)
    assert int(live_cfg["max_concurrent_children"]) == 12
    assert live_cfg["mascot_motion"] == "minimal"
    assert live_cfg["default_members_density"] == "matrix"
    assert int(live_cfg["collapse_completed_threshold"]) == 16

    # 4. board_state emits ui_prefs and pod grouping metadata (parent_scope_id, workstream_id, is_lead, pod_label)
    pri, coord, lead_s, coder_s = "sess_v17_bs_p", "sess_v17_bs_c", "sess_v17_bs_l", "sess_v17_bs_w"
    root_sc = "sw-v17-ui"
    db_file = bus.db_path_for_owner(pri)
    conn = bus.connect(db_file)
    try:
        bus.scope_open(conn, root_swarm_id=root_sc, owner_session=pri, tier="C", vision_anchor="Pod test", scope_id=root_sc)
        bus.roster_upsert(conn, root_sc, coord, subagent_id="sa-c", role_name="coordinator", role_profile="coordinator", state="waiting")
        sub_sc = f"{root_sc}:pod1"
        bus.scope_open(conn, root_swarm_id=root_sc, parent_scope_id=root_sc, owner_session=coord, tier="B", vision_anchor="Core Pod", scope_id=sub_sc)
        bus.roster_upsert(conn, sub_sc, lead_s, subagent_id="sa-l", role_name="core-lead", role_profile="lead", state="active")
        bus.roster_upsert(conn, sub_sc, coder_s, subagent_id="sa-w", role_name="api", role_profile="coder", state="active")
        payload = board_state.state_payload(conn, root_sc, viewer=pri, scope_id="all")
    finally:
        bus.close_pooled(db_file)

    assert payload["ui_prefs"]["mascot_motion"] == "minimal"
    assert payload["ui_prefs"]["default_members_density"] == "matrix"
    assert payload["ui_prefs"]["collapse_completed_threshold"] == 16
    m_lead = next(m for m in payload["members"] if m["name"] == "core-lead")
    assert m_lead["is_lead"] is True and m_lead["parent_scope_id"] == root_sc and m_lead["pod_label"]

    # 5. Hygiene: zero secrets, personal paths, or forbidden words in production/skills/desktop
    forb_re = re.compile(r"\b(?:" + "gi" + "rl" + r")\b", re.IGNORECASE)
    leak_re = re.compile(r"beatforge|relaylab|circuitlab|pulselab|starhop|swarm-demos|\bhive_wake\b", re.IGNORECASE)
    for prod_file in [*PLUGIN_DIR.rglob("*.py"), *PLUGIN_DIR.rglob("*.md"), PLUGIN_DIR / "plugin.yaml", DESKTOP_DIR / "plugin.js"]:
        if prod_file.name in {"AGENTS.local.md", "AGENTS.md", "CHANGELOG.md", "SECURITY.md", "PRIVACY.md", "CONTRIBUTING.md", "README.md"}:
            continue  # repo-root docs / historical changelog (not plugin runtime or skills)
        if any(
            p in {"tests", "__pycache__", "docs", "desktop-src", "scripts", "node_modules", "hermes-swarm-brain-locks"}
            or p.startswith(".")
            or p.startswith("pytest-of-")
            or p.startswith("swarm-golden-repo-")
            for p in prod_file.parts
        ):
            continue
        txt = prod_file.read_text(encoding="utf-8")
        assert not forb_re.search(txt), f"Forbidden token in {prod_file}"
        if prod_file.suffix == ".md" or prod_file.name in ("plugin.yaml", "plugin.js", "schemas.py"):
            assert not leak_re.search(txt), f"Leak token in {prod_file}"
        if prod_file.name != "plugin.yaml" and prod_file.name != "AGENTS.md":
            assert not re.search(r"(?:[A-Za-z]:\\Users\\|/home/|/Users/)(?!\.\.\.|<)[A-Za-z0-9._-]+", txt), f"Personal path in {prod_file}"


def test_v17_fresh_run_subagent_id_leaf_semaphore_and_pod_scale(v17_env, monkeypatch):
    """_run_worker mints fresh run_subagent_id per wake while looking up saved_sid history; leaf semaphore never starves @coordinator/@lead."""
    _hh_dir, _ws_dir, ctx = v17_env
    pri = "sess_v17_run_pri"
    coord = "sess_v17_run_coord"
    worker = "sess_v17_run_w"
    scope_id, db_file = _bootstrap_root_with_coord(ctx, monkeypatch, owner_sess=pri, coord_sess=coord)

    conn = bus.connect(db_file)
    try:
        st_w = bus.step_create(conn, scope_id, name="worker", role_profile="coder", work_packet={"objective": "Implement module"})
        bus.roster_upsert(conn, scope_id, worker, subagent_id="sa-0-initial", role_name="worker", role_profile="coder", state="waiting")
        bus.step_claim_cas(conn, scope_id, worker, step_id=int(st_w))

        # 0 = unlimited default + configurable tree_cap >= 32
        assert bus.MEMBER_CAP_CEILING == 0
        c_sc = "sw-v17-tierc"
        bus.scope_open(conn, root_swarm_id=c_sc, owner_session=pri, tier="C", vision_anchor="Pod 32", scope_id=c_sc)
        snap = bus._budget_snapshot(conn, c_sc, c_sc)  # noqa: SLF001
        assert snap["tree_cap"] == 0
        bus.set_limits(tree_cap=32)
        try:
            snap_capped = bus._budget_snapshot(conn, c_sc, c_sc)  # noqa: SLF001
            assert snap_capped["tree_cap"] >= 32
        finally:
            bus.set_limits(tree_cap=0)
    finally:
        bus.close_pooled(db_file)

    seen_lookup_sids: list[str] = []
    seen_child_subagent_ids: list[str] = []

    class _FakeChild:
        def __init__(self, **_kw):
            pass

    def _fake_load_stored(store, saved_sid, parents):
        seen_lookup_sids.append(str(saved_sid or ""))
        return [{"role": "user", "content": "prior"}]

    class _SyncExecutor:
        def submit(self, fn, *a, **kw):
            fn(*a, **kw)
            return SimpleNamespace(result=lambda timeout=None: None)

    class _FakeStore:
        messages = SimpleNamespace(read_conversation=lambda *_a, **_k: [{"role": "user", "content": "prior"}])
        sessions = SimpleNamespace(reopen=lambda *_a, **_k: None)
        def __enter__(self):
            return self
        def __exit__(self, *_a):
            return False

    def _fake_stored_fn(store, saved_sid, parents):
        seen_lookup_sids.append(str(saved_sid or ""))
        return "tip_saved"

    def _fake_build_child(**kw):
        seen_child_subagent_ids.append(str(kw.get("subagent_id") or ""))
        return SimpleNamespace(session_id="child_tip", subagent_id=kw.get("subagent_id"))

    def _fake_lazy(mod, attr):
        return {
            ("persistence_assembly", "open_persistence"): lambda _p: _FakeStore(),
            ("persistence_assembly", "profile_scope"): lambda: "user",
            ("persistence.conversation.messages", "ConversationRequest"): lambda **_k: SimpleNamespace(**_k),
            ("agent.subagents.sessions", "stored_child_session"): _fake_stored_fn,
            ("agent.subagents.results", "_build_child_preserving_parent_tools"): _fake_build_child,
            ("agent.subagents.results", "_run_child_lifecycle"): lambda *_a, **_k: None,
        }.get((mod, attr))

    fake_parent = SimpleNamespace(enabled_toolsets=["file", "terminal"], _delegate_depth=0)
    monkeypatch.setattr(loop_driver, "_get_executor", lambda _ctx=None: _SyncExecutor())
    monkeypatch.setattr(loop_driver, "_lazy_hermes_attr", _fake_lazy)
    monkeypatch.setattr(loop_driver, "_is_real_ai_agent", lambda ag: ag is not None)
    monkeypatch.setattr(loop_driver, "_resolve_live_parent_agent", lambda *_a, **_k: fake_parent)

    for _wake_i in range(2):
        conn = bus.connect(db_file)
        try:
            bus.roster_upsert(conn, scope_id, worker, subagent_id="sa-0-initial", role_name="worker", role_profile="coder", state="waiting")
            res = loop_driver.wake_teammate(scope_id, scope_id, worker, "Wake now", ctx=ctx, conn=conn)
            assert res["ok"] is True
        finally:
            bus.close_pooled(db_file)

    assert seen_lookup_sids == ["sa-0-initial", "sa-0-initial"]
    assert len(seen_child_subagent_ids) == 2
    assert len(set(seen_child_subagent_ids)) == 2
    assert "sa-0-initial" not in seen_child_subagent_ids

    # Leaf-only semaphore: saturating _LEAF_CONCURRENCY_SEM never blocks @coordinator or @lead
    cap = loop_driver._max_concurrent_children_cap(ctx)  # noqa: SLF001
    acquired = 0
    try:
        for _ in range(cap):
            loop_driver._LEAF_CONCURRENCY_SEM.acquire(cap)  # noqa: SLF001
            acquired += 1
        assert loop_driver._LEAF_CONCURRENCY_SEM._in_use == cap  # noqa: SLF001
        conn = bus.connect(db_file)
        try:
            bus.roster_upsert(conn, scope_id, coord, subagent_id="sa-coord", role_name="coordinator", role_profile="coordinator", state="waiting")
            coord_res = loop_driver.wake_teammate(scope_id, scope_id, coord, "Coordinate pod", ctx=ctx, conn=conn)
            assert coord_res["ok"] is True
        finally:
            bus.close_pooled(db_file)
    finally:
        for _ in range(acquired):
            loop_driver._LEAF_CONCURRENCY_SEM.release()  # noqa: SLF001


def test_v17_universal_domain_detection_and_multi_domain_policies(v17_env, ws_dir=None):
    """_infer_domain_profile evaluates goal/domain before .git cwd; policies support non-SWE roles, localization & coord docs."""
    _hh_dir, ws_dir, _ctx = v17_env
    (ws_dir / ".git").mkdir(exist_ok=True)
    (ws_dir / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")

    assert tools._infer_domain_profile("Synthesize peer-reviewed literature survey on battery chemistry", "", "") == "research"  # noqa: SLF001
    assert tools._infer_domain_profile("Write editorial localization guide and Spanish glossary", "", "") == "writing"  # noqa: SLF001
    assert tools._infer_domain_profile("Design Q3 roadmap and milestone plan", "", "") == "planning"  # noqa: SLF001
    assert tools._infer_domain_profile("Analyze metrics", "", "", explicit_domain="analytics") == "research"  # noqa: SLF001

    parent_ts = ["file", "terminal", "web", "browser", "vision"]
    for role_name in ("researcher", "briefer", "analyst", "auditor", "security"):
        prof = policies.get_role_profile(role_name)
        assert prof.allow_scratch_write is True
        eff = set(policies.resolve_child_toolsets(prof, parent_toolsets=parent_ts))
        assert {"web", "browser", "vision"} <= eff, f"{role_name} missing research/visual tools: {eff}"

    assert policies.get_role_profile("translator").name == "editor"
    assert policies.get_role_profile("l10n").name == "editor"
    assert "locales/**" in policies.get_role_profile("documenter").default_path_globs
    assert policies._is_coord_doc_name("editorial-plan.md") is True  # noqa: SLF001
    assert policies._is_coord_doc_name("rubric.md") is True  # noqa: SLF001


def test_v17_forensic_hive_fixes_and_scratch_guards(v17_env, monkeypatch):
    """Covers hive_scope(list), int attachments, probe evidence, blob heredoc, SCR+sqlite3, /tmp/ & verifier scripts."""
    hh_dir, ws_dir, ctx = v17_env
    pri = "sess_v17_for_pri"
    coord = "sess_v17_for_coord"
    ver = "sess_v17_for_ver"

    scope_id, db_file = _bootstrap_root_with_coord(ctx, monkeypatch, owner_sess=pri, coord_sess=coord)

    # 1. hive_scope(action='list') -> status
    listed = json.loads(tools.hive_scope({"action": "list"}, session_id=coord))
    assert listed["ok"] is True and listed["scope_id"] == scope_id

    # Setup verifier + coder step + integer artifact ID
    conn = bus.connect(db_file)
    try:
        st_c = bus.step_create(conn, scope_id, name="coder", role_profile="coder", work_packet={"objective": "Code", "allowed_paths": ["src/"]})
        bus.roster_upsert(conn, scope_id, "sess_c", subagent_id="sa-c", role_name="coder", role_profile="coder", state="active")
        bus.step_claim_cas(conn, scope_id, "sess_c", step_id=int(st_c))
        bus.step_submit(conn, scope_id, st_c, "sess_c", status="done", summary="Done")

        st_v = bus.step_create(conn, scope_id, name="qa", role_profile="verifier", work_packet={"objective": "Verify", "max_tool_calls": 0})
        bus.roster_upsert(conn, scope_id, ver, subagent_id="sa-v", role_name="qa", role_profile="verifier", state="active")
        bus.step_claim_cas(conn, scope_id, ver, step_id=int(st_v))

        ver_scratch = Path(bus.scratch_root_for_owner(pri, scope_id)) / "qa"
        ver_scratch.mkdir(parents=True, exist_ok=True)
        conn.execute(
            "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
            (json.dumps({"objective": "Verify", "scratch_dir": str(ver_scratch), "max_tool_calls": 0}), scope_id, int(st_v)),
        )
        shot = ver_scratch / "check.png"
        shot.write_bytes(_TINY_PNG)
        art = bus.artifact_add(conn, scope_id, ver, "check.png", type_value="screenshot", meta={"path": str(shot)}, mime_type="image/png", step_id=int(st_v))
        art_id = int(art["id"])
    finally:
        bus.close_pooled(db_file)

    # 2. Read-only own-blob heredoc ALLOWED vs blob write & foreign blob BLOCKED
    own_blob_dir = Path(bus.blob_vault_dir(scope_id, owner_session=pri))
    own_blob_dir.mkdir(parents=True, exist_ok=True)
    own_blob = own_blob_dir / "demo.png"
    own_blob.write_bytes(_TINY_PNG)
    foreign_blob = Path(bus.blob_vault_dir("sw-other", owner_session="other_owner")) / "x.png"
    assert ctx.hooks["pre_tool_call"](
        tool_name="terminal",
        args={"command": f"python - <<'EOF'\nprint(open(r'{own_blob}', 'rb').read(4))\nEOF"},
        session_id=ver,
    ) is None
    blk_blob_w = ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": f"echo x > '{own_blob}'"}, session_id=ver)
    assert isinstance(blk_blob_w, dict) and blk_blob_w.get("action") == "block"
    blk_blob_f = ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": f"cat '{foreign_blob}'"}, session_id=ver)
    assert isinstance(blk_blob_f, dict) and blk_blob_f.get("action") == "block"

    # 3. SCR=.../scratch/... + project-local sqlite3 ALLOWED vs swarm_bus.db BLOCKED
    assert ctx.hooks["pre_tool_call"](
        tool_name="terminal",
        args={"command": f'SCR="{ver_scratch.as_posix()}"\npython -c "import sqlite3; print(sqlite3.sqlite_version)" > "$SCR/res.txt"'},
        session_id=ver,
    ) is None
    blk_bus = ctx.hooks["pre_tool_call"](
        tool_name="terminal",
        args={"command": f'python -c "import sqlite3; sqlite3.connect(r\'{db_file}\')"'},
        session_id=ver,
    )
    assert isinstance(blk_bus, dict) and blk_bus.get("action") == "block"

    # 4. Verifier scratch-confined scripts & /tmp/ ALLOWED vs pip install / rm -rf / workspace / /tmp/../etc/passwd BLOCKED
    assert ctx.hooks["pre_tool_call"](
        tool_name="terminal",
        args={"command": f"cd '{ver_scratch.as_posix()}' && node -e \"require('fs').writeFileSync('out.json', '{{}}')\""},
        session_id=ver,
    ) is None
    assert ctx.hooks["pre_tool_call"](
        tool_name="terminal",
        args={"command": "echo ok > /tmp/v17_probe.log"},
        session_id=ver,
    ) is None
    for bad_cmd in (
        f"pip install playwright > '{ver_scratch.as_posix()}/pip.log'",
        f"rm -rf '{ws_dir}'",
        "echo hack > /tmp/../etc/passwd",
        f"echo hack > '{ws_dir / 'app.py'}'",
    ):
        blk = ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": bad_cmd}, session_id=ver)
        assert isinstance(blk, dict) and blk.get("action") == "block", f"Expected block for {bad_cmd}"

    # 5. Integer artifact ID in attachments + exit-0 verification probe evidence
    ctx.hooks["post_tool_call"](
        tool_name="terminal",
        args={"command": "python -c \"print('ok')\""},
        result={"output": "ok", "returncode": 0},
        session_id=ver,
    )
    sub_v = json.loads(
        tools.hive_submit(
            {"outcome": "pass", "target": st_c, "summary": "Inspected check.png via vision_analyze", "attachments": [art_id]},
            session_id=ver,
        )
    )
    assert sub_v["ok"] is True and sub_v["verdict"] == "PASS"
