"""Iteration 5B Lane 5B-D2 regression suite (``_hooks/*.py``).

Covers every Lane 5B-D2 cross-interaction, endurance, and s39 fix hermetically:
- CI5-03: deleting rotated Primary A2 halts A1's scope via lineage_resolve, clears
          both forward & reverse tip aliases, clears settled timers & LIVE_MEMBER_STREAM.
- END5-04: _USER_STOPPED_SCOPES is a bounded OrderedDict LRU (cap 512).
- END5-05: _on_session_delete clears _SESSION_KEY_TO_IDS buckets & empty keys + tip_alias_map.
- CI5-06:  post_compaction skips worker hive_submit lines for coordinators, registers
           lineage only AFTER terminal-scope checks, and routes rotation copy via _rearm_put.
- END5:    _SPILL_SEQ is a bounded OrderedDict LRU (cap MAX_SPILL_DIRS=512).
- s39:     mw.on_tool_request delegates structured path virtualization to pre_tool
           with zero duplicate logic while rewriting read_file & multi_edit paths.
"""

from __future__ import annotations

import contextlib
import sys
import time
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bus  # noqa: E402
import event_hub  # noqa: E402
import runtime_state as rs  # noqa: E402
from _hooks import activity as hooks_activity  # noqa: E402
from _hooks import lifecycle as hooks_lifecycle  # noqa: E402
from _hooks import middleware as hooks_mw  # noqa: E402
from _hooks import opt_in as hooks_opt_in  # noqa: E402
from _hooks import pre_llm as hooks_pre_llm  # noqa: E402
from _hooks import session_maps as hooks_session_maps  # noqa: E402
from _hooks import state as hooks_state  # noqa: E402


@pytest.fixture
def hooks_env(tmp_path, monkeypatch):
    hermes_home = tmp_path / "hermes_home"
    hermes_home.mkdir(parents=True, exist_ok=True)
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    db_path = hermes_home / "plugin-data" / "hermes-swarm" / "state" / "swarm_bus.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))
    monkeypatch.setattr(rs, "_DB_PATH_OVERRIDE", str(db_path), raising=False)
    conn = bus.connect(str(db_path))
    try:
        yield ws, db_path, conn
    finally:
        with contextlib.suppress(Exception):
            bus.close_pooled(str(db_path))


def test_ci5_03_delete_rotated_primary_halts_scope_and_clears_stream(hooks_env, monkeypatch):
    _, db_path, conn = hooks_env
    a1 = "sess_ci503_a1"
    a2 = "sess_ci503_a2"
    sc = "sw-ci503-rot"

    bus.scope_open(conn, root_swarm_id=sc, owner_session=a1, tier="B", vision_anchor="Rotate", scope_id=sc)
    bus.lineage_register(a2, a1, sc, sc, tip_session_id=a2, db_path=str(db_path), base_db_path=str(db_path))

    cleared_scopes: list[str] = []
    cleared_sessions: list[str] = []
    canceled_timers: list[str] = []

    fake_store = SimpleNamespace(
        clear_scope=lambda s: cleared_scopes.append(s),
        clear_session=lambda s: cleared_sessions.append(s),
    )
    monkeypatch.setattr(event_hub, "LIVE_MEMBER_STREAM", fake_store)
    monkeypatch.setattr(hooks_activity, "_cancel_settle_timer", lambda s: canceled_timers.append(s))

    # Forward and reverse tip aliases referencing a2.
    hooks_state._tip_alias_set(a2, a1)  # noqa: SLF001
    hooks_state._tip_alias_set("sess_ci503_a3", a2)  # noqa: SLF001

    # Even with RAM alias cleared first, lineage_resolve must let deleting a2 halt a1's scope.
    hooks_state._tip_alias_clear(a2)  # noqa: SLF001
    halted = hooks_lifecycle.halt_owner_scopes_on_user_stop(a2, reason="session_deleted")
    assert sc in halted
    assert sc in cleared_scopes
    assert a2 in canceled_timers
    assert hooks_lifecycle.is_scope_user_stopped(sc) is True

    # Re-seed aliases and verify _on_session_delete purges BOTH forward & reverse entries + stream.
    hooks_state._tip_alias_set(a2, a1)  # noqa: SLF001
    hooks_state._tip_alias_set("sess_ci503_a3", a2)  # noqa: SLF001
    hooks_session_maps._on_session_delete(session_id=a2)  # noqa: SLF001
    assert a2 in cleared_sessions
    with hooks_state._TIP_ALIAS_LOCK:  # noqa: SLF001
        assert a2 not in hooks_state._TIP_ALIAS_MAP  # noqa: SLF001
        assert "sess_ci503_a3" not in hooks_state._TIP_ALIAS_MAP  # noqa: SLF001


