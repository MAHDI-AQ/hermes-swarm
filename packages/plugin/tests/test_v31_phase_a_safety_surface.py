"""v0.31 Phase A — Data-Safety Hazards, Live WS Sync, Messaging & Installer Safety.

Hermetic unit tests (synthetic tmp_path fixtures, zero network/LLM calls) verifying:
  1. ``_stewards/warden.py``: ``DEFAULT_RSI_MODE = "off"`` (opt-in modes still work).
  2. ``_stewards/canary_ledger.py``: ``_target_file`` resolves ``.swarm/`` through
     ``_brain.layout.resolve_swarm_dir(project_root)`` without polluting clean repos.
  3. ``_hygiene/repo_janitor.py``: refuses to move files in non-git dirs unless
     ``allow_non_git=True``.
  4. ``_hooks/live_wiring.py``: automatic close-time janitor sweep gated behind
     opt-in ``auto_janitor_on_close`` (default ``False``).
  5. ``_devops/iac_guard.py``: ``stage_iac_outbox`` and ``list_outbox`` resolve
     through ``_brain.layout.resolve_swarm_dir(project_root) / "outbox"``.
  6. ``_host/messaging_cards.py``: ``handle_slack_action``, ``handle_platform_event``,
     and ``_make_platform_factory`` open/pass a real SQLite bus ``conn=`` so
     Approve/Option buttons persist escalation resolution in ``swarm_bus.db``.
  7. ``dashboard/ws_transport.py`` + ``packages/desktop/src/01-state.js``: extracts
     ``capacity``, ``brain``, ``workstreams`` (``workstream_records``),
     ``waiting_reason``, ``scope_metrics``; folds telemetry-only patches into
     ``overview``; routes host ``state.db`` open through ``routes_read._open_state()``.
  8. ``dashboard/routes_write.py``: ``action == "retire"`` signals board events;
     deduplicated outbox action dispatch works.
  9. ``dashboard/routes_read.py``: ``GET /brief`` returns ``active_scope.scope_id``
     for sub-scopes (falling back to ``id`` / ``root_id``).
 10. ``scripts/install.py``: ``--uninstall`` delegates cleanly to ``scripts/uninstall.py``.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from _kit import PLUGIN_DIR, authed_app, load

REPO_ROOT = PLUGIN_DIR.parents[1]

bus = load("bus")
init = load("__init__")
warden = load("_stewards.warden")
canary_ledger = load("_stewards.canary_ledger")
dispatcher = load("_stewards.dispatcher")
brain_layout = load("_brain.layout")
janitor = load("_hygiene.repo_janitor")
live_wiring = load("_hooks.live_wiring")
iac_guard = load("_devops.iac_guard")
messaging_cards = load("_host.messaging_cards")
ws_transport = load("dashboard.ws_transport")
routes_read = load("dashboard.routes_read")
routes_write = load("dashboard.routes_write")
dash_auth = load("dashboard.auth")
plugin_api = load("dashboard.plugin_api")


def _load_script_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# ── 1. Warden default RSI mode is "off" (opt-in still works) ──────────────────


def test_warden_default_rsi_mode_is_off_and_opt_in_works(tmp_path, monkeypatch):
    monkeypatch.delenv("HERMES_SWARM_RSI_MODE", raising=False)
    monkeypatch.delenv("HERMES_SWARM_RSI_MAX_BUDGET_SHARE", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))

    assert warden.DEFAULT_RSI_MODE == "off"
    assert warden.resolve_rsi_mode() == "off"
    assert warden.resolve_rsi_mode("invalid-mode") == "off"
    assert warden.rsi_enabled() is False

    # Opt-in modes still resolve via explicit argument, config, and env var.
    assert warden.resolve_rsi_mode("propose_only") == "propose_only"
    assert warden.resolve_rsi_mode("canary_auto") == "canary_auto"
    assert warden.resolve_rsi_mode(config={"rsi_mode": "canary_auto"}) == "canary_auto"
    assert warden.resolve_rsi_mode(env={"HERMES_SWARM_RSI_MODE": "propose_only"}) == "propose_only"
    assert warden.rsi_enabled(mode="canary_auto") is True
    assert warden.rsi_enabled(mode="propose_only") is True

    # Dispatcher stays idle by default even when a trigger event is present.
    project = tmp_path / "proj"
    project.mkdir()
    conn = bus.connect(str(tmp_path / "bus.db"), pooled=False)
    try:
        event = {
            "scope_id": "sc_rsi_off",
            "wasted_turns": 3,
            "steps": [
                {"step_id": 1, "status": "done", "facts_out": ["fact:a"]},
                {"step_id": 2, "status": "failed", "depends_on": [1], "required_facts": ["fact:a"]},
            ],
            "failed_step_id": 2,
        }
        default_res = dispatcher.dispatch(None, event, project_root=str(project), conn=conn)
        assert default_res["ok"] is True
        assert default_res["woke"] == []
        assert default_res["skipped_reason"] == "rsi_mode_off"

        opted_in = dispatcher.dispatch(
            None, event, project_root=str(project), conn=conn, mode="propose_only"
        )
        assert opted_in["ok"] is True
        assert opted_in["woke"] == ["kaizen"]
    finally:
        conn.close()


# ── 2. Canary ledger routes .swarm/ via _brain.layout.resolve_swarm_dir ───────


def test_canary_ledger_routes_dot_swarm_via_layout_without_repo_pollution(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SWARM_PROJECT_STORAGE", raising=False)

    clean_repo = tmp_path / "clean_repo"
    clean_repo.mkdir()
    assert not (clean_repo / ".swarm").exists()

    expected_base = Path(brain_layout.resolve_swarm_dir(clean_repo)).expanduser().resolve()
    resolved = canary_ledger._target_file(clean_repo, ".swarm/roles/coder.memory.md")
    assert resolved is not None
    assert resolved == (expected_base / "roles" / "coder.memory.md").resolve()
    assert not (clean_repo / ".swarm").exists()

    conn = bus.connect(str(tmp_path / "bus.db"), pooled=False)
    try:
        res = canary_ledger.begin_canary(
            conn,
            str(clean_repo),
            scope_id="sc_clean_canary",
            steward="coach",
            target_path=".swarm/roles/coder.memory.md",
            content="# Role memory\n- keep repos clean\n",
            mode="canary_auto",
        )
        assert res["ok"] is True and res["applied"] is True
        assert resolved.is_file()
        assert not (clean_repo / ".swarm").exists(), "clean repo must never be polluted with .swarm/"
    finally:
        conn.close()

    # Existing .swarm/ repo preserves in-repo layout.
    legacy_repo = tmp_path / "legacy_repo"
    (legacy_repo / ".swarm").mkdir(parents=True)
    legacy_target = canary_ledger._target_file(legacy_repo, ".swarm/roles/coder.memory.md")
    assert legacy_target == (legacy_repo / ".swarm" / "roles" / "coder.memory.md").resolve()

    # Traversal and bare ".swarm" are rejected.
    assert canary_ledger._target_file(clean_repo, ".swarm") is None
    assert canary_ledger._target_file(clean_repo, ".swarm/../../escape.txt") is None


# ── 3. Repo janitor refuses non-git dirs unless allow_non_git=True ────────────


def test_repo_janitor_refuses_non_git_dir_unless_allow_non_git(tmp_path, monkeypatch):
    data_dir = tmp_path / "plugin-data"
    non_git = tmp_path / "plain_folder"
    non_git.mkdir()
    (non_git / "notes.md").write_text("user notes\n", encoding="utf-8")
    (non_git / "tmp_scratch.txt").write_text("scratch\n", encoding="utf-8")

    # Default call refuses to move files in a non-git directory.
    refused = janitor.sweep_scratch(non_git, owner="u1", scope_id="s1", data_dir=data_dir)
    assert refused["ok"] is True
    assert refused["non_git_skipped"] is True
    assert refused["skipped"] == "not_a_git_worktree"
    assert refused["swept_count"] == 0
    assert refused["moved"] == []
    assert (non_git / "notes.md").is_file()
    assert (non_git / "tmp_scratch.txt").is_file()

    # Even respect_git=False still refuses unless allow_non_git=True.
    refused_no_git = janitor.sweep_scratch(
        non_git, owner="u1", scope_id="s1", data_dir=data_dir, respect_git=False
    )
    assert refused_no_git["non_git_skipped"] is True
    assert refused_no_git["swept_count"] == 0
    assert (non_git / "tmp_scratch.txt").is_file()

    # Explicit opt-in allow_non_git=True sweeps scratch files.
    allowed = janitor.sweep_scratch(
        non_git, owner="u1", scope_id="s1", data_dir=data_dir, allow_non_git=True
    )
    assert allowed["ok"] is True
    assert allowed.get("non_git_skipped") is not True
    assert allowed["swept_count"] >= 2
    assert not (non_git / "tmp_scratch.txt").exists()

    # Git worktree sweeps without needing allow_non_git=True.
    git_dir = tmp_path / "git_repo"
    git_dir.mkdir()
    (git_dir / ".git").mkdir()
    (git_dir / "tmp_probe.txt").write_text("probe\n", encoding="utf-8")
    monkeypatch.setattr(janitor, "_git_tracked", lambda _root: set())
    swept = janitor.sweep_scratch(git_dir, owner="u1", scope_id="s2", data_dir=data_dir)
    assert swept["ok"] is True
    assert swept["swept_count"] == 1
    assert not (git_dir / "tmp_probe.txt").exists()


# ── 4. Close-time automatic janitor sweep is opt-in (default False) ───────────


def test_live_wiring_close_janitor_sweep_is_opt_in_default_false(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("HERMES_SWARM_AUTO_JANITOR_ON_CLOSE", raising=False)
    monkeypatch.setattr(live_wiring, "_runtime_cfg", lambda: {})
    monkeypatch.setattr(janitor, "_git_tracked", lambda _root: set())

    git_repo = tmp_path / "repo"
    git_repo.mkdir()
    (git_repo / ".git").mkdir()
    scratch = git_repo / "tmp_close_probe.txt"
    scratch.write_text("keep by default\n", encoding="utf-8")

    assert live_wiring._auto_janitor_on_close_enabled() is False

    # Default close sweep is a safe no-op.
    skipped = live_wiring.repo_janitor_close_sweep(None, "sc_close_1", str(git_repo), owner="owner_1")
    assert skipped["ok"] is True
    assert skipped["skipped"] == "auto_janitor_disabled"
    assert skipped["swept_count"] == 0
    assert scratch.is_file()

    # Opt-in via config enables the sweep on a git worktree.
    swept = live_wiring.repo_janitor_close_sweep(
        None,
        "sc_close_1",
        str(git_repo),
        owner="owner_1",
        config={"auto_janitor_on_close": True},
    )
    assert swept["ok"] is True
    assert swept["swept_count"] == 1
    assert not scratch.exists()

    # Env var opt-in also enables the flag.
    monkeypatch.setenv("HERMES_SWARM_AUTO_JANITOR_ON_CLOSE", "true")
    assert live_wiring._auto_janitor_on_close_enabled() is True


# ── 5. IaC guard outbox resolves via _brain.layout.resolve_swarm_dir ──────────


def test_iac_guard_outbox_resolves_via_layout_without_repo_pollution(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SWARM_PROJECT_STORAGE", raising=False)

    clean_repo = tmp_path / "clean_iac_repo"
    clean_repo.mkdir()
    assert not (clean_repo / ".swarm").exists()

    expected_outbox = Path(brain_layout.resolve_swarm_dir(clean_repo)) / "outbox"
    analysis = iac_guard.classify_command("terraform apply -auto-approve")
    staged = iac_guard.stage_iac_outbox(
        clean_repo,
        analysis,
        command="terraform apply -auto-approve",
        plan_diff="Plan: 1 to add, 0 to change, 0 to destroy.",
        now=1700000000.0,
    )
    assert staged["ok"] is True
    assert Path(staged["abs_path"]).parent.resolve() == expected_outbox.resolve()
    assert Path(staged["abs_path"]).is_file()
    assert not (clean_repo / ".swarm").exists(), "clean repo must not get a .swarm/ dir"

    rows = iac_guard.list_outbox(clean_repo)
    assert len(rows) == 1
    assert rows[0]["command"] == "terraform apply -auto-approve"

    # Repo with existing .swarm/ continues to use <repo>/.swarm/outbox.
    legacy_repo = tmp_path / "legacy_iac_repo"
    (legacy_repo / ".swarm").mkdir(parents=True)
    staged_legacy = iac_guard.stage_iac_outbox(
        legacy_repo, analysis, command="terraform apply", now=1700000001.0
    )
    assert staged_legacy["ok"] is True
    assert staged_legacy["path"].startswith(".swarm/outbox/")
    assert len(iac_guard.list_outbox(legacy_repo)) == 1


# ── 6. Messaging card handlers open/pass real bus conn and persist resolution ─


def _seed_open_escalation(db_path: Path, scope_id: str, owner_session: str, step_name: str) -> tuple[int, int]:
    conn = bus.connect(str(db_path), pooled=False)
    try:
        bus.scope_open(
            conn,
            root_swarm_id=scope_id,
            owner_session=owner_session,
            tier="B",
            vision_anchor="Escalation card persistence",
            scope_id=scope_id,
        )
        step_id = int(bus.step_create(conn, scope_id, name=step_name, role_profile="coder"))
        esc = bus.escalation_open(
            conn,
            scope_id,
            step_id=step_id,
            asked_by=owner_session,
            question="Approve deployment?",
            to="human",
        )
        return step_id, int(esc["message_id"])
    finally:
        conn.close()


def _read_step_escalation(db_path: Path, scope_id: str, step_id: int) -> dict[str, Any]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT escalation_json FROM steps WHERE scope_id=? AND step_id=?",
            (scope_id, step_id),
        ).fetchone()
        return json.loads(row["escalation_json"] or "{}") if row is not None else {}
    finally:
        conn.close()


def _read_msg_row(db_path: Path, msg_id: int) -> dict[str, Any]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT * FROM messages WHERE id=?", (msg_id,)).fetchone()
        return dict(row) if row is not None else {}
    finally:
        conn.close()


def test_messaging_cards_persist_escalation_resolution_to_bus_db(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    db_path = tmp_path / "swarm_bus.db"
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))

    # 6a. handle_slack_action opens real bus conn and persists step escalation approval.
    step1, _ = _seed_open_escalation(db_path, "sw_slack_card", "U_APPROVER", "deploy-slack")
    acked = []

    async def _ack():
        acked.append(True)

    slack_res = asyncio.run(
        messaging_cards.handle_slack_action(
            _ack,
            {"user": {"id": "U_APPROVER"}, "scope_id": "sw_slack_card", "step_id": step1},
            {"action_id": "swarm:approve"},
        )
    )
    assert acked == [True]
    assert slack_res["ok"] is True
    assert slack_res["handled"] is True
    assert slack_res["resolved"] is True, slack_res
    esc1 = _read_step_escalation(db_path, "sw_slack_card", step1)
    assert esc1.get("state") == "resolved"
    assert esc1.get("resolved_by") == "U_APPROVER"
    assert esc1.get("answer") == "approved"

    # 6b. handle_platform_event opens real bus conn and persists message option choice.
    _, msg2 = _seed_open_escalation(db_path, "sw_tg_card", "tg_reviewer", "deploy-tg")
    tg_res = messaging_cards.handle_platform_event(
        {
            "platform": "telegram",
            "callback_data": "swarm:option",
            "actor_id": "tg_reviewer",
            "scope_id": "sw_tg_card",
            "msg_id": msg2,
            "option": "canary_rollout",
        }
    )
    assert tg_res is not None
    assert tg_res["ok"] is True
    assert tg_res["resolved"] is True, tg_res
    msg2_row = _read_msg_row(db_path, msg2)
    assert msg2_row.get("resolved_by") == "tg_reviewer"
    assert msg2_row.get("resolved_ts") is not None

    # 6c. _make_platform_factory handler opens real bus conn and persists resolution.
    step3, _ = _seed_open_escalation(db_path, "sw_dc_card", "dc_admin", "deploy-dc")
    factory = messaging_cards._make_platform_factory("discord", r"^swarm:")
    descriptor = factory(object(), adapter=None)
    dc_res = descriptor["handles"](
        "swarm:approve",
        actor_id="dc_admin",
        payload={"scope_id": "sw_dc_card", "step_id": step3},
    )
    assert dc_res["ok"] is True
    assert dc_res["resolved"] is True, dc_res
    esc3 = _read_step_escalation(db_path, "sw_dc_card", step3)
    assert esc3.get("state") == "resolved"
    assert esc3.get("resolved_by") == "dc_admin"
    assert esc3.get("answer") == "approved"


# ── 7. ws_transport slice extraction, routes_read._open_state, & 01-state.js ──


def test_ws_transport_extracts_new_slices_and_routes_state_db_via_routes_read(tmp_path, monkeypatch):
    sample_state = {
        "live_rev": 9,
        "counts": {"workstream_records": 2, "steps": 3},
        "metrics": {"tokens": 420},
        "capacity": {"queued": 1, "active_slots": 3, "limit": 6},
        "brain": {"available": True, "lease_count": 2},
        "workstream_records": [{"id": "ws-1", "label": "API"}, {"id": "ws-2", "label": "UI"}],
        "overview": {
            "headline": "Shipping Phase A",
            "telemetry_summary": {"cost_usd": 0.12, "calls": 5},
            "cache_hit_pct": 87.5,
        },
        "status": {
            "members_active": 0,
            "waiting_reason": {"code": "awaiting_human_decision", "label": "Waiting for your decision"},
            "scope_metrics": {"turns": 11, "verdicts": 2},
        },
    }

    cap_patch = ws_transport._extract_patch_data(sample_state, ["capacity"])
    assert cap_patch == {"capacity": sample_state["capacity"]}

    brain_patch = ws_transport._extract_patch_data(sample_state, ["brain"])
    assert brain_patch["brain"] == sample_state["brain"]
    assert brain_patch["status"] == sample_state["status"]

    ws_patch = ws_transport._extract_patch_data(sample_state, ["workstreams"])
    assert ws_patch["workstream_records"] == sample_state["workstream_records"]
    assert ws_patch["counts"] == sample_state["counts"]

    wait_patch = ws_transport._extract_patch_data(sample_state, ["waiting_reason"])
    assert wait_patch["waiting_reason"] == sample_state["status"]["waiting_reason"]
    assert wait_patch["status"] == sample_state["status"]

    sm_patch = ws_transport._extract_patch_data(sample_state, ["scope_metrics"])
    assert sm_patch["scope_metrics"] == sample_state["status"]["scope_metrics"]
    assert sm_patch["status"] == sample_state["status"]

    tele_patch = ws_transport._extract_patch_data(sample_state, ["telemetry"])
    assert "overview" not in tele_patch
    assert tele_patch["telemetry_summary"] == sample_state["overview"]["telemetry_summary"]
    assert tele_patch["cache_hit_pct"] == 87.5
    assert tele_patch["overview_patch"] == {
        "telemetry_summary": sample_state["overview"]["telemetry_summary"],
        "cache_hit_pct": 87.5,
    }

    # Verify _ws_open_state() delegates through routes_read._state_db_path() + routes_read._open_state().
    fake_state_db = tmp_path / "state.db"
    fake_state_db.write_bytes(b"")
    sentinel = object()
    called: list[str] = []

    monkeypatch.setattr(routes_read, "_state_db_path", lambda: (called.append("path") or fake_state_db))
    monkeypatch.setattr(routes_read, "_open_state", lambda: (called.append("open") or sentinel))
    monkeypatch.setattr(
        dash_auth,
        "_open_state",
        lambda: (_ for _ in ()).throw(AssertionError("must not bypass routes_read._open_state")),
    )

    assert ws_transport._ws_state_db_path() == fake_state_db
    assert ws_transport._ws_open_state() is sentinel
    assert "path" in called and "open" in called


def test_desktop_merge_state_patch_folds_telemetry_and_partial_slices():
    node = shutil.which("node")
    if not node:
        pytest.skip("node binary not available")
    state_js_url = (REPO_ROOT / "packages" / "desktop" / "src" / "01-state.js").resolve().as_uri()
    script = f"""
