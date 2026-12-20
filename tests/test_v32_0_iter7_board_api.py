"""Iteration 7B-E tests: BT7-01 through BT7-13 (Board API, watermarks, WS, telemetry, control endpoints)."""

from __future__ import annotations

import asyncio
import collections
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _mods():
    import board_state
    import bus
    from _board import escalations, steps_overview, telemetry_shared, watermarks
    from _hub import sidecar
    from dashboard import auth, plugin_api, routes_read, routes_write, ws_transport

    return {
        "bus": bus,
        "board_state": board_state,
        "escalations": escalations,
        "steps_overview": steps_overview,
        "telemetry_shared": telemetry_shared,
        "watermarks": watermarks,
        "sidecar": sidecar,
        "auth": auth,
        "plugin_api": plugin_api,
        "routes_read": routes_read,
        "routes_write": routes_write,
        "ws_transport": ws_transport,
    }


def _open_room(bus, conn, root_id: str, owner: str = "sess_owner", *, budget=None, loop_spec=None, wd_state=None, oracle=None):
    bus.scope_open(conn, root_swarm_id=root_id, owner_session=owner, tier="B", vision_anchor="Build app", scope_id=root_id)
    if budget is not None:
        conn.execute("UPDATE scopes SET budget_json=? WHERE scope_id=?", (json.dumps(budget), root_id))
    if loop_spec is not None:
        conn.execute("UPDATE scopes SET loop_spec_json=? WHERE scope_id=?", (json.dumps(loop_spec), root_id))
    if wd_state is not None:
        conn.execute("UPDATE scopes SET watchdog_state_json=? WHERE scope_id=?", (json.dumps(wd_state), root_id))
    if oracle is not None:
        conn.execute("UPDATE scopes SET oracle_manifest_json=? WHERE scope_id=?", (json.dumps(oracle), root_id))
    conn.commit()


# ── BT7-01: canonical budget_summary & oracle_project_root on regular scopes ─


def test_bt7_01_regular_scope_exposes_budget_summary_and_oracle_root(tmp_path: Path):
    m = _mods()
    conn = m["bus"].connect(tmp_path / "swarm_bus.db")
    try:
        _open_room(
            m["bus"],
            conn,
            "sw-bt7-01",
            budget={"limits": {}, "usage": {"uncached_tokens": 952590, "cache_read_tokens": 5880576, "cost_usd": 0.0}},
            oracle={"toolchain": {"project_root": "/proj/orbital-drift"}},
        )
        payload, _ = m["board_state"].payload_for(conn, swarm_ref="sw-bt7-01", viewer="sess_owner")
        assert payload["ok"] is True
        bs = payload["active_scope"]["budget_summary"]
        assert payload["status"]["budget_summary"] == bs
        assert bs["unlimited"] is True
        assert bs["status"] == "ok"
        assert bs["pct_used"] is None
        assert bs["cost_status"] == "unknown"
        assert bs["usage"]["uncached_tokens"] == 952590
        assert bs["usage"]["cache_read_tokens"] == 5880576
        assert bs["budget_frozen"] is False
        assert payload["active_scope"]["oracle_project_root"] == "/proj/orbital-drift"
        assert "budget" in payload["slice_revs"]
    finally:
        conn.close()


# ── BT7-02: watermarks hash full budget_json/watchdog_state_json/oracle_manifest_json


