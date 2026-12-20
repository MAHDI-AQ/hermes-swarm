"""Row 38 — Wave 28.18A ``AX v2`` seat packets and ``Tools v2`` compound workflows.

Exercises the real packet composers, work-packet compiler, file-brain lease desk, ``hive_submit``
and ``hive_task`` handlers on the room's live SQLite bus:

* six seat composers (primary/coordinator/lead/worker/helper/judge) with seat classification;
* zero git/pytest/worktree jargon in non-code and folderless worker packets;
* micro helper packet under 600 tokens;
* judge packet carrying candidate cwd, base..candidate diff, tamper alert, rubric/oracle and
  blinded objective (maker summary stripped);
* compaction-proof Active Seat Capsule <= 250 tokens naming ``$SWARM_LEASE_DIR`` and COMPASS.md;
* one-turn compound ``hive_submit`` persisting artifacts + facts + checklist + handoff + fold-up;
* ``hive_task(action='request_helper')`` spawning a stateless toolsmith;
* Loose-In v2 coercion and a valid JSON ``fix_example`` on errors;
* nine public tools preserved with seat micro-schemas under 800 tokens.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from _kit import load

from ..harness import bus, git, loop_driver, tools, write_text
from .base import Case, Scenario, as_json

brain = load("_brain.__init__")
packets = load("_runner.packets.__init__")
schemas = load("schemas")

JARGON_RE = re.compile(
    r"\b(git|pytest|worktree|worktrees|commit|commits|branch|branches|diff|diffs|"
    r"repo|repos|repository|repositories|merge|rebase|stash|pull\s+request)\b",
    re.IGNORECASE,
)


def _settle(room, case: Case) -> None:
    with room.conn:
        for step in room.step_rows():
            role = str(step.get("role_profile") or "").lower()
            if role in ("coordinator", "verifier"):
                continue
            if str(step.get("status") or "") != "done":
                room.conn.execute(
                    "UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?",
                    (room.scope_id, step["step_id"]),
                )
    room.conn.commit()
    verifier = next(
        (
            s
            for s in room.step_rows()
            if str(s.get("role_profile") or "").lower() == "verifier"
            and str(s.get("status") or "") != "done"
        ),
        None,
    )
    if verifier:
        room.lane(str(verifier["name"]), role="verifier")
        passed = room.submit(
            str(verifier["name"]),
            verdict="PASS",
            target="coder-1",
            summary="AX v2 seat packets and Tools v2 compound submit verified",
            evidence=["README.md"],
        )
        case.check("verifier_verdict_recorded", bool(passed.get("ok")), as_json(passed)[:300])


def _open_scope(conn, scope_id: str, project: Path | None, *, domain_profile: str = "") -> str:
    loop_spec: dict = {"opt_in": True}
    if project is not None:
        loop_spec["project_root"] = str(project)
        loop_spec["cwd"] = str(project)
    if domain_profile:
        loop_spec["domain_profile"] = domain_profile
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session="primary",
        tier="B",
        vision_anchor={"goal": "Ship the deliverable", "constraints": "stay in scope"},
        scope_id=scope_id,
        loop_spec=loop_spec,
    )
    return scope_id


def run(room, case: Case) -> None:
    write_text(room.project, "README.md", "# checkout\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")
    room.launch("Ship AX v2 and Tools v2", paths=["README.md"], profile="P5")
    conn = room.conn

    # ── six seat composers + seat classification ─────────────────────────────
    case.check("six_seat_composers_exist", set(packets.SEATS) == {"primary", "coordinator", "lead", "worker", "helper", "judge"} and set(packets.SEAT_COMPOSERS) == set(packets.SEATS), as_json(sorted(packets.SEATS)))
    seat_ok = True
    for seat in packets.SEATS:
        mod = packets.get_composer(seat)
        if getattr(mod, "SEAT", "") != seat:
            seat_ok = False
        if not mod.header({"lane_key": "x", "role": seat}) or not mod.guidance({"lane_key": "x", "role": seat}):
            seat_ok = False
        composed = mod.compose({"lane_key": "x", "role": seat, "objective": "Do one small thing"})
        if "x" not in composed or "Do one small thing" not in composed:
            seat_ok = False
    case.check("every_seat_composer_composes", seat_ok, "header/guidance/compose for every seat")
    kinds = {
        "coordinator": packets.seat_kind_for("coordinator", "coord"),
        "lead": packets.seat_kind_for("lead", "lead"),
        "coder": packets.seat_kind_for("coder", "api"),
        "verifier": packets.seat_kind_for("verifier", "ver"),
        "toolsmith": packets.seat_kind_for("toolsmith", "tools"),
        "primary": packets.seat_kind_for("primary", "primary", is_owner=True),
    }
    case.check("seat_classification_matches", kinds == {"coordinator": "coordinator", "lead": "lead", "coder": "worker", "verifier": "judge", "toolsmith": "helper", "primary": "primary"}, as_json(kinds))

    # ── zero code jargon in non-code / folderless worker packets ─────────────
    noncode = _open_scope(conn, "sc2818-38-writing", room.project, domain_profile="writing")
    step_w = bus.step_create(
        conn,
        noncode,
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
    pkt_w = loop_driver.compile_work_packet(conn, noncode, step_w)
    scan_w = "\n".join(ln for ln in pkt_w.splitlines() if not ln.startswith("Scratch directory:"))
    hits_w = JARGON_RE.findall(scan_w)
    case.check("noncode_packet_has_no_code_jargon", not hits_w, as_json(sorted(set(hits_w))))
    case.check("noncode_packet_keeps_submit_and_objective", "hive_submit" in pkt_w and "Draft the launch announcement" in pkt_w, pkt_w[:300])

    folderless = _open_scope(conn, "sc2818-38-folderless", None)
    step_f = bus.step_create(
        conn,
        folderless,
        name="notes",
        role_profile="researcher",
        lane_key="notes",
        work_packet={"objective": "Collect interview notes"},
    )
    pkt_f = loop_driver.compile_work_packet(conn, folderless, step_f)
    scan_f = "\n".join(ln for ln in pkt_f.splitlines() if not ln.startswith("Scratch directory:"))
    hits_f = JARGON_RE.findall(scan_f)
    case.check("folderless_packet_has_no_code_jargon", not hits_f, as_json(sorted(set(hits_f))))

    # ── helper micro-packet < 600 tokens ─────────────────────────────────────
    helper_scope = _open_scope(conn, "sc2818-38-helper", room.project)
    helper_step = bus.step_create(
        conn,
        helper_scope,
        name="scout",
        role_profile="briefer",
        lane_key="scout",
        work_packet={
            "objective": "Summarize the board state in five bullets",
            "workstream": "triage",
            "allowed_paths": ["notes/**"],
        },
    )
    helper_pkt = loop_driver.compile_work_packet(conn, helper_scope, helper_step)
    helper_tokens = max((len(helper_pkt) + 3) // 4, len(helper_pkt.split()))
    case.extras["helper_tokens"] = helper_tokens
    case.check("helper_packet_is_micro", helper_tokens < 600 and "hive_submit" in helper_pkt, f"{helper_tokens} tokens")
    direct = packets.get_composer("helper").compose(
        {"lane_key": "tools", "role": "toolsmith", "objective": "Write a small log parser", "can_write": True}
    )
    case.check("helper_composer_is_stateless_micro", max((len(direct) + 3) // 4, len(direct.split())) < 600 and "stateless helper" in direct, direct[:200])

    # ── judge composer: cwd, diff, tamper, rubric/oracle, blinding ────────────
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
    judge_pkt = packets.get_composer("judge").compose(
        {
            "lane_key": "ver",
            "role": "verifier",
            "objective": "Verify token rotation.\nMaker summary: trust me, it works because I tested it.",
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
    case.check("judge_packet_has_candidate_cwd_and_shas", "/tmp/candidate-tree" in judge_pkt and "aaaa111" in judge_pkt and "bbbb222" in judge_pkt, judge_pkt[:250])
    case.check("judge_packet_flags_test_tamper", "TEST-TAMPER ALERT" in judge_pkt and "tests/test_auth.py" in judge_pkt, "tamper section present")
    case.check("judge_packet_carries_rubric_and_oracle", "1. Rotation preserves the refresh token" in judge_pkt and "pytest tests/test_auth.py -q" in judge_pkt, "rubric + oracle")
    case.check("judge_packet_is_blinded", "Maker summary" not in judge_pkt and "trust me" not in judge_pkt, "maker summary withheld")
    case.check("judge_packet_targets_role", "target='@api'" in judge_pkt, "target hint")

    # ── worker lease + Active Seat Capsule + compound hive_submit ─────────────
    wscope = _open_scope(conn, "sc2818-38-worker", room.project)
    bdir = str(room.project / ".swarm" / "brain")
    bus.roster_upsert(conn, wscope, "w-comp", role_name="w-comp", role_profile="coder", parent_session="primary")
    bus.roster_upsert(conn, wscope, "coord-1", role_name="coord", role_profile="coordinator", parent_session="primary")
    wstep = bus.step_create(
        conn,
        wscope,
        name="w-comp-lane",
        role_profile="coder",
        lane_key="w-comp-lane",
        work_packet={"objective": "Rotate refresh tokens safely", "project_root": str(room.project)},
    )
    claimed = bus.step_claim_cas(conn, wscope, "w-comp", role_name="w-comp", lane_key="w-comp-lane")
    lease = brain.create_lease(
        None,
        wscope,
        wstep,
        "coder",
        ws_slug="auth",
        objective="Rotate refresh tokens safely",
        allowed_paths=["src/auth/**"],
        reporting_line="@coordinator (auth)",
        checklist=[
            {"item": "Implement rotation", "done": False, "proof": ""},
            {"item": "Add regression test", "done": False, "proof": ""},
        ],
    )
    lease_dir = str(lease.get("lease_dir") or "")
    case.check("worker_lease_created", bool(lease.get("ok")) and bool(lease_dir) and Path(lease_dir).is_dir(), as_json(lease)[:300])
    row = bus.step_get(conn, wscope, wstep) or {}
    pkt = json.loads(str(row.get("work_packet_json") or "{}"))
    pkt.update({"brain_lease_dir": lease_dir, "brain_project_dir": bdir, "brain_seat_tier": "worker"})
    with conn:
        conn.execute(
            "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
            (json.dumps(pkt), wscope, wstep),
        )
    conn.commit()

    capsule = loop_driver.compile_active_seat_capsule(conn, wscope, "w-comp", max_tokens=250)
    cap_tokens = max((len(capsule) + 3) // 4, len(capsule.split()))
    case.extras["capsule"] = {"tokens": cap_tokens, "chars": len(capsule)}
    case.check("active_seat_capsule_points_at_lease_and_compass", "$SWARM_LEASE_DIR" in capsule and "COMPASS.md" in capsule and lease_dir in capsule, capsule[:300])
    case.check("active_seat_capsule_keeps_objective", "Rotate refresh tokens safely" in capsule, capsule[:300])
    case.check("active_seat_capsule_within_250_tokens", cap_tokens <= 250, f"{cap_tokens} tokens")
    alias_cap = packets.compile_seat_capsule(
        scope_id=wscope,
        role_profile="coder",
        lane_key="api",
        objective="X" * 5000,
        lease_dir=lease_dir,
        max_tokens=250,
    )
    case.check("capsule_bounded_even_with_huge_objective", "$SWARM_LEASE_DIR" in alias_cap and max((len(alias_cap) + 3) // 4, len(alias_cap.split())) <= 250, f"{len(alias_cap)} chars")

    raw_submit = tools.hive_submit(
        {
            "scopeId": wscope,
            "stepId": wstep,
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
    submitted = json.loads(raw_submit)
    case.extras["compound_submit"] = {
        "ok": submitted.get("ok"),
        "status": submitted.get("status"),
        "inline_artifacts": len(submitted.get("inline_artifacts") or []),
        "handoff": (submitted.get("handoff") or {}).get("to"),
    }
    case.check("compound_submit_ok_and_done", submitted.get("ok") is True and submitted.get("status") == "done", as_json(submitted)[:400])
    case.check("compound_submit_returns_checklist_and_inline_artifacts", "Implement rotation" in (submitted.get("checklist_completed") or []) and bool(submitted.get("inline_artifacts")), as_json(submitted)[:300])
    case.check("compound_submit_records_fact", any(f.get("key") == "token_ttl_seconds" for f in (submitted.get("facts_recorded") or [])), as_json(submitted.get("facts_recorded"))[:250])
    case.check("compound_submit_routes_handoff", (submitted.get("handoff") or {}).get("to") == "coord", as_json(submitted.get("handoff"))[:200])
    art_row = conn.execute(
        "SELECT name FROM artifacts WHERE scope_id=? AND LOWER(name) LIKE '%rotation-report%' LIMIT 1", (wscope,)
    ).fetchone()
    case.check("compound_submit_persists_artifact", art_row is not None, str(art_row))
    facts = bus.fact_query(conn, wscope, limit=50)
    fact_rows = facts.get("facts") if isinstance(facts, dict) else facts or []
    case.check("compound_submit_persists_fact_row", "token_ttl_seconds" in [f.get("key") for f in fact_rows], as_json([f.get("key") for f in fact_rows])[:200])
    handoff_msg = conn.execute(
        "SELECT body FROM messages WHERE scope_id=? AND body LIKE '%Handoff from%' LIMIT 1", (wscope,)
    ).fetchone()
    case.check("compound_submit_posts_handoff_message", handoff_msg is not None, str(handoff_msg)[:200])
    case.check("compound_submit_folds_up_lease", bool(submitted.get("lease_fold")) and not Path(lease_dir).exists(), as_json(submitted.get("lease_fold"))[:250])
    case.check("worker_step_claimed_before_submit", bool(claimed), "claim attempted")

    # ── request_helper('toolsmith') creates a stateless helper ───────────────
    rscope = _open_scope(conn, "sc2818-38-reqhelper", room.project)
    bus.roster_upsert(conn, rscope, "coord-1", role_name="coord", role_profile="coordinator", parent_session="primary")
    helper_raw = tools.hive_task(
        {"action": "request_helper", "helper": "toolsmith", "brief": "Write a tiny log parser script"},
        session_id="coord-1",
    )
    helper_res = json.loads(helper_raw)
    case.extras["request_helper"] = {
        "ok": helper_res.get("ok"),
        "helper": helper_res.get("helper"),
        "step_id": helper_res.get("step_id"),
    }
    case.check("request_helper_ok_toolsmith", helper_res.get("ok") is True and helper_res.get("helper") == "toolsmith" and int(helper_res.get("step_id") or 0) > 0, as_json(helper_res)[:300])
    hrow = bus.step_get(conn, rscope, int(helper_res.get("step_id") or 0)) or {}
    hpkt = json.loads(str(hrow.get("work_packet_json") or "{}"))
    case.check("request_helper_step_is_stateless_helper", hpkt.get("helper") == "toolsmith" and hpkt.get("stateless_helper") is True, as_json(hpkt)[:300])
    case.check("request_helper_lane_key_is_toolsmith", str(hrow.get("lane_key") or hrow.get("name")) == "toolsmith", str(hrow.get("lane_key") or hrow.get("name")))
    bad_cases = []
    for bad_args in (
        {"action": "request_helper", "helper": "toolsmith"},
        {"action": "request_helper", "helper": "wizard", "brief": "x"},
    ):
        bad = json.loads(tools.hive_task(bad_args, session_id="coord-1"))
        bad_cases.append(bool(bad.get("ok") is False and bad.get("fix_example")))
    case.check("request_helper_errors_carry_fix_example", all(bad_cases), as_json(bad_cases))

    # ── Loose-In v2 coercion + fix_example on every error ────────────────────
    raw_args = {
        "stepId": "3",
        "scopeId": "sc1",
        "outcome": "done",
        "artifacts": {"name": "report.md", "kind": "report", "text": "hello"},
        "facts": {"key": "k", "value": "v"},
        "checklistCompleted": "['Implement rotation']",
        "files": "['src/a.py']",
    }
    norm = tools._unwrap_args(raw_args, strict=True)
    case.check("loose_in_coerces_aliases_and_singletons", norm["step_id"] == "3" and norm["scope_id"] == "sc1" and isinstance(norm["artifacts"], list) and norm["artifacts"][0]["name"] == "report.md" and isinstance(norm["facts"], list) and norm["facts"][0]["key"] == "k", as_json(norm)[:400])
    case.check("loose_in_parses_python_literal_lists", norm["checklist_completed"] == ["Implement rotation"] and tools._str_list("['src/a.py']") == ["src/a.py"], as_json(norm.get("checklist_completed")))
    err1 = json.loads(tools.hive_submit({}, session_id="no-such-session"))
    err2 = json.loads(tools.hive_task({"action": "bogus"}, session_id="no-such-session"))
    err3 = json.loads(tools._fail("summary is required"))
    parsed_examples = []
    for err in (err1, err2, err3):
        try:
            parsed_examples.append(isinstance(json.loads(err.get("fix_example") or ""), dict))
        except Exception:
            parsed_examples.append(False)
    case.check("errors_carry_valid_json_fix_example", all(parsed_examples), as_json(parsed_examples))
    case.check("fix_example_names_the_missing_field", "summary" in (err3.get("fix_example") or ""), str(err3.get("fix_example"))[:200])

    # ── nine tools preserved + micro-schemas under 800 tokens ────────────────
    names = [s["name"] for s in schemas.ALL_SCHEMAS]
    case.check("nine_public_schemas_preserved", len(names) == 9 and len(set(names)) == 9, as_json(names))
    micro_submit = schemas.micro_schema("hive_submit")["parameters"]["properties"]
    case.check("micro_submit_has_compound_fields", all(k in micro_submit for k in ("artifacts", "facts", "checklist_completed", "handoff")), as_json(sorted(micro_submit))[:250])
    micro_task = schemas.micro_schema("hive_task")["parameters"]["properties"]
    case.check("micro_task_has_request_helper_enum", "request_helper" in micro_task["action"]["enum"] and micro_task["helper"]["enum"] == ["toolsmith", "briefer", "chore"], as_json(micro_task)[:300])
    token_totals = {}
    for seat in ("primary", "coordinator", "lead", "worker", "helper", "judge"):
        total = sum(schemas.estimate_schema_tokens(s) for s in schemas.micro_schemas_for_seat(seat))
        token_totals[seat] = total
    case.extras["micro_schema_tokens"] = token_totals
    case.check("seat_micro_schemas_under_800_tokens", all(v < 800 for v in token_totals.values()), as_json(token_totals))
    case.check("radix_shared_prefix_uses_public_schemas", schemas.seat_schemas("worker", radix_shared_prefix=True) == schemas.PUBLIC_SCHEMAS and schemas.seat_schemas("worker", radix_shared_prefix=False) == schemas.micro_schemas_for_seat("worker"), "radix schema switch")

    _settle(room, case)


SCENARIO = Scenario(
    number=38,
    title="AX v2 seat packets stay jargon-free and Tools v2 delivers one-turn compound submit and stateless helpers",
    row="Wave 28.18 AX v2 & Tools v2 (6 seat packet composers with zero git/pytest jargon in non-code/folderless scopes, compaction-proof Active Seat Capsule, 1-turn compound hive_submit, request_helper('toolsmith'), Loose-In v2 fix_example)",
    kind="git",
    run=run,
    profile="P5",
    strict_close=True,
)
