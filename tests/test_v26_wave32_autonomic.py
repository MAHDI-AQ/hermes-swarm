"""v26.0 Wave 3.2 — autonomic failure reshaping, closed-loop conflict resolution and
bounded headless Primary arbitration.

Three invariants are pinned here:

* a first attempt that died on ``timeout`` / ``context_length_exceeded`` / ``loop_entropy``
  is **reshaped** into deterministic, file-scoped sub-steps instead of retrying the identical
  prompt — while every non-reshape failure keeps the historical retry/verdict/freeze path;
* a merge conflict at submit or close seeds a single ``@refinery`` with both lane diffs and
  their step goals and chains an independent ``@verifier`` on ``swarm/<scope>/integrate``, so
  a human is only interrupted when refining *and* verification both fail;
* a level-3 question asked while the Primary has no active turn is answered from prior user
  context in one bounded turn, or becomes a level-4 card with a recommended default.
"""

from __future__ import annotations

import json
import time

import pytest
from _kit import load

bus = load("bus")
init = load("__init__")
loop_driver = load("loop_driver")
tools = load("tools")
autonomic = load("_bus.autonomic")


class _Ctx:
    """Minimal PluginContext stand-in: injection capture plus an optional headless Primary turn."""

    def __init__(self, config: dict | None = None) -> None:
        self.config = dict(config or {})
        self.injected: list[tuple[str, str]] = []
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.is_session_streaming = None

    def register_tool(self, *, name, toolset="", schema=None, handler=None, **_kw):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_system_prompt_section(self, name, fn, **kwargs):
        return None

    def register_delegation_provider(self, provider):
        return None

    def on_unload(self, fn):
        return None

    def session_cwd(self) -> str:
        return ""

    def get_config(self, key, default=None):
        return self.config.get(key, default)

    def inject_message(self, content, *, session_key="", **_kw):
        self.injected.append((session_key, content))
        return True


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    conn = bus.connect(db)
    try:
        yield {"tmp": tmp_path, "db": db, "conn": conn}
    finally:
        tools.set_ctx(None)
        init._PLUGIN_CTX = None
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        bus.close_pooled(db)


def _open(conn, scope_id: str, owner: str = "prim_x", anchor=None, tier: str = "B") -> None:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        tier=tier,
        vision_anchor=anchor or {"goal": f"Goal for {scope_id}"},
        scope_id=scope_id,
    )


def _steps(conn, scope_id: str) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM steps WHERE scope_id=? ORDER BY step_id", (scope_id,)).fetchall()]


def _packet(row: dict) -> dict:
    return json.loads(row.get("work_packet_json") or "{}")


def _failed_step(conn, scope_id: str, worker: str, *, paths, objective="Do the work", name="lane-a", attempt=1, max_attempts=2) -> int:
    bus.roster_upsert(conn, scope_id, worker, role_name=worker, role_profile="coder", parent_session="coord_x")
    sid = bus.step_create(
        conn,
        scope_id,
        name=name,
        role_profile="coder",
        lane_key=name,
        max_attempts=max_attempts,
        work_packet={"objective": objective, "allowed_paths": list(paths)},
    )
    bus.step_claim_cas(conn, scope_id, worker, role_name=worker, step_id=sid)
    if attempt != 1:
        bus.step_retry_or_freeze(conn, scope_id, sid, "seed attempt")
        bus.step_claim_cas(conn, scope_id, worker, role_name=worker, step_id=sid)
    assert bus.step_mark_failed_if_active(conn, scope_id, sid, reason="departed:timeout") is True
    return int(sid)


# --------------------------------------------------------------------------- #
# 1. Deterministic reshape planning and classification
# --------------------------------------------------------------------------- #
def test_failure_classification_is_deterministic_and_narrow():
    assert bus.classify_failure_kind("Attempt 1 timed out after 900s") == "timeout"
    assert bus.classify_failure_kind("", "departed:timeout", "", "") == "timeout"
    assert bus.classify_failure_kind("context_length_exceeded: 131072 > 128000") == "context_length_exceeded"
    assert bus.classify_failure_kind("provider: maximum context length is 200k") == "context_length_exceeded"
    assert bus.classify_failure_kind("loop entropy detected on turn 6 (repeating the same patch)") == "loop_entropy"
    # A context ceiling that also reports a stall still reshapes as the window, not the clock.
    assert bus.classify_failure_kind("prompt is too long; turn timed out") == "context_length_exceeded"
    # Non-ceiling failures keep the historical retry path.
    assert bus.classify_failure_kind("verifier said FAIL: missing null check") == ""
    assert bus.classify_failure_kind("") == ""
    assert bus.RESHAPE_FAILURE_KINDS == ("context_length_exceeded", "timeout", "loop_entropy")