def test_bt7_02_watermark_changes_on_equal_length_budget_and_watchdog_edits(tmp_path: Path):
    m = _mods()
    conn = m["bus"].connect(tmp_path / "swarm_bus.db")
    try:
        b1 = json.dumps({"limits": {"max_tokens": 600000}, "status": "ok"})
        b2 = json.dumps({"limits": {"max_tokens": 999999}, "status": "ok"})
        assert len(b1) == len(b2)
        _open_room(m["bus"], conn, "sw-bt7-02", budget=json.loads(b1))
        db_key, db_ino = m["board_state"]._conn_db_identity(conn)
        _, cols = m["board_state"]._get_schema_info(conn, db_key, db_ino)
        wm1 = m["watermarks"]._fetch_room_watermarks(conn, "sw-bt7-02", cols)
        p1, _ = m["board_state"].payload_for(conn, swarm_ref="sw-bt7-02", viewer="sess_owner")
        assert p1["active_scope"]["budget_summary"]["limits"]["max_tokens"] == 600000

        conn.execute("UPDATE scopes SET budget_json=? WHERE scope_id='sw-bt7-02'", (b2,))
        conn.commit()
        wm2 = m["watermarks"]._fetch_room_watermarks(conn, "sw-bt7-02", cols)
        assert wm2["scopes"] != wm1["scopes"]
        p2, _ = m["board_state"].payload_for(conn, swarm_ref="sw-bt7-02", viewer="sess_owner")
        assert p2["active_scope"]["budget_summary"]["limits"]["max_tokens"] == 999999
        assert p2["slice_revs"]["budget"] != p1["slice_revs"]["budget"]

        # Same length watchdog_state_json mutation
        w1 = json.dumps({"workspace_missing": {"project_root": "/a/one"}})
        w2 = json.dumps({"workspace_missing": {"project_root": "/a/two"}})
        assert len(w1) == len(w2)
        conn.execute("UPDATE scopes SET watchdog_state_json=? WHERE scope_id='sw-bt7-02'", (w1,))
        conn.commit()
        wm3 = m["watermarks"]._fetch_room_watermarks(conn, "sw-bt7-02", cols)
        conn.execute("UPDATE scopes SET watchdog_state_json=? WHERE scope_id='sw-bt7-02'", (w2,))
        conn.commit()
        wm4 = m["watermarks"]._fetch_room_watermarks(conn, "sw-bt7-02", cols)
        assert wm4["scopes"] != wm3["scopes"]
    finally:
        conn.close()


# ── BT7-03: workspace_missing, budget_frozen (even with active members), scope_suspended


def test_bt7_03_waiting_reason_and_run_status_honesty(tmp_path: Path):
    m = _mods()
    conn = m["bus"].connect(tmp_path / "swarm_bus.db")
    try:
        # 1. workspace_missing is live (not dead code!)
        _open_room(
            m["bus"],
            conn,
            "sw-ws-miss",
            wd_state={"workspace_missing": {"project_root": "/gone/repo"}},
        )
        p_miss, _ = m["board_state"].payload_for(conn, swarm_ref="sw-ws-miss", viewer="sess_owner")
        assert p_miss["status"]["waiting_reason"]["code"] == "workspace_missing"
        assert p_miss["status"]["waiting_reason"]["detail"]["project_root"] == "/gone/repo"

        # 2. budget_frozen fires even while members_active > 0 and sets run_status == "paused"
        _open_room(
            m["bus"],
            conn,
            "sw-frozen",
            budget={
                "limits": {"max_uncached_tokens": 600000},
                "usage": {"uncached_tokens": 612000, "cost_usd": 0.0},
                "status": "freeze_100",
                "freeze_reason": "max_uncached_tokens reached",
                "source": "launch_envelope",
            },
        )
        m["bus"].roster_upsert(conn, "sw-frozen", "sess_w1", role_name="ui-dev", role_profile="coder", parent_session="sess_owner")
        p_fr, _ = m["board_state"].payload_for(conn, swarm_ref="sw-frozen", viewer="sess_owner")
        assert p_fr["status"]["members_active"] >= 1
        assert p_fr["status"]["run_status"] == "paused"
        assert p_fr["status"]["budget_frozen"] is True
        wr = p_fr["status"]["waiting_reason"]
        assert wr["code"] == "budget_frozen"
        assert wr["detail"]["limit_key"] == "max_uncached_tokens"
        assert wr["detail"]["used"] == 612000
        assert wr["detail"]["cap"] == 600000
        assert wr["detail"]["primary_unlocked"] is True

        # 3. suspended scope reports scope_suspended (not pod_paused)
        _open_room(
            m["bus"],
            conn,
            "sw-susp",
            loop_spec={"suspended": True, "suspend_reason": "manual pause", "suspended_by": "sess_owner", "primary_unlocked": True},
        )
        p_sp, _ = m["board_state"].payload_for(conn, swarm_ref="sw-susp", viewer="sess_owner")
        assert p_sp["status"]["waiting_reason"]["code"] == "scope_suspended"
        assert p_sp["status"]["primary_unlocked"] is True
    finally:
        conn.close()


# ── BT7-04 / BT7-05: POST /say control actions, cancel_scope state, /plugin-config