def test_end5_04_user_stopped_scopes_bounded_lru():
    assert isinstance(hooks_lifecycle._USER_STOPPED_SCOPES, OrderedDict)  # noqa: SLF001
    cap = hooks_lifecycle._USER_STOPPED_CAP  # noqa: SLF001
    with hooks_lifecycle._USER_STOPPED_LOCK:  # noqa: SLF001
        hooks_lifecycle._USER_STOPPED_SCOPES.clear()  # noqa: SLF001
    try:
        for i in range(cap + 50):
            hooks_lifecycle.mark_scope_user_stopped(f"sc_lru_{i}")
        with hooks_lifecycle._USER_STOPPED_LOCK:  # noqa: SLF001
            assert len(hooks_lifecycle._USER_STOPPED_SCOPES) == cap  # noqa: SLF001
            assert "sc_lru_0" not in hooks_lifecycle._USER_STOPPED_SCOPES  # noqa: SLF001
            assert f"sc_lru_{cap + 49}" in hooks_lifecycle._USER_STOPPED_SCOPES  # noqa: SLF001
    finally:
        with hooks_lifecycle._USER_STOPPED_LOCK:  # noqa: SLF001
            hooks_lifecycle._USER_STOPPED_SCOPES.clear()  # noqa: SLF001


def test_end5_05_on_session_delete_clears_session_key_to_ids():
    sid_keep = "sess_end505_keep"
    sid_drop = "sess_end505_drop"
    with hooks_state._SESSION_COORDS_LOCK:  # noqa: SLF001
        hooks_state._SESSION_KEY_TO_IDS["k_shared"] = {sid_keep, sid_drop}  # noqa: SLF001
        hooks_state._SESSION_KEY_TO_IDS["k_only"] = {sid_drop}  # noqa: SLF001
        hooks_state._SESSION_KEY_TO_IDS[sid_drop] = {"orphan"}  # noqa: SLF001
    try:
        hooks_session_maps._on_session_delete(session_id=sid_drop)  # noqa: SLF001
        with hooks_state._SESSION_COORDS_LOCK:  # noqa: SLF001
            assert hooks_state._SESSION_KEY_TO_IDS.get("k_shared") == {sid_keep}  # noqa: SLF001
            assert "k_only" not in hooks_state._SESSION_KEY_TO_IDS  # noqa: SLF001
            assert sid_drop not in hooks_state._SESSION_KEY_TO_IDS  # noqa: SLF001
    finally:
        with hooks_state._SESSION_COORDS_LOCK:  # noqa: SLF001
            hooks_state._SESSION_KEY_TO_IDS.pop("k_shared", None)  # noqa: SLF001
            hooks_state._SESSION_KEY_TO_IDS.pop("k_only", None)  # noqa: SLF001
            hooks_state._SESSION_KEY_TO_IDS.pop(sid_drop, None)  # noqa: SLF001


def test_ci5_06_post_compaction_coord_skip_terminal_lineage_and_rearm_cap(hooks_env):
    _, db_path, conn = hooks_env

    # 1. Terminal (cancelled) scope must NOT register new lineage on post_compaction.
    c_old = "sess_ci506_c_old"
    c_new = "sess_ci506_c_new"
    sc_cancel = "sw-ci506-cancel"
    bus.scope_open(conn, root_swarm_id=sc_cancel, owner_session=c_old, tier="B", vision_anchor="Stop", scope_id=sc_cancel)
    conn.execute(
        "UPDATE scopes SET state='cancelled', closed_by='user_stop', closed_ts=? WHERE scope_id=?",
        (time.time(), sc_cancel),
    )
    conn.commit()
    hooks_pre_llm._on_post_compaction(session_id=c_new, old_session_id=c_old, kind="auto")  # noqa: SLF001
    assert bus.lineage_resolve(c_new, base_db_path=str(db_path)) is None

    # 2. Coordinator member must NOT receive worker edit/hive_submit re-arm lines.
    owner = "sess_ci506_owner"
    coord_old = "sess_ci506_coord_old"
    coord_new = "sess_ci506_coord_new"
    sc_open = "sw-ci506-open"
    bus.scope_open(conn, root_swarm_id=sc_open, owner_session=owner, tier="B", vision_anchor="Coord", scope_id=sc_open)
    bus.roster_upsert(conn, sc_open, coord_old, role_name="coordinator", role_profile="coordinator", parent_session=owner)
    st = bus.step_create(conn, sc_open, name="coordinator", role_profile="coordinator", work_packet={"objective": "Coordinate"})
    bus.step_claim_cas(conn, sc_open, coord_old, role_name="coordinator", step_id=st)
    hooks_session_maps._clear_rearm(coord_old, coord_new)  # noqa: SLF001
    hooks_pre_llm._on_post_compaction(session_id=coord_new, old_session_id=coord_old, kind="auto")  # noqa: SLF001
    with rs._REARM_LOCK:  # noqa: SLF001
        coord_digest = str((rs._REARM.get(coord_new) or (0, ""))[1] or "")  # noqa: SLF001
    assert coord_digest
    assert "worker re-arm:" not in coord_digest
    assert "before `hive_submit`" not in coord_digest

    # 3. Rotation copy goes through _rearm_put and respects REARM_CAP.
    cap = hooks_session_maps.REARM_CAP
    hooks_session_maps._clear_rearm(*[f"cap_{i}" for i in range(cap + 5)], "cap_new")  # noqa: SLF001
    with rs._REARM_LOCK:  # noqa: SLF001
        rs._REARM.clear()  # noqa: SLF001
    try:
        for i in range(cap):
            hooks_opt_in._rearm_put(f"cap_{i}", f"msg_{i}")  # noqa: SLF001
        hooks_pre_llm._on_post_compaction(session_id="cap_new", old_session_id="cap_0", kind="auto")  # noqa: SLF001
        with rs._REARM_LOCK:  # noqa: SLF001
            assert len(rs._REARM) <= cap  # noqa: SLF001
            entry = rs._REARM.get("cap_new")  # noqa: SLF001
            assert entry is not None and entry[1] == "msg_0"
    finally:
        with rs._REARM_LOCK:  # noqa: SLF001
            rs._REARM.clear()  # noqa: SLF001