def test_plan_reshape_subtasks_is_file_scoped_and_chained():
    step = {
        "step_id": 7,
        "name": "lane-a",
        "kind": "lane",
        "requires_verdict": 1,
        "work_packet_json": json.dumps(
            {"objective": "Wire the settings page", "allowed_paths": ["src/ui.py", "src/api.py", "docs/ui.md"]}
        ),
    }
    parts = bus.plan_reshape_subtasks(step, kind="timeout")
    assert [p["allowed_paths"] for p in parts] == [["src/ui.py"], ["src/api.py"], ["docs/ui.md"]]
    assert [p["depends_on_indices"] for p in parts] == [[], [0], [1]]
    assert all(_packet_from_sub(p)["reshape_of"] == 7 for p in parts)
    assert all("src/" in p["objective"] or "docs/" in p["objective"] for p in parts)
    # Only the tail carries the verdict requirement, so the chain is judged once.
    assert [p.get("requires_verdict", 0) for p in parts] == [0, 0, 1]
    # Globs and bare directories are not a file scope.
    assert bus.plan_reshape_subtasks(
        {"step_id": 1, "name": "x", "work_packet_json": json.dumps({"allowed_paths": ["src/**", "docs/"]})}, kind="timeout"
    ) == []


def _packet_from_sub(sub: dict) -> dict:
    return dict(sub.get("work_packet") or {})


def test_reshape_failure_prefers_file_mentions_in_the_objective():
    parts = bus.plan_reshape_subtasks(
        {"step_id": 3, "name": "p", "work_packet_json": json.dumps({"objective": "Fix tests/test_api.py and api/handlers.py"})},
        kind="loop_entropy",
    )
    assert [p["allowed_paths"] for p in parts] == [["tests/test_api.py"], ["api/handlers.py"]]


# --------------------------------------------------------------------------- #
# 2. Reshape before attempt 2, preserving every other failure path
# --------------------------------------------------------------------------- #
def test_reshape_splits_parent_rewires_dependants_and_releases_claims(env):
    conn = env["conn"]
    sid = "sw-reshape-bus"
    _open(conn, sid)
    parent = _failed_step(conn, sid, "w_a", paths=["src/a.py", "src/b.py"], name="lane-a")
    bus.claim_upsert(conn, sid, "src/a.py", f"step:{parent}", ttl=600)
    downstream = bus.step_create(
        conn, sid, name="after", role_profile="coder", depends_on=[parent], work_packet={"objective": "verify then ship"}
    )

    res = bus.reshape_step_for_failure(conn, sid, parent, reason="Attempt 1 timed out after 900s")
    assert res["reshaped"] is True and res["failure_kind"] == "timeout"
    assert len(res["created_step_ids"]) == 2

    rows = {int(r["step_id"]): r for r in _steps(conn, sid)}
    assert rows[parent]["status"] == "skipped"
    parent_pkt = _packet(rows[parent])
    assert parent_pkt["reshape_into"] == res["created_step_ids"]
    assert parent_pkt["reshape_kind"] == "timeout"
    # Each child owns exactly one file and inherits the parent's upstream deps.
    for cid, want in zip(res["created_step_ids"], (["src/a.py"], ["src/b.py"])):
        pkt = _packet(rows[cid])
        assert pkt["allowed_paths"] == want and pkt["reshape_of"] == parent
        assert pkt["split_from_step"] == parent
        assert rows[cid]["status"] == "pending" and rows[cid]["attempt"] == 1
    # The chain is ordered, not fanned out.
    assert _packet(rows[res["created_step_ids"][1]])["reshape_part"] == 2
    assert json.loads(rows[res["created_step_ids"][1]]["depends_on_json"]) == [res["created_step_ids"][0]]
    # Downstream dependants now wait for the whole chain, not the skipped parent.
    assert json.loads(rows[downstream]["depends_on_json"]) == res["created_step_ids"]
    assert downstream in res["rewired_steps"]
    # The parent's claim lease is released with history.
    assert conn.execute("SELECT 1 FROM claims WHERE scope_id=? AND holder_session=?", (sid, f"step:{parent}")).fetchone() is None
    assert conn.execute(
        "SELECT 1 FROM claim_history WHERE scope_id=? AND holder_session=? LIMIT 1", (sid, f"step:{parent}")
    ).fetchone() is not None