import module from 'node:module';

module.registerHooks({{
  resolve(specifier, context, nextResolve) {{
    if (specifier === '@hermes/plugin-sdk') {{
      return {{
        shortCircuit: true,
        url: 'data:text/javascript,export const atom = init => ({{ get: () => init, set: () => {{}}, subscribe: () => () => {{}} }}); export const cn = (...a) => a.filter(Boolean).join(" "); export const host = null; export const PanelEmpty = () => null; export const PALETTE_AREA = "palette"; export const KEYBINDS_AREA = "keybinds"; export const SearchField = () => null; export const StatusDot = () => null; export const useComposerSession = () => null; export const usePluginI18n = () => ({{ t: k => k }}); export const useQuery = () => ({{}}); export const useValue = a => a?.get?.();'
      }};
    }}
    if (specifier === 'react') {{
      return {{
        shortCircuit: true,
        url: 'data:text/javascript,export class Component {{}} export const createContext = () => ({{}}); export const createElement = () => null; export const memo = x => x; export const useCallback = fn => fn; export const useContext = () => null; export const useEffect = () => {{}}; export const useId = () => "id"; export const useLayoutEffect = () => {{}}; export const useMemo = fn => fn(); export const useRef = v => ({{ current: v }}); export const useState = v => [v, () => {{}}]; export const useSyncExternalStore = (_s, g) => g();'
      }};
    }}
    if (specifier === 'react/jsx-runtime') {{
      return {{ shortCircuit: true, url: 'data:text/javascript,export const jsx = () => null; export const jsxs = () => null;' }};
    }}
    return nextResolve(specifier, context);
  }}
}});

