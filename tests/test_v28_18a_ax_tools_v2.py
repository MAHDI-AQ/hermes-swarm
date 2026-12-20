"""Wave 28.18A — AX v2 seat packets, Active Seat Capsule & tools v2 core.

Hermetic tests: throwaway ``HERMES_HOME`` / SQLite bus, zero LLM/network calls.

| behaviour | test |
|---|---|
| six dedicated seat composers exist and classify every seat | ``test_six_seat_composers_and_seat_classification`` |
| zero git/pytest/worktree jargon in non-code/folderless worker packets | ``test_non_code_folderless_worker_packet_has_zero_code_jargon`` |
| helper micro-packet stays under 600 tokens | ``test_helper_packet_is_micro_under_600_tokens`` |
| judge packet: candidate cwd, base..candidate diff, tamper alert, rubric/oracle, blinding | ``test_judge_composer_diff_tamper_rubric_and_blinding`` |
| compaction-proof Active Seat Capsule <= 250 tokens ($SWARM_LEASE_DIR + COMPASS.md) | ``test_active_seat_capsule_restores_lease_and_compass`` |
| compound 1-turn hive_submit (artifacts+facts+checklist+handoff+fold-up) | ``test_compound_hive_submit_one_turn`` |
| hive_task(action='request_helper') creates a stateless helper | ``test_request_helper_spawns_stateless_helper`` |
| Loose-In v2 coercion + 100% fix_example JSON errors | ``test_loose_in_v2_coercion_and_fix_example`` |
| 9 tools preserved + seat micro-schemas < 800 tokens | ``test_schemas_keep_nine_tools_and_micro_schemas`` |
"""

from __future__ import annotations

import contextlib
import json
import re
from pathlib import Path

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
init = load("__init__")
rs = load("runtime_state")
loop_driver = load("loop_driver")
brain = load("_brain.__init__")
lease_desk = load("_brain.lease_desk")
packets = load("_runner.packets.__init__")
schemas = load("schemas")

JARGON_RE = re.compile(
    r"\b(git|pytest|worktree|worktrees|commit|commits|branch|branches|diff|diffs|"
    r"repo|repos|repository|repositories|merge|rebase|stash|pull\s+request)\b",
    re.IGNORECASE,
)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "plugin-data"))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    conn = bus.connect(db)
    yield {"db": db, "conn": conn, "tmp": tmp_path}
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    bus.close_pooled(db)


def _seed_scope(env, scope_id: str, *, owner: str = "primary", domain_profile: str = "", project: Path | None = None):
    conn = env["conn"]
    loop_spec: dict = {"opt_in": True}
    if domain_profile:
        loop_spec["domain_profile"] = domain_profile
    if project is not None:
        loop_spec["project_root"] = str(project)
        loop_spec["cwd"] = str(project)
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        tier="B",
        vision_anchor={"goal": "Ship the deliverable", "constraints": "stay in scope"},
        scope_id=scope_id,
        loop_spec=loop_spec,
    )
    return scope_id


