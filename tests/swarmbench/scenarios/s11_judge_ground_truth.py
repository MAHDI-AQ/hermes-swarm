"""Row 11 — the judge sees the candidate tree, and the merged tree is proven before landing.

Two Wave 2 guarantees, measured end to end on a real git repository:

* **VER-01** — a read-only ``@verifier`` is inspected against a *detached inspection worktree*
  containing the coder's **unmerged** commit. The guard rewrites its project-root reads into that
  tree, the test command runs there and passes, and the same command on the stale
  ``project_root`` fails (the file the candidate added is not there). That is the difference
  between a real judge and a judge nodding at the old code.
* **VER-02** — two lanes that are each green alone but semantically disagree (one lowercases the
  contract, the other asserts it is never lowercased) are merged onto
  ``swarm/<scope>/integrate``; the scope's own pytest oracle runs **inside** that tree, fails,
  and ``project_root`` is never touched. The scope reopens, the failure is persisted, and
  ``integration_evidence`` is bound to the tree that was actually tested.

No model is needed: the work is real file writes through the guard and real ``git``/``pytest``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from ..harness import GIT_ENV, git, write_text
from .base import Case, as_json

CONTRACT = "def slug(value):\n    return value\n"
BASE_TEST = "def test_base():\n    assert True\n"
#: Lane A's intent: normalise case. Its own test proves the change exists.
LOWER_CONTRACT = "def slug(value):\n    return value.lower()\n"
LOWER_TEST = (
    "from pathlib import Path\n"
    "\n"
    "def test_slug_lowercases():\n"
    "    src = (Path(__file__).resolve().parent.parent / 'src' / 'contract.py').read_text()\n"
    "    assert 'value.lower()' in src\n"
)
#: Lane B's intent: the API is case-preserving. Alone it is green; merged with lane A it is not.
NO_LOWER_TEST = (
    "from pathlib import Path\n"
    "\n"
    "def test_api_is_case_preserving():\n"
    "    src = (Path(__file__).resolve().parent.parent / 'src' / 'contract.py').read_text()\n"
    "    assert 'value.lower()' not in src\n"
)
#: The reconciled spec the refinery writes on the integrate branch: both intents folded in.
RECONCILED_TEST = (
    "from pathlib import Path\n"
    "\n"
    "def test_contract_normalises_case():\n"
    "    # Reconciled by the repair chain: lane A's case normalisation wins, and lane B's\n"
    "    # invariant is kept as an explicit assertion instead of a contradiction.\n"
    "    src = (Path(__file__).resolve().parent.parent / 'src' / 'contract.py').read_text()\n"
    "    assert 'value.lower()' in src\n"
    "    assert 'case_preserving' not in src\n"
)


def _pytest(path: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *extra],
        cwd=str(path),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def _bus_root(room) -> Path:
    return room.home / "plugin-data" / "swarm-bus"


def _lane_branch(path: Path | None) -> str:
    if not path or not path.is_dir():
        return ""
    try:
        return git(path, "rev-parse", "--abbrev-ref", "HEAD")
    except AssertionError:
        return ""


def _merged_integrate_tree(room, lane_branches: list[str]) -> Path | None:
    """Merge the lanes onto ``swarm/<scope>/integrate`` and reconcile the two intents.

    This is the repair the failed integration asks for (``@refinery``'s deliverable): a commit on
    the integrate branch that has every lane as an ancestor and a tree the scope oracle passes, so
    the close's integrator can land the combined work instead of aborting on the conflict again.
    """
    integ = f"swarm/{room.scope_id}/integrate"
    listing = git(room.project, "worktree", "list", "--porcelain")
    path = ""
    target: Path | None = None
    for line in str(listing).splitlines():
        if line.startswith("worktree "):
            path = line.split(" ", 1)[1].strip()
        elif line.strip() == f"branch refs/heads/{integ}" and path:
            target = Path(path)
            break
    if target is None:
        target = room.home / "refinery-integrate"
        if not target.exists():
            added = subprocess.run(
                ["git", "worktree", "add", "-B", integ, str(target)],
                cwd=str(room.project),
                capture_output=True,
                text=True,
                env={**os.environ, **GIT_ENV},
                check=False,
            )
            if added.returncode != 0:
                return None
    for branch in [b for b in lane_branches if b and b != integ]:
        git(target, "merge", "--no-edit", branch, check=False)
    write_text(target, "src/contract.py", LOWER_CONTRACT)
    write_text(target, "tests/test_no_lower.py", RECONCILED_TEST)
    git(target, "add", "-A")
    git(target, "commit", "-q", "-m", "refinery: reconcile case-normalising slug() with the contract spec")
    return target


def _judge_step(room, name: str, target_step_id: int) -> int:
    from ..harness import bus

    return int(
        bus.step_create(
            room.conn,
            room.scope_id,
            name,
            role_profile="verifier",
            lane_key=name,
            work_packet={
                "objective": "verify the candidate slug() change against its own tree",
                "project_root": str(room.project),
                "read_only": True,
                "verify_of_step": int(target_step_id),
                "target_step_id": int(target_step_id),
                "acceptance_cmd": "pytest -q tests/test_lower.py",
            },
        )
    )


def run(room, case: Case) -> None:
    from ..harness import autonomic, bus, loop_driver

    write_text(room.project, "src/contract.py", CONTRACT)
    write_text(room.project, "tests/test_base.py", BASE_TEST)
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")
    base_sha = git(room.project, "rev-parse", "HEAD")

    launch_paths = ["src/contract.py", "tests/test_lower.py", "tests/test_no_lower.py"]
    payload = room.launch("Normalise slug() and keep the public contract honest", paths=launch_paths, profile="P7")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P7")
    for name in ("coder-1", "coder-2"):
        room.lane(name, paths=launch_paths)

    lane_a = room.lane_steps().get("coder-1") or {}
    lane_b = room.lane_steps().get("coder-2") or {}
    case.check("two_coder_lanes_planned", bool(lane_a) and bool(lane_b), as_json({"a": lane_a.get("name"), "b": lane_b.get("name")}))

    # ── lane A: the change under review, committed but never merged ──────────
    room.write("coder-1", "src/contract.py", LOWER_CONTRACT)
    room.write("coder-1", "tests/test_lower.py", LOWER_TEST)
    submit_a = room.submit("coder-1", summary="slug() lowercases the value", files=["src/contract.py", "tests/test_lower.py"])
    case.check("lane_a_submitted", bool(submit_a.get("ok")), as_json(submit_a)[:400])

    lane_a_wt = Path(str(room.lane_worktree("coder-1") or ""))
    case.check("lane_a_has_worktree", lane_a_wt.is_dir() and lane_a_wt != room.project, str(lane_a_wt))
    candidate_sha = git(lane_a_wt, "rev-parse", "HEAD") if lane_a_wt.is_dir() else ""
    case.check("candidate_commit_exists", candidate_sha not in ("", base_sha), f"{candidate_sha[:12]} vs base {base_sha[:12]}")

    # ── VER-01: the verifier is bound to the candidate, not to project_root ──
    verifier = room.member("verifier-gt", role="verifier")
    judge_id = _judge_step(room, "verifier-gt", int(lane_a.get("step_id") or 0))
    profile = loop_driver.get_role_profile("verifier")
    case.check("verifier_is_a_judge", bool(getattr(profile, "can_judge", False)), str(profile.name))
    bind = loop_driver.bind_judge_workspace(
        room.conn,
        room.scope_id,
        lane_key="verifier-gt",
        profile=profile,
        step=bus.step_get(room.conn, room.scope_id, judge_id),
        project_root=str(room.project),
        bus_root=str(_bus_root(room)),
    )
    case.check("judge_workspace_bound", bool(bind.get("ok")), as_json(bind)[:400])
    judge_wt = Path(str(bind.get("worktree_path") or ""))
    ver01: dict[str, object] = {
        "candidate_sha": str(bind.get("candidate_sha") or ""),
        "base_sha": str(bind.get("base_sha") or ""),
        "judge_worktree": str(judge_wt),
        "detached": "",
    }
    case.extras["ver01"] = ver01
    if bind.get("ok") and judge_wt.is_dir():
        loop_driver._update_step_packet(room.conn, room.scope_id, judge_id, bind["pkt_updates"])
        bus.roster_upsert(
            room.conn,
            room.scope_id,
            verifier,
            role_name="verifier-gt",
            role_profile="verifier",
            state="active",
            worktree_path=str(judge_wt),
        )
        with room.conn:
            room.conn.execute(
                "UPDATE steps SET status='active', child_session=? WHERE scope_id=? AND step_id=?",
                (verifier, room.scope_id, judge_id),
            )
        head = git(judge_wt, "rev-parse", "HEAD")
        branch = git(judge_wt, "rev-parse", "--abbrev-ref", "HEAD")
        case.extras["ver01"]["detached"] = branch
        case.check("judge_tree_is_the_candidate", head == str(bind.get("candidate_sha")), f"{head[:12]}")
        case.check("judge_tree_is_detached", branch == "HEAD", branch)
        case.check("judge_tree_is_not_project_root", judge_wt != room.project and judge_wt != lane_a_wt, f"{judge_wt}")

        # The guard rewrites a project-root read into the inspection tree...
        read = room.act("verifier-gt", "read_file", {"path": str(room.project / "src" / "contract.py")})
        mapped = str(read.get("path") or "")
        case.check("judge_read_maps_into_inspection_tree", str(judge_wt) in mapped, as_json({"mapped": mapped})[:300])
        case.check("judge_sees_unmerged_edit", "value.lower()" in str(read.get("content") or ""), str(read.get("content"))[:200])
        # ...while the project root still holds the old bytes.
        stale = (room.project / "src" / "contract.py").read_text(encoding="utf-8")
        case.check("project_root_still_stale", "value.lower()" not in stale, stale[:200])
        case.check("candidate_file_absent_from_project_root", not (room.project / "tests" / "test_lower.py").exists(), "tests/test_lower.py")

        # ...and the command the verifier runs executes the candidate's code, not the stale tree.
        in_tree = _pytest(judge_wt, "tests/test_lower.py")
        stale_run = _pytest(room.project, "tests/test_lower.py")
        case.extras["ver01"]["in_tree_rc"] = in_tree.returncode
        case.extras["ver01"]["stale_rc"] = stale_run.returncode
        case.check("judge_test_passes_in_candidate_tree", in_tree.returncode == 0, (in_tree.stdout + in_tree.stderr)[-400:])
        case.check("same_test_fails_on_stale_root", stale_run.returncode != 0, (stale_run.stdout + stale_run.stderr)[-400:])

        packet = loop_driver.compile_work_packet(room.conn, room.scope_id, judge_id)
        posix_wt = str(judge_wt).replace("\\", "/")
        case.check("judge_brief_names_the_candidate", f"Candidate SHA: {bind.get('candidate_sha')}" in packet, packet[:300])
        case.check(
            "judge_brief_points_at_the_inspection_tree",
            str(judge_wt) in packet or posix_wt in packet.replace("\\", "/"),
            "inspection tree path in packet",
        )

    # ── lane B: green alone, incompatible with lane A ────────────────────────
    room.write("coder-2", "tests/test_no_lower.py", NO_LOWER_TEST)
    submit_b = room.submit("coder-2", summary="pin the case-preserving contract", files=["tests/test_no_lower.py"])
    case.check("lane_b_submitted", bool(submit_b.get("ok")), as_json(submit_b)[:400])
    lane_b_wt = Path(str(room.lane_worktree("coder-2") or ""))
    lane_b_alone = _pytest(lane_b_wt) if lane_b_wt.is_dir() else None
    case.extras["lane_b_alone_rc"] = lane_b_alone.returncode if lane_b_alone else None
    case.check("lane_b_is_green_alone", bool(lane_b_alone and lane_b_alone.returncode == 0), (lane_b_alone.stdout + lane_b_alone.stderr)[-300:] if lane_b_alone else "no worktree")

    # ── VER-02: the combined tree is tested before project_root moves ────────
    oracle_cmd = f'"{sys.executable}" -m pytest -q -p no:cacheprovider'
    with room.conn:
        room.conn.execute(
            "UPDATE scopes SET oracle_manifest_json=? WHERE scope_id=?",
            (
                json.dumps(
                    {
                        "toolchain": {
                            "commands": [oracle_cmd],
                            "command_details": [{"name": "pytest", "command": oracle_cmd, "source": "test"}],
                        }
                    }
                ),
                room.scope_id,
            ),
        )
        # The repair chain needs no live lane, exactly as the runner parks them before integrating.
        room.conn.execute("UPDATE steps SET status='done' WHERE scope_id=?", (room.scope_id,))

    head_before = git(room.project, "rev-parse", "HEAD")
    integrated = loop_driver.integrate_scope_worktrees(
        room.conn, room.scope_id, bus_root=str(_bus_root(room)), project_root=str(room.project)
    )
    case.extras["ver02"] = {
        "ok": bool(integrated.get("ok")),
        "applied": bool(integrated.get("applied")),
        "error_code": str(integrated.get("error_code") or ""),
        "returncode": (integrated.get("integration_test") or {}).get("returncode"),
        "project_root_before": head_before[:12],
        "project_root_after": git(room.project, "rev-parse", "HEAD")[:12],
    }
    case.check("combined_tree_verification_ran", bool((integrated.get("integration_test") or {}).get("command")), as_json(integrated.get("integration_test"))[:300])
    case.check("semantic_conflict_is_caught", integrated.get("ok") is False and str(integrated.get("error_code")) == "integration_test_failed", as_json(integrated)[:500])
    case.check("combined_tree_test_failed", int((integrated.get("integration_test") or {}).get("returncode") or 0) != 0, as_json(integrated.get("integration_test"))[:300])
    case.check("nothing_landed_in_project_root", integrated.get("applied") is False and git(room.project, "rev-parse", "HEAD") == head_before, case.extras["ver02"]["project_root_after"])
    landed = (room.project / "src" / "contract.py").read_text(encoding="utf-8")
    case.check("project_root_keeps_its_old_bytes", "value.lower()" not in landed, landed[:200])
    case.check("no_candidate_files_in_project_root", not (room.project / "tests" / "test_no_lower.py").exists(), "tests/test_no_lower.py")

    evidence = room.conn.execute(
        "SELECT git_tree_sha, meta_json FROM artifacts WHERE scope_id=? AND type='evidence'"
        " AND name LIKE 'integration-evidence%' ORDER BY id DESC LIMIT 1",
        (room.scope_id,),
    ).fetchone()
    meta = json.loads(str((evidence or {})["meta_json"] or "{}")) if evidence is not None else {}
    case.extras["integration_evidence"] = {
        "tree_sha": str((evidence or {})["git_tree_sha"] or "")[:16],
        "ok": meta.get("ok"),
        "kind": meta.get("kind"),
        "returncode": meta.get("returncode"),
    }
    case.check("integration_evidence_recorded", evidence is not None and bool(str((evidence or {})["git_tree_sha"] or "").strip()), as_json(meta)[:300])
    case.check(
        "evidence_bound_to_the_tested_tree",
        meta.get("kind") == "integration_evidence" and meta.get("ok") is False and int(meta.get("returncode") or 0) != 0,
        as_json(meta)[:300],
    )
    scope_row = bus.scope_get(room.conn, room.scope_id) or {}
    manifest = json.loads(str(scope_row.get("oracle_manifest_json") or "{}"))
    case.check("scope_reopened_after_failed_integration", str(scope_row.get("state") or "") == "open", str(scope_row.get("state")))
    case.check("failure_persisted_on_the_scope", bool(manifest.get("integration_test_failed")), as_json(manifest.get("integration_test_failed"))[:300])
    queue_rows = bus.merge_queue_list(room.conn, room.scope_id)
    case.check(
        "no_lane_row_marks_the_merge_applied",
        all(str(r.get("state") or "") != "applied" for r in queue_rows),
        as_json([str(r.get("state") or "") for r in queue_rows]),
    )
    case.check("repair_chain_seeded", "refinery" in [str(r.get("role_profile") or "") for r in room.step_rows()], as_json([str(r.get("role_profile") or "") for r in room.step_rows()])[:300])

    # ── the repair the gate asked for: reconcile on the integrate branch ─────
    # The refinery's deliverable is a resolution commit on ``swarm/<scope>/integrate`` that has
    # both lanes as ancestors: the bench cannot run the refinery's model turn, so it performs
    # exactly that git/authoring work here. Nothing is written into ``project_root`` by hand —
    # the close's own integrator lands the reconciled tree, which is the point.
    lane_branches = [_lane_branch(lane_a_wt), _lane_branch(lane_b_wt)]
    integrated_tree = _merged_integrate_tree(room, lane_branches)
    repair: dict[str, object] = {"integrate_worktree": str(integrated_tree or ""), "green": None}
    case.extras["repair"] = repair
    case.check("integrate_branch_available_for_repair", bool(integrated_tree), str(integrated_tree))
    if integrated_tree is not None:
        green = _pytest(integrated_tree)
        repair["green"] = green.returncode == 0
        case.check("reconciled_tree_is_green", green.returncode == 0, (green.stdout + green.stderr)[-400:])

    # The repair chain's own lanes are real steps: settle them the way the live runner does, so the
    # close has nothing left to refuse about.
    refinery_name = ""
    for row in [
        s
        for s in room.step_rows()
        if str(s.get("role_profile") or "") in ("refinery", "verifier")
        and str(s.get("name") or "") not in ("verifier-gt",)
        and str(s.get("status") or "") == "pending"
    ]:
        name = str(row.get("name") or "")
        role = str(row.get("role_profile") or "refinery")
        room.lane(name, role=role, paths=["src/contract.py", "tests/test_no_lower.py"])
        owns = any(
            str(s.get("child_session") or "") == room.session(name) and str(s.get("status")) in ("active", "waiting")
            for s in room.step_rows()
        )
        if not owns:
            case.note(f"repair lane {name!r} has no claimable step; left for the next round")
            continue
        if role == "refinery":
            refinery_name = name
            settled = room.act(name, "hive_submit", {"outcome": "done", "summary": f"{name}: reconciled on the integrate branch"})
            case.check(f"repair_lane_settled_{name.replace('-', '_')}", bool(settled.get("ok")), as_json(settled)[:300])
            loop_driver_reconcile = getattr(autonomic, "reconcile_conflict_chain", None)
            if callable(loop_driver_reconcile):
                loop_driver_reconcile(room.conn, room.scope_id)
            continue
        settled = room.act(
            name,
            "hive_submit",
            {
                "outcome": "done",
                "verdict": "PASS",
                "target": refinery_name or "coder-1",
                "summary": f"{name}: reconciled tree is green",
                "evidence": ["oracle:pytest", "src/contract.py"],
            },
        )
        case.check(f"repair_lane_settled_{name.replace('-', '_')}", bool(settled.get("ok")), as_json(settled)[:300])

    for target in ("coder-1", "coder-2"):
        verdict = room.act(
            "verifier-gt",
            "hive_submit",
            {
                "outcome": "done",
                "verdict": "PASS",
                "target": target,
                "summary": f"{target}: candidate tree inspected and tested in a detached worktree",
                "evidence": ["oracle:pytest", "src/contract.py"],
            },
        )
        case.check(f"verdict_recorded_for_{target.replace('-', '_')}", bool(verdict.get("ok")), as_json(verdict)[:300])

    # ── the repaired merge now lands: all-or-nothing, and only now ────────────
    for row in bus.merge_queue_list(room.conn, room.scope_id):
        qid = int(row.get("queue_id") or row.get("id") or 0)
        if str(row.get("state") or "") != "applied" and qid > 0:
            bus.merge_queue_update(
                room.conn,
                qid,
                state="queued",
                resolution_summary="refinery: reconciled the combined tree on the integrate branch",
            )
    head_repaired = git(room.project, "rev-parse", "HEAD")
    repaired = loop_driver.integrate_scope_worktrees(
        room.conn, room.scope_id, bus_root=str(_bus_root(room)), project_root=str(room.project)
    )
    case.extras["repaired_integration"] = {
        "ok": bool(repaired.get("ok")),
        "applied": bool(repaired.get("applied")),
        "method": str(repaired.get("apply_method") or ""),
        "error_code": str(repaired.get("error_code") or ""),
        "landed_count": repaired.get("landed_count"),
    }
    case.check("repaired_tree_lands", bool(repaired.get("ok")) and bool(repaired.get("applied")), as_json(repaired)[:500])
    case.check("project_root_moved_only_after_the_repair", git(room.project, "rev-parse", "HEAD") != head_repaired, "project_root HEAD advanced")
    case.check(
        "landed_tree_is_the_reconciled_one",
        "value.lower()" in (room.project / "src" / "contract.py").read_text(encoding="utf-8"),
        (room.project / "src" / "contract.py").read_text(encoding="utf-8")[:200],
    )