def test_end5_spill_seq_bounded_lru(tmp_path):
    assert isinstance(hooks_mw._SPILL_SEQ, OrderedDict)  # noqa: SLF001
    cap = hooks_mw.MAX_SPILL_DIRS
    with hooks_mw._SPILL_LOCK:  # noqa: SLF001
        hooks_mw._SPILL_SEQ.clear()  # noqa: SLF001
    try:
        for i in range(cap + 25):
            hooks_mw._next_spill_path(tmp_path / f"dir_{i}")  # noqa: SLF001
        with hooks_mw._SPILL_LOCK:  # noqa: SLF001
            assert len(hooks_mw._SPILL_SEQ) == cap  # noqa: SLF001
    finally:
        with hooks_mw._SPILL_LOCK:  # noqa: SLF001
            hooks_mw._SPILL_SEQ.clear()  # noqa: SLF001


def test_s39_middleware_delegates_virtualization_to_pre_tool(hooks_env):
    ws, _, conn = hooks_env
    wt = ws.parent / "wt_s39"
    (wt / "src").mkdir(parents=True, exist_ok=True)
    (ws / "src").mkdir(parents=True, exist_ok=True)
    target = ws / "src" / "app.py"
    target.write_text("x = 1\n", encoding="utf-8")
    (wt / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")

    sc = "sw-s39-virt"
    owner = "sess_s39_owner"
    worker = "sess_s39_worker"
    bus.scope_open(
        conn,
        root_swarm_id=sc,
        owner_session=owner,
        tier="B",
        vision_anchor="Virt",
        scope_id=sc,
        loop_spec={"project_root": str(ws)},
    )
    bus.roster_upsert(
        conn,
        sc,
        worker,
        role_name="coder-1",
        role_profile="coder",
        parent_session=owner,
        worktree_path=str(wt),
    )
    st = bus.step_create(
        conn,
        sc,
        name="coder-1",
        role_profile="coder",
        work_packet={"objective": "Edit app", "project_root": str(ws), "worktree_path": str(wt)},
    )
    bus.step_claim_cas(conn, sc, worker, role_name="coder-1", step_id=st)
    hooks_activity._session_coords_set(worker, sc, sc)  # noqa: SLF001
    hooks_mw.reset_middleware_trace()

    # read_file rewrite
    res = hooks_mw.on_tool_request(tool_name="read_file", args={"path": str(target)}, session_id=worker)
    assert isinstance(res, dict) and res.get("source") == "hermes-swarm"
    assert res.get("name") == "path_virtualization"
    mapped = Path(res["args"]["path"]).as_posix()
    assert mapped == (wt / "src" / "app.py").as_posix()

    # multi_edit rewrites edits[].file_path only, keeps relative path untouched.
    edit_res = hooks_mw.on_tool_request(
        tool_name="multi_edit",
        args={"edits": [{"file_path": str(target), "old": "a", "new": "b"}], "path": "relative/ok.py"},
        session_id=worker,
    )
    assert isinstance(edit_res, dict)
    assert Path(edit_res["args"]["edits"][0]["file_path"]).as_posix() == (wt / "src" / "app.py").as_posix()
    assert edit_res["args"]["path"] == "relative/ok.py"

    # NTFS ADS / unsafe target must NOT be rewritten.
    ads_target = str(target) + ":stream"
    ads_res = hooks_mw.on_tool_request(tool_name="read_file", args={"path": ads_target}, session_id=worker)
    assert ads_res is None
