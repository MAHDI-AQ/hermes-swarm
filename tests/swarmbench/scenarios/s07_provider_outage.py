"""Row 7 — provider outage and laptop sleep: park without burning attempts, resume clean."""

from __future__ import annotations

import json
import time

from ..harness import bus, child_turn, git, write_text
from .base import Case, as_json

BASE = "export const value = 1;\n"
FIXED = "export const value = 7;\n"


def run(room, case: Case) -> None:
    write_text(room.project, "app.js", BASE)
    write_text(room.project, "CHANGES.md", "# Changes\n\n- seed\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    def policy(messages, turn):
        if turn == 1:
            return {"fault": "429"}
        if turn == 2:
            return {"fault": "refused"}
        return {"tool": ("write_file", {"path": str(room.project / "app.js"), "content": FIXED})}

    client = room.start_model(policy)
    payload = room.launch("Set value to 7 in app.js and config.js", paths=["app.js", "CHANGES.md"], profile="P5")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P5")

    room.lane("coder-1", role="coder")
    step_before = next((s for s in room.step_rows() if s.get("name") == "coder-1"), {})
    attempts_before = int(step_before.get("attempt") or 1)

    first = room.decide("coder-1", prompt="Set value to 7")
    case.check("rate_limit_surfaced", int(first.get("status") or 0) == 429, as_json(first)[:300])
    second = room.decide("coder-1", prompt="Set value to 7")
    case.check("connection_refused_surfaced", str(second.get("fault") or "") == "refused", as_json(second)[:300])
    calls_at_pause = client.calls
    case.check("two_faults_served", calls_at_pause == 2, f"calls={calls_at_pause}")

    member = bus.member_row(room.conn, room.scope_id, room.members["coder-1"]) or {}
    scope_row = bus.scope_get(room.conn, room.scope_id) or {}
    parked = child_turn._pause_for_provider_outage(
        room.conn,
        room.root_id or room.scope_id,
        room.scope_id,
        room.members["coder-1"],
        member,
        scope_row,
        {"kind": "provider_outage", "status": 429, "reason": "mock provider quota exceeded"},
        ctx=room.ctx,
    )
    case.check("lane_parked", bool(parked), str(parked))
    pause = child_turn.provider_pause_state(room.conn, room.scope_id) or {}
    case.check("pause_recorded", bool(pause), as_json(pause)[:400])
    roster = bus.member_row(room.conn, room.scope_id, room.members["coder-1"]) or {}
    case.check("lane_waiting_not_failed", str(roster.get("state")) in ("waiting", "parked", "sleeping"), str(roster.get("state")))

    # A multi-hour laptop sleep: the recorded pause ages by four hours. Nothing may promote
    # that age into a stall kill, an attempt burn or a new request while parked.
    sleep_seconds = 4 * 3600
    with room.conn:
        state = dict(bus.scope_watchdog_state_get(room.conn, room.scope_id) or {})
        rec = dict(state.get("provider_pause") or {})
        if rec:
            rec["ts"] = float(rec.get("ts") or time.time()) - sleep_seconds
            state["provider_pause"] = rec
            bus.scope_watchdog_state_set(room.conn, room.scope_id, state)
    after_sleep = bus.scope_watchdog_state_get(room.conn, room.scope_id) or {}
    case.check("pause_survives_sleep", bool(after_sleep.get("provider_pause")), as_json(after_sleep)[:300])
    case.check("zero_burned_attempts", client.calls == calls_at_pause, f"model calls={client.calls} while parked")
    step_after = next((s for s in room.step_rows() if s.get("name") in ("coder-1", "maker")), {})
    case.check("attempt_untouched_by_pause", int(step_after.get("attempt") or 1) == attempts_before, f"{attempts_before}->{step_after.get('attempt')}")
    case.check("lane_not_killed_by_sleep", str(step_after.get("status")) in ("active", "waiting"), str(step_after.get("status")))
    case.extras["pause"] = {k: pause.get(k) for k in ("kind", "status", "lanes", "resume") if k in pause}

    resumed = child_turn.resume_after_provider_outage(room.conn, room.root_id or room.scope_id, room.scope_id, ctx=room.ctx)
    case.check("resume_ok", bool(resumed.get("ok")), as_json(resumed)[:300])
    case.check("resume_changed_state", bool(resumed.get("resumed")), as_json(resumed)[:300])
    case.check("pause_cleared", not child_turn.provider_pause_state(room.conn, room.scope_id), "no pause record remains")
    again = child_turn.resume_after_provider_outage(room.conn, room.root_id or room.scope_id, room.scope_id, ctx=room.ctx)
    case.check("resume_idempotent", bool(again.get("ok")) and not again.get("resumed"), as_json(again)[:200])

    decision = room.decide("coder-1", prompt="Set value to 7")
    case.check("provider_answers_after_resume", decision.get("tool") == "write_file", as_json(decision)[:300])
    wrote = room.act("coder-1", "write_file", decision.get("arguments") or {})
    case.check("lane_completes_after_resume", bool(wrote.get("ok")), as_json(wrote)[:300])
    submit = room.submit("coder-1", summary="value is 7", files=["app.js"])
    case.check("submit_after_resume", bool(submit.get("ok")), as_json(submit)[:400])

    room.lane("coder-2", paths=["CHANGES.md"])
    room.write("coder-2", "CHANGES.md", "# Changes\n\n- value is 7\n")
    case.check("second_lane_submit", bool(room.submit("coder-2", summary="documented the value change", files=["CHANGES.md"]).get("ok")), "CHANGES.md updated")

    room.lane("verifier-1", role="verifier")
    verdict = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "app.js sets value 7",
            "evidence": ["oracle:builtin", "app.js"],
        },
    )
    case.check("verifier_pass", bool(verdict.get("ok")), as_json(verdict)[:300])
    case.check("zero_false_stall_kills", room.human_interrupts()["escape_blocks"] == 0, "no escape latch from the outage")
    # Metric 2 is exempt here: a provider outage is exactly when the operator should be told.
    case.skipped_metrics = ("human_interrupts",)
    case.note("human-interrupt metric is exempt on this row: an outage alert is not a false positive")
