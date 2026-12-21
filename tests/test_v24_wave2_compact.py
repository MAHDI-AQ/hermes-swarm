"""Wave 2.1 tests: auto-compact read defaults, cross-scope @parent & tree artifacts, _BusCaps & runtime config."""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path

import pytest
from _kit import load

bus = load("bus")
loop_driver = load("loop_driver")
runtime_state = load("runtime_state")
tools = load("tools")

PLUGIN_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture()
def wave2_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = tmp_path / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db))
    monkeypatch.setattr(tools, "_db_path", lambda: str(db))
    conn = bus.connect(db)
    try:
        yield tmp_path, db, conn
    finally:
        bus.close_pooled(db)


def test_hive_scope_status_auto_compact_32_workers_and_small_scope(wave2_env):
    _, _, conn = wave2_env

    # 1. Large scope with 32 workers & 32 steps auto-compacts (< 8 KB) by default
    sid_big = "sw-w2-big"
    bus.scope_open(conn, root_swarm_id=sid_big, owner_session="prim_big", tier="C", vision_anchor="Large 32-worker swarm", scope_id=sid_big)
    for i in range(1, 33):
        cs = f"worker_big_{i:02d}"
        bus.roster_upsert(conn, sid_big, cs, role_name=f"coder-{i:02d}", role_profile="coder", parent_session="prim_big")
        st_id = bus.step_create(conn, sid_big, name=f"task-{i:02d}", role_profile="coder", work_packet={"objective": f"Build module {i}"})
        bus.step_claim_cas(conn, sid_big, cs, role_name=f"coder-{i:02d}", step_id=st_id)

    raw_auto = tools.hive_scope({"action": "status", "scope_id": sid_big}, session_id="prim_big")
    assert len(raw_auto.encode("utf-8")) < 8192, f"auto-compacted 32-worker status too large: {len(raw_auto)} bytes"
    res_auto = json.loads(raw_auto)
    assert res_auto["ok"] is True
    assert res_auto["compact"] is True
    assert res_auto["auto_compacted"] is True
    assert res_auto["members_total"] == 32
    assert res_auto["steps_total"] == 32
    assert "members" not in res_auto and "steps" not in res_auto
    assert sum(res_auto["counts"].values()) == 32

    # Explicit compact=False returns full 32-worker payload
    res_full = json.loads(tools.hive_scope({"action": "status", "scope_id": sid_big, "compact": False}, session_id="prim_big"))
    assert res_full["ok"] is True
    assert not res_full.get("compact")
    assert len(res_full["members"]) == 32
    assert len(res_full["steps"]) == 32

    # Add 28 more steps (60 total) -> default limit=50 caps lists when compact=False; explicit limit=0 returns all 60
    for i in range(33, 61):
        bus.step_create(conn, sid_big, name=f"task-{i:02d}", role_profile="coder", work_packet={"objective": f"Extra {i}"})
    res_cap50 = json.loads(tools.hive_scope({"action": "status", "scope_id": sid_big, "compact": False}, session_id="prim_big"))
    assert res_cap50["ok"] is True
    assert len(res_cap50["steps"]) == 50
    assert res_cap50.get("truncated") is True and res_cap50.get("limit") == 50

    res_unbounded = json.loads(tools.hive_scope({"action": "status", "scope_id": sid_big, "compact": False, "limit": 0}, session_id="prim_big"))
    assert res_unbounded["ok"] is True
    assert len(res_unbounded["steps"]) == 60

    # 2. Small scope (<= 12 members, <= 20 steps) returns full status cleanly without compacting
    sid_small = "sw-w2-small"
    bus.scope_open(conn, root_swarm_id=sid_small, owner_session="prim_sm", tier="B", vision_anchor="Small swarm", scope_id=sid_small)
    for i in range(1, 5):
        cs = f"worker_sm_{i}"
        bus.roster_upsert(conn, sid_small, cs, role_name=f"coder-{i}", role_profile="coder", parent_session="prim_sm")
        bus.step_create(conn, sid_small, name=f"step-{i}", role_profile="coder")

    res_sm = json.loads(tools.hive_scope({"action": "status", "scope_id": sid_small}, session_id="prim_sm"))
    assert res_sm["ok"] is True
    assert not res_sm.get("compact")
    assert len(res_sm["members"]) == 4
    assert len(res_sm["steps"]) == 4