def test_bt7_04_05_say_limits_unfreeze_step_control_cancel_and_plugin_config(tmp_path: Path, monkeypatch):
    m = _mods()
    db_path = tmp_path / "swarm_bus.db"
    conn = m["bus"].connect(db_path)
    try:
        _open_room(
            m["bus"],
            conn,
            "sw-ctl",
            budget={"limits": {"max_uncached_tokens": 500000}, "usage": {"uncached_tokens": 520000}, "status": "freeze_100"},
        )
        st_id = conn.execute(
            "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts) VALUES (?, 'coder-2', 'coder', 'lane', 'pending', 2, 2)",
            ("sw-ctl",),
        ).lastrowid
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr(m["auth"], "_host_attested", lambda req: True)
    monkeypatch.setattr(m["auth"], "_resolve_viewer_db", lambda aliases, swarm_ref="": (db_path, "sess_owner", False))
    monkeypatch.setattr(m["auth"], "_resolve_viewer_and_aliases", lambda *a, **kw: ("sess_owner", ("sess_owner",), "", False))
    monkeypatch.setattr(m["auth"], "_resolve_mutation_viewer_or_error", lambda *a, **kw: ("sess_owner", ("sess_owner",), None))
    monkeypatch.setattr(m["auth"], "_rate_limited", lambda *a, **kw: None)
    monkeypatch.setattr(m["auth"], "_signal_board_event", lambda *a, **kw: None)
    monkeypatch.setattr(m["auth"], "_audit", lambda *a, **kw: None)

    req_ok = SimpleNamespace(headers={"origin": "http://127.0.0.1:8787"}, state=SimpleNamespace())

    # unfreeze with 2x raise_multiplier (delegates to bus.budget_update_scope_limits: max(cap, usage) * 2)
    r_2x = m["routes_write"].say({"viewer": "sess_owner", "swarm": "sw-ctl", "action": "unfreeze", "raise_multiplier": 2.0, "resume": False}, request=req_ok)
    assert r_2x["ok"] is True, f"unfreeze failed: {r_2x}"
    assert r_2x["budget_summary"]["limits"]["max_uncached_tokens"] == 1040000
    assert r_2x["budget_summary"]["budget_frozen"] is False

    # set_limits clear_all -> unlimited=True, pct_used=None
    r_inf = m["routes_write"].say({"viewer": "sess_owner", "swarm": "sw-ctl", "action": "set_limits", "clear_all": True, "resume": False}, request=req_ok)
    assert r_inf["ok"] is True
    assert r_inf["budget_summary"]["unlimited"] is True
    assert r_inf["budget_summary"]["pct_used"] is None

    # step_control skip + reset_attempts
    r_skip = m["routes_write"].say({"viewer": "sess_owner", "swarm": "sw-ctl", "action": "step_control", "step_id": st_id, "op": "skip"}, request=req_ok)
    assert r_skip["ok"] is True and r_skip["status"] == "skipped"
    r_rst = m["routes_write"].say({"viewer": "sess_owner", "swarm": "sw-ctl", "action": "step_control", "step_id": st_id, "op": "reset"}, request=req_ok)
    assert r_rst["ok"] is True and r_rst["status"] == "pending"

    # suspend_scope
    r_susp = m["routes_write"].say({"viewer": "sess_owner", "swarm": "sw-ctl", "action": "suspend_scope", "body": "manual pause"}, request=req_ok)
    assert r_susp["ok"] is True and r_susp["suspended"] is True

    # cancel_scope returns state="cancelled" (never misleading closed=True)
    r_can = m["routes_write"].say({"viewer": "sess_owner", "swarm": "sw-ctl", "action": "cancel_scope", "body": "done testing"}, request=req_ok)
    assert r_can["ok"] is True
    assert r_can["cancelled"] is True
    assert r_can["state"] == "cancelled"
    assert "closed" not in r_can

    # /plugin-config routes mounted + CSRF enforced
    route_paths = {getattr(r, "path", "") for r in m["plugin_api"].router.routes}
    assert "/plugin-config" in route_paths
    fake_state = {"launch_tokens_per_seat": 0}
    fake_cfg_mod = SimpleNamespace(
        get_runtime_config_snapshot=lambda: {"values": dict(fake_state), "sources": {"launch_tokens_per_seat": "default"}, "schema": {}, "override_path": ""},
        set_runtime_config_override=lambda k, v: (fake_state.__setitem__(k, v) or {"ok": True}),
        reset_runtime_config_override=lambda k=None: (fake_state.clear() or {"ok": True}),
    )
    monkeypatch.setattr(m["routes_read"], "_hooks_config_module", lambda: fake_cfg_mod)
    monkeypatch.setattr(m["routes_write"], "_hooks_submodule", lambda name: fake_cfg_mod if name == "config" else None)
    r_get = m["routes_read"].plugin_config_get(viewer="sess_owner", request=req_ok)
    assert r_get["ok"] is True and r_get["values"]["launch_tokens_per_seat"] == 0

    class _FakeReq:
        def __init__(self, headers, body):
            self.headers = headers
            self._body = body
            self.state = SimpleNamespace()

        async def json(self):
            return self._body

    # Cross-origin POST /plugin-config rejected 403
    r_csrf = asyncio.run(m["routes_write"].plugin_config_post(_FakeReq({"origin": "https://evil.example"}, {"op": "set", "key": "launch_tokens_per_seat", "value": 1})))
    assert r_csrf["ok"] is False and r_csrf["http_status"] == 403

    r_set = asyncio.run(m["routes_write"].plugin_config_post(_FakeReq({"origin": "http://127.0.0.1:8787"}, {"op": "set", "key": "max_scope_tokens_default", "value": 0})))
    assert r_set["ok"] is True and r_set["values"]["max_scope_tokens_default"] == 0


