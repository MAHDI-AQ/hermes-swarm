"""v0.36.5 Lane C — failing-first tests for actionable errors, zero silent drops & honest coercion echoes.

Covers:
1. _tools/submit.py: warnings[] on _safe_dict_arg/_safe_list_arg coercions, dropped_facts, and
   downgraded inline fact kind -> "convention"; wrapped bus error passthroughs with ok=False, error, next.
2. _tools/messaging.py: coerced/routed_to/note on unknown kind -> "info", urgency="blocking" -> "urgent",
   and non-owner human clamp; live addressees on "no live member matching ..."; next + fix_example on
   steer/ping single-addressee and grant_paths_invalid; wrapped bus error passthroughs with next.
3. _tools/collab.py: blinded + hidden_maker_artifacts on hive_artifact(list); coerced_kind="contract" +
   error_code="invalid_kind"/next on hive_memory; next with start_line=<end+1> on truncated slice;
   next/anchor example on annotate and hive_review error paths; wrapped bus error passthroughs.
4. _tools/tasks.py: next hints on lease(renew) conflicts, lease(transfer) errors, split unauthorized,
   plan_steps errors, requeue errors; explicit wait_on_conflict/parked echo.
5. _hooks/pre_tool.py: opaque shell script alternative using caller's real scratch_dir/wt_raw,
   read-only/mutating-shell blocks naming scratch_dir or hive_artifact(action='publish') + hive_post,
   and outside-writable-paths exact hive_post recovery call.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from _kit import PLUGIN_DIR, load

REPO_ROOT = PLUGIN_DIR
bus = load("bus")
tools_mod = load("tools")
collab = load("_tools.collab")
messaging = load("_tools.messaging")
submit = load("_tools.submit")
tasks = load("_tools.tasks")
tools_ref = load("_tools._ref").tools_ref


def _make_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, owner: str = "primary-sess"):
    db_file = tmp_path / "swarm_bus.db"
    proj = tmp_path / "repo"
    proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_file))
    conn = bus.connect(db_file)
    sid = f"sw-v365c-{tmp_path.name[:24]}"
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session=owner,
        tier="B",
        vision_anchor="Verify actionable errors and coercion echoes",
        scope_id=sid,
    )
    bus.roster_upsert(conn, sid, "coord-sess", role_name="coordinator", role_profile="coordinator", parent_session=owner)
    bus.roster_upsert(conn, sid, "maker-sess", role_name="maker", role_profile="coder", parent_session="coord-sess")
    bus.roster_upsert(conn, sid, "judge-sess", role_name="breaker", role_profile="breaker", parent_session="coord-sess")
    return conn, sid, proj


def _call_json(fn, args: dict, session_id: str) -> dict:
    return json.loads(fn(args, session_id=session_id))


# ── 1. _tools/submit.py ──────────────────────────────────────────────────────


def test_submit_safe_arg_coercion_warnings_and_inline_fact_warnings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn, scope_id, proj = _make_scope(tmp_path, monkeypatch)
    try:
        step = bus.step_create(
            conn,
            scope_id,
            name="maker-task",
            lane_key="maker",
            role_profile="coder",
            work_packet={"objective": "build app", "allowed_paths": ["src/app.py"]},
        )
        sid = int(step)
        conn.execute(
            "UPDATE steps SET status='active', child_session='maker-sess' WHERE scope_id=? AND step_id=?",
            (scope_id, sid),
        )
        conn.commit()
        (proj / "src").mkdir(parents=True, exist_ok=True)
        (proj / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")

        # Direct helper check: optional warnings list captures coercions
        w: list[str] = []
        assert submit._safe_dict_arg("plain non-json text", field="verdict_data", warnings=w) == {"text": "plain non-json text"}
        assert submit._safe_list_arg("single-check-line", field="checks", warnings=w) == ["single-check-line"]
        assert submit._safe_dict_arg("raw-structured", field="structured_output", warnings=w) == {"text": "raw-structured"}
        assert len(w) == 3

        # Full hive_submit check: coerced structured args + dropped fact + downgraded kind -> warnings[]
        out = _call_json(
            submit.hive_submit,
            {
                "scope_id": scope_id,
                "step_id": sid,
                "outcome": "done",
                "summary": "Finished implementation and smoke check.",
                "verdict_data": "not-json-dict",
                "checks": "single-line-check",
                "structured_output": "not-json-structured",
                "facts": [
                    "not_a_kv_entry",
                    {"key": "api.mode", "value": "strict", "kind": "mystery_kind"},
                ],
                "auto_verify": False,
            },
            session_id="maker-sess",
        )
        assert out["ok"] is True, out
        assert out.get("dropped_facts"), out
        assert isinstance(out.get("warnings"), list) and len(out["warnings"]) >= 4, out
        joined = " ".join(out["warnings"]).lower()
        assert "verdict_data" in joined
        assert "checks" in joined
        assert "structured_output" in joined
        assert "dropped" in joined
        assert "convention" in joined or "mystery_kind" in joined
    finally:
        conn.close()


def test_submit_bus_error_passthrough_has_ok_error_next(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn, scope_id, _ = _make_scope(tmp_path, monkeypatch)
    try:
        step = bus.step_create(
            conn,
            scope_id,
            name="maker-task",
            lane_key="maker",
            role_profile="coder",
            work_packet={"objective": "build app"},
        )
        sid = int(step)
        conn.execute(
            "UPDATE steps SET status='active', child_session='maker-sess' WHERE scope_id=? AND step_id=?",
            (scope_id, sid),
        )
        conn.commit()

        monkeypatch.setattr(tools_ref._bus, "step_submit", lambda *a, **kw: {"ok": False})
        out = _call_json(
            submit.hive_submit,
            {
                "scope_id": scope_id,
                "step_id": sid,
                "outcome": "done",
                "summary": "Completed work.",
                "auto_verify": False,
            },
            session_id="maker-sess",
        )
        assert out["ok"] is False
        assert str(out.get("error") or "").strip()
        assert str(out.get("next") or "").strip()

        # Verifier verdict_record passthrough
        jstep = bus.step_create(
            conn,
            scope_id,
            name="judge-task",
            lane_key="breaker",
            role_profile="breaker",
            work_packet={"objective": "verify maker"},
        )
        jsid = int(jstep)
        conn.execute(
            "UPDATE steps SET status='active', child_session='judge-sess' WHERE scope_id=? AND step_id=?",
            (scope_id, jsid),
        )
        conn.commit()
        monkeypatch.setattr(tools_ref._bus, "verdict_record", lambda *a, **kw: {"ok": False})
        vout = _call_json(
            submit.hive_submit,
            {
                "scope_id": scope_id,
                "step_id": jsid,
                "target": f"#{sid}",
                "outcome": "pass",
                "summary": "Looks good.",
            },
            session_id="judge-sess",
        )
        assert vout["ok"] is False
        assert str(vout.get("error") or "").strip()
        assert str(vout.get("next") or "").strip()
    finally:
        conn.close()


# ── 2. _tools/messaging.py ───────────────────────────────────────────────────


def test_messaging_coercions_and_actionable_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn, scope_id, _ = _make_scope(tmp_path, monkeypatch)
    try:
        # Unknown kind -> coerced to "info", urgency="blocking" -> "urgent"
        monkeypatch.setattr(tools_ref._bus, "URGENCIES", ("low", "normal", "high", "urgent"))
        out_coerce = _call_json(
            messaging.hive_post,
            {
                "scope_id": scope_id,
                "to": "@maker",
                "kind": "totally_custom_kind",
                "urgency": "blocking",
                "message": "Heads up on schema change.",
            },
            session_id="coord-sess",
        )
        assert out_coerce["ok"] is True, out_coerce
        assert out_coerce["kind"] == "info"
        assert isinstance(out_coerce.get("coerced"), dict), out_coerce
        assert "kind" in out_coerce["coerced"]
        assert "urgency" in out_coerce["coerced"]
        assert str(out_coerce.get("note") or "").strip()

        # Non-owner decision to 'human' clamped to coordinator/primary
        out_clamp = _call_json(
            messaging.hive_post,
            {
                "scope_id": scope_id,
                "to": "human",
                "audience": "human",
                "decision": True,
                "message": "Should we rotate API keys?",
            },
            session_id="maker-sess",
        )
        assert out_clamp["ok"] is True, out_clamp
        assert out_clamp.get("routed_to") in ("coordinator", "primary", "lead"), out_clamp
        assert isinstance(out_clamp.get("coerced"), dict) and out_clamp["coerced"], out_clamp
        assert str(out_clamp.get("note") or "").strip()

        # Unknown explicit addressee includes live addressees list
        out_miss = _call_json(
            messaging.hive_post,
            {"scope_id": scope_id, "to": "@ghost", "message": "Hello?"},
            session_id="coord-sess",
        )
        assert out_miss["ok"] is False
        assert "live addressees" in out_miss["error"].lower()
        assert "@maker" in out_miss["error"]

        # steer / ping single-addressee error carries next + fix_example
        for k in ("steer", "ping"):
            out_single = _call_json(
                messaging.hive_post,
                {"scope_id": scope_id, "to": "@all", "kind": k, "message": "check"},
                session_id="coord-sess",
            )
            assert out_single["ok"] is False
            assert str(out_single.get("next") or "").strip()
            assert str(out_single.get("fix_example") or "").strip()

        # grant_paths_invalid carries next + fix_example
        out_gp = _call_json(
            messaging.hive_post,
            {
                "scope_id": scope_id,
                "to": "@all",
                "kind": "info",
                "grant_paths": ["src/a.py"],
                "message": "grant",
            },
            session_id="maker-sess",
        )
        assert out_gp["ok"] is False
        assert out_gp.get("error_code") == "grant_paths_invalid"
        assert str(out_gp.get("next") or "").strip()
        assert str(out_gp.get("fix_example") or "").strip()
    finally:
        conn.close()


def test_messaging_bus_error_passthroughs_have_next(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn, scope_id, _ = _make_scope(tmp_path, monkeypatch)
    try:
        monkeypatch.setattr(tools_ref._bus, "escalation_open", lambda *a, **kw: {"ok": False, "error": "boom open"})
        r_open = _call_json(
            messaging.hive_post,
            {"scope_id": scope_id, "decision": True, "message": "Need choice"},
            session_id="maker-sess",
        )
        assert r_open["ok"] is False
        assert str(r_open.get("next") or "").strip()

        monkeypatch.setattr(tools_ref._bus, "escalation_resolve_msg", lambda *a, **kw: {"ok": False, "error": "boom resolve"})
        r_res = _call_json(
            messaging.hive_post,
            {"scope_id": scope_id, "resolves": 999, "message": "Answer"},
            session_id="coord-sess",
        )
        assert r_res["ok"] is False
        assert str(r_res.get("next") or "").strip()

        def _raise_perm(*a, **kw):
            raise PermissionError("insufficient authority")

        monkeypatch.setattr(tools_ref._bus, "escalation_resolve_msg", _raise_perm)
        r_perm = _call_json(
            messaging.hive_post,
            {"scope_id": scope_id, "resolves": 999, "message": "Answer"},
            session_id="maker-sess",
        )
        assert r_perm["ok"] is False
        assert str(r_perm.get("next") or "").strip()

        monkeypatch.setattr(tools_ref._bus, "react_to_message", lambda *a, **kw: {"ok": False, "error": "bad react"})
        r_react = _call_json(
            messaging.hive_post,
            {"scope_id": scope_id, "react_to": 1, "reaction": "ack", "message": "ok"},
            session_id="maker-sess",
        )
        assert r_react["ok"] is False
        assert str(r_react.get("next") or "").strip()
    finally:
        conn.close()


# ── 3. _tools/collab.py ──────────────────────────────────────────────────────


def test_collab_blinding_memory_slice_annotate_review_and_passthroughs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn, scope_id, _ = _make_scope(tmp_path, monkeypatch)
    try:
        # Attach a blinded breaker step targeting maker's active step so CTX-08 blinding activates
        m_step = bus.step_create(
            conn,
            scope_id,
            name="maker-lane",
            lane_key="maker",
            role_profile="coder",
            work_packet={"objective": "build feature"},
        )
        m_sid = int(m_step)
        conn.execute(
            "UPDATE steps SET status='active', child_session='maker-sess' WHERE scope_id=? AND step_id=?",
            (scope_id, m_sid),
        )
        conn.commit()
        j_step = bus.step_create(
            conn,
            scope_id,
            name="breaker-lane",
            lane_key="breaker",
            role_profile="breaker",
            work_packet={"objective": "verify maker", "verify_of_step": m_sid},
        )
        j_sid = int(j_step)
        conn.execute(
            "UPDATE steps SET status='active', child_session='judge-sess' WHERE scope_id=? AND step_id=?",
            (scope_id, j_sid),
        )
        conn.commit()
        # Seed maker narrative report + long text artifact
        bus.artifact_add(
            conn,
            scope_id,
            "maker-sess",
            "maker-notes.md",
            type_value="report",
            body="Self-praise narrative.",
            meta={"kind": "report"},
        )
        long_lines = "\n".join(f"line-{i}" for i in range(1, 260))
        long_art = bus.artifact_add(
            conn,
            scope_id,
            "coord-sess",
            "big.log",
            type_value="log",
            body=long_lines,
            meta={"kind": "log"},
        )
        long_id = int(long_art["id"])

        # Blinded judge list echoes blinded=True & hidden_maker_artifacts=1
        alist = _call_json(
            collab.hive_artifact,
            {"scope_id": scope_id, "action": "list"},
            session_id="judge-sess",
        )
        assert alist["ok"] is True
        assert alist.get("blinded") is True, alist
        assert alist.get("hidden_maker_artifacts") == 1, alist

        # Truncated slice includes next call with start_line=<end+1>
        sl = _call_json(
            collab.hive_artifact,
            {"scope_id": scope_id, "action": "slice", "artifact_id": long_id, "start_line": 1, "end_line": 50},
            session_id="coord-sess",
        )
        assert sl["ok"] is True
        assert sl["truncated"] is True
        assert "start_line=51" in str(sl.get("next") or ""), sl

        # Annotate missing args includes next + anchor format example
        ann_err = _call_json(
            collab.hive_artifact,
            {"scope_id": scope_id, "action": "annotate"},
            session_id="coord-sess",
        )
        assert ann_err["ok"] is False
        assert str(ann_err.get("next") or "").strip()
        assert "l10" in str(ann_err.get("fix_example") or ann_err.get("next") or "").lower()

        # hive_memory coerced_kind="contract" + invalid_kind error_code & next
        m_put = _call_json(
            collab.hive_memory,
            {"scope_id": scope_id, "action": "put", "key": "svc.port", "value": "8080", "kind": "fact"},
            session_id="coord-sess",
        )
        assert m_put["ok"] is True, m_put
        assert m_put.get("coerced_kind") == "contract", m_put

        m_bad_put = _call_json(
            collab.hive_memory,
            {"scope_id": scope_id, "action": "put", "key": "x", "value": "y", "kind": "bogus"},
            session_id="coord-sess",
        )
        assert m_bad_put["ok"] is False
        assert m_bad_put.get("error_code") == "invalid_kind"
        assert str(m_bad_put.get("next") or "").strip()

        m_bad_q = _call_json(
            collab.hive_memory,
            {"scope_id": scope_id, "action": "query", "kind": "bogus"},
            session_id="coord-sess",
        )
        assert m_bad_q["ok"] is False
        assert m_bad_q.get("error_code") == "invalid_kind"
        assert str(m_bad_q.get("next") or "").strip()

        # hive_review errors carry crisp next hints
        for rv_args in (
            {"action": "open"},
            {"action": "open", "artifact_ref": "a.md", "quorum_mode": "invalid"},
            {"action": "open", "artifact_ref": "a.md", "reviewers": ["@breaker"], "min_votes": 5},
            {"action": "commit"},
            {"action": "critique"},
            {"action": "vote"},
            {"action": "resolve"},
            {"action": "bogus"},
        ):
            rv_out = _call_json(collab.hive_review, {"scope_id": scope_id, **rv_args}, session_id="coord-sess")
            assert rv_out["ok"] is False, rv_args
            assert str(rv_out.get("next") or "").strip(), (rv_args, rv_out)

        # Raw bus passthroughs in collab.py wrap failures with next hints
        monkeypatch.setattr(tools_ref._bus, "claim_upsert", lambda *a, **kw: {"ok": False, "error": "held"})
        c1 = _call_json(collab.hive_claim, {"scope_id": scope_id, "action": "claim", "item": "src/a.py"}, "maker-sess")
        assert c1["ok"] is False and str(c1.get("next") or "").strip()

        monkeypatch.setattr(tools_ref._bus, "claim_release", lambda *a, **kw: {"ok": False, "error": "not held"})
        c2 = _call_json(collab.hive_claim, {"scope_id": scope_id, "action": "release", "item": "src/a.py"}, "maker-sess")
        assert c2["ok"] is False and str(c2.get("next") or "").strip()

        monkeypatch.setattr(tools_ref._driver, "wake_member", lambda *a, **kw: {"ok": False, "error": "no lane"})
        w1 = _call_json(collab.hive_wake, {"scope_id": scope_id, "target": "@maker", "action": "steer", "message": "hi"}, "coord-sess")
        assert w1["ok"] is False and str(w1.get("next") or "").strip()

        monkeypatch.setattr(tools_ref._bus, "review_status", lambda *a, **kw: {"ok": False, "error": "review missing"})
        rs = _call_json(collab.hive_review, {"scope_id": scope_id, "action": "status", "review_id": 999}, "coord-sess")
        assert rs["ok"] is False and str(rs.get("next") or "").strip()
    finally:
        conn.close()


# ── 4. _tools/tasks.py ───────────────────────────────────────────────────────


def test_tasks_actionable_errors_and_wait_echo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn, scope_id, _ = _make_scope(tmp_path, monkeypatch)
    try:
        s1 = bus.step_create(
            conn,
            scope_id,
            name="t1",
            lane_key="t1",
            role_profile="coder",
            work_packet={"objective": "one", "allowed_paths": ["src/a.py"]},
        )
        s1_id = int(s1)
        conn.execute("UPDATE steps SET status='active', child_session='maker-sess' WHERE scope_id=? AND step_id=?", (scope_id, s1_id))
        conn.commit()

        # lease(renew) conflict mentions wait_on_conflict=true and hive_post
        bus.claim_upsert(conn, scope_id, "src/a.py", "coord-sess", ttl=300)
        lr = _call_json(
            tasks.hive_task,
            {"scope_id": scope_id, "action": "lease", "op": "renew", "paths": ["src/a.py"], "wait_on_conflict": False},
            session_id="maker-sess",
        )
        assert lr["ok"] is False
        assert lr.get("wait_on_conflict") is False
        assert lr.get("parked") is False
        lr_next = str(lr.get("next") or "").lower()
        assert "wait_on_conflict=true" in lr_next and "hive_post" in lr_next, lr

        # lease(transfer) errors carry next
        for args_tr in (
            {"action": "lease", "op": "transfer", "paths": ["src/a.py"]},
            {"action": "lease", "op": "transfer", "paths": ["src/a.py"], "to": "@nobody"},
            {"action": "lease", "op": "transfer", "paths": ["src/unheld.py"], "to": "@maker"},
        ):
            tr = _call_json(tasks.hive_task, {"scope_id": scope_id, **args_tr}, session_id="coord-sess")
            assert tr["ok"] is False, args_tr
            assert str(tr.get("next") or "").strip(), (args_tr, tr)

        # split unauthorized carries next
        sp = _call_json(
            tasks.hive_task,
            {"scope_id": scope_id, "action": "split", "task": s1_id, "subtasks": [{"name": "a", "objective": "sub"}]},
            session_id="judge-sess",
        )
        assert sp["ok"] is False and sp.get("error_code") == "unauthorized"
        assert str(sp.get("next") or "").strip()

        # plan_steps errors carry next
        for ps_args in (
            {"action": "plan_steps", "steps": []},
            {"action": "plan_steps", "steps": ["not-an-object"]},
            {"action": "plan_steps", "steps": [{"name": "a", "objective": "x", "depends_on": ["b"]}, {"name": "b", "objective": "y"}]},
        ):
            ps = _call_json(tasks.hive_task, {"scope_id": scope_id, **ps_args}, session_id="coord-sess")
            assert ps["ok"] is False, ps_args
            assert str(ps.get("next") or "").strip(), (ps_args, ps)

        # requeue active & terminal errors carry next
        rq_active = _call_json(tasks.hive_task, {"scope_id": scope_id, "action": "requeue", "task": s1_id}, "coord-sess")
        assert rq_active["ok"] is False and str(rq_active.get("next") or "").strip()

        conn.execute("UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?", (scope_id, s1_id))
        conn.commit()
        rq_done = _call_json(tasks.hive_task, {"scope_id": scope_id, "action": "requeue", "task": s1_id}, "coord-sess")
        assert rq_done["ok"] is False and str(rq_done.get("next") or "").strip()
    finally:
        conn.close()


# ── 5. _hooks/pre_tool.py ────────────────────────────────────────────────────


def test_pre_tool_actionable_block_messages_source_and_behavior() -> None:
    src = (REPO_ROOT / "_hooks" / "pre_tool.py").read_text(encoding="utf-8")
    # Opaque shell block suggests writing a script file in caller's scratch_dir/wt_raw
    assert "script.py" in src
    assert "write_file" in src
    # Read-only / mutating-shell blocks name scratch_dir or hive_artifact(action='publish'
    assert "hive_artifact(action='publish'" in src
    assert "Read-only role '{role_lbl}'" in src
    # Outside assigned writable paths block appends exact hive_post recovery call
    assert "hive_post(to='@coordinator', message='Request write path" in src
    assert "decision=True" in src