def test_hive_inbox_default_8000_clip_and_explicit_compact_false(wave2_env):
    _, _, conn = wave2_env
    sid = "sw-w2-ibx"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_i", tier="B", vision_anchor="Inbox budget", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_i", role_name="coordinator", role_profile="coordinator", parent_session="prim_i")
    bus.roster_upsert(conn, sid, "w_i", role_name="worker", role_profile="coder", parent_session="coord_i")

    # 1. Short message retains intact body under default compact mode
    bus.post_msg(conn, sid, "w_i", "worker", "info", "Short hello update")
    short_ibx = json.loads(tools.hive_inbox({"scope_id": sid, "since_seq": 0, "advance": False}, session_id="coord_i"))
    assert short_ibx["ok"] is True
    assert short_ibx["max_chars"] == 8000
    assert short_ibx["compact"] is True
    assert any("Short hello update" in m.get("body", "") for m in short_ibx["messages"])
    assert all(
        m["body"].startswith(runtime_state.DATA_PREFIX) for m in short_ibx["messages"] if m.get("body")
    ), "peer-authored bodies must arrive inside the untrusted-data envelope"

    # 2. Large 15,000-char body clips at 8000 chars by default, and returns full body with compact=False
    big_body = "A" * 15000
    bus.post_msg(conn, sid, "w_i", "worker", "info", big_body)
    clipped = json.loads(tools.hive_inbox({"scope_id": sid, "since_seq": 0, "advance": False}, session_id="coord_i"))
    assert clipped["ok"] is True
    big_msgs = [m for m in clipped["messages"] if "AAAA" in m.get("body", "") or "AAAA" in m.get("preview", "")]
    assert len(big_msgs) == 1
    assert len(big_msgs[0].get("body", "")) <= 8000 + 512
    assert big_msgs[0].get("truncated") is True

    full_ibx = json.loads(tools.hive_inbox({"scope_id": sid, "since_seq": 0, "compact": False, "max_chars": 20000, "advance": False}, session_id="coord_i"))
    assert full_ibx["ok"] is True
    assert full_ibx["compact"] is False
    full_big = [m for m in full_ibx["messages"] if "AAAA" in m.get("body", "")]
    assert len(full_big) == 1
    # v0.33.0: compact=False honors caller max_chars=20000 (up to 64,000), returning the full 15,000-char body.
    assert len(full_big[0]["body"]) >= 15000
    assert not full_big[0].get("body_omitted")

    # 3. Explicit compact=True omits raw body cleanly
    strict_ibx = json.loads(tools.hive_inbox({"scope_id": sid, "since_seq": 0, "compact": True, "advance": False}, session_id="coord_i"))
    assert strict_ibx["ok"] is True
    assert all("body" not in m for m in strict_ibx["messages"])


def test_hive_artifact_fetch_8000_clip_and_annotations_limit_20(wave2_env):
    _, _, conn = wave2_env
    sid = "sw-w2-art"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_a", tier="B", vision_anchor="Artifact clip", scope_id=sid)
    bus.roster_upsert(conn, sid, "w_a", role_name="coder", role_profile="coder", parent_session="prim_a")

    long_text = "\n".join(f"L{idx:03d}: " + ("Z" * 40) for idx in range(1, 320))
    assert len(long_text) > 12000
    pub = json.loads(
        tools.hive_artifact({"action": "publish", "scope_id": sid, "kind": "report", "name": "huge.log", "content": long_text}, session_id="w_a")
    )
    assert pub["ok"] is True
    aid = pub["artifact_id"]

    # Add 25 annotations
    for idx in range(1, 26):
        ann = json.loads(
            tools.hive_artifact(
                {"action": "annotate", "scope_id": sid, "artifact_id": aid, "body": f"Note #{idx}", "line_start": idx},
                session_id="prim_a",
            )
        )
        assert ann["ok"] is True

    # Default fetch clips at 8000 chars with slice pointer and caps annotations at 20
    ft = json.loads(tools.hive_artifact({"action": "fetch", "scope_id": sid, "artifact_id": aid}, session_id="prim_a"))
    assert ft["ok"] is True
    assert ft["truncated"] is True
    assert ft["content"].startswith(runtime_state.DATA_PREFIX)
    assert len(ft["content"]) <= 8000 + 512
    assert "action='slice'" in ft.get("next", "")
    assert len(ft["annotations"]) == 20
    assert ft["annotations_total"] == 25
    assert ft["annotations_truncated"] is True

    # Explicit annotations_limit works
    ft5 = json.loads(tools.hive_artifact({"action": "fetch", "scope_id": sid, "artifact_id": aid, "annotations_limit": 5}, session_id="prim_a"))
    assert ft5["ok"] is True and len(ft5["annotations"]) == 5 and ft5["annotations_total"] == 25
    ft_all = json.loads(tools.hive_artifact({"action": "fetch", "scope_id": sid, "artifact_id": aid, "annotations_limit": 50}, session_id="prim_a"))
    assert ft_all["ok"] is True and len(ft_all["annotations"]) == 25 and not ft_all.get("annotations_truncated")

    # Slice accepts line_start / line_end aliases cleanly
    sl = json.loads(tools.hive_artifact({"action": "slice", "scope_id": sid, "artifact_id": aid, "line_start": 3, "line_end": 5}, session_id="prim_a"))
    assert sl["ok"] is True and sl["start_line"] == 3 and sl["end_line"] == 5
    assert "L003:" in sl["text"] and "L005:" in sl["text"] and "L006:" not in sl["text"]


