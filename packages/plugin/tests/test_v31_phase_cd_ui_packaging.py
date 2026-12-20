"""v31 Phase C + Phase D: Live Cockpit Wiring, Retired /ui, CSS/i18n Consolidation & Packaging/Doc-Truth.

Hermetic tests (throwaway HERMES_HOME, zero LLM/network calls):
- ``_board/projection.py`` emits ``git_landed_sha`` (active_scope + top-level),
  ``review_receipt``, ``attention_zones``, and resolved ``interaction_mode``.
- ``_board/projection.py`` collapses the ``_brain_invoke`` reflection shim to direct ``_brain`` calls.
- ``GET /outbox`` read-only route (owner 200, worker 403, read rate-limit bucket).
- ``GET /room-settings`` route reflects ``loop_spec_json`` / ``.swarm/project.yaml`` / env.
- Cross-session ``POST /fork`` allows an authenticated new owner session to fork an archived
  swarm from Past Swarms while strictly blocking workers and active cross-room intruders with 403.
- Retired standalone ``GET /ui`` answers clean typed 404 JSON; ``standalone_ui.py`` & ``13c-standalone.js`` removed.
- Desktop cockpit polish checks (``07g-outbox.js``, ``07f-reversibility.js``, ``06-transport.js``,
  ``07a-overview-chrome.js``, ``08-board.js``, ``11-panel.js``, ``12-styles.js``, ``13-i18n.js``,
  ``14-index.js``, ``.hermes-package.json``, ``AGENTS.md``).
- ``scripts/verify_doc_truth.py`` accounts for all 7 runtime subpackages (100% runtime Python coverage).
- ``scripts/install.py`` scopes ``"src"`` ignore strictly to desktop and verifies embedded desktop
  ``plugin.js`` version lockstep against ``plugin.yaml``.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from _kit import PLUGIN_DIR, load

bus = load("bus")
board_state = load("board_state")
projection = load("_board.projection")
plugin_api = load("dashboard.plugin_api")
routes_read = load("dashboard.routes_read")
routes_write = load("dashboard.routes_write")
auth = load("dashboard.auth")

REPO_ROOT = PLUGIN_DIR.parent.parent
DESKTOP_DIR = REPO_ROOT / "packages" / "desktop"
DESKTOP_SRC = DESKTOP_DIR / "src"
PREFIX = "/api/plugins/hermes-swarm"


def _load_script(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_client() -> TestClient:
    app = FastAPI()

    @app.middleware("http")
    async def _attach_host_session(request, call_next):
        sess = request.headers.get("x-test-host-session", "").strip()
        if sess:
            request.state.session_id = sess
        return await call_next(request)

    app.include_router(plugin_api.router, prefix=PREFIX)
    return TestClient(app)


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    data = home / "plugin-data" / "swarm-bus"
    data.mkdir(parents=True, exist_ok=True)
    db = data / "swarm_bus.db"
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(data))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SWARM_INTERACTION_MODE", raising=False)
    monkeypatch.setattr(auth, "_bus_db", lambda: db)
    monkeypatch.setattr(auth, "_data_dir", lambda: data)
    board_state.clear_slice_cache()
    auth._SAY_SEEN.clear()
    yield {"home": home, "data": data, "db": db, "tmp": tmp_path}
    board_state.clear_slice_cache()
    auth._SAY_SEEN.clear()
    bus.close_pooled(db)


# ── 1. Board payload: git_landed_sha, review_receipt, attention_zones, interaction_mode ──


def test_board_payload_emits_reversibility_and_interaction_mode(env, monkeypatch):
    proj = env["tmp"] / "repo_rev"
    (proj / ".swarm").mkdir(parents=True, exist_ok=True)
    (proj / ".swarm" / "project.yaml").write_text("interaction_mode: room\n", encoding="utf-8")

    conn = bus.connect(env["db"])
    root = "sw_v31_rev"
    try:
        bus.scope_open(
            conn,
            root_swarm_id=root,
            owner_session="owner_rev",
            tier="B",
            vision_anchor={"goal": "Verify reversibility & room mode"},
            loop_spec={"project_root": str(proj)},
            scope_id=root,
        )
        bus.runtime_kv_set(conn, root, "landed_sha", "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678")
        receipt = {
            "scope_id": root,
            "verified": True,
            "git": {"base_sha": "0000000000000000000000000000000000000001", "landed_sha": "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"},
            "parked_followups": [{"path": "docs/todo.md", "reason": "out of scope"}],
            "attention_zones": {
                "ok": True,
                "order": ["red", "yellow", "green"],
                "show_first": "red",
                "red": [{"id": "r1", "kind": "parked_followup", "title": "docs/todo.md", "detail": "out of scope"}],
                "yellow": [{"id": "y1", "kind": "change", "title": "app.py", "why": "core logic"}],
                "green": [{"id": "g1", "kind": "test", "title": "test_app.py"}],
                "counts": {"red": 1, "yellow": 1, "green": 1, "total": 3},
            },
        }
        bus.artifact_add(
            conn,
            root,
            "owner_rev",
            "completion-receipt.json",
            "report",
            body=json.dumps(receipt),
            meta={"verified": True, "landed_sha": "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"},
        )
        payload = board_state.state_payload(conn, root, viewer="owner_rev", scope_id=root)
        assert payload["ok"] is True
        assert payload["git_landed_sha"] == "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
        assert payload["active_scope"]["git_landed_sha"] == "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
        assert isinstance(payload["review_receipt"], dict)
        assert payload["review_receipt"]["verified"] is True
        assert isinstance(payload["attention_zones"], dict)
        assert payload["attention_zones"]["counts"]["red"] == 1
        assert payload["active_scope"]["attention_zones"]["counts"]["total"] == 3
        # .swarm/project.yaml set interaction_mode: room
        assert payload["interaction_mode"] == "room"
        assert payload["active_scope"]["interaction_mode"] == "room"

        # Env override flips mode immediately even on warm slice cache!
        monkeypatch.setenv("HERMES_SWARM_INTERACTION_MODE", "pyramid")
        payload_env = board_state.state_payload(conn, root, viewer="owner_rev", scope_id=root)
        assert payload_env["interaction_mode"] == "pyramid"
    finally:
        bus.close_pooled(env["db"])


def test_projection_removed_brain_reflection_shim(env):
    assert not hasattr(projection, "_brain_invoke")
    assert not hasattr(projection, "_brain_fn")
    assert not hasattr(projection, "_brain_pkg_roots")

    proj = env["tmp"] / "repo_brain"
    proj.mkdir(parents=True, exist_ok=True)
    conn = bus.connect(env["db"])
    root = "sw_v31_brain"
    try:
        bus.scope_open(
            conn,
            root_swarm_id=root,
            owner_session="owner_b",
            tier="B",
            vision_anchor="Direct brain slice",
            loop_spec={"project_root": str(proj)},
            scope_id=root,
        )
        payload = board_state.state_payload(conn, root, viewer="owner_b", scope_id=root)
        assert payload["ok"] is True
        assert payload["brain"]["available"] is True
        assert payload["brain"]["project_root"] == str(proj)
    finally:
        bus.close_pooled(env["db"])


# ── 2. Read-only GET /outbox & GET /room-settings ────────────────────────────


def test_get_outbox_and_room_settings_routes(env, monkeypatch):
    proj = env["tmp"] / "repo_outbox"
    (proj / ".swarm").mkdir(parents=True, exist_ok=True)
    (proj / ".swarm" / "project.yaml").write_text("interaction_mode: room\n", encoding="utf-8")

    conn = bus.connect(env["db"])
    root = "sw_v31_ob"
    try:
        bus.scope_open(
            conn,
            root_swarm_id=root,
            owner_session="owner_ob",
            tier="B",
            vision_anchor="Outbox read route",
            loop_spec={"project_root": str(proj)},
            scope_id=root,
        )
        bus.roster_upsert(conn, root, "worker_ob", role_name="coder", role_profile="coder", parent_session="owner_ob")
        staged = bus.outbox_stage(
            conn,
            root,
            project_root=str(proj),
            kind="api",
            tool_name="http_post",
            command="POST /v1/deploy",
            reason="deploy preview",
            actor_session="worker_ob",
            title="Deploy preview",
        )
        assert staged["ok"] is True
    finally:
        bus.close_pooled(env["db"])

    client = _make_client()

    # Owner reads GET /outbox (200 OK, read rate bucket, returns staged cards)
    res_ok = client.get(
        f"{PREFIX}/outbox",
        params={"viewer": "owner_ob", "swarm": root, "scope_id": root},
        headers={"x-test-host-session": "owner_ob"},
    )
    assert res_ok.status_code == 200, res_ok.text
    body_ok = res_ok.json()
    assert body_ok["ok"] is True
    assert body_ok["count"] == 1
    assert body_ok["cards"][0]["title"] == "Deploy preview"

    # Worker is refused 403 on GET /outbox
    res_denied = client.get(
        f"{PREFIX}/outbox",
        params={"viewer": "worker_ob", "swarm": root, "scope_id": root},
        headers={"x-test-host-session": "worker_ob"},
    )
    assert res_denied.status_code == 403
    assert res_denied.json()["ok"] is False

    # GET /room-settings resolves .swarm/project.yaml -> room
    rs = client.get(
        f"{PREFIX}/room-settings",
        params={"viewer": "owner_ob", "swarm": root, "scope_id": root},
        headers={"x-test-host-session": "owner_ob"},
    )
    assert rs.status_code == 200, rs.text
    rs_body = rs.json()
    assert rs_body["ok"] is True
    assert rs_body["interaction_mode"] == "room"
    assert rs_body["room_composer"] is True


# ── 3. Cross-session POST /fork (Past Swarms in new owner chat) ──────────────


def test_cross_session_fork_from_archived_swarm_and_security_boundaries(env):
    proj = env["tmp"] / "repo_fork"
    proj.mkdir(parents=True, exist_ok=True)
    # Use per-session partitioned DB just like live Hermes sessions!
    old_db = bus.db_path_for_session("owner_old", create_for_owner=True, base_db_path=env["db"])
    conn = bus.connect(old_db)
    archived_id = "sw_v31_arch"
    active_id = "sw_v31_live"
    try:
        bus.scope_open(
            conn,
            root_swarm_id=archived_id,
            owner_session="owner_old",
            tier="B",
            vision_anchor={"goal": "Archived mission"},
            loop_spec={"project_root": str(proj)},
            scope_id=archived_id,
        )
        bus.roster_upsert(conn, archived_id, "worker_arch", role_name="coder", role_profile="coder", parent_session="owner_old")
        bus.fact_put(conn, archived_id, "stack", "python", author_session="owner_old")
        bus.post_msg(conn, archived_id, "owner_old", "primary", "info", "All done")
        bus.scope_close(conn, archived_id, closed_by="owner_old", summary="Completed")

        # Also open an active (non-archived) swarm owned by owner_old
        bus.scope_open(
            conn,
            root_swarm_id=active_id,
            owner_session="owner_old",
            tier="B",
            vision_anchor={"goal": "Live active mission"},
            loop_spec={"project_root": str(proj)},
            scope_id=active_id,
        )
    finally:
        bus.close_pooled(old_db)

    client = _make_client()

    # 1. Worker from the archived swarm is STRICTLY blocked with 403!
    r_worker = client.post(
        f"{PREFIX}/fork",
        json={"viewer": "worker_arch", "swarm": archived_id, "scope_id": archived_id, "at_seq": 999},
        headers={"x-test-host-session": "worker_arch"},
    )
    assert r_worker.status_code == 403, r_worker.text

    # 2. Another session CANNOT fork an ACTIVE (non-archived) swarm -> 403!
    r_active = client.post(
        f"{PREFIX}/fork",
        json={"viewer": "owner_new", "swarm": active_id, "scope_id": active_id, "at_seq": 999},
        headers={"x-test-host-session": "owner_new"},
    )
    assert r_active.status_code == 403, r_active.text

    # 3. Fresh authenticated owner session CAN Fork & Continue an ARCHIVED swarm -> 200 OK!
    r_ok = client.post(
        f"{PREFIX}/fork",
        json={
            "viewer": "owner_new",
            "swarm": archived_id,
            "scope_id": archived_id,
            "at_seq": 999,
            "override_goal": "Continue archived mission",
            "steer_note": "Pick up from Past Swarms",
        },
        headers={"x-test-host-session": "owner_new"},
    )
    assert r_ok.status_code == 200, r_ok.text
    fork_body = r_ok.json()
    assert fork_body["ok"] is True
    assert fork_body.get("cross_session_archive") is True
    forked_id = fork_body.get("forked_scope_id") or fork_body.get("scope_id")
    assert forked_id and forked_id != archived_id

    # Verify the forked scope is now owned by owner_new and readable via GET /state!
    st = client.get(
        f"{PREFIX}/state",
        params={"viewer": "owner_new", "swarm": forked_id, "scope_id": forked_id},
        headers={"x-test-host-session": "owner_new"},
    )
    assert st.status_code == 200, st.text
    st_body = st.json()
    assert st_body["ok"] is True
    assert st_body["active_scope"]["owner_session"] == "owner_new"

    # 4. Cross-scope IDOR on archived swarm still returns 404!
    r_idor = client.post(
        f"{PREFIX}/fork",
        json={"viewer": "owner_new", "swarm": archived_id, "scope_id": "sw-does-not-belong", "at_seq": 1},
        headers={"x-test-host-session": "owner_new"},
    )
    assert r_idor.status_code == 404, r_idor.text


# ── 4. Retired standalone GET /ui ────────────────────────────────────────────


def test_retired_standalone_ui_returns_clean_404_and_files_removed(env):
    assert not (PLUGIN_DIR / "dashboard" / "standalone_ui.py").exists()
    assert not (DESKTOP_SRC / "13c-standalone.js").exists()
    assert not (DESKTOP_SRC / "18-outbox.js").exists()
    assert (DESKTOP_SRC / "07g-outbox.js").is_file()

    client = _make_client()
    r = client.get(f"{PREFIX}/ui")
    assert r.status_code == 404
    body = r.json()
    assert body["ok"] is False
    assert body["error_code"] == "not_found"
    assert body["http_status"] == 404


# ── 5. Desktop cockpit consolidation & stale copy fixes ──────────────────────


def test_desktop_cockpit_consolidation_and_copy_truth():
    transport = (DESKTOP_SRC / "06-transport.js").read_text(encoding="utf-8")
    chrome = (DESKTOP_SRC / "07a-overview-chrome.js").read_text(encoding="utf-8")
    rev = (DESKTOP_SRC / "07f-reversibility.js").read_text(encoding="utf-8")
    outbox = (DESKTOP_SRC / "07g-outbox.js").read_text(encoding="utf-8")
    board = (DESKTOP_SRC / "08-board.js").read_text(encoding="utf-8")
    panel = (DESKTOP_SRC / "11-panel.js").read_text(encoding="utf-8")
    styles = (DESKTOP_SRC / "12-styles.js").read_text(encoding="utf-8")
    i18n = (DESKTOP_SRC / "13-i18n.js").read_text(encoding="utf-8")
    index = (DESKTOP_SRC / "14-index.js").read_text(encoding="utf-8")
    pkg_json = json.loads((DESKTOP_DIR / ".hermes-package.json").read_text(encoding="utf-8"))
    agents_md = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")

    # 06-transport: hidden-tab polling paused for useTelemetry and useLane (3 occurrences including useSwarm)
    assert transport.count("document.hidden") >= 3

    # 07a-overview-chrome: surfaces OBS-05 waiting_reason and SILENT-01 config_warnings
    assert "status.waiting_reason" in chrome and "status.config_warnings" in chrome
    assert "data-hsw-waiting-reason" in chrome and "data-hsw-config-warning" in chrome

    # 07f-reversibility: stored_session on /artifact + zero no-op chip early-returns + i18n
    assert "storedSessionQueryParam" in rev
    assert "if (chip.action === 'request_changes' || chip.action === 'focus_red'" not in rev
    assert "t('overview.rev.attnTitle')" in rev

    # 07g-outbox: uses GET /outbox (with fallback) and i18n keys
    assert "/outbox?viewer=" in outbox
    assert "t('outbox.title')" in outbox and "t('outbox.approveAll'" in outbox

    # 08-board + 11-panel + 12-styles + 13-i18n: consolidated CSS and i18n tables
    assert "BOARD2_CSS" not in board and "hsw-board2-style" not in board
    assert "BOARD_V2_TEXT" not in board and "BOARD_ROOM_TEXT" not in board
    assert "PANEL_COPY" not in panel
    assert ".hsw-board-v2" in styles and ".hsw-diag-banner" in styles
    assert "boardRoom:" in i18n and "boardV2:" in i18n and "explorer:" in i18n and "outbox:" in i18n

    # 14-index: standalone mount removed; accurate 6-tab description
    assert "scheduleStandaloneMount" not in index
    for tab_name in ("Overview", "Board", "Members", "Files", "Graph", "Past"):
        assert tab_name in index
        assert tab_name in pkg_json["description"]

    # AGENTS.md: no hardcoded 0.27.1; accurate 6-tab description
    assert "0.27.1" not in agents_md
    assert "6-tab ADE cockpit" in agents_md


# ── 6. Doc-truth & Installer packaging checks ────────────────────────────────


def test_verify_doc_truth_covers_all_runtime_subpackages():
    vdt = _load_script("verify_doc_truth_v31", REPO_ROOT / "scripts" / "verify_doc_truth.py")
    area_dirs = {Path(d).as_posix() for _, d, _, _ in vdt.AREAS}
    for sub in ("_brain", "_devops", "_hygiene", "_protocols", "_se", "_spaces", "_stewards"):
        assert f"packages/plugin/{sub}" in area_dirs, f"missing {sub} in verify_doc_truth.AREAS"
    # Every runtime underscore subpackage in packages/plugin/ must be covered.
    actual_runtime = {
        f"packages/plugin/{p.name}"
        for p in PLUGIN_DIR.iterdir()
        if p.is_dir() and p.name.startswith("_") and p.name != "__pycache__"
    }
    assert actual_runtime <= area_dirs, f"unaccounted runtime subpackages: {actual_runtime - area_dirs}"


def test_installer_src_ignore_scoped_to_desktop_and_verifies_plugin_js_version(tmp_path):
    inst = _load_script("install_v31", REPO_ROOT / "scripts" / "install.py")

    # "src" is ignored ONLY for desktop, never for plugin source trees.
    assert "src" not in inst.PLUGIN_IGNORE("any", ["src", "__pycache__"])
    assert "src" in inst.DESKTOP_IGNORE("any", ["src", "__pycache__"])
    assert inst._ignore_for_source(inst.DESKTOP_SRC) is inst.DESKTOP_IGNORE
    assert inst._ignore_for_source(inst.PLUGIN_SRC) is inst.PLUGIN_IGNORE

    # End-to-end install + verify, then corrupt embedded version in installed desktop/plugin.js.
    home = tmp_path / "hermes-inst"
    assert inst.main(["--hermes-home", str(home)]) == 0
    assert inst.verify_install(home) == 0

    pjs = home / "desktop-plugins" / "hermes-swarm" / "plugin.js"
    original = pjs.read_text(encoding="utf-8")
    mutated = re.sub(r"PLUGIN_VERSION_FALLBACK\s*=\s*'[^']+'", "PLUGIN_VERSION_FALLBACK = '0.0.1'", original, count=1)
    assert mutated != original
    pjs.write_text(mutated, encoding="utf-8")
    assert inst.verify_install(home) == 1
