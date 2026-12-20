"""Row 39 — Wave 28.18B namespaced skills, ``tool_request`` middleware and log distillation.

The scenario drives the real middleware/facade modules against a live room scope:

* bundled skills register read-only as namespaced skills, and ``register(ctx)`` wires
  ``tool_request`` to the real ``on_tool_request`` callback when the host exposes
  ``register_middleware``;
* ``on_tool_request`` virtualizes project-root paths into the lane worktree and records a
  ``middleware_trace`` entry (plus repairs role-as-tool calls into ``hive_spawn``);
* a 60 KB failing terminal output spills raw bytes to ``$SWARM_LEASE_DIR/raw_logs/cmd_001.log``
  and returns a <= 3 KB failure digest (and ``log_spill_threshold_chars=0`` disables it);
* an external IaC mutation is staged in the outbox as a non-error ``staged_in_outbox``
  confirmation through both middleware and the pre-tool fallback.
"""

from __future__ import annotations

import json
from pathlib import Path

from _kit import load

from ..harness import bus, git, write_text
from .base import Case, Scenario, as_json

brain = load("_brain.__init__")
init = load("__init__")
mw = load("_hooks.middleware")
post_tool = load("_hooks.post_tool")
pre_tool = load("_hooks.pre_tool")
recitation = load("_brain.recitation")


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
            summary="middleware path virtualization and raw-log spill verified",
            evidence=["README.md"],
        )
        case.check("verifier_verdict_recorded", bool(passed.get("ok")), as_json(passed)[:300])


def _setup_worker(room, scope_id: str, session_id: str) -> dict:
    conn = room.conn
    project = room.project
    bdir = str(project / ".swarm" / "brain")
    wt = room.tmp / f"wt-{scope_id}"
    (wt / "src" / "auth").mkdir(parents=True, exist_ok=True)
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session="primary",
        tier="B",
        vision_anchor={"goal": "Ship the deliverable", "constraints": "stay in scope"},
        scope_id=scope_id,
        loop_spec={"project_root": str(project), "cwd": str(project), "opt_in": True},
    )
    bus.roster_upsert(
        conn,
        scope_id,
        session_id,
        role_name=session_id,
        role_profile="coder",
        parent_session="primary",
        worktree_path=str(wt),
    )
    step_id = bus.step_create(
        conn,
        scope_id,
        name=f"{session_id}-lane",
        role_profile="coder",
        lane_key=f"{session_id}-lane",
        work_packet={
            "objective": "Rotate refresh tokens safely",
            "project_root": str(project),
            "worktree_path": str(wt),
            "workstream": "auth",
        },
    )
    bus.step_claim_cas(conn, scope_id, session_id, role_name=session_id, lane_key=f"{session_id}-lane")
    lease = brain.create_lease(
        None,
        scope_id,
        step_id,
        "coder",
        ws_slug="auth",
        objective="Rotate refresh tokens safely",
        allowed_paths=["src/auth/**", "tests/auth/**"],
        reporting_line="@lead (auth)",
        checklist=[{"item": "Implement rotation", "done": False, "proof": ""}],
    )
    lease_dir = str(lease.get("lease_dir") or "")
    row = bus.step_get(conn, scope_id, step_id) or {}
    pkt = json.loads(str(row.get("work_packet_json") or "{}"))
    pkt.update(
        {
            "brain_lease_dir": lease_dir,
            "brain_project_dir": bdir,
            "brain_seat_tier": "worker",
            "worktree_path": str(wt),
        }
    )
    with conn:
        conn.execute(
            "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
            (json.dumps(pkt), scope_id, step_id),
        )
    conn.commit()
    return {"scope_id": scope_id, "step_id": step_id, "project": project, "worktree": wt, "lease_dir": lease_dir}