def test_cross_scope_parent_routing_and_lead_escalation(wave2_env, monkeypatch):
    _, _, conn = wave2_env
    root = "sw-w2-hier"
    child = "sw-w2-hier:pod-api"
    bus.scope_open(conn, root_swarm_id=root, owner_session="prim_h", tier="C", vision_anchor="Root", scope_id=root)
    bus.roster_upsert(conn, root, "coord_old", role_name="coordinator-old", role_profile="coordinator", parent_session="prim_h")
    conn.execute("UPDATE roster SET started_ts = 100.0 WHERE scope_id = ? AND child_session = 'coord_old'", (root,))
    conn.commit()
    bus.roster_upsert(conn, root, "coord_live", role_name="coordinator", role_profile="coordinator", parent_session="prim_h")
    conn.execute("UPDATE roster SET started_ts = 200.0 WHERE scope_id = ? AND child_session = 'coord_live'", (root,))
    conn.commit()

    bus.scope_open(conn, root_swarm_id=root, parent_scope_id=root, owner_session="coord_live", tier="B", vision_anchor="API pod", scope_id=child)
    bus.roster_upsert(conn, child, "lead_api", role_name="lead", role_profile="lead", parent_session="coord_live")
    bus.roster_upsert(conn, child, "coder_api", role_name="coder", role_profile="coder", parent_session="lead_api")

    wakes: list[tuple[str, str, str]] = []

    def _fake_notify(c, r_id, s_id, target_s, body, **kw):
        wakes.append((s_id, target_s, body))
        return {"woke": True, "target": target_s}

    monkeypatch.setattr(loop_driver, "notify_owner_or_wake", _fake_notify)

    # 1. Child @lead posting to="@parent" delivers to parent scope's latest live @coordinator and wakes it
    r1 = json.loads(tools.hive_post({"scope_id": child, "to": "@parent", "message": "API pod ready for integration"}, session_id="lead_api"))
    assert r1["ok"] is True
    assert r1["scope_id"] == root
    assert r1["from_scope_id"] == child
    assert r1["target_scope_id"] == root
    assert r1["woke"] == ["@coordinator"]
    assert wakes[-1][0] == root and wakes[-1][1] == "coord_live" and child in wakes[-1][2]
    row1 = conn.execute("SELECT scope_id, sender_session, to_session, body FROM messages WHERE id = ?", (r1["message_id"],)).fetchone()
    assert row1["scope_id"] == root and row1["sender_session"] == "lead_api" and row1["to_session"] == "coord_live"

    # 2. Child @lead posting to="@coordinator" escalates UP to parent @coordinator (never loops to self)
    wakes.clear()
    r2 = json.loads(tools.hive_post({"scope_id": child, "to": "@coordinator", "message": "Need schema decision from root"}, session_id="lead_api"))
    assert r2["ok"] is True and r2["scope_id"] == root and r2["from_scope_id"] == child
    assert wakes[-1][0] == root and wakes[-1][1] == "coord_live"

    # 3. Child leaf worker posting to="@coordinator" stays in child pod targeting @lead; to="@parent" reaches parent @coordinator
    wakes.clear()
    r3 = json.loads(tools.hive_post({"scope_id": child, "to": "@coordinator", "message": "Question for pod lead"}, session_id="coder_api"))
    assert r3["ok"] is True and r3["scope_id"] == child and wakes[-1][0] == child and wakes[-1][1] == "lead_api"

    wakes.clear()
    r4 = json.loads(tools.hive_post({"scope_id": child, "to": "@parent", "message": "Direct note to parent"}, session_id="coder_api"))
    assert r4["ok"] is True and r4["scope_id"] == root and wakes[-1][0] == root and wakes[-1][1] == "coord_live"

    # 4. Root scope has no parent scope -> to="@parent" fails cleanly
    r5 = json.loads(tools.hive_post({"scope_id": root, "to": "@parent", "message": "No parent here"}, session_id="coord_live"))
    assert r5["ok"] is False and "no parent scope" in r5["error"].lower()


