"""Row 1 — P3 one-file static app: zero coordinator overhead, oracle inside submit."""

from __future__ import annotations

import json

from ..harness import git, write_text
from .base import Case, as_json, require

BASE_HTML = "<!doctype html><html><body><div id=c>0</div></body></html>\n"

FIXED_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Counter</title></head>
<body>
  <button id="inc">+1</button><output id="c">0</output>
  <script>
    let n = 0;
    document.getElementById('inc').addEventListener('click', () => {
      n += 1;
      document.getElementById('c').textContent = String(n);
    });
  </script>
</body>
</html>
"""


def run(room, case: Case) -> None:
    write_text(room.project, "index.html", BASE_HTML)
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    goal = "Fix the click counter in index.html so +1 increments the output"

    def policy(messages, turn):
        if turn == 1:
            return {"tool": ("write_file", {"path": str(room.project / "index.html"), "content": FIXED_HTML})}
        return {
            "tool": (
                "hive_submit",
                {"outcome": "done", "summary": "counter increments", "files": ["index.html"]},
            )
        }

    client = room.start_model(policy)
    payload = room.launch(goal, paths=["index.html"], profile="auto")
    case.profile = str((payload.get("profile") or {}).get("profile") or "")
    case.check("profile_auto_p3", case.profile == "P3", f"auto estimate chose {case.profile}")
    lanes = list((payload.get("team") or {}).get("lanes") or [])
    case.check("no_coordinator_overhead", "coordinator" not in lanes, f"lanes={lanes}")
    case.check("oracle_preflight_ran", bool((payload.get("preflight") or {}).get("ran")), as_json(payload.get("preflight")))

    room.lane("builder-1")

    decision = room.decide("builder-1", prompt=goal)
    case.check("sse_model_serves_tool_calls", decision.get("tool") == "write_file", as_json(decision)[:300])
    case.check("sse_stream_completed", bool(decision.get("saw_done")), "SSE terminal [DONE] frame consumed")

    write = room.act("builder-1", str(decision.get("tool")), decision.get("arguments") or {}, tool_call_id="call-1")
    case.check("first_write_ok", bool(write.get("ok")), as_json(write)[:300])
    mapped = room.turns[-1].decision == "modify"
    case.check("path_virtualized_into_lane", mapped or room.lane_worktree("builder-1") is None, f"decision={room.turns[-1].decision}")
    wt = room.lane_worktree("builder-1")
    case.check(
        "worktree_holds_the_edit",
        (wt / "index.html").read_text(encoding="utf-8") == FIXED_HTML if wt else True,
        f"worktree={wt}",
    )

    submit = room.submit("builder-1", summary="counter increments", files=["index.html"])
    oracle = submit.get("auto_verified") or {}
    case.check("submit_ok", bool(submit.get("ok")), as_json(submit)[:400])
    case.check("builtin_html_oracle_in_submit", str(oracle.get("oracle_type")) == "builtin", as_json(oracle)[:300])
    case.check("html_oracle_command", str(oracle.get("command", "")).startswith("oracle:html"), str(oracle.get("command")))
    case.check("oracle_exit_zero", int(oracle.get("returncode", 1)) == 0, as_json(oracle))
    case.extras["oracle_elapsed_ms"] = oracle.get("elapsed_ms")
    case.extras["model_calls"] = client.calls
    # The judge is spawned once its dependency is satisfied, the way a live tie-off runs.
    room.lane("verifier-1", role="verifier")

    case.check("judge_report_stored", bool(room.write("verifier-1", "verification-report.md", "# Verification\n\n- index.html parses\n- #inc increments #c\n").get("ok")), "verifier report written")
    verdict = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "builder-1",
            "summary": "index.html parses and the increment handler is bound",
            "evidence": ["oracle:builtin", "app.js"],
        },
    )
    case.check("verifier_pass", bool(verdict.get("ok")) and str(verdict.get("verdict")) == "PASS", as_json(verdict)[:400])

    room.wrap_up()
    closed = room.close_scope(summary="P3 pocket run complete")
    case.check("close_ok", bool(closed.get("ok")) and bool(closed.get("verified")), as_json(closed)[:300])
    case.check("close_clean", bool(closed.get("verified")), as_json(closed)[:200])
    survival, survival_detail = room.survival()
    case.survival_override = survival
    case.survival_detail = survival_detail
    case.skipped_metrics = ("survival",)
    case.note("metric 4 is asserted end-to-end by scenario 5; this row reports its own archive probe")
    if not survival_detail.get("history_row"):
        case.gap(
            "the closed P3 swarm has a browsable close capsule but no row in the history catalog, "
            f"so a later session cannot list it (rows seen: {survival_detail.get('rows_seen')})"
        )

    counters = room.counters()
    case.check("zero_blocked_retries", counters["blocked_retries"] == 0, as_json(counters))
    require(room.turns, "the scenario produced no child turns")
    case.check("cold_start_target_p3", room.first_worker_action_s() < 10.0, f"{room.first_worker_action_s():.2f}s")