def test_reshape_refuses_roles_attempts_and_nested_children(env):
    conn = env["conn"]
    sid = "sw-reshape-guards"
    _open(conn, sid)
    parent = _failed_step(conn, sid, "w_b", paths=["src/a.py", "src/b.py"])
    # attempt 2 is the freeze rung, never a second reshape.
    bus.step_retry_or_freeze(conn, sid, parent, "retry")
    assert bus.reshape_step_for_failure(conn, sid, parent, reason="timed out")["reason"] == "attempt_advanced"

    fresh = _failed_step(conn, sid, "w_c", paths=["src/c.py", "src/d.py"], name="lane-c")
    reshaped = bus.reshape_step_for_failure(conn, sid, fresh, reason="timed out")
    assert reshaped["reshaped"] is True
    grandchild = int(reshaped["created_step_ids"][0])
    nested = bus.reshape_step_for_failure(conn, sid, grandchild, reason="timed out again")
    assert nested["reshaped"] is False and nested["reason"] == "nested_reshape_refused"

    judge = bus.step_create(conn, sid, name="v1", role_profile="verifier")
    assert bus.reshape_step_for_failure(conn, sid, judge, reason="timed out")["reason"] == "role_not_reshapeable"
    coord = bus.step_create(conn, sid, name="c9", role_profile="coordinator")
    assert bus.reshape_step_for_failure(conn, sid, coord, reason="timed out")["reason"] == "role_not_reshapeable"


def test_on_step_completed_reshapes_instead_of_blind_retry(env):
    conn = env["conn"]
    sid = "sw-reshape-loop"
    _open(conn, sid)
    parent = _failed_step(conn, sid, "w_d", paths=["app/main.py", "app/routes.py"], objective="Add the route")

    res = loop_driver.on_step_completed(None, conn, sid, parent)
    assert res["action"] == "reshaped_step"
    assert res["failure_kind"] == "timeout"
    created = res["created_step_ids"]
    assert len(created) == 2
    rows = {int(r["step_id"]): r for r in _steps(conn, sid)}
    # No blind attempt 2: the parent is retired and no step sits at attempt 2.
    assert rows[parent]["status"] == "skipped"
    assert all(rows[cid]["attempt"] == 1 for cid in created)
    assert not any(int(r["attempt"]) > 1 for r in rows.values())


def test_non_ceiling_failure_keeps_the_historical_retry(env):
    conn = env["conn"]
    sid = "sw-reshape-plain"
    _open(conn, sid)
    bus.roster_upsert(conn, sid, "w_e", role_name="w_e", role_profile="coder", parent_session="coord_x")
    st = bus.step_create(conn, sid, name="lane-e", role_profile="coder", work_packet={"allowed_paths": ["a.py", "b.py"]})
    bus.step_claim_cas(conn, sid, "w_e", role_name="w_e", step_id=st)
    assert bus.step_mark_failed_if_active(conn, sid, st, reason="departed:error") is True

    res = loop_driver.on_step_completed(None, conn, sid, st)
    assert res["action"] == "retried_coder"
    assert res["retry"]["attempt"] == 2
    assert not [r for r in _steps(conn, sid) if _packet(r).get("reshape_of")]


def test_verdict_driven_retry_never_reshapes_a_coder(env):
    conn = env["conn"]
    sid = "sw-reshape-verdict"
    _open(conn, sid)
    bus.roster_upsert(conn, sid, "w_f", role_name="w_f", role_profile="coder", parent_session="coord_x")
    st = bus.step_create(conn, sid, name="lane-f", role_profile="coder", work_packet={"allowed_paths": ["a.py", "b.py"]})
    bus.step_claim_cas(conn, sid, "w_f", role_name="w_f", step_id=st)

    res = loop_driver._retry_or_freeze_coder(
        None, conn, bus.scope_get(conn, sid), int(st),
        "FAIL: pytest timed out after 30s", failure_delta="pytest timed out", allow_reshape=False,
    )
    assert res["action"] == "retried_coder"
    assert not [r for r in _steps(conn, sid) if _packet(r).get("reshape_of")]


def test_attempt_2_timeout_freezes_instead_of_reshaping(env):
    conn = env["conn"]
    sid = "sw-reshape-freeze"
    _open(conn, sid)
    st = _failed_step(conn, sid, "w_g", paths=["a.py", "b.py"], attempt=2, max_attempts=2)

    res = loop_driver.on_step_completed(None, conn, sid, st)
    assert res["action"] == "frozen_escalated"
    assert not [r for r in _steps(conn, sid) if _packet(r).get("reshape_of")]
    row = conn.execute("SELECT status, escalation_json FROM steps WHERE scope_id=? AND step_id=?", (sid, st)).fetchone()
    assert row["status"] == "waiting"
    assert json.loads(row["escalation_json"])["frozen"] is True


