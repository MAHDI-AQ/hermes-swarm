"""Row 14 — a lane inherits the parent's skills, MCP servers and a port lease, and a git commit
failure is never reported as success.

* **TOOL-01 / TOOL-08** — ``hive_spawn`` gives the child the ``skills`` baseline and every parent
  ``mcp-*`` server (and says so in ``inherited_mcp``), so a teammate is not spawned blind to the
  user's skill library or the MCP servers the parent was armed with.
* **TOOL-06** — the writer lane gets its own collision-free ``SWARM_PORT`` / ``SWARM_PORT_EXTRA``
  lease, actually free on loopback, exported into the lane's work packet.
* **PROJ-08** — a simulated git commit failure on ``hive_submit`` returns a typed
  ``worktree_commit_failed`` with an exact ``next=`` remediation, does **not** mark the step done,
  and leaves the lane's edits intact; once git works again the same submit succeeds.
"""

from __future__ import annotations

from ..harness import bus, git, loop_driver, write_text
from .base import Case, as_json

CONTRACT = "def slug(value):\n    return value\n"
BASE_TEST = "def test_base():\n    assert True\n"
PARENT_TOOLSETS = ("file", "skills", "terminal", "web", "vision", "mcp-jira", "mcp__cloudflare")


def _port_is_free(port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", int(port)))
            return True
        except OSError:
            return False


def run(room, case: Case) -> None:
    write_text(room.project, "src/contract.py", CONTRACT)
    write_text(room.project, "tests/test_base.py", BASE_TEST)
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    payload = room.launch("Serve the settings page and keep the contract", paths=["src/contract.py"], profile="P5")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P5")

    # The host's own enabled toolsets for the root session (skills + two MCP servers).
    room.ctx.parent_enabled_toolsets = PARENT_TOOLSETS  # type: ignore[attr-defined]
    spawned = room.spawn("coder-1", role="coder", paths=["src/contract.py"], brief="settings page lane")
    case.check("spawn_launched", bool(spawned.get("ok")), as_json(spawned)[:400])
    toolsets = [str(t) for t in (spawned.get("allowed_toolsets") or [])]
    inherited = [str(t) for t in (spawned.get("inherited_mcp") or [])]
    dropped = [str(t) for t in (spawned.get("dropped_toolsets") or [])]
    tool01: dict[str, object] = {"allowed": toolsets, "inherited_mcp": inherited, "dropped": dropped}
    case.extras["tool01"] = tool01
    # The spawn report carries the MCP inheritance; the *full* resolved toolset list (including the
    # `skills` baseline) comes from the same launch resolver via a spec-only spawn of a spare lane.
    spec_step = int(bus.step_create(room.conn, room.scope_id, "coder-spec", role_profile="coder", lane_key="coder-spec"))
    spec = loop_driver.spawn_step(
        None,
        room.conn,
        room.scope_id,
        spec_step,
        lane_key="coder-spec",
        role_profile="coder",
        parent_enabled_toolsets=PARENT_TOOLSETS,
    )
    resolved = [str(t) for t in (spec.get("allowed_toolsets") or [])]
    tool01["resolved"] = resolved
    tool01["spec_mode"] = str(spec.get("mode") or "")
    case.check("spec_only_spawn_resolved_toolsets", bool(resolved), as_json(spec)[:300])
    case.check("child_gets_the_skills_baseline", "skills" in [t.lower() for t in resolved], as_json(resolved))
    case.check("resolved_toolsets_include_parent_mcp", {"mcp-jira", "mcp__cloudflare"} <= set(resolved), as_json(resolved))
    case.check("child_inherits_parent_mcp_servers", {"mcp-jira", "mcp__cloudflare"} <= set(inherited), as_json(inherited))
    case.check("spawn_report_names_the_inheritance", {"mcp-jira", "mcp__cloudflare"} <= set(inherited), as_json(spawned.get("inherited_mcp")))
    case.check("inherited_mcp_is_not_reported_as_dropped", not ({"mcp-jira", "mcp__cloudflare"} & set(dropped)), as_json(dropped))
    case.check("coordinator_only_toolsets_stay_dropped", "swarm-manage" not in resolved, as_json(resolved))

    # TOOL-06: the lane's own port pair, free on loopback, published in its packet.
    lease = dict(spawned.get("port_lease") or {})
    port = int(lease.get("port") or 0)
    extra = int(lease.get("extra") or 0)
    case.extras["tool06"] = {"port": port, "extra": extra, "url": str(lease.get("url") or "")}
    case.check("lane_got_a_port_lease", port > 0 and extra == port + 1, as_json(lease))
    case.check("leased_port_is_actually_free", port > 0 and _port_is_free(port) and _port_is_free(extra), f"{port}/{extra}")
    case.check("lease_carries_a_localhost_url", str(lease.get("url") or "").endswith(str(port)), str(lease.get("url") or ""))
    step = room.lane_steps().get("coder-1") or {}
    step_id = int(step.get("step_id") or 0)
    packet_text = loop_driver.compile_work_packet(room.conn, room.scope_id, step_id) if step_id else ""
    case.check("work_packet_exports_swarm_port", f"SWARM_PORT={port}" in packet_text, "SWARM_PORT in packet")
    lane_lease = getattr(__import__("swarm_bus_test_pkg._tools.common", fromlist=["common"]), "lane_port_lease", None)
    if callable(lane_lease):
        same = lane_lease(room.scope_id, "coder-1") or {}
        case.check("lease_is_reusable_by_the_lane", int(same.get("port") or 0) == port, as_json(same)[:200])

    # Adopt the spawned lane in the harness, then exercise PROJ-08 on its worktree.
    room.lane("coder-1", role="coder", paths=["src/contract.py"])
    room.write("coder-1", "src/contract.py", "def slug(value):\n    return value.strip()\n")
    worktree = room.lane_worktree("coder-1")
    case.check("lane_worktree_bound", worktree is not None and worktree.is_dir(), str(worktree))

    calls: list[dict] = []
    original = loop_driver.enqueue_and_rebase_worktree

    def _failing_commit(*args, **kwargs):
        calls.append({"args": args[:5], "kwargs": dict(kwargs)})
        return {
            "ok": False,
            "state": "commit_failed",
            "error": "simulated git commit failure: pre-commit hook rejected the change",
            "error_code": "commit_failed",
        }

    loop_driver.enqueue_and_rebase_worktree = _failing_commit  # type: ignore[assignment]
    try:
        failed = room.submit("coder-1", summary="settings page wired", files=["src/contract.py"])
    finally:
        loop_driver.enqueue_and_rebase_worktree = original  # type: ignore[assignment]

    proj08: dict[str, object] = {
        "ok": bool(failed.get("ok")),
        "error_code": str(failed.get("error_code") or ""),
        "attempts": len(calls),
        "step_status": str((room.lane_steps().get("coder-1") or {}).get("status") or ""),
    }
    case.extras["proj08"] = proj08
    case.check("commit_was_attempted", len(calls) == 1, f"{len(calls)} call(s)")
    case.check("failed_commit_is_not_a_success", failed.get("ok") is False, as_json(failed)[:400])
    case.check("failure_is_typed", str(failed.get("error_code") or "") == "worktree_commit_failed", as_json(failed)[:300])
    case.check("failure_names_the_commit_error", "simulated git commit failure" in str(failed.get("error") or ""), str(failed.get("error") or "")[:200])
    case.check("failure_carries_a_remediation", bool(str(failed.get("next") or "").strip()), str(failed.get("next") or "")[:200])
    case.check("step_is_not_marked_done", str(proj08["step_status"]) != "done", str(proj08["step_status"]))
    # Metric 1 is exempt by design on this row: it injects exactly one rejected submit to prove the
    # failure is honest. The honest bar is asserted directly instead (one rejection, no cascade).
    case.skipped_metrics = ("wasted_retry",)
    rejections = [t for t in room.turns if t.tool == "hive_submit" and not t.ok]
    case.extras["proj08"]["rejected_submits"] = len(rejections)
    case.check("exactly_one_injected_rejection", len(rejections) == 1, as_json([t.result for t in rejections])[:300])
    if worktree is not None:
        kept = (worktree / "src" / "contract.py").read_text(encoding="utf-8")
        case.check("lane_edits_are_untouched", "value.strip()" in kept, kept[:200])

    # Git works again: the same submit now lands (the failure was honest, not destructive).
    recovered = room.submit("coder-1", summary="settings page wired", files=["src/contract.py"])
    case.check("resubmit_after_repair_succeeds", bool(recovered.get("ok")), as_json(recovered)[:400])
    queued = [str(r.get("state") or "") for r in bus.merge_queue_list(room.conn, room.scope_id)]
    proj08["queue_states"] = queued
    case.check("successful_submit_enqueues_the_lane", any(s in ("queued", "merged", "conflict") for s in queued), as_json(queued))

    verdict = room.lane("verifier-1", role="verifier")
    case.check("verifier_lane_present", bool(verdict), str(verdict))
    passed = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "slug() returns the stripped value and the baseline test is green",
            "evidence": ["src/contract.py"],
        },
    )
    case.check("independent_verdict_recorded", bool(passed.get("ok")), as_json(passed)[:300])
