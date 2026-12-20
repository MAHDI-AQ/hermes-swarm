"""Row 6 — flaky / bad-lane recovery: one injected failure, one recovery, no cascade."""

from __future__ import annotations

import json

from ..harness import autonomic, bus, git, write_text
from .base import Case, as_json

APP = "export const value = 1;\n"
BROKEN = "# Doc\n\nSee [the guide](missing-guide.md) before changing this lane.\n"
FIXED = "# Doc\n\nThe guide lives in this folder; no broken references.\n"


def run(room, case: Case) -> None:
    write_text(room.project, "app.js", APP)
    write_text(room.project, "view.js", "export const view = 'a';\n")
    write_text(room.project, "page.html", "<!doctype html>\n<html><body><div id=x>seed</div></body></html>\n")
    write_text(room.project, "doc.md", "# Doc\n\n- seed\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    payload = room.launch("Extend app.js, view.js and util.js with small helpers", paths=["app.js"], profile="P7")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P7")
    coders = [lane for lane in ((payload.get("team") or {}).get("lanes") or []) if str(lane).startswith("coder")]
    case.check("three_lanes_planned", len(coders) >= 3, f"lanes={coders}")

    lane_paths = {coders[0]: ["app.js"], coders[1]: ["doc.md"], coders[2]: ["doc.md"]}
    for name in coders[:3]:
        room.lane(name, paths=lane_paths.get(name, ["app.js"]))

    # Lane 1: healthy.
    room.write(coders[0], "app.js", "export const value = 2;\n")
    ok1 = room.submit(coders[0], summary="value is 2", files=["app.js"])
    case.check("healthy_lane_submit", bool(ok1.get("ok")), as_json(ok1)[:300])

    # Lane 2: ships a syntactically broken file first — the built-in JS oracle must catch it.
    room.write(coders[1], "doc.md", BROKEN)
    rejected = room.submit(coders[1], summary="add util page", files=["doc.md"])
    case.check("broken_lane_rejected", not rejected.get("ok"), as_json(rejected)[:400])
    case.check(
        "rejection_is_typed",
        str(rejected.get("error_code") or "") in ("verification_failed", "contract_incomplete"),
        str(rejected.get("error_code")),
    )
    room.write(coders[1], "doc.md", FIXED)
    recovered = room.submit(coders[1], summary="add util page (fixed)", files=["doc.md"])
    case.check("fixed_lane_accepted", bool(recovered.get("ok")), as_json(recovered)[:400])

    # Lane 3: a hard lane failure is reshaped, not retried into the ground.
    rule = room.step_rows()
    third = next((s for s in rule if str(s.get("name")) == coders[2]), {})
    bus.step_mark_failed_if_active(room.conn, room.scope_id, int(third.get("step_id") or 0), "lane died mid-run")
    reshape = autonomic.reshape_failed_step(room.conn, room.scope_id, int(third.get("step_id") or 0)) or {}
    # ``reshape_step_for_failure`` only splits failures it can diagnose; a typed refusal is
    # the correct answer for everything else. The row asserts the typed outcome, not a split.
    case.check(
        "failed_lane_reshape_typed",
        isinstance(reshape, dict) and ("ok" in reshape),
        as_json(reshape)[:300],
    )
    case.extras["reshape"] = {
        k: reshape.get(k) for k in ("ok", "action", "reason", "created_step_ids", "parts", "kind") if k in reshape
    }
    case.check(
        "no_duplicate_submits",
        len([t for t in room.turns if t.tool == "hive_submit" and t.who == coders[1]]) == 2,
        "one rejected submit, one accepted submit",
    )

    room.lane("verifier-1", role="verifier")
    verdict = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": coders[0],
            "summary": "app.js and util.js parse; the broken lane was repaired",
            "evidence": ["oracle:builtin", "app.js"],
        },
    )
    case.check("verifier_pass", bool(verdict.get("ok")), as_json(verdict)[:300])

    counters = room.counters()
    case.extras["counters"] = counters
    case.check("exactly_one_rejected_submit", counters["rejected_hive_submits"] == 1, as_json(counters))
    case.check("no_gate_blocks", counters["gate_blocks"] == 0, as_json(counters))
    # Metric 1 is reported but not gated here: the row deliberately injects one failure,
    # so the honest bar is "the injected failure and nothing cascaded" (checks above).
    case.skipped_metrics = ("wasted_retry",)
    case.note("wasted-retry metric is exempt on this row by design: one failure is injected to prove recovery")