# --------------------------------------------------------------------------- #
# 3. Closed-loop conflict resolution: seeded refinery + independent verifier
# --------------------------------------------------------------------------- #
def _conflicted_scope(conn, sid: str) -> tuple[int, int]:
    """Two lanes that both wrote ``shared.py`` and both parked their merge on a conflict."""
    _open(conn, sid)
    ids: list[int] = []
    for idx, lane in ((1, "ui"), (2, "api")):
        worker = f"w{idx}"
        bus.roster_upsert(conn, sid, worker, role_name=worker, role_profile="coder", parent_session="coord_x")
        st = bus.step_create(
            conn, sid, name=f"lane-{lane}", role_profile="coder", lane_key=f"lane-{lane}",
            work_packet={"objective": f"Rework {lane} half of shared.py", "allowed_paths": ["pkg/shared.py"]},
        )
        bus.step_claim_cas(conn, sid, worker, role_name=worker, step_id=st)
        bus.step_submit(conn, sid, st, worker, "done", summary=f"{lane} done",
                        files_changed=["pkg/shared.py"], git_tree_sha=f"t{idx}")
        bus.merge_queue_enqueue(conn, sid, st, f"lane-{lane}", f"swarm/{sid}/lane-{lane}", f"base{idx}")
        rows = bus.merge_queue_list(conn, sid)
        bus.merge_queue_update(conn, int(rows[-1]["id"]), state="conflict", conflict_files=["pkg/shared.py"])
        ids.append(int(st))
    return ids[0], ids[1]


def test_ensure_conflict_refinery_seeds_both_diffs_and_chains_a_verifier(env):
    conn = env["conn"]
    sid = "sw-conflict-chain"
    a, b = _conflicted_scope(conn, sid)

    res = bus.ensure_conflict_refinery(conn, sid, strict=True, actor_session="prim_x")
    assert res["created"] is True
    assert res["conflict_files"] == ["pkg/shared.py"]
    assert res["integrate_branch"] == f"swarm/{sid}/integrate"
    assert res["lane_diff_count"] == 2  # both lane diffs are seeded, not just the loser

    rows = {int(r["step_id"]): r for r in _steps(conn, sid)}
    ref = rows[res["refinery_step_id"]]
    ver = rows[res["verifier_step_id"]]
    assert ref["role_profile"] == "refinery" and ref["status"] == "pending"
    assert int(ref["requires_verdict"]) == 1  # strict: close stays gated on the verdict
    ref_pkt = _packet(ref)
    seeds = ref_pkt["lane_diffs"]
    assert [s["step_id"] for s in seeds] == [a, b]
    assert all(s["goal"] for s in seeds) and all(s["diff_excerpt"] for s in seeds)
    assert ref_pkt["lane_key"] == "refinery-conflict"
    assert "Rework ui half" in ref_pkt["objective"] and "Rework api half" in ref_pkt["objective"]

    # The verifier is independent, chained *after* the refinery, and reads the integrate branch.
    assert ver["role_profile"] == "verifier" and ver["status"] == "pending"
    assert json.loads(ver["depends_on_json"]) == [int(ref["step_id"])]
    ver_pkt = _packet(ver)
    assert ver_pkt["verify_of_step"] == int(ref["step_id"])
    assert ver_pkt["target_step_id"] == int(ref["step_id"])
    assert ver_pkt["verify_integrate_branch"] == f"swarm/{sid}/integrate"
    assert ver_pkt["resolves_conflict"] is True and ver_pkt["auto_spawn_on_ready"] is True
    assert int(ver["requires_verdict"]) == 0  # a judge is never asked to judge itself

    # Idempotent: one conflict chain per scope, never a second refinery.
    again = bus.ensure_conflict_refinery(conn, sid, strict=True)
    assert again["created"] is False and again["already"] is True
    assert again["refinery_step_id"] == res["refinery_step_id"]
    assert again["verifier_step_id"] == res["verifier_step_id"]
    assert len([r for r in rows.values() if r["role_profile"] == "refinery"]) == 1


def test_conflict_chain_respects_qa_gate_mode(env):
    conn = env["conn"]
    sid = "sw-conflict-advisory"
    _conflicted_scope(conn, sid)
    res = bus.ensure_conflict_refinery(conn, sid, strict=False)
    assert res["created"] is True and res["requires_verdict"] is False
    ref = conn.execute("SELECT requires_verdict FROM steps WHERE step_id=?", (res["refinery_step_id"],)).fetchone()
    assert int(ref["requires_verdict"]) == 0