const {{ mergeStatePatch }} = await import({json.dumps(state_js_url)});

const prev = {{
  ok: true,
  rev: '1:1:1',
  live_rev: 1,
  board_head_seq: 1,
  root_swarm: {{ id: 'sw_js' }},
  overview: {{ headline: 'Keep Me', telemetry_summary: {{ calls: 1 }}, cache_hit_pct: 20 }},
  status: {{ members_active: 1, waiting_reason: null, scope_metrics: {{ turns: 1 }} }},
  capacity: {{ queued: 0 }},
  brain: {{ available: false }},
  workstream_records: []
}};

const afterTele = mergeStatePatch(prev, {{
  rev: '1:2:1',
  live_rev: 2,
  data: {{
    telemetry_summary: {{ calls: 5, cost_usd: 0.25 }},
    cache_hit_pct: 88.5,
    overview_patch: {{ telemetry_summary: {{ calls: 5, cost_usd: 0.25 }}, cache_hit_pct: 88.5 }}
  }}
}});

if (afterTele.overview.headline !== 'Keep Me') throw new Error('overview.headline clobbered');
if (afterTele.overview.cache_hit_pct !== 88.5) throw new Error('overview.cache_hit_pct not folded');
if (afterTele.overview.telemetry_summary.calls !== 5) throw new Error('overview.telemetry_summary not folded');
if ('overview_patch' in afterTele) throw new Error('overview_patch leaked onto merged state');

