"""Iteration 5B Lane C (tools-brain) regression tests.

Covers A-02, A-03, END5-01, END5-03, RT5-07, and s01 (profile='auto' -> 'P3')
hermetically with ``tmp_path`` and synthetic fixtures only.
"""
from __future__ import annotations

import gc
import json
import weakref
from pathlib import Path
from unittest import mock

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
common = load("_tools.common")
scope_lc = load("_tools.scope_lifecycle")
conf_roots = load("_tools.confinement_roots")
layout = load("_brain.layout")
wiki = load("_spaces.wiki")
init = load("__init__")


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    proj = tmp_path / "project"
    proj.mkdir(parents=True, exist_ok=True)
    db = home / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db))
    monkeypatch.setenv("SWARM_WORKSPACE_ROOT", str(proj))
    monkeypatch.delenv("HERMES_SWARM_OPT_IN", raising=False)
    monkeypatch.setattr(tools, "_db_path", lambda: str(db))
    conn = bus.connect(str(db))
    yield {"home": home, "proj": proj, "db": db, "conn": conn}
    conn.close()
    bus.close_pooled(str(db))
    layout.reset_ram_brain_for_tests()
    init._PLUGIN_CTX = None


# ── [A-02] import_snapshot persists step status/attempt through rollback ─────


def test_a02_import_snapshot_commits_step_status_and_attempt(env):
    conn = env["conn"]
    snap = {
        "schema": "hermes-swarm/snapshot@1",
        "v": 1,
        "root": {"scope_id": "sw-src", "vision_anchor": "imported", "domain_profile": "software"},
        "scopes": [{"scope_id": "sw-src", "vision_anchor": "imported", "domain_profile": "software"}],
        "steps": [{"scope_id": "sw-src", "name": "lane-a", "role_profile": "coder", "status": "done", "attempt": 3}],
        "members": [{"scope_id": "sw-src", "child_session": "w_old", "role_name": "lane-a", "role_profile": "coder"}],
    }
    res = scope_lc.import_snapshot(conn, snap, owner_session="owner_a02", project_root=str(env["proj"]))
    assert res["ok"] is True, res
    new_sid = res["scope_id"]
    row = conn.execute("SELECT status, attempt FROM steps WHERE scope_id=?", (new_sid,)).fetchone()
    assert row is not None, res
    assert row[0] == "done"
    assert int(row[1]) == 3


# ── [A-03] hive_submit idempotent replay vs distinct follow-up (LIFE-05) ─────


def test_a03_submit_replays_identical_and_appends_distinct_followup(env):
    conn = env["conn"]
    sid = "sw-a03"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="owner_a03", vision_anchor="a03", loop_spec={"project_root": str(env["proj"])})
    bus.roster_upsert(conn, sid, "w_a03", role_name="lane", role_profile="coder", parent_session="owner_a03")
    step_id = bus.step_create(conn, sid, "lane", role_profile="coder", lane_key="lane")
    bus.step_claim_cas(conn, sid, "w_a03", role_name="lane", lane_key="lane", step_id=step_id)
    bus.evidence_record(conn, sid, step_id, 1, "w_a03", "pytest -q", 0, git_tree_sha="")
    conn.commit()

    args = {"scope_id": sid, "step_id": step_id, "outcome": "done", "summary": "lane complete", "files": ["app.py"]}
    first = json.loads(tools.hive_submit(dict(args), session_id="w_a03"))
    assert first["ok"] is True, first
    count_after_first = conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id=?", (sid,)).fetchone()[0]

    replay = json.loads(tools.hive_submit(dict(args), session_id="w_a03"))
    assert replay["ok"] is True and replay.get("idempotent_replay") is True, replay
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id=?", (sid,)).fetchone()[0] == count_after_first

    followup = json.loads(tools.hive_submit({**args, "summary": "lane complete with follow-up"}, session_id="w_a03"))
    assert followup["ok"] is True and not followup.get("idempotent_replay"), followup
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id=?", (sid,)).fetchone()[0] == count_after_first + 1


# ── [END5-01] bounded RAM brain LRUs + WeakValueDictionary + close cleanup ───