# ── BT7-06 / BT7-07 / BT7-11: ws_transport signature, patch keys, ok->!ok ─────


def test_bt7_06_07_11_ws_tele_sig_patch_and_room_lost_transition(monkeypatch):
    m = _mods()
    ws_t = m["ws_transport"]
    assert not hasattr(ws_t, "_OPAQUE_WS_SCHEMES")

    base = {
        "ok": True,
        "totals": {"calls": 1, "tool_calls": 1, "proc": 1000, "pure": 200, "cached": 800, "out": 0, "cost": 0.0, "cacheHitRate": 0.8},
        "cost_status": "unknown",
        "budget_summary": {"unlimited": True, "status": "ok", "budget_frozen": False, "limits": {"max_tokens": 0}},
        "members": [],
    }
    shifted_split = json.loads(json.dumps(base))
    shifted_split["totals"]["pure"] = 500
    shifted_split["totals"]["cached"] = 500
    assert ws_t._tele_signature(base) != ws_t._tele_signature(shifted_split)

    capped = json.loads(json.dumps(base))
    capped["budget_summary"]["unlimited"] = False
    capped["budget_summary"]["status"] = "freeze_100"
    capped["budget_summary"]["budget_frozen"] = True
    assert ws_t._tele_signature(base) != ws_t._tele_signature(capped)

    patch = ws_t._extract_patch_data(
        {"status": {"budget_summary": capped["budget_summary"]}, "active_scope": {"scope_id": "sw-1"}},
        ["budget"],
    )
    assert patch["budget_summary"]["budget_frozen"] is True
    assert patch["active_scope"]["scope_id"] == "sw-1"

    # ok=True -> ok=False emits typed no_room frame instead of silently freezing UI
    class _FakeHub:
        def __init__(self):
            self.q = None

        def get_rev(self, room=""):
            return 0

        def subscribe(self, root_swarm_id=None, loop=None, queue_maxsize=512):
            self.q = asyncio.Queue()
            return "sub-1", self.q

        def unsubscribe(self, sub_id):
            pass

    fake_hub = _FakeHub()

    class _FakeWS:
        def __init__(self):
            self.headers = {"origin": "http://localhost:8787"}
            self.sent = []
            self._n = 0

        async def accept(self):
            pass

        async def close(self, code=1000):
            pass

        async def send_json(self, data):
            self.sent.append(data)

        async def receive_json(self):
            await asyncio.sleep(0.05)
            self._n += 1
            if self._n == 1:
                fake_hub.q.put_nowait({"type": "scope.closed", "root_swarm_id": "sw-r1", "scope_id": "sw-r1", "owner_session": "sess_r1"})
                return {"type": "noop"}
            raise ws_t.WebSocketDisconnect()

    bundles = [
        ({"ok": True, "rev": "1", "live_rev": 1, "slice_revs": {"board": "1"}, "root_swarm": {"id": "sw-r1"}}, None, None, set()),
        ({"ok": False, "error": "no_room"}, None, None, set()),
    ]
    idx = {"i": 0}

    def _bundle(*args, **kwargs):
        cur = min(idx["i"], len(bundles) - 1)
        idx["i"] += 1
        return bundles[cur]

    monkeypatch.setattr(ws_t._auth, "_host_attested", lambda ws: True)
    monkeypatch.setattr(ws_t._auth, "_resolve_viewer_and_aliases", lambda *a, **kw: ("sess_r1", ("sess_r1",), "", False))
    monkeypatch.setattr(ws_t._auth, "_board_state", lambda: m["board_state"])
    monkeypatch.setattr(ws_t._auth, "_event_hub", lambda b: (fake_hub, None))
    monkeypatch.setattr(ws_t._auth, "_resolve_viewer_db", lambda aliases, swarm_ref="": (None, "", False))
    monkeypatch.setattr(ws_t._auth, "WS_COALESCE_S", 0.0)
    monkeypatch.setattr(ws_t, "_ws_compute_bundle", _bundle)

    ws = _FakeWS()
    asyncio.run(ws_t.ws_events(ws, viewer="sess_r1", swarm="sw-r1"))
    assert ws.sent[0]["type"] == "hello"
    assert ws.sent[1]["type"] == "no_room"