const afterSlices = mergeStatePatch(afterTele, {{
  rev: '1:3:1',
  live_rev: 3,
  data: {{
    capacity: {{ queued: 2 }},
    brain: {{ available: true, lease_count: 1 }},
    workstream_records: [{{ id: 'ws-1' }}],
    waiting_reason: {{ code: 'capacity_queued', label: 'Queued' }},
    scope_metrics: {{ turns: 7 }}
  }}
}});

if (afterSlices.capacity.queued !== 2) throw new Error('capacity not merged');
if (!afterSlices.brain.available) throw new Error('brain not merged');
if (afterSlices.workstream_records.length !== 1) throw new Error('workstream_records not merged');
if (afterSlices.status.members_active !== 1) throw new Error('status sibling clobbered');
if (afterSlices.status.waiting_reason.code !== 'capacity_queued') throw new Error('waiting_reason not folded into status');
if (afterSlices.status.scope_metrics.turns !== 7) throw new Error('scope_metrics not folded into status');
console.log('OK');
"""
    proc = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "OK" in proc.stdout


# ── 8 & 9. routes_write retire signal + outbox dedup & routes_read /brief ─────


def test_routes_write_retire_signals_board_event_and_outbox_actions_work(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    db_path = tmp_path / "bus.db"
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))

    proj = tmp_path / "proj_rw"
    proj.mkdir()

    conn = bus.connect(str(db_path), pooled=False)
    try:
        bus.scope_open(
            conn,
            root_swarm_id="sw_rw",
            owner_session="owner_rw",
            tier="B",
            vision_anchor="routes write test",
            scope_id="sw_rw",
            loop_spec={"project_root": str(proj)},
        )
        bus.roster_upsert(
            conn, "sw_rw", "owner_rw", role_name="coordinator", role_profile="coordinator", parent_session="owner_rw"
        )
        bus.roster_upsert(
            conn, "sw_rw", "worker_retire", role_name="coder", role_profile="coder", parent_session="owner_rw"
        )
    finally:
        conn.close()

    signals: list[Any] = []
    orig_signal = dash_auth._signal_board_event

    def _spy_signal(ld=None):
        signals.append(ld)
        return orig_signal(ld)

    monkeypatch.setattr(dash_auth, "_signal_board_event", _spy_signal)

    app = FastAPI()
    app.include_router(plugin_api.router, prefix="/api/plugins/hermes-swarm")
    client = TestClient(authed_app(app))

    # Retire must signal board event.
    resp = client.post(
        "/api/plugins/hermes-swarm/say",
        json={"viewer": "owner_rw", "swarm": "sw_rw", "action": "retire", "to": "worker_retire"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True, body
    assert body["member_state"] == "retired"
    assert len(signals) >= 1, "retire action must call _auth._signal_board_event"

    # Deduplicated outbox action dispatch still handles outbox_list cleanly.
    ob_resp = client.post(
        "/api/plugins/hermes-swarm/say",
        json={"viewer": "owner_rw", "swarm": "sw_rw", "action": "outbox_list", "project_root": str(proj)},
    )
    assert ob_resp.status_code == 200, ob_resp.text
    ob_body = ob_resp.json()
    assert ob_body["ok"] is True, ob_body
    assert ob_body["action"] == "outbox_list"


def test_routes_read_brief_uses_active_scope_scope_id(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    db_path = tmp_path / "bus.db"
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))

    conn = bus.connect(str(db_path), pooled=False)
    try:
        bus.scope_open(
            conn,
            root_swarm_id="sw_brief_root",
            owner_session="owner_brief",
            tier="B",
            vision_anchor="root scope",
            scope_id="sw_brief_root",
        )
        bus.scope_open(
            conn,
            root_swarm_id="sw_brief_root",
            owner_session="owner_brief",
            tier="B",
            vision_anchor="child sub-scope",
            scope_id="sw_brief_child",
            parent_scope_id="sw_brief_root",
        )
    finally:
        conn.close()

    app = FastAPI()
    app.include_router(plugin_api.router, prefix="/api/plugins/hermes-swarm")
    client = TestClient(authed_app(app))

    resp = client.get(
        "/api/plugins/hermes-swarm/brief",
        params={"viewer": "owner_brief", "swarm": "sw_brief_root", "scope_id": "sw_brief_child"},
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["ok"] is True, payload
    assert payload["swarm_id"] == "sw_brief_root"
    assert payload["scope_id"] == "sw_brief_child"


# ── 10. scripts/install.py --uninstall delegates to scripts/uninstall.py ──────


def test_install_uninstall_flag_delegates_to_uninstall_script(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    (home / "plugins" / "hermes-swarm").mkdir(parents=True)
    (home / "plugins" / "hermes-swarm" / "plugin.yaml").write_text("name: hermes-swarm\n", encoding="utf-8")
    (home / "desktop-plugins" / "hermes-swarm").mkdir(parents=True)
    (home / "desktop-plugins" / "hermes-swarm" / "plugin.js").write_text("// stub\n", encoding="utf-8")
    plugin_data = home / "plugin-data" / "swarm-bus" / "keep.txt"
    plugin_data.parent.mkdir(parents=True)
    plugin_data.write_text("preserve me\n", encoding="utf-8")
    (home / "config.yaml").write_text(
        "plugins:\n  enabled:\n    - hermes-swarm\n", encoding="utf-8"
    )

    # Dry run via install.py --uninstall leaves files untouched.
    dry_proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "install.py"), "--uninstall", "--dry-run", "--hermes-home", str(home)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert dry_proc.returncode == 0, f"stdout={dry_proc.stdout}\nstderr={dry_proc.stderr}"
    assert (home / "plugins" / "hermes-swarm" / "plugin.yaml").is_file()

    # Live PID lock triggers OPS-07 exit code 4 from scripts/uninstall.py without deleting files.
    pid_file = home / "gateway.pid"
    pid_file.write_text(str(os.getpid()), encoding="utf-8")
    live_proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "install.py"), "--uninstall", "--hermes-home", str(home)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert live_proc.returncode == 4, f"expected OPS-07 exit 4; stdout={live_proc.stdout}\nstderr={live_proc.stderr}"
    assert (home / "plugins" / "hermes-swarm" / "plugin.yaml").is_file()
    pid_file.unlink()

    # Clean uninstall removes plugin halves, disables config, and never touches plugin-data.
    real_proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "install.py"), "--uninstall", "--hermes-home", str(home)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert real_proc.returncode == 0, f"stdout={real_proc.stdout}\nstderr={real_proc.stderr}"
    assert not (home / "plugins" / "hermes-swarm").exists()
    assert not (home / "desktop-plugins" / "hermes-swarm").exists()
    assert plugin_data.read_text(encoding="utf-8") == "preserve me\n"
    assert "plugin-data is never touched" in real_proc.stdout