def test_tree_wide_authorized_artifact_reads_and_foreign_isolation(wave2_env):
    _, _, conn = wave2_env
    root_a = "sw-w2-tree-a"
    pod_1 = "sw-w2-tree-a:pod-1"
    pod_2 = "sw-w2-tree-a:pod-2"
    root_b = "sw-w2-tree-b"

    bus.scope_open(conn, root_swarm_id=root_a, owner_session="prim_a", tier="C", vision_anchor="Tree A", scope_id=root_a)
    bus.roster_upsert(conn, root_a, "coord_a", role_name="coordinator", role_profile="coordinator", parent_session="prim_a")
    bus.roster_upsert(conn, root_a, "root_w_a", role_name="arch", role_profile="architect", parent_session="coord_a")

    bus.scope_open(conn, root_swarm_id=root_a, parent_scope_id=root_a, owner_session="coord_a", tier="B", vision_anchor="Pod 1", scope_id=pod_1)
    bus.roster_upsert(conn, pod_1, "w_p1", role_name="api", role_profile="coder", parent_session="coord_a")

    bus.scope_open(conn, root_swarm_id=root_a, parent_scope_id=root_a, owner_session="coord_a", tier="B", vision_anchor="Pod 2", scope_id=pod_2)
    bus.roster_upsert(conn, pod_2, "w_p2", role_name="ui", role_profile="coder", parent_session="coord_a")

    bus.scope_open(conn, root_swarm_id=root_b, owner_session="prim_b", tier="B", vision_anchor="Foreign B", scope_id=root_b)
    bus.roster_upsert(conn, root_b, "w_foreign", role_name="foreign", role_profile="coder", parent_session="prim_b")

    pub_p1 = json.loads(
        tools.hive_artifact({"action": "publish", "scope_id": pod_1, "kind": "report", "name": "api-spec.md", "content": "line1\nline2\nline3\n"}, session_id="w_p1")
    )
    pub_root = json.loads(
        tools.hive_artifact({"action": "publish", "scope_id": root_a, "kind": "report", "name": "arch.md", "content": "Root architecture doc"}, session_id="root_w_a")
    )
    assert pub_p1["ok"] is True and pub_root["ok"] is True

    # Sibling pod-2 member reads pod-1 & parent root_a artifacts cleanly
    sib_list = json.loads(tools.hive_artifact({"action": "list", "scope_id": pod_1}, session_id="w_p2"))
    assert sib_list["ok"] is True and sib_list["count"] == 1 and sib_list["artifacts"][0]["name"] == "api-spec.md"

    sib_fetch = json.loads(tools.hive_artifact({"action": "fetch", "scope_id": pod_1, "artifact_id": pub_p1["artifact_id"]}, session_id="w_p2"))
    assert sib_fetch["ok"] is True and "line2" in sib_fetch["content"]

    sib_slice = json.loads(
        tools.hive_artifact({"action": "slice", "scope_id": pod_1, "artifact_id": pub_p1["artifact_id"], "start_line": 2, "end_line": 2}, session_id="w_p2")
    )
    assert sib_slice["ok"] is True and "line2" in sib_slice["text"]
    assert sib_slice["text"].startswith(runtime_state.DATA_PREFIX)

    parent_fetch = json.loads(tools.hive_artifact({"action": "fetch", "scope_id": root_a, "artifact_id": pub_root["artifact_id"]}, session_id="w_p2"))
    assert parent_fetch["ok"] is True and "Root architecture doc" in parent_fetch["content"]

    # Root non-coordinator member reads child pod-1 artifact cleanly
    root_child_fetch = json.loads(tools.hive_artifact({"action": "fetch", "scope_id": pod_1, "artifact_id": pub_p1["artifact_id"]}, session_id="root_w_a"))
    assert root_child_fetch["ok"] is True and "line1" in root_child_fetch["content"]

    # Cross-pod WRITE (publish) remains blocked for sibling
    sib_pub_blocked = json.loads(
        tools.hive_artifact({"action": "publish", "scope_id": pod_1, "kind": "report", "name": "hijack.md", "content": "nope"}, session_id="w_p2")
    )
    assert sib_pub_blocked["ok"] is False and "not authorized" in sib_pub_blocked["error"].lower()

    # Foreign root tree member is strictly blocked on list, fetch, and slice
    for act_payload in (
        {"action": "list", "scope_id": root_a},
        {"action": "list", "scope_id": pod_1},
        {"action": "fetch", "scope_id": pod_1, "artifact_id": pub_p1["artifact_id"]},
        {"action": "slice", "scope_id": pod_1, "artifact_id": pub_p1["artifact_id"], "start_line": 1, "end_line": 1},
    ):
        denied = json.loads(tools.hive_artifact(act_payload, session_id="w_foreign"))
        assert denied["ok"] is False and "not authorized" in denied["error"].lower(), (act_payload, denied)


