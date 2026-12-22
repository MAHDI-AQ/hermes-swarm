"""v0.36.1 Lane B tests: role admission, initial_plan preservation, close-gate digest fallback,
post-resolution duplicate escalation wake suppression, and unified grant_paths errors.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import pytest

from _kit import load

bus = load("bus")
policies = load("policies")
tools = load("tools")
t_scope = load("_tools.scope")
t_spawn = load("_tools.spawn")
t_submit = load("_tools.submit")
t_msg = load("_tools.messaging")
wake_steer = load("_runner.wake_steer")
work_packet = load("_runner.work_packet")
coord_pkt = load("_runner.packets.coordinator")
wd_nudges = load("_watchdog.nudges")
wd_sweep = load("_watchdog.sweep")


class _Ctx:
    def __init__(self, cwd: Path, *, inject_cb=None):
        self._cwd = str(cwd)
        self.config: dict[str, Any] = {}
        self.injected: list[tuple[str, str]] = []
        self._inject_cb = inject_cb

    def get_config(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return self._cwd

    def inject_message(self, text: str, *, session_key: str = "") -> bool:
        self.injected.append((session_key, text))
        if callable(self._inject_cb):
            return bool(self._inject_cb(text, session_key))
        return True

    def dispatch_tool(self, name: str, args: Any = None, *, session_id: str = "") -> str:
        return json.dumps({"ok": True, "subagent_id": f"sa-{abs(hash(str(args))) % 10000}"})


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hh = tmp_path / "hermes-home"
    hh.mkdir(parents=True, exist_ok=True)
    proj = tmp_path / "proj"
    proj.mkdir(parents=True, exist_ok=True)
    db_path = hh / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))
    monkeypatch.setenv("SWARM_WORKSPACE_ROOT", str(proj))
    monkeypatch.delenv("HERMES_SWARM_OPT_IN", raising=False)
    monkeypatch.setattr(tools, "_db_path", lambda: str(db_path))
    conn = bus.connect(str(db_path))
    ctx = _Ctx(proj)
    old_ctx = tools.get_ctx() if hasattr(tools, "get_ctx") else None
    if hasattr(tools, "set_ctx"):
        tools.set_ctx(ctx)
    wake_steer.reset_resumption_retries_for_tests()
    try:
        yield {"conn": conn, "db_path": db_path, "proj": proj, "ctx": ctx}
    finally:
        wake_steer.reset_resumption_retries_for_tests()
        if hasattr(tools, "set_ctx"):
            tools.set_ctx(old_ctx)
        conn.close()
        bus.close_pooled(str(db_path))


def _open_scope_with_coord(env: dict[str, Any], scope_id: str, owner: str = "owner_b", coord: str = "coord_b"):
    conn = env["conn"]
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        vision_anchor="test lane b",
        loop_spec={"project_root": str(env["proj"]), "cwd": str(env["proj"])},
    )
    bus.roster_upsert(conn, scope_id, coord, role_profile="coordinator", role_name="coordinator")
    return conn


def _join(conn, scope_id: str, session_id: str, role_profile: str, role_name: str = ""):
    bus.roster_upsert(
        conn,
        scope_id,
        session_id,
        role_profile=role_profile,
        role_name=role_name or role_profile,
    )


# ── Bug #2: Least-privilege analyst + zero silent paths strip ────────────────


def test_analyst_least_privilege_vs_explicit_paths_and_grant_paths(env):
    # Profile default stays read-only when NO paths are given.
    prof = policies.resolve_role_profile("analyst", strict=True)
    assert prof.allow_write_by_default is False

    eff_empty = policies.resolve_effective_write_policy(prof, allowed_paths=[])
    assert eff_empty.can_write is False and eff_empty.read_only is True

    # Explicit deliverable paths unlock scoped writes strictly to those paths (unless read_only=True).
    eff_scoped = policies.resolve_effective_write_policy(prof, allowed_paths=["reports/out.md"])
    assert eff_scoped.can_write is True and eff_scoped.read_only is False
    assert "reports/out.md" in eff_scoped.write_paths

    eff_ro = policies.resolve_effective_write_policy(prof, allowed_paths=["reports/out.md"], read_only=True)
    assert eff_ro.can_write is False and eff_ro.read_only is True

    # briefer and researcher remain default read-only even with paths when read_only=None.
    for ro_role in ("briefer", "researcher"):
        rp = policies.resolve_role_profile(ro_role, strict=True)
        eff = policies.resolve_effective_write_policy(rp, allowed_paths=["docs/note.md"], read_only=None)
        assert eff.can_write is False and eff.review_paths == ("docs/note.md",)

    # grant_paths succeeds for analyst and still rejects researcher/briefer/verifier/auditor/architect.
    conn = _open_scope_with_coord(env, "sw-b2-grant")
    bus.roster_upsert(conn, "sw-b2-grant", "an_1", role_profile="analyst", role_name="analyst")
    gres = bus.grant_member_paths(conn, "sw-b2-grant", "an_1", ["reports/summary.md"])
    assert gres["ok"] is True, gres
    assert "reports/summary.md" in gres["allowed_paths"]

    for blocked_role in ("researcher", "briefer", "verifier", "auditor", "architect"):
        sid = f"m_{blocked_role}"
        bus.roster_upsert(conn, "sw-b2-grant", sid, role_profile=blocked_role, role_name=blocked_role)
        bres = bus.grant_member_paths(conn, "sw-b2-grant", sid, ["reports/x.md"])
        assert bres["ok"] is False, f"{blocked_role} should reject grant_paths"


def test_spawn_refuses_explicit_paths_on_readonly_non_judge_without_silent_strip(env):
    _open_scope_with_coord(env, "sw-b2-spawn")
    for ro_role in ("briefer", "researcher"):
        res = json.loads(
            tools.hive_spawn(
                {
                    "scope_id": "sw-b2-spawn",
                    "name": f"{ro_role}-1",
                    "role": ro_role,
                    "brief": "Read the docs and produce a note.",
                    "paths": ["docs/note.md"],
                },
                session_id="coord_b",
            )
        )
        assert res["ok"] is False, res
        assert "read_only=false" in str(res.get("next") or res.get("error") or "").lower()
        assert "review_paths" in str(res.get("next") or res.get("error") or "").lower()
        assert res.get("error_code")


def test_scope_primary_steps_refuses_explicit_paths_on_readonly_non_judge(env):
    with pytest.raises(ValueError, match="read_only"):
        t_scope._primary_steps_subtasks(
            [{"role": "researcher", "name": "res-1", "objective": "Research", "paths": ["docs/out.md"]}],
            goal="Research goal",
            paths=[],
        )


# ── Bug #3: Preserve Primary's steps as initial_plan when needs_coordinator=True ──


def test_launch_needs_coordinator_preserves_initial_plan_and_constraints(env, monkeypatch: pytest.MonkeyPatch):
    captured_spawn: list[dict[str, Any]] = []
    orig_spawn = tools.hive_spawn

    def _capture_spawn(args, session_id="", ctx=None, **kw):
        captured_spawn.append(dict(args))
        return json.dumps({"ok": True, "launched": True, "step_id": 101})

    monkeypatch.setattr(tools, "hive_spawn", _capture_spawn)
    try:
        steps = [
            {
                "name": "api",
                "role": "coder",
                "objective": "Build GET /api/invoices returning items on PORT=4100 into out/invoices/",
                "paths": ["out/invoices/api.py"],
                "evidence_cmd": "pytest -q",
            },
            {
                "name": "qa",
                "role": "verifier",
                "objective": "Verify GET /api/invoices on PORT=4100",
                "depends_on": ["api"],
            },
        ]
        res = json.loads(
            tools.hive_scope(
                {
                    "action": "launch",
                    "goal": "Build invoices service",
                    "needs_coordinator": True,
                    "coordinator_opt_in": True,
                    "wait": False,
                    "project_root": str(env["proj"]),
                    "steps": steps,
                },
                session_id="owner_b",
            )
        )
    finally:
        monkeypatch.setattr(tools, "hive_spawn", orig_spawn)

    assert res["ok"] is True, res
    assert res["plan"]["auto_placeholders"] is False
    assert res["plan"]["deferred_to_coordinator"] is True
    assert res["plan"]["initial_plan_steps"] == 2

    scope_row = bus.scope_get(env["conn"], res["scope_id"])
    lp = json.loads(scope_row["loop_spec_json"] or "{}")
    assert isinstance(lp.get("initial_plan"), list) and len(lp["initial_plan"]) == 2
    assert lp["initial_plan"][0]["name"] == "api"
    assert "/api/invoices" in lp["initial_plan"][0]["objective"]

    assert captured_spawn, "coordinator spawn must be attempted"
    coord_brief = str(captured_spawn[0].get("brief") or "")
    assert "initial_plan" in coord_brief.lower()
    assert "/api/invoices" in coord_brief
    assert "PORT=4100" in coord_brief
    assert "preserve" in coord_brief.lower() and "escalat" in coord_brief.lower()

    # Coordinator packet composer renders loop_spec.initial_plan with constraint preservation.
    rendered = coord_pkt.compose(
        {
            "lane_key": "coordinator",
            "role": "coordinator",
            "goal": "Build invoices service",
            "initial_plan": lp["initial_plan"],
        }
    )
    assert "initial_plan" in rendered.lower()
    assert "/api/invoices" in rendered
    assert "endpoints" in rendered.lower() and "port" in rendered.lower()
    assert "escalat" in rendered.lower()

    # work_packet.compile_work_packet also renders loop_spec.initial_plan for coordinator.
    _join(env["conn"], res["scope_id"], "coord_wp", "coordinator", role_name="coordinator")
    st_c = bus.step_create(env["conn"], res["scope_id"], "coordinator", role_profile="coordinator", lane_key="coordinator")
    env["conn"].execute(
        "UPDATE steps SET child_session=? WHERE scope_id=? AND step_id=?",
        ("coord_wp", res["scope_id"], int(st_c)),
    )
    env["conn"].commit()
    st_row = bus.step_get(env["conn"], res["scope_id"], int(st_c))
    compiled = work_packet.compile_work_packet(env["conn"], res["scope_id"], st_row)
    pkt_text = str(compiled)
    assert "/api/invoices" in pkt_text
    assert "initial_plan" in pkt_text.lower()


def test_launch_needs_coordinator_empty_steps_keeps_legacy_plan_shape(env):
    res = json.loads(
        tools.hive_scope(
            {
                "action": "launch",
                "goal": "Empty steps coordinator launch",
                "needs_coordinator": True,
                "coordinator_opt_in": True,
                "wait": False,
                "project_root": str(env["proj"]),
            },
            session_id="owner_b",
        )
    )
    assert res["ok"] is True, res
    plan = res["plan"]
    assert plan["planned"] is False
    assert plan["auto_placeholders"] is False
    assert plan["deferred_to_coordinator"] is True
    assert not plan.get("initial_plan_steps")


# ── Bug #5A: Close-gate verifier coverage + content-hash fallback ────────────


def test_verdict_content_sha256_fallback_satisfies_non_git_close_gate(env):
    conn = _open_scope_with_coord(env, "sw-b5a-nongit")
    _join(conn, "sw-b5a-nongit", "w1", "coder", role_name="writer-1")
    _join(conn, "sw-b5a-nongit", "j1", "verifier", role_name="qa-1")

    doc = env["proj"] / "deliverable.md"
    doc.write_text("# Final Report\n\nVerified content.\n", encoding="utf-8")
    digest = t_submit._compute_content_sha256_digest(str(env["proj"]), files=["deliverable.md"])
    assert digest

    w_step = bus.step_create(conn, "sw-b5a-nongit", "writer-1", role_profile="coder", lane_key="writer-1")
    j_step = bus.step_create(conn, "sw-b5a-nongit", "qa-1", role_profile="verifier", lane_key="qa-1")
    conn.execute("UPDATE steps SET child_session=?, status='done' WHERE scope_id=? AND step_id=?", ("w1", "sw-b5a-nongit", w_step))
    conn.execute("UPDATE steps SET child_session=?, status='active' WHERE scope_id=? AND step_id=?", ("j1", "sw-b5a-nongit", j_step))
    conn.commit()
    bus.artifact_add(
        conn,
        "sw-b5a-nongit",
        "w1",
        "submit",
        type_value="delta",
        body="wrote deliverable.md",
        meta={"status": "done", "files_changed": ["deliverable.md"], "content_sha256": digest},
        step_id=w_step,
        attempt=1,
        git_tree_sha="",
    )
    conn.commit()

    # Judge records a standalone verdict on its OWN step with matching content_sha256 (non-git folder).
    vr = bus.verdict_record(
        conn,
        "sw-b5a-nongit",
        j_step,
        1,
        "j1",
        "PASS",
        "Checked deliverable.md",
        ["deliverable.md"],
        standalone=True,
        content_sha256=digest,
    )
    assert vr["ok"] is True
    assert vr["self_verdict"] is True  # Recorded on judge's own step; cross-step credit comes from matching digest!
    art_row = conn.execute("SELECT meta_json FROM artifacts WHERE id=?", (vr["artifact_id"],)).fetchone()
    meta = json.loads(art_row["meta_json"])
    assert meta["content_sha256"] == digest

    # Because judge's standalone verdict is self_verdict=True, it must NOT credit a writer step!
    # Wait: an INDEPENDENT (non-self) verdict on ANOTHER step with matching content_sha256 DOES credit w_step.
    _join(conn, "sw-b5a-nongit", "j2", "verifier", role_name="qa-2")
    j_step2 = bus.step_create(conn, "sw-b5a-nongit", "qa-2", role_profile="verifier", lane_key="qa-2")
    conn.execute("UPDATE steps SET child_session=?, status='active' WHERE scope_id=? AND step_id=?", ("j2", "sw-b5a-nongit", j_step2))
    conn.commit()
    vr_ind = bus.verdict_record(
        conn,
        "sw-b5a-nongit",
        j_step2,
        1,
        "j1",  # j1 judging j_step2 (non-self, independent of w1) with matching content_sha256
        "PASS",
        "Integration check passed",
        ["deliverable.md"],
        content_sha256=digest,
    )
    assert vr_ind["ok"] is True and vr_ind["self_verdict"] is False

    w_row = bus.step_get(conn, "sw-b5a-nongit", w_step)
    qgate = bus.step_qa_gate(conn, "sw-b5a-nongit", w_row)
    assert qgate["verdict_ok"] is True, qgate
    assert qgate["ok"] is True, qgate

    summary = bus.scope_verification_summary(conn, "sw-b5a-nongit")
    assert "writer-1:verdict" in summary["judge_pass_steps"], summary

    # Mismatched/empty digest must NOT verify a writer step.
    w_step2 = bus.step_create(conn, "sw-b5a-nongit", "writer-2", role_profile="coder", lane_key="writer-2")
    conn.execute("UPDATE steps SET child_session=?, status='done' WHERE scope_id=? AND step_id=?", ("w1", "sw-b5a-nongit", w_step2))
    conn.commit()
    bus.artifact_add(
        conn,
        "sw-b5a-nongit",
        "w1",
        "submit",
        type_value="delta",
        body="other deliverable",
        meta={"status": "done", "files_changed": ["other.md"], "content_sha256": hashlib.sha256(b"other").hexdigest()},
        step_id=w_step2,
        attempt=1,
        git_tree_sha="",
    )
    conn.commit()
    qgate2 = bus.step_qa_gate(conn, "sw-b5a-nongit", bus.step_get(conn, "sw-b5a-nongit", w_step2))
    assert qgate2["verdict_ok"] is False, qgate2


def test_submit_multi_writer_judge_expands_all_writer_deps(env):
    conn = _open_scope_with_coord(env, "sw-b5a-multi")
    _join(conn, "sw-b5a-multi", "w1", "coder", role_name="w1")
    _join(conn, "sw-b5a-multi", "w2", "coder", role_name="w2")
    _join(conn, "sw-b5a-multi", "j1", "verifier", role_name="qa")

    s1 = bus.step_create(conn, "sw-b5a-multi", "w1", role_profile="coder", lane_key="w1")
    s2 = bus.step_create(conn, "sw-b5a-multi", "w2", role_profile="coder", lane_key="w2")
    sj = bus.step_create(conn, "sw-b5a-multi", "qa", role_profile="verifier", lane_key="qa", depends_on=[s1, s2])
    conn.execute("UPDATE steps SET child_session=?, status='done' WHERE scope_id=? AND step_id=?", ("w1", "sw-b5a-multi", s1))
    conn.execute("UPDATE steps SET child_session=?, status='done' WHERE scope_id=? AND step_id=?", ("w2", "sw-b5a-multi", s2))
    conn.execute("UPDATE steps SET child_session=?, status='active' WHERE scope_id=? AND step_id=?", ("j1", "sw-b5a-multi", sj))
    conn.commit()
    for s_id, sess, fn in ((s1, "w1", "a.txt"), (s2, "w2", "b.txt")):
        (env["proj"] / fn).write_text(f"content-{fn}", encoding="utf-8")
        bus.artifact_add(conn, "sw-b5a-multi", sess, "submit", type_value="delta", body=fn, step_id=s_id, attempt=1, git_tree_sha="")
    bus.evidence_record(conn, "sw-b5a-multi", sj, 1, "j1", "pytest -q", 0)

    sub_res = json.loads(
        tools.hive_submit(
            {
                "scope_id": "sw-b5a-multi",
                "outcome": "pass",
                "summary": "Both writer deliverables verified.",
                "evidence_refs": ["pytest -q: exit 0"],
            },
            session_id="j1",
        )
    )
    assert sub_res["ok"] is True, sub_res
    for wid in (s1, s2):
        ver_rows = conn.execute(
            "SELECT meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND type='verdict'",
            ("sw-b5a-multi", wid),
        ).fetchall()
        assert ver_rows, f"Expected expanded verdict on writer step {wid}"
        vmeta = json.loads(ver_rows[0]["meta_json"])
        assert vmeta.get("self_verdict") is False
        assert vmeta.get("content_sha256"), f"Expected non-git content_sha256 digest on verdict for step {wid}"


# ── Bug #5B: Eliminate stale post-resolution duplicate escalation wakes ──────


def test_resolved_escalation_filters_unread_directive_and_cancels_retries(env):
    conn = _open_scope_with_coord(env, "sw-b5b-wake")
    _join(conn, "sw-b5b-wake", "w1", "coder", role_name="w1")
    st_w = bus.step_create(conn, "sw-b5b-wake", "w1", role_profile="coder", lane_key="w1")
    conn.execute("UPDATE steps SET child_session=?, status='waiting' WHERE scope_id=? AND step_id=?", ("w1", "sw-b5b-wake", st_w))
    conn.commit()

    esc = bus.escalation_open(conn, "sw-b5b-wake", step_id=st_w, asked_by="w1", question="Need port?")
    ticket = int(esc["message_id"])
    assert bus.is_ticket_resolved(conn, "sw-b5b-wake", ticket=ticket, step_id=st_w) is False

    # Queue a resumption retry tied to this ticket.
    wake_steer.enqueue_resumption_retry(
        conn,
        "sw-b5b-wake",
        "sw-b5b-wake",
        "coord_b",
        f"Stale escalation #{ticket}",
        ctx=env["ctx"],
        audience="stale_non_human_escalation",
        ticket=ticket,
        step_id=st_w,
    )
    assert len(wake_steer.resumption_retry_snapshot()) == 1

    # Unread mentions includes it before resolution.
    unread_before = bus.unread_mentions_for(conn, "sw-b5b-wake", "coord_b")
    assert any(int(m["id"]) == ticket for m in unread_before)
    assert wake_steer._is_priority_directive({"kind": "need_decision", "resolved_ts": None}) is True

    # Resolve via _resolve_escalation_msg_impl (hive_post resolves=...).
    res = json.loads(
        t_msg._resolve_escalation_msg_impl(
            conn,
            bus.scope_get(conn, "sw-b5b-wake"),
            "sw-b5b-wake",
            "coord_b",
            ticket,
            "Use port 4100",
            ctx=env["ctx"],
        )
    )
    assert res["ok"] is True, res
    assert bus.is_ticket_resolved(conn, "sw-b5b-wake", ticket=ticket, step_id=st_w) is True
    assert wake_steer.resumption_retry_snapshot() == []

    # Resolved need_decision is filtered out from unread_mentions_for and is NOT a priority directive.
    unread_after = bus.unread_mentions_for(conn, "sw-b5b-wake", "coord_b")
    assert not any(int(m["id"]) == ticket for m in unread_after)
    assert wake_steer._is_priority_directive({"kind": "need_decision", "resolved_ts": time.time()}) is False

    # Attempting delivery of a stale resolved resumption entry is skipped cleanly.
    att = wake_steer._attempt_resumption_delivery(
        conn,
        {
            "root_id": "sw-b5b-wake",
            "scope_id": "sw-b5b-wake",
            "target": "owner_b",
            "message": f"Stale escalation #{ticket}",
            "audience": "stale_non_human_escalation",
            "ticket": ticket,
            "step_id": st_w,
        },
        ctx=env["ctx"],
    )
    assert att["delivered"] is False
    assert att.get("skipped") == "ticket_resolved"
    assert env["ctx"].injected == []


def test_nudges_preserves_ticket_and_dedup_unless_escalated(env, monkeypatch: pytest.MonkeyPatch):
    conn = _open_scope_with_coord(env, "sw-b5b-nudge")
    calls: list[dict[str, Any]] = []

    class _FakeLD:
        def notify_owner_or_wake(self, c, root_id, scope_id, target, msg, *, ctx=None, audience="", ticket=0, step_id=0, bypass_dedup=False):
            calls.append({"ticket": ticket, "step_id": step_id, "bypass_dedup": bypass_dedup})
            return {"ok": True, "woke": True}

    monkeypatch.setattr(wd_nudges._state, "_loop_driver", lambda: _FakeLD())
    sc = bus.scope_get(conn, "sw-b5b-nudge")
    # Repeat reminder (not escalated): real ticket preserved, bypass_dedup=False.
    res = wd_nudges._send_nudge_action(
        conn, sc, sc,
        target_session="owner_b", target_scope_id="sw-b5b-nudge", tier="primary",
        rule="stale_non_human_escalation", message="Reminder", ctx=env["ctx"],
        step_id=7, ticket=42,
    )
    assert res["ok"] is True
    assert calls[-1]["ticket"] == 42
    assert calls[-1]["bypass_dedup"] is False

    # Tier escalation: bypass_dedup=True.
    res2 = wd_nudges._send_nudge_action(
        conn, sc, sc,
        target_session="owner_b", target_scope_id="sw-b5b-nudge", tier="primary",
        rule="stale_non_human_escalation", message="Escalated", ctx=env["ctx"],
        step_id=7, ticket=42, bypass_dedup=True,
    )
    assert res2["ok"] is True
    assert calls[-1]["ticket"] == 42
    assert calls[-1]["bypass_dedup"] is True


# ── Bug #7A: Unified hive_post grant_paths error payload ─────────────────────


def test_grant_paths_returns_all_violated_preconditions_in_one_payload(env):
    conn = _open_scope_with_coord(env, "sw-b7a-grant")
    _join(conn, "sw-b7a-grant", "w1", "coder", role_name="w1")
    _join(conn, "sw-b7a-grant", "w2", "coder", role_name="w2")

    # Non-authority sender + kind='info' + decision=True + no single addressee => ALL reported together.
    res = json.loads(
        tools.hive_post(
            {
                "scope_id": "sw-b7a-grant",
                "message": "Grant paths please",
                "kind": "info",
                "decision": True,
                "grant_paths": ["src/app.py"],
            },
            session_id="w1",
        )
    )
    assert res["ok"] is False
    assert res.get("error_code") == "grant_paths_invalid"
    errs = res.get("errors") or []
    assert len(errs) >= 4, errs
    joined = " | ".join(errs).lower()
    assert "decision" in joined
    assert "owner or coordinator" in joined
    assert "kind='steer'" in joined
    assert "single live teammate" in joined
    assert isinstance(res.get("required"), dict)
    assert res["required"]["kind"] == "steer"
    assert res["required"]["single_live_teammate"] is True

    # Roster-level multi-error validation: read-only role + wildcard/outside-root path.
    _join(conn, "sw-b7a-grant", "v1", "verifier", role_name="v1")
    gres = bus.grant_member_paths(conn, "sw-b7a-grant", "v1", ["../outside.py", "src/*.py"])
    assert gres["ok"] is False
    assert gres.get("error_code") == "grant_paths_invalid"
    gerrs = " | ".join(gres.get("errors") or []).lower()
    assert "read-only" in gerrs
    assert "traversal" in gerrs or ".." in gerrs
    assert "wildcard" in gerrs
    assert isinstance(gres.get("required"), dict)