def _setup_worker(env, *, scope_id: str, session_id: str, role: str = "coder", checklist=None, domain_profile: str = ""):
    conn = env["conn"]
    tmp = env["tmp"]
    project = tmp / f"proj-{scope_id}"
    project.mkdir(parents=True, exist_ok=True)
    bdir = str(project / ".swarm" / "brain")
    _seed_scope(env, scope_id, domain_profile=domain_profile, project=project)
    bus.roster_upsert(
        conn,
        scope_id,
        session_id,
        role_name=session_id,
        role_profile=role,
        parent_session="primary",
    )
    step_id = bus.step_create(
        conn,
        scope_id,
        name=f"{session_id}-lane",
        role_profile=role,
        lane_key=f"{session_id}-lane",
        work_packet={"objective": "Rotate refresh tokens safely", "project_root": str(project)},
    )
    bus.step_claim_cas(conn, scope_id, session_id, role_name=session_id, lane_key=f"{session_id}-lane")
    lease = None
    lease_dir = ""
    if role == "coder":
        lease = brain.create_lease(
            None,
            scope_id,
            step_id,
            role,
            ws_slug="auth",
            objective="Rotate refresh tokens safely",
            allowed_paths=["src/auth/**"],
            reporting_line="@coordinator (auth)",
            checklist=checklist if checklist is not None else [{"item": "Implement rotation", "done": False, "proof": ""}],
        )
        assert lease["ok"], lease
        lease_dir = lease["lease_dir"]
        step_row = bus.step_get(conn, scope_id, step_id) or {}
        pkt = json.loads(step_row.get("work_packet_json") or "{}")
        pkt.update({"brain_lease_dir": lease_dir, "brain_project_dir": bdir, "brain_seat_tier": "worker"})
        conn.execute(
            "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
            (json.dumps(pkt), scope_id, step_id),
        )
        conn.commit()
    return {"scope_id": scope_id, "step_id": step_id, "project": project, "lease_dir": lease_dir, "lease": lease}


# ── 1. six seat composers ────────────────────────────────────────────────────
def test_six_seat_composers_and_seat_classification():
    assert set(packets.SEATS) == {"primary", "coordinator", "lead", "worker", "helper", "judge"}
    assert set(packets.SEAT_COMPOSERS) == set(packets.SEATS)
    for seat in packets.SEATS:
        mod = packets.get_composer(seat)
        assert getattr(mod, "SEAT", "") == seat
        assert mod.header({"lane_key": "x", "role": seat})
        assert mod.guidance({"lane_key": "x", "role": seat})
        text = mod.compose({"lane_key": "x", "role": seat, "objective": "Do one small thing"})
        assert "x" in text and "Do one small thing" in text

    assert packets.seat_kind_for("coordinator", "coord") == "coordinator"
    assert packets.seat_kind_for("lead", "lead") == "lead"
    assert packets.seat_kind_for("coder", "api") == "worker"
    assert packets.seat_kind_for("verifier", "ver") == "judge"
    assert packets.seat_kind_for("briefer", "scout") == "helper"
    assert packets.seat_kind_for("toolsmith", "tools") == "helper"
    assert packets.seat_kind_for("primary", "primary", is_owner=True) == "primary"


# ── 2. zero code jargon in non-code / folderless worker packets ──────────────
def test_non_code_folderless_worker_packet_has_zero_code_jargon(env):
    conn = env["conn"]
    sid = _seed_scope(env, "sc2818-noncode", domain_profile="writing")
    step_id = bus.step_create(
        conn,
        sid,
        name="draft",
        role_profile="documenter",
        lane_key="draft",
        work_packet={
            "objective": "Draft the launch announcement",
            "acceptance": "The draft names every feature and reads in the customer's voice",
            "acceptance_cmd": "pytest tests/test_draft.py -q",
            "workstream": "launch",
        },
    )
    pkt = loop_driver.compile_work_packet(conn, sid, step_id)
    # Scratch/cache path segments may legitimately contain the test runner's own name.
    scan = "\n".join(ln for ln in pkt.splitlines() if not ln.startswith("Scratch directory:"))
    hits = JARGON_RE.findall(scan)
    assert not hits, f"code jargon leaked into non-code packet: {sorted(set(hits))}\n{pkt}"
    assert "hive_submit" in pkt
    assert "Draft the launch announcement" in pkt

    # A folderless scope with no domain profile is also jargon-free.
    sid2 = _seed_scope(env, "sc2818-folderless")
    step2 = bus.step_create(
        conn,
        sid2,
        name="notes",
        role_profile="researcher",
        lane_key="notes",
        work_packet={"objective": "Collect interview notes"},
    )
    pkt2 = loop_driver.compile_work_packet(conn, sid2, step2)
    scan2 = "\n".join(ln for ln in pkt2.splitlines() if not ln.startswith("Scratch directory:"))
    hits2 = JARGON_RE.findall(scan2)
    assert not hits2, f"code jargon leaked into folderless packet: {sorted(set(hits2))}\n{pkt2}"