# ── BT7-08: /telemetry filters sidecar by root_swarm_id & includes budget_summary


def test_bt7_08_telemetry_passes_root_swarm_id_and_emits_budget_summary(tmp_path: Path, monkeypatch):
    m = _mods()
    conn = m["bus"].connect(tmp_path / "swarm_bus.db")
    seen_roots: list[str] = []
    try:
        _open_room(
            m["bus"],
            conn,
            "sw-t8",
            budget={"limits": {"max_tokens": 0}, "usage": {"uncached_tokens": 12000, "cost_usd": 0.0}},
        )
        m["bus"].roster_upsert(conn, "sw-t8", "sess_foreign", role_name="w1", role_profile="coder", parent_session="sess_owner")
        conn.execute("UPDATE roster SET owner_pid=999999, state='active' WHERE child_session='sess_foreign'")
        conn.commit()

        monkeypatch.setattr(m["board_state"], "_conn_db_identity", lambda c: (str(tmp_path / "swarm_bus.db"), 0))
        monkeypatch.setattr(
            m["board_state"],
            "_read_cross_process_sidecar",
            lambda dk, pid, root_swarm_id="": (seen_roots.append(root_swarm_id) or {"telemetry": {}}),
        )
        res = m["routes_read"]._telemetry_for_conn(conn, None, m["board_state"], root_id="sw-t8", eff_viewer="sess_owner")
        assert res["ok"] is True
        assert seen_roots == ["sw-t8"]
        assert res["budget_summary"]["unlimited"] is True
        assert res["budget_summary"]["pct_used"] is None
        assert res["cost_status"] in ("unknown", "zero")
    finally:
        conn.close()


# ── BT7-09 / BT7-10: cost_status + bounded sidecar dicts ─────────────────────


def test_bt7_09_10_cost_status_and_bounded_sidecar_dicts():
    m = _mods()
    s_unknown = m["telemetry_shared"]._build_cache_efficiency_summary(
        {"s1": {"pure": 1000, "cached": 2000, "output": 300, "reasoning": 45}},
        session_tele={"s1": {"calls": 1, "tool_calls": 2, "cost_usd": 0.0}},
    )
    assert s_unknown["cost_status"] == "unknown"
    assert s_unknown["reasoning_tokens"] == 45

    s_priced = m["telemetry_shared"]._build_cache_efficiency_summary(
        {"s1": {"pure": 100, "cached": 0, "output": 50}},
        session_tele={"s1": {"calls": 1, "tool_calls": 0, "cost_usd": 0.02}},
    )
    assert s_priced["cost_status"] == "priced"

    assert isinstance(m["sidecar"]._SIDECAR_LAST_WRITE, collections.OrderedDict)
    assert isinstance(m["sidecar"]._SIDECAR_BOUND_DIRS, collections.OrderedDict)
    assert m["sidecar"]._SIDECAR_LAST_WRITE_CAP <= 512
    assert m["sidecar"]._SIDECAR_BOUND_DIRS_CAP <= 256