def test_conflict_chain_defers_to_a_live_lane(env):
    conn = env["conn"]
    sid = "sw-conflict-active"
    _conflicted_scope(conn, sid)
    bus.roster_upsert(conn, sid, "w_live", role_name="w_live", role_profile="coder", parent_session="coord_x")
    live = bus.step_create(conn, sid, name="live", role_profile="coder")
    bus.step_claim_cas(conn, sid, "w_live", role_name="w_live", step_id=live)

    res = bus.ensure_conflict_refinery(conn, sid, strict=True)
    assert res["created"] is False and res.get("deferred") is True
    assert not [r for r in _steps(conn, sid) if r["role_profile"] == "refinery"]


def test_on_step_completed_spawns_the_conflict_refinery(env):
    conn = env["conn"]
    sid = "sw-conflict-loop"
    a, _b = _conflicted_scope(conn, sid)

    res = loop_driver.on_step_completed(None, conn, sid, a)
    assert res["action"] == "spawned_conflict_refinery"
    assert res["refinery_step_id"] > 0 and res["verifier_step_id"] > 0
    assert res["conflict_files"] == ["pkg/shared.py"]


def test_verified_conflict_lands_the_queue_and_failed_verification_parks_it(env):
    conn = env["conn"]
    sid = "sw-conflict-settle"
    a, _b = _conflicted_scope(conn, sid)
    chain = bus.ensure_conflict_refinery(conn, sid, strict=True)
    ref_id = int(chain["refinery_step_id"])

    # Before the verdict the lanes stay parked: nothing is silently declared landed.
    pending = bus.reconcile_conflict_chain(conn, sid, strict=True)
    assert pending["created"] is False and pending["reason"] == "conflict_chain_exists"
    assert [r["state"] for r in bus.merge_queue_list(conn, sid)] == ["conflict", "conflict"]

    bus.verdict_record(conn, sid, ref_id, 1, "judge_1", "PASS", "integrate branch resolves both halves")
    settled = bus.reconcile_conflict_chain(conn, sid, strict=True)
    assert settled["reason"] == "conflict_settled" and settled["settled"] == 2
    rows = bus.merge_queue_list(conn, sid)
    assert [r["state"] for r in rows] == ["merged", "merged"]
    assert all("refinery" in str(r["resolution_summary"]) for r in rows)


def test_only_the_seeded_rows_settle_when_a_new_lane_conflicts_later(env):
    conn = env["conn"]
    sid = "sw-conflict-late"
    _conflicted_scope(conn, sid)
    chain = bus.ensure_conflict_refinery(conn, sid, strict=True)
    # A third lane parks on a conflict *after* the chain was seeded; it is not covered by it.
    late = bus.step_create(conn, sid, name="lane-docs", role_profile="coder", lane_key="lane-docs")
    bus.merge_queue_enqueue(conn, sid, late, "lane-docs", f"swarm/{sid}/lane-docs", "base3", state="conflict",
                            conflict_files=["pkg/shared.py"])

    bus.verdict_record(conn, sid, int(chain["refinery_step_id"]), 1, "judge_3", "PASS", "first two lanes coherent")
    settled = bus.reconcile_conflict_chain(conn, sid, strict=True)
    assert settled["settled"] == 2
    states = {int(r["step_id"]): r["state"] for r in bus.merge_queue_list(conn, sid)}
    assert states[int(late)] == "conflict"  # never claimed as landed by an unrelated verdict
    assert sorted(v for k, v in states.items() if k != int(late)) == ["merged", "merged"]


def test_failed_verification_is_the_human_interrupt_point(env):
    conn = env["conn"]
    sid = "sw-conflict-fail"
    _conflicted_scope(conn, sid)
    chain = bus.ensure_conflict_refinery(conn, sid, strict=True)
    bus.verdict_record(conn, sid, int(chain["refinery_step_id"]), 1, "judge_2", "FAIL", "both halves still diverge")

    res = bus.reconcile_conflict_chain(conn, sid, strict=True)
    assert res["created"] is False and res["failed"] is True
    assert res["reason"] == "verification_failed"
    # The queue is untouched so the lanes are still recoverable, never "landed" on a FAIL.
    assert [r["state"] for r in bus.merge_queue_list(conn, sid)] == ["conflict", "conflict"]