def test_end5_01_ram_brain_lru_caps_and_close_eviction(env):
    layout.reset_ram_brain_for_tests()
    assert isinstance(layout._PROCESS_LOCKS, weakref.WeakValueDictionary)

    for i in range(600):
        sid = f"sw-lru-{i}"
        layout.ram_brain_state(sid, create=True)
        layout.register_scope_storage_mode(sid, "disk_durable")
        layout.note_scope_compaction(sid)

    assert len(layout._RAM_BRAIN) <= layout._RAM_BRAIN_MAX
    assert len(layout._SCOPE_MODE_OVERRIDES) <= layout._SCOPE_MODE_OVERRIDES_MAX
    assert len(layout._COMPACTED_SCOPES) <= layout._SCOPE_MARKER_MAX
    assert len(layout._PROMOTED_SCOPES) <= layout._SCOPE_MARKER_MAX

    # Process locks drop automatically when callers release references.
    lk = layout._get_rlock("ephemeral-lock-key")
    assert "ephemeral-lock-key" in layout._PROCESS_LOCKS
    del lk
    gc.collect()
    assert "ephemeral-lock-key" not in layout._PROCESS_LOCKS

    # Closing a scope eagerly clears its RAM brain state.
    conn = env["conn"]
    sid_c = "sw-end5-close"
    bus.scope_open(conn, root_swarm_id=sid_c, owner_session="owner_e5", vision_anchor="close", loop_spec={"project_root": str(env["proj"])})
    conn.commit()
    layout.ram_brain_state(sid_c, create=True)
    assert sid_c in layout._RAM_BRAIN
    closed = json.loads(tools.hive_scope({"action": "close", "scope_id": sid_c, "force": True, "summary": "done"}, session_id="owner_e5"))
    assert closed["ok"] is True
    assert sid_c not in layout._RAM_BRAIN


# ── [END5-03] WeakValueDictionary locks in common.py & _spaces/wiki.py ───────


def test_end5_03_session_open_and_wiki_locks_are_weak(tmp_path: Path):
    assert isinstance(common._SESSION_OPEN_LOCKS, weakref.WeakValueDictionary)
    assert isinstance(wiki._LOCKS, weakref.WeakValueDictionary)

    lk1 = common._session_open_lock("sess-weak-test")
    assert "sess-weak-test" in common._SESSION_OPEN_LOCKS
    del lk1
    gc.collect()
    assert "sess-weak-test" not in common._SESSION_OPEN_LOCKS

    p = tmp_path / "INDEX.md"
    lk2 = wiki._lock_for(p)
    assert len(wiki._LOCKS) >= 1
    del lk2
    gc.collect()
    assert not any(str(p).lower() in k.lower() for k in list(wiki._LOCKS.keys()))


# ── [RT5-07] drive-agnostic Win system dirs + ProgramData + symlink dep check ─


def test_rt5_07_drive_agnostic_system_dirs_and_symlink_dep_target(tmp_path: Path):
    assert conf_roots._is_dangerous_dep_target(Path(r"D:\Windows\System32")) is True
    assert conf_roots._is_dangerous_dep_target(Path(r"C:\ProgramData\Acme")) is True
    assert conf_roots._is_dangerous_dep_target(Path(r"\\?\D:\Windows\System32")) is True
    assert conf_roots._is_dangerous_dep_target(Path(r"\\?\E:\ProgramData\Secrets")) is True
    assert conf_roots._is_dangerous_dep_target(Path(r"C:\safe\proj\.venv")) is False

    # _has_symlink_component must reject symlinked .venv pointing to a dangerous target.
    root = tmp_path / "proj"
    dep = root / ".venv" / "lib" / "mod.py"
    dep.parent.mkdir(parents=True, exist_ok=True)
    dep.write_text("# x\n", encoding="utf-8")

    def _fake_is_sym(p: Path) -> bool:
        return p.name == ".venv"

    with mock.patch.object(conf_roots, "_is_symlink_or_reparse_point", side_effect=_fake_is_sym):
        with mock.patch.object(Path, "resolve", return_value=Path(r"D:\Windows\System32")):
            assert conf_roots._has_symlink_component(dep, root, allow_readonly_deps=True) is True


# ── s01: hive_scope(launch, profile='auto', needs_coordinator=False) -> 'P3' ─


def test_s01_launch_profile_auto_resolves_to_p3_when_no_coordinator(env):
    res = json.loads(
        tools.hive_scope(
            {
                "action": "launch",
                "goal": "build a single-file counter app",
                "project_root": str(env["proj"]),
                "paths": ["index.html"],
                "profile": "auto",
                "needs_coordinator": False,
                "steps": [{"role": "coder", "objective": "build index.html", "paths": ["index.html"]}],
                "wait": False,
            },
            session_id="owner_s01",
        )
    )
    assert res["ok"] is True, res
    prof = (res.get("profile") or {}).get("profile")
    assert prof == "P3", res.get("profile")