# ── 3. helper micro-packet < 600 tokens ─────────────────────────────────────
def test_helper_packet_is_micro_under_600_tokens(env):
    conn = env["conn"]
    sid = _seed_scope(env, "sc2818-helper")
    step_id = bus.step_create(
        conn,
        sid,
        name="scout",
        role_profile="briefer",
        lane_key="scout",
        work_packet={
            "objective": "Summarize the board state in five bullets",
            "workstream": "triage",
            "allowed_paths": ["notes/**"],
        },
    )
    pkt = loop_driver.compile_work_packet(conn, sid, step_id)
    toks = max((len(pkt) + 3) // 4, len(pkt.split()))
    assert toks < 600, f"helper packet is {toks} tokens"
    assert "hive_submit" in pkt

    direct = packets.get_composer("helper").compose(
        {"lane_key": "tools", "role": "toolsmith", "objective": "Write a small log parser", "can_write": True}
    )
    assert max((len(direct) + 3) // 4, len(direct.split())) < 600
    assert "stateless helper" in direct


# ── 4. judge composer: diff, tamper, rubric/oracle, blinding ─────────────────
def test_judge_composer_diff_tamper_rubric_and_blinding():
    diff = (
        "diff --git a/tests/test_auth.py b/tests/test_auth.py\n"
        "--- a/tests/test_auth.py\n"
        "+++ b/tests/test_auth.py\n"
        "@@ -1,4 +1,2 @@\n"
        "-def test_rotation():\n"
        "-    assert rotate() != old\n"
        "+def test_rotation():\n"
        "+    assert True\n"
    )
    obj = "Verify token rotation.\nMaker summary: trust me, it works because I tested it."
    pkt = packets.get_composer("judge").compose(
        {
            "lane_key": "ver",
            "role": "verifier",
            "objective": obj,
            "is_blinded": True,
            "can_write": False,
            "cwd": "/tmp/candidate-tree",
            "base_sha": "aaaa111",
            "candidate_sha": "bbbb222",
            "diff": diff,
            "test_tamper": ["tests/test_auth.py: assertion(s) deleted"],
            "rubric": ["Rotation preserves the refresh token", "Tests cover token reuse"],
            "oracle": ["pytest tests/test_auth.py -q"],
            "target_hint": "api",
        }
    )
    assert "/tmp/candidate-tree" in pkt
    assert "aaaa111" in pkt and "bbbb222" in pkt
    assert "base..candidate" in pkt
    assert "TEST-TAMPER ALERT" in pkt
    assert "tests/test_auth.py" in pkt
    assert "1. Rotation preserves the refresh token" in pkt
    assert "pytest tests/test_auth.py -q" in pkt
    assert "Maker summary" not in pkt and "trust me" not in pkt
    assert "target='@api'" in pkt


# ── 5. compaction-proof Active Seat Capsule ─────────────────────────────────
def test_active_seat_capsule_restores_lease_and_compass(env):
    setup = _setup_worker(
        env,
        scope_id="sc2818-capsule",
        session_id="w-cap",
        checklist=[{"item": "Implement rotation", "done": False, "proof": ""}],
    )
    cap = loop_driver.compile_active_seat_capsule(
        env["conn"], setup["scope_id"], "w-cap", max_tokens=250
    )
    assert "$SWARM_LEASE_DIR" in cap
    assert "COMPASS.md" in cap
    assert setup["lease_dir"] in cap
    assert "Rotate refresh tokens safely" in cap
    toks = max((len(cap) + 3) // 4, len(cap.split()))
    assert toks <= 250, f"capsule is {toks} tokens: {cap}"
    # Alias parity + bounded even with a huge objective.
    cap2 = packets.compile_seat_capsule(
        scope_id=setup["scope_id"],
        role_profile="coder",
        lane_key="api",
        objective="X" * 5000,
        lease_dir=setup["lease_dir"],
        max_tokens=250,
    )
    assert "$SWARM_LEASE_DIR" in cap2 and "COMPASS.md" in cap2
    assert max((len(cap2) + 3) // 4, len(cap2.split())) <= 250


# ── 6. compound 1-turn hive_submit ──────────────────────────────────────────
def test_compound_hive_submit_one_turn(env):
    conn = env["conn"]
    setup = _setup_worker(
        env,
        scope_id="sc2818-submit",
        session_id="w-comp",
        checklist=[
            {"item": "Implement rotation", "done": False, "proof": ""},
            {"item": "Add regression test", "done": False, "proof": ""},
        ],
    )
    # Existing coordinator member so the handoff has a real recipient.
    bus.roster_upsert(
        conn,
        setup["scope_id"],
        "coord-1",
        role_name="coord",
        role_profile="coordinator",
        parent_session="primary",
    )
    raw = tools.hive_submit(
        {
            "scopeId": setup["scope_id"],
            "stepId": setup["step_id"],
            "outcome": "done",
            "summary": "Implemented rotation endpoint and tests.",
            "artifacts": [
                {"name": "rotation-report.md", "kind": "report", "text": "# Rotation report\nAll checks green."}
            ],
            "facts": [{"key": "token_ttl_seconds", "value": "900", "kind": "contract"}],
            "checklist_completed": [
                {"item": "Implement rotation", "proof": "pytest tests/auth -q"},
                "Add regression test",
            ],
            "handoff": {"to": "@coord", "summary": "Rotation endpoint ready; tests pass."},
        },
        session_id="w-comp",
    )
    res = json.loads(raw)
    assert res.get("ok") is True, res
    assert res.get("status") == "done"
    assert "Implement rotation" in (res.get("checklist_completed") or [])
    assert res.get("inline_artifacts"), res
    assert any(f.get("key") == "token_ttl_seconds" for f in (res.get("facts_recorded") or [])), res
    assert res.get("handoff") and res["handoff"].get("to") == "coord", res

    # Artifact + fact + handoff message + checklist are all persisted from that one call.
    art = conn.execute(
        "SELECT name FROM artifacts WHERE scope_id = ? AND LOWER(name) LIKE '%rotation-report%' LIMIT 1",
        (setup["scope_id"],),
    ).fetchone()
    assert art is not None
    facts = bus.fact_query(conn, setup["scope_id"], limit=50)
    fact_rows = facts.get("facts") if isinstance(facts, dict) else facts or []
    keys = [f.get("key") for f in fact_rows]
    assert "token_ttl_seconds" in keys
    msgs = conn.execute(
        "SELECT body FROM messages WHERE scope_id = ? AND body LIKE '%Handoff from%' LIMIT 1",
        (setup["scope_id"],),
    ).fetchone()
    assert msgs is not None
    # Lease folded up in the same turn (fold result returned and folder removed).
    assert res.get("lease_fold"), res
    assert not Path(setup["lease_dir"]).exists(), f"lease dir not folded: {setup['lease_dir']}"


# ── 7. request_helper ───────────────────────────────────────────────────────
def test_request_helper_spawns_stateless_helper(env):
    conn = env["conn"]
    sid = _seed_scope(env, "sc2818-reqhelper")
    bus.roster_upsert(
        conn, sid, "coord-1", role_name="coord", role_profile="coordinator", parent_session="primary"
    )
    raw = tools.hive_task(
        {"action": "request_helper", "helper": "toolsmith", "brief": "Write a tiny log parser script"},
        session_id="coord-1",
    )
    res = json.loads(raw)
    assert res.get("ok") is True, res
    assert res.get("helper") == "toolsmith"
    assert int(res.get("step_id") or 0) > 0
    row = bus.step_get(conn, sid, int(res["step_id"]))
    assert row is not None
    pkt = json.loads(row.get("work_packet_json") or "{}")
    assert pkt.get("helper") == "toolsmith"
    assert pkt.get("stateless_helper") is True
    assert str(row.get("lane_key") or row.get("name")) == "toolsmith"

    # Validation error carries fix_example.
    bad = json.loads(tools.hive_task({"action": "request_helper", "helper": "toolsmith"}, session_id="coord-1"))
    assert bad.get("ok") is False and bad.get("fix_example")
    bad2 = json.loads(tools.hive_task({"action": "request_helper", "helper": "wizard", "brief": "x"}, session_id="coord-1"))
    assert bad2.get("ok") is False and bad2.get("fix_example")


# ── 8. Loose-In v2 coercion + fix_example errors ────────────────────────────
def test_loose_in_v2_coercion_and_fix_example():
    common = tools  # facade re-exports common helpers
    raw_args = {
        "stepId": "3",
        "scopeId": "sc1",
        "outcome": "done",
        "artifacts": {"name": "report.md", "kind": "report", "text": "hello"},
        "facts": {"key": "k", "value": "v"},
        "checklistCompleted": "['Implement rotation']",
        "files": "['src/a.py']",
    }
    norm = common._unwrap_args(raw_args, strict=True)
    assert norm["step_id"] == "3"
    assert norm["scope_id"] == "sc1"
    assert isinstance(norm["artifacts"], list) and norm["artifacts"][0]["name"] == "report.md"
    assert isinstance(norm["facts"], list) and norm["facts"][0]["key"] == "k"
    assert isinstance(norm["checklist_completed"], list) and norm["checklist_completed"] == ["Implement rotation"]
    # Python-literal list coercion in path helpers.
    assert common._str_list("['src/a.py']") == ["src/a.py"]

    # 100% of error payloads carry a valid JSON fix_example.
    err = json.loads(tools.hive_submit({}, session_id="no-such-session"))
    assert err.get("ok") is False
    assert err.get("fix_example")
    parsed = json.loads(err["fix_example"])
    assert isinstance(parsed, dict)
    err2 = json.loads(tools.hive_task({"action": "bogus"}, session_id="no-such-session"))
    assert err2.get("fix_example")
    json.loads(err2["fix_example"])
    err3 = json.loads(common._fail("summary is required"))
    assert "summary" in json.loads(err3["fix_example"])


# ── 9. schemas: 9 tools + micro-schemas < 800 tokens ────────────────────────
def test_schemas_keep_nine_tools_and_micro_schemas():
    names = [s["name"] for s in schemas.ALL_SCHEMAS]
    assert len(names) == 9 and len(set(names)) == 9
    # The full radix-identical public schemas stay lean; AX v2 compound fields live in the
    # seat-scoped micro-schemas (plus Loose-In v2 handler coercion for full-schema callers).
    micro_submit = schemas.micro_schema("hive_submit")["parameters"]["properties"]
    for key in ("artifacts", "facts", "checklist_completed", "handoff"):
        assert key in micro_submit
    micro_task = schemas.micro_schema("hive_task")["parameters"]["properties"]
    assert "request_helper" in micro_task["action"]["enum"]
    assert micro_task["helper"]["enum"] == ["toolsmith", "briefer", "chore"]
    assert "brief" in micro_submit or "brief" in micro_task
    # Tool descriptions advertise the AX v2 capabilities in the full schemas too.
    assert "artifact" in schemas.HIVE_SUBMIT["description"].lower() or "inline" in schemas.HIVE_SUBMIT["description"].lower()
    assert "request_helper" in schemas.HIVE_TASK["description"]

    for seat in ("primary", "coordinator", "lead", "worker", "helper", "judge"):
        ms = schemas.micro_schemas_for_seat(seat)
        assert ms, seat
        total = sum(schemas.estimate_schema_tokens(s) for s in ms)
        assert total < 800, f"{seat} micro-schemas = {total} tokens"
        assert schemas.seat_schemas(seat, radix_shared_prefix=True) == schemas.PUBLIC_SCHEMAS
        assert schemas.seat_schemas(seat, radix_shared_prefix=False) == ms