# --------------------------------------------------------------------------- #
# 4. Bounded headless Primary arbitration
# --------------------------------------------------------------------------- #
def _ask_primary(conn, sid: str, *, question: str, tried: str = "", step_id: int = 0):
    bus.roster_upsert(conn, sid, "coord_q", role_name="coordinator", role_profile="coordinator", parent_session="prim_arb")
    coord_step = step_id or bus.step_create(conn, sid, name="coordinate", role_profile="coordinator")
    if step_id:
        conn.execute(
            "UPDATE steps SET child_session=? WHERE scope_id=? AND step_id=?", ("coord_q", sid, int(step_id))
        )
    else:
        conn.execute(
            "UPDATE steps SET child_session=?, status='active' WHERE scope_id=? AND step_id=?",
            ("coord_q", sid, int(coord_step)),
        )
    conn.commit()
    esc = bus.escalation_open(
        conn, sid, step_id=int(coord_step), asked_by="coord_q", question=question, tried=tried, audience="primary",
    )
    assert esc["level"] == 3 and esc["audience"] == "primary"
    return int(coord_step), esc


def test_level3_question_is_answered_from_prior_user_context(env):
    conn = env["conn"]
    sid = "sw-arb-context"
    _open(conn, sid, owner="prim_arb", anchor={"goal": "Build the page", "decisions": {"theme": "dark"}})
    step_id, esc = _ask_primary(conn, sid, question="Should the page use the dark theme?")

    res = bus.arbitrate_level3_question(conn, sid)
    assert res["arbitrated"] is True and res["answered"] is True
    assert res["answer"] == "dark"
    assert res["source"].startswith("prior_context")
    assert res["wake_session"] == "coord_q"
    assert res["level"] == 3

    row = conn.execute("SELECT status, escalation_json FROM steps WHERE scope_id=? AND step_id=?", (sid, step_id)).fetchone()
    saved = json.loads(row["escalation_json"])
    assert saved["state"] == "resolved" and saved["answer"] == "dark"
    assert saved["arbitration"]["mode"] == "headless_primary"
    # The coordinator is unblocked, not left parked.
    assert row["status"] == "active"
    msg = conn.execute("SELECT resolved_ts FROM messages WHERE scope_id=? AND id=?", (sid, int(esc["message_id"]))).fetchone()
    assert msg["resolved_ts"] is not None


def test_level3_question_uses_one_bounded_primary_turn(env):
    conn = env["conn"]
    sid = "sw-arb-turn"
    _open(conn, sid, owner="prim_arb", anchor={"goal": "Ship the settings page"})
    _ask_primary(conn, sid, question="Which folder should the settings assets live in?")
    calls: list[dict] = []

    def _turn(payload: dict) -> dict:
        calls.append(payload)
        return {"answer": "src/settings/", "confident": True, "source": "conversation_history"}

    res = bus.arbitrate_level3_question(conn, sid, primary_turn=_turn, timeout_s=2.0)
    assert res["answered"] is True and res["answer"] == "src/settings/"
    assert res["source"] == "conversation_history"
    assert len(calls) == 1  # exactly one bounded turn
    assert calls[0]["read_only"] is True and calls[0]["max_turns"] == 1
    assert calls[0]["vision_anchor"]["goal"] == "Ship the settings page"


def test_arbitration_never_races_an_active_primary_turn(env):
    conn = env["conn"]
    sid = "sw-arb-busy"
    _open(conn, sid, owner="prim_arb")
    step_id, _esc = _ask_primary(conn, sid, question="Ship it?")
    calls: list[dict] = []

    res = bus.arbitrate_level3_question(conn, sid, primary_turn=lambda p: calls.append(p) or {"answer": "yes"}, primary_busy=True)
    assert res["arbitrated"] is False and res["reason"] == "primary_turn_active"
    assert calls == []
    row = conn.execute("SELECT escalation_json FROM steps WHERE scope_id=? AND step_id=?", (sid, step_id)).fetchone()
    assert json.loads(row["escalation_json"])["state"] == "open"