def test_bus_caps_caches_signatures_once_and_centralized_runtime_config(wave2_env, monkeypatch):
    _, _, conn = wave2_env
    sid = "sw-w2-caps"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_c", tier="B", vision_anchor="Caps cache", scope_id=sid)
    bus.roster_upsert(conn, sid, "w_c", role_name="coder", role_profile="coder", parent_session="prim_c")

    tools._BUS_CAPS.clear()
    sig_calls: list[int] = []
    real_sig = inspect.signature

    def _counting_sig(fn, *a, **kw):
        sig_calls.append(id(fn))
        return real_sig(fn, *a, **kw)

    monkeypatch.setattr(inspect, "signature", _counting_sig)

    # Repeated _bus_fn_params calls on same function resolve inspect.signature ONCE
    for _ in range(10):
        params = tools._bus_fn_params(bus.post_msg)
        assert "attachments" in params
    assert sig_calls.count(id(bus.post_msg)) == 1

    # Repeated tool calls do not re-reflect already cached functions
    for idx in range(4):
        p_res = json.loads(tools.hive_post({"scope_id": sid, "to": "coder", "message": f"Ping {idx}"}, session_id="prim_c"))
        assert p_res["ok"] is True
        i_res = json.loads(tools.hive_inbox({"scope_id": sid, "since_seq": 0, "advance": False}, session_id="w_c"))
        assert i_res["ok"] is True
    assert sig_calls.count(id(bus.post_msg)) == 1
    assert sig_calls.count(id(bus.inbox_bounded)) == 1

    # Replacing callable with a new function resolves once for the new identity
    def _custom_fn(a, b, custom_kw=True):
        return (a, b, custom_kw)

    assert "custom_kw" in tools._bus_fn_params(_custom_fn)
    assert "custom_kw" in tools._bus_fn_params(_custom_fn)
    assert sig_calls.count(id(_custom_fn)) == 1

    # Source hygiene: handler sources (thin tools.py facade + _tools/*) have zero direct
    # ctx.get_config() probes and only 1 inspect.signature() call (inside _BusCaps).
    handler_files = [PLUGIN_DIR / "tools.py", *sorted((PLUGIN_DIR / "_tools").glob("*.py"))]
    tools_src = "\n".join(p.read_text(encoding="utf-8") for p in handler_files)
    assert "get_config(" not in tools_src
    assert len(re.findall(r"\binspect\.signature\(", tools_src)) == 1

    # Centralized runtime config helpers read from runtime_state.get_runtime_config()
    monkeypatch.setattr(runtime_state, "get_runtime_config", lambda **kw: {"qa_gate_mode": "advisory", "isolation_mode": "worktree"})
    assert tools._read_qa_gate_mode() == "advisory"
    assert tools._read_isolation_mode() == "worktree"