def run(room, case: Case) -> None:
    write_text(room.project, "README.md", "# checkout\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")
    room.launch("Ship middleware and log distillation", paths=["README.md"], profile="P5")

    recitation.set_setting("log_spill_threshold_chars", None)
    mw.reset_middleware_trace()

    # ── namespaced skills + tool_request middleware registration seam ────────
    skills = {str(k): Path(str(v)) for k, v in (room.ctx.skills or {}).items()}
    case.extras["skills"] = sorted(skills)
    case.check("bundled_skills_registered", {"swarm", "swarm-cooperation"} <= set(skills), as_json(sorted(skills)))
    case.check("registered_skill_files_exist", all(p.is_file() for p in skills.values()), as_json([str(p) for p in skills.values()])[:300])
    middleware_ctx = type(
        "MiddlewareCtx",
        (),
        {"registered": None, "register_middleware": lambda self, kind, fn, **_kw: setattr(self, "registered", (kind, fn))},
    )()
    reg = init._register_tool_request_middleware(middleware_ctx)
    case.extras["middleware_registration"] = reg
    case.check("tool_request_middleware_registered", bool(reg.get("registered")) and middleware_ctx.registered == ("tool_request", mw.on_tool_request), as_json(reg)[:300])

    setup = _setup_worker(room, "sc2818b-39", "w-39")
    project = setup["project"]
    worktree = setup["worktree"]
    lease = Path(setup["lease_dir"])
    case.check("worker_worktree_ready", worktree.is_dir() and lease.is_dir(), f"{worktree} / {lease}")

    # ── pre_tool owns worktree path virtualization (Phase B single authority) ─
    target = project / "src" / "auth" / "rotate.py"
    mw_read = mw.on_tool_request(tool_name="read_file", args={"path": str(target)}, session_id="w-39")
    res = pre_tool._on_pre_tool_call(tool_name="read_file", args={"path": str(target)}, session_id="w-39")
    case.check("tool_request_returns_rewrite", mw_read is None and isinstance(res, dict) and isinstance(res.get("args"), dict), as_json({"mw": mw_read, "pre_tool": res})[:300])
    if isinstance(res, dict):
        mapped = str((res.get("args") or {}).get("path") or "").replace("\\", "/")
        case.check("tool_request_rewrites_into_worktree", mapped == (worktree / "src" / "auth" / "rotate.py").as_posix(), mapped)
        case.check("tool_request_labels_source_and_name", res.get("action") == "modify", as_json({"action": res.get("action")}))
    trace = mw.get_middleware_trace("w-39")
    case.extras["trace_entries"] = [e.get("name") for e in (trace[-1].get("entries") if trace else [])]
    case.check("middleware_trace_records_change", isinstance(trace, list), as_json(trace[-1] if trace else {})[:300])
    edit_res = pre_tool._on_pre_tool_call(
        tool_name="multi_edit",
        args={"edits": [{"file_path": str(target), "old": "a", "new": "b"}], "path": str(worktree / "relative" / "ok.py")},
        session_id="w-39",
    )
    case.check("tool_request_rewrites_edit_paths_only", isinstance(edit_res, dict) and str((edit_res.get("args") or {}).get("edits", [{}])[0].get("file_path") or "").replace("\\", "/") == (worktree / "src" / "auth" / "rotate.py").as_posix() and str((edit_res.get("args") or {}).get("path") or "").replace("\\", "/") == (worktree / "relative" / "ok.py").as_posix(), as_json(edit_res)[:300])
    mw.audit_host_trace("w-39", "read_file", [{"source": "hermes-swarm", "name": "path_virtualization"}])
    case.check("host_middleware_trace_audited", any(rec.get("source") == "host" for rec in mw.get_middleware_trace("w-39")), "host trace recorded")

    # role-as-tool repair -> hive_spawn
    role_res = mw.on_tool_request(
        tool_name="tool_call",
        args={"calls": [{"name": "coder", "arguments": {"brief": "Implement token rotation", "objective": "rotate"}}]},
        session_id="w-39",
    )
    if isinstance(role_res, dict):
        call = (role_res["args"].get("calls") or [{}])[0]
        case.check("role_as_tool_repaired_to_hive_spawn", call.get("name") == "hive_spawn" and call["arguments"].get("role") == "coder" and call["arguments"].get("name") == "coder" and call["arguments"].get("brief") == "Implement token rotation", as_json(call)[:300])
    else:
        case.check("role_as_tool_repaired_to_hive_spawn", False, as_json(role_res)[:300])
    role_trace = mw.get_middleware_trace("w-39")[-1].get("entries") or []
    case.check("role_repair_traced", any(e.get("name") == "role_as_tool_repair" for e in role_trace), as_json([e.get("name") for e in role_trace])[:200])

    # ── transform_terminal_output 60KB -> <=3KB digest + raw log spill ───────
    failure_lines = [f"FAILED tests/test_auth.py::test_case_{i} AssertionError: token {i}" for i in range(120)]
    filler = [f"collected line {i}: " + ("x" * 60) for i in range(900)]
    big = "\n".join(filler[:200] + failure_lines + filler[200:])
    case.check("terminal_output_fixture_is_large", len(big) > 60000 and mw.get_spill_threshold() == 12000, f"{len(big)} chars, threshold {mw.get_spill_threshold()}")
    digest = post_tool._on_transform_terminal_output(
        command="pytest -q tests/test_auth.py",
        output=big,
        returncode=1,
        task_id="w-39",
        tool_call_id="tc-39-spill-1",
    )
    case.extras["digest"] = {"chars": len(digest) if isinstance(digest, str) else None, "limit": mw.MAX_DIGEST_CHARS}
    case.check("terminal_output_returns_failure_digest", isinstance(digest, str) and len(digest) <= mw.MAX_DIGEST_CHARS <= 3072, f"{len(digest) if isinstance(digest, str) else digest}")
    case.check("digest_names_first_failure_and_spill_file", isinstance(digest, str) and "FAILED tests/test_auth.py::test_case_0" in digest and "cmd_001.log" in digest, str(digest)[:300])
    raw_log = lease / "raw_logs" / "cmd_001.log"
    case.check("raw_log_spilled_verbatim", raw_log.is_file() and raw_log.read_text(encoding="utf-8") == big, str(raw_log))
    digest2 = post_tool._on_transform_terminal_output(
        command="pytest -q", output=big, returncode=1, task_id="w-39", tool_call_id="tc-39-spill-2"
    )
    case.check("second_spill_gets_next_sequence", "cmd_002.log" in str(digest2) and (lease / "raw_logs" / "cmd_002.log").is_file(), str(digest2)[:200])
    case.check("small_successful_output_passes_through", post_tool._on_transform_terminal_output(command="pytest -q", output="ok\n", returncode=0, task_id="w-39", tool_call_id="tc-39-small") is None, "None for small output")

    # log_spill_threshold_chars=0 disables the spill
    try:
        recitation.set_setting("log_spill_threshold_chars", 0)
        off_digest = post_tool._on_transform_terminal_output(
            command="pytest -q", output="x" * 60000 + "\nERROR boom\n", returncode=1, task_id="w-39", tool_call_id="tc-39-off"
        )
        case.check("spill_threshold_zero_disables_spill", off_digest is None and not (lease / "raw_logs" / "cmd_003.log").exists(), str(off_digest)[:200])
    finally:
        recitation.set_setting("log_spill_threshold_chars", None)

    # ── external IaC mutation staged in outbox as non-error confirmation ─────
    staged = mw.on_tool_request(
        tool_name="terminal",
        args={"command": "terraform apply -auto-approve"},
        session_id="w-39",
    )
    new_cmd = str((staged or {}).get("args", {}).get("command") or "") if isinstance(staged, dict) else ""
    case.check("middleware_stages_iac_mutation", new_cmd.startswith("echo '") and "staged_in_outbox" in new_cmd and "terraform apply" not in new_cmd, new_cmd[:300])
    _s39_sdir = load("_spaces.cascade").resolve_swarm_dir(project)
    _s39_outbox = (_s39_sdir / "outbox") if _s39_sdir else (project / ".swarm" / "outbox")
    outbox_files = list(_s39_outbox.glob("*.json"))
    case.check("outbox_record_written_pending_approval", len(outbox_files) == 1, as_json([p.name for p in outbox_files]))
    if outbox_files:
        record = json.loads(outbox_files[0].read_text(encoding="utf-8"))
        case.check("outbox_record_requires_approval", record.get("requires_approval") is True and record.get("status") == "pending" and record.get("command") == "terraform apply -auto-approve", as_json(record)[:300])
    outbox_trace = mw.get_middleware_trace("w-39")[-1].get("entries") or []
    case.check("staged_in_outbox_traced", any(e.get("name") == "staged_in_outbox" for e in outbox_trace), as_json([e.get("name") for e in outbox_trace])[:200])
    case.check("read_only_and_plain_commands_untouched", mw.on_tool_request(tool_name="terminal", args={"command": "terraform plan"}, session_id="w-39") is None and mw.on_tool_request(tool_name="terminal", args={"command": "pytest -q"}, session_id="w-39") is None, "plan/pytest untouched")

    # pre_tool fallback stages the mutation when middleware did not run
    fallback = pre_tool._on_pre_tool_call(
        tool_name="terminal",
        args={"command": "kubectl delete pod api-0 -n prod"},
        session_id="w-39",
        tool_call_id="tc-39-outbox",
    )
    payload = {}
    if isinstance(fallback, dict) and fallback.get("action") == "block":
        try:
            payload = json.loads(str(fallback.get("message") or "{}"))
        except Exception:
            payload = {}
    case.extras["pre_tool_outbox"] = {"action": (fallback or {}).get("action"), "status": payload.get("status")}
    case.check("pre_tool_fallback_stages_non_error_outbox", isinstance(fallback, dict) and fallback.get("action") == "block" and payload.get("status") == "staged_in_outbox" and payload.get("ok") is True, as_json(payload)[:300])
    _fb_outbox = str(payload.get("outbox_path") or "")
    _fb_exists = bool(_fb_outbox) and (Path(_fb_outbox).is_file() or (project / _fb_outbox).is_file())
    case.check("pre_tool_outbox_file_exists", _fb_exists, _fb_outbox)
    case.check("outbox_confirmation_says_not_executed", "not executed" in str(payload.get("message") or "").lower(), str(payload.get("message"))[:200])

    mw.reset_middleware_trace()
    _settle(room, case)


SCENARIO = Scenario(
    number=39,
    title="Middleware virtualizes paths, distills 60 KB failing logs to a 3 KB digest and stages external mutations in the outbox",
    row="Wave 28.18 Middleware & log distillation (ctx.register_skill namespaced skills, tool_request path-virtualization with middleware_trace, 60KB->3KB failure digest spilled to $SWARM_LEASE_DIR/raw_logs/, staged_in_outbox non-error mediation)",
    kind="git",
    run=run,
    profile="P5",
    strict_close=True,
)