def test_ambiguous_question_mints_a_level4_card_with_a_recommended_default(env):
    conn = env["conn"]
    sid = "sw-arb-card"
    _open(conn, sid, owner="prim_arb", anchor={"goal": "Ship the page"})
    step_id, _esc = _ask_primary(conn, sid, question="Ship it?", tried="asked the Primary twice")

    res = bus.arbitrate_level3_question(conn, sid)
    assert res["arbitrated"] is True and res["answered"] is False and res["escalated"] is True
    assert res["level"] == 4
    card = res["card"]
    assert card["kind"] == "decision_card" and card["step_id"] == step_id
    assert card["recommended_default"] == "proceed"
    assert [o["id"] for o in card["options"]] == ["proceed", "hold", "abort"]
    assert card["options"][0]["recommended"] is True

    row = conn.execute("SELECT status, escalation_json FROM steps WHERE scope_id=? AND step_id=?", (sid, step_id)).fetchone()
    saved = json.loads(row["escalation_json"])
    assert int(saved["level"]) == 4 and saved["audience"] == "human"
    assert saved["card"]["recommended_default"] == "proceed"
    assert saved["arbitration"]["mode"] == "decision_card"
    # The ask reaches the person as a structured card, not an open-ended question.
    msg = conn.execute("SELECT body, audience FROM messages WHERE scope_id=? AND id=?", (sid, int(res["message_id"]))).fetchone()
    assert msg["audience"] == "human"
    assert "Recommended default: proceed" in msg["body"]
    assert '"recommended_default": "proceed"' in msg["body"]


def test_a_hung_primary_turn_is_bounded_and_falls_back_to_a_card(env):
    conn = env["conn"]
    sid = "sw-arb-timeout"
    _open(conn, sid, owner="prim_arb")
    _ask_primary(conn, sid, question="Which of these two layouts?")

    def _slow(_payload: dict) -> dict:
        time.sleep(2.0)
        return {"answer": "never", "confident": True}

    started = time.monotonic()
    res = bus.arbitrate_level3_question(conn, sid, primary_turn=_slow, timeout_s=0.05)
    elapsed = time.monotonic() - started
    assert elapsed < 1.5  # the wait budget, not the turn, decides
    assert res["answered"] is False and res["level"] == 4
    assert res["card"]["kind"] == "decision_card"
    saved = json.loads(
        conn.execute("SELECT escalation_json FROM steps WHERE scope_id=?", (sid,)).fetchone()["escalation_json"]
    )
    assert saved["arbitration"]["source"] == "arbitration_timeout"


def test_question_alternatives_become_the_card_options(env):
    conn = env["conn"]
    sid = "sw-arb-options"
    _open(conn, sid, owner="prim_arb")
    _ask_primary(conn, sid, question="Use a modal or a separate page?")
    res = bus.arbitrate_level3_question(conn, sid)
    assert [o["label"] for o in res["card"]["options"]] == ["Use a modal", "a separate page"]
    assert res["card"]["recommended_default"] == "opt1"


def test_arbitration_is_one_shot_per_question(env):
    conn = env["conn"]
    sid = "sw-arb-once"
    _open(conn, sid, owner="prim_arb", anchor={"goal": "x", "decisions": {"theme": "dark"}})
    _ask_primary(conn, sid, question="Dark theme?")
    assert bus.arbitrate_level3_question(conn, sid)["answered"] is True
    again = bus.arbitrate_level3_question(conn, sid)
    assert again["arbitrated"] is False and again["reason"] == "no_level3_question"


def test_non_level3_questions_are_left_to_their_holder(env):
    conn = env["conn"]
    sid = "sw-arb-internal"
    _open(conn, sid, owner="prim_arb")
    bus.roster_upsert(conn, sid, "coord_r", role_name="coordinator", role_profile="coordinator", parent_session="prim_arb")
    st = bus.step_create(conn, sid, name="sub", role_profile="coder", work_packet={"objective": "x"})
    bus.roster_upsert(conn, sid, "w_q", role_name="w_q", role_profile="coder", parent_session="coord_r")
    bus.step_claim_cas(conn, sid, "w_q", role_name="w_q", step_id=st)
    esc = bus.escalation_open(conn, sid, step_id=st, asked_by="w_q", question="Which file first?", audience="coordinator")
    assert esc["level"] <= 2

    res = bus.arbitrate_open_level3_questions(conn, sid)
    assert res["arbitrated"] is False
    assert res["results"] == []


def test_worker_asks_that_reach_the_primary_are_not_arbitrated(env):
    conn = env["conn"]
    sid = "sw-arb-worker"
    _open(conn, sid, owner="prim_arb")
    bus.roster_upsert(conn, sid, "w_solo", role_name="w_solo", role_profile="coder", parent_session="prim_arb")
    st = bus.step_create(conn, sid, name="solo", role_profile="coder", work_packet={"objective": "x"})
    bus.step_claim_cas(conn, sid, "w_solo", role_name="w_solo", step_id=st)
    esc = bus.escalation_open(conn, sid, step_id=st, asked_by="w_solo", question="Which API version?", audience="primary")
    assert esc["level"] == 3

    # No coordinator asked, so this stays a real Primary decision — never a headless guess.
    assert bus.open_level3_questions(conn, sid) == []
    assert bus.arbitrate_open_level3_questions(conn, sid)["arbitrated"] is False
    row = conn.execute("SELECT escalation_json FROM steps WHERE scope_id=? AND step_id=?", (sid, st)).fetchone()
    assert json.loads(row["escalation_json"])["state"] == "open"


def test_frozen_escalations_keep_their_freeze_semantics(env):
    conn = env["conn"]
    sid = "sw-arb-frozen"
    _open(conn, sid, owner="prim_arb")
    st = _failed_step(conn, sid, "w_fz", paths=["a.py"], name="lane-fz", attempt=2, max_attempts=2)

    res = loop_driver.on_step_completed(None, conn, sid, st)
    assert res["action"] == "frozen_escalated"
    saved = json.loads(
        conn.execute("SELECT escalation_json FROM steps WHERE scope_id=? AND step_id=?", (sid, st)).fetchone()[
            "escalation_json"
        ]
    )
    assert saved["state"] == "open" and saved["frozen"] is True
    assert "arbitration" not in saved  # a stall ticket is never answered headlessly
    assert bus.open_level3_questions(conn, sid) == []
    assert bus.arbitrate_open_level3_questions(conn, sid)["arbitrated"] is False


def test_primary_self_questions_are_left_to_the_primary(env):
    conn = env["conn"]
    sid = "sw-arb-self"
    _open(conn, sid, owner="prim_arb")
    st = bus.step_create(conn, sid, name="primary-own", role_profile="coordinator")
    bus.roster_upsert(conn, sid, "prim_arb", role_name="primary", role_profile="coordinator", parent_session="prim_arb")
    conn.execute(
        "UPDATE steps SET child_session=?, status='active' WHERE scope_id=? AND step_id=?", ("prim_arb", sid, int(st))
    )
    conn.commit()
    bus.escalation_open(
        conn, sid, step_id=int(st), asked_by="prim_arb", question="Should I split this into two turns?", audience="primary",
    )

    res = bus.arbitrate_open_level3_questions(conn, sid)
    assert res["arbitrated"] is False
    assert res["results"][0]["reason"] == "primary_self_question"
    row = conn.execute("SELECT escalation_json FROM steps WHERE scope_id=? AND step_id=?", (sid, st)).fetchone()
    assert json.loads(row["escalation_json"])["state"] == "open"  # still open for the Primary itself


def test_outer_loop_drives_arbitration_and_wakes_the_coordinator(env, monkeypatch):
    conn = env["conn"]
    sid = "sw-arb-loop"
    _open(conn, sid, owner="prim_arb", anchor={"goal": "Publish the docs", "decisions": {"format": "markdown"}})
    step_id, _esc = _ask_primary(conn, sid, question="Which format should the docs use?")
    wakes: list[dict] = []

    def _fake_wake(root_swarm_id, scope_id, target_session, wakeup_text, **kwargs):
        wakes.append({"target": target_session, "text": wakeup_text, **kwargs})
        return {"ok": True, "woke": True, "mode": "test"}

    monkeypatch.setattr(load("_runner.wake_steer"), "wake_teammate", _fake_wake)
    ctx = _Ctx()

    res = loop_driver.on_step_completed(ctx, conn, sid, step_id)
    assert res["ok"] is True
    row = conn.execute("SELECT status, escalation_json FROM steps WHERE scope_id=? AND step_id=?", (sid, step_id)).fetchone()
    saved = json.loads(row["escalation_json"])
    assert saved["state"] == "resolved" and saved["answer"] == "markdown"
    assert row["status"] == "active"
    assert any("[Arbitration]" in w["text"] and "markdown" in w["text"] for w in wakes)
    assert [w["target"] for w in wakes] == ["coord_q"]


def test_outer_loop_skips_arbitration_while_the_primary_is_streaming(env):
    conn = env["conn"]
    sid = "sw-arb-loop-busy"
    _open(conn, sid, owner="prim_arb")
    step_id, _esc = _ask_primary(conn, sid, question="Ship it?")

    ctx = _Ctx()
    ctx.is_session_streaming = lambda session: True
    turns: list[dict] = []
    loop_driver.on_step_completed(ctx, conn, sid, step_id)
    row = conn.execute("SELECT escalation_json FROM steps WHERE scope_id=? AND step_id=?", (sid, step_id)).fetchone()
    assert json.loads(row["escalation_json"])["state"] == "open"
    assert turns == []
