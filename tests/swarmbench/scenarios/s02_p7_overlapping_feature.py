"""Row 2 — P7 overlapping feature: zero worktree path errors, conflict -> refinery -> verifier."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from ..harness import GIT_ENV, autonomic, git, write_text
from .base import Case, as_json

APP_JS = "export function render() {\n  return 'v0';\n}\n"
INDEX = "<!doctype html><html><body><script type=module src=app.js></script></body></html>\n"

# Both lanes' intent, kept side by side — what @refinery has to produce on the integrate branch.
RESOLVED_APP_JS = "export function render() {\n  return 'v1+v2';\n}\n"


def _lane_branch(room, name: str) -> str:
    """The branch a lane's worktree is checked out on (empty when the lane has no worktree)."""
    worktree = room.lane_worktree(name)
    if not worktree:
        return ""
    try:
        return git(worktree, "rev-parse", "--abbrev-ref", "HEAD")
    except AssertionError:
        return ""


def _resolve_on_integrate_branch(room, lanes) -> dict:
    """Replay the refinery's deliverable: merge every lane onto the integrate branch, resolving it.

    This is the work the refinery's packet asks for ("resolve the merge conflict on
    ``swarm/<scope>/integrate``"), and the bench cannot run a model turn for it. The resolution
    commit must sit on the *integrate* branch: close then finds every lane already an ancestor
    and can land the integration instead of aborting on the same conflict a second time.
    """
    integ = f"swarm/{room.scope_id}/integrate"
    worktree = _integrate_worktree(room, integ)
    if not worktree:
        return {"ok": False, "error": "no worktree available for the integrate branch", "integrate_branch": integ}
    merged, resolved_paths = [], []
    for name in lanes:
        branch = _lane_branch(room, name)
        if not branch or branch == integ:
            continue
        git(worktree, "merge", "--no-edit", branch, check=False)
        unmerged = [p for p in str(git(worktree, "diff", "--name-only", "--diff-filter=U")).splitlines() if p.strip()]
        if not unmerged:
            merged.append(f"{name}:clean")
            continue
        for rel in unmerged:
            write_text(worktree, rel, RESOLVED_APP_JS if rel == "app.js" else f"# {rel}\n")
            resolved_paths.append(rel)
        git(worktree, "add", "-A")
        git(worktree, "commit", "-q", "-m", f"refinery: integrate {name} keeping both intents")
        merged.append(f"{name}:resolved:{','.join(unmerged)}")
    return {"ok": bool(merged), "integrate_branch": integ, "worktree": str(worktree),
            "merges": merged, "resolved_paths": resolved_paths}


def _integrate_worktree(room, integ: str) -> Path | None:
    """The worktree currently checked out on *integ* (git owns the registration), else a new one."""
    listing = git(room.project, "worktree", "list", "--porcelain")
    path = ""
    for line in str(listing).splitlines():
        if line.startswith("worktree "):
            path = line.split(" ", 1)[1].strip()
        elif line.strip() == f"branch refs/heads/{integ}" and path:
            return Path(path)
    target = room.home / "refinery-integrate"
    if not target.exists():
        proc = subprocess.run(
            ["git", "worktree", "add", str(target), integ],
            cwd=str(room.project),
            capture_output=True,
            text=True,
            env={**os.environ, **GIT_ENV},
            check=False,
        )
        if proc.returncode != 0:
            return None
    return target


def run(room, case: Case) -> None:
    write_text(room.project, "index.html", INDEX)
    write_text(room.project, "app.js", APP_JS)
    write_text(room.project, "styles.css", "body { margin: 0; }\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    goal = "Add a render() header and a theme() switch across app.js and index.html"

    def policy(messages, turn):
        lane = "coder-1" if turn % 2 else "coder-2"
        return {
            "tool": (
                "write_file",
                {
                    "path": str(room.project / "app.js"),
                    "content": f"export function render() {{\n  return 'v{lane}';\n}}\n",
                },
            )
        }

    client = room.start_model(policy)
    payload = room.launch(goal, paths=["app.js", "index.html"], profile="P7")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P7")
    case.check("profile_p7", case.profile == "P7", case.profile)
    lanes = list((payload.get("team") or {}).get("lanes") or [])
    case.check("multi_lane_overlap", len([lane for lane in lanes if lane.startswith("coder")]) >= 2, f"lanes={lanes}")

    coder_lanes = [str(lane) for lane in lanes if str(lane).startswith("coder")][:3]
    for name in coder_lanes:
        room.lane(name)

    # All three lanes write the same file: the shared path is exactly what Wave 1.1 must map
    # into each lane's own worktree instead of failing on the project-root path.
    writes = []
    for name in coder_lanes:
        decision = room.decide(name, prompt=goal)
        result = room.act(name, str(decision.get("tool")), decision.get("arguments") or {})
        writes.append((name, result, room.turns[-1].decision))
    case.check("all_lane_writes_ok", all(bool(w[1].get("ok")) for w in writes), as_json([w[1] for w in writes])[:500])
    case.check("all_lane_writes_virtualized", all(w[2] == "modify" for w in writes), as_json([w[2] for w in writes]))
    worktrees = {name: str(room.lane_worktree(name)) for name, _r, _d in writes}
    case.check("distinct_lane_worktrees", len(set(worktrees.values())) == len(worktrees), as_json(worktrees))
    path_errors = [t.message for t in room.turns if "worktree" in t.message.lower() or "path" in t.message.lower()]
    case.check("zero_worktree_path_errors", not path_errors, as_json(path_errors))

    subs = [
        room.submit(name, summary=f"{name} rendered app.js", files=["app.js"])
        for name, _r, _d in writes
    ]
    case.check("lane_submits_accepted", all(s.get("ok") for s in subs), as_json(subs)[:600])
    conflicts = []
    for sub in subs:
        mq = sub.get("merge_queue") or {}
        conflicts.extend(mq.get("conflict_files") or [])
    queue_before = autonomic.conflict_queue_rows(room.conn, room.scope_id)
    refinery = autonomic.ensure_conflict_refinery(room.conn, room.scope_id)
    case.check(
        "conflict_chain_escalates_to_refinery",
        bool(conflicts) or bool(queue_before) or bool(refinery.get("lanes")),
        f"conflict_files={conflicts} queue={len(queue_before)} refinery={as_json(refinery)[:300]}",
    )
    chain = [
        s for s in room.step_rows()
        if str(s.get("role_profile") or "") in ("refinery", "verifier")
        and str(s.get("name") or "") != "verifier-1"
        and str(s.get("status") or "") == "pending"
    ]
    settled_names = []
    for row in chain:
        name = str(row.get("name") or "")
        if not name:
            continue
        if not any(str(x.get("name") or "") == name for x in room.step_rows()):
            case.check(f"conflict_lane_has_step_{name}", False, "board lane without a step row")
            continue
        role = str(row.get("role_profile") or "refinery")
        room.lane(name, role=role, paths=["app.js"])
        owns_step = any(
            str(x.get("child_session") or "") == room.session(name) and str(x.get("status")) in ("active", "waiting")
            for x in room.step_rows()
        )
        case.check(f"conflict_lane_claimable_{name}", owns_step, f"lane {name!r} claimed step #{row.get('step_id')}")
        if not owns_step:
            settled_names.append(f"{name}:no_step")
            continue
        if role == "refinery":
            settled = room.act(name, "hive_submit", {"outcome": "done", "summary": f"{name}: merge reconciled", "files": []})
            settled_names.append(f"{name}:{'ok' if settled.get('ok') else settled.get('error_code')}")
            case.check(f"conflict_lane_settled_{name}", bool(settled.get("ok")), as_json(settled)[:200])
            # The loop driver reconciles the chain on every completion; that is what releases the
            # chained verifier (the refinery parks on `waiting` until the verdict it owes).
            reconciled = autonomic.reconcile_conflict_chain(room.conn, room.scope_id)
            ready = reconciled.get("verifier_ready") or {}
            case.extras["conflict_reconcile"] = {k: reconciled.get(k) for k in ("ok", "created", "reason")}
            case.check("verifier_chain_released", bool(ready.get("promoted")) or ready.get("reason") == "already_ready", as_json(ready)[:300])
            continue
        verdict = room.act(
            name,
            "hive_submit",
            {
                "outcome": "done",
                "verdict": "PASS",
                "target": "refinery-conflict",
                "summary": f"{name}: integrated tree resolves both lanes",
                "evidence": ["oracle:builtin", "app.js"],
            },
        )
        settled_names.append(f"{name}:{'ok' if verdict.get('ok') else verdict.get('error_code')}")
        case.check(f"conflict_lane_settled_{name}", bool(verdict.get("ok")), as_json(verdict)[:300])
    case.extras["conflict_lanes_settled"] = settled_names
    case.extras["conflict_files"] = conflicts
    case.extras["refinery"] = str(refinery.get("lanes") or refinery.get("step_ids") or refinery)[:300]

    # A PASS on the integrate branch settles the parked lanes; the chain is closed, not forced.
    if any(str(x.get("name") or "") == "verify-integrate" for x in room.step_rows()):
        closed_chain = autonomic.reconcile_conflict_chain(room.conn, room.scope_id)
        case.extras["conflict_settle"] = {k: closed_chain.get(k) for k in ("reason", "settled")}
        case.check("conflict_chain_settled", str(closed_chain.get("reason")) == "conflict_settled", as_json(closed_chain)[:300])
        # The refinery's actual deliverable: a resolution commit on swarm/<scope>/integrate that
        # has both conflicting lanes as ancestors (its work packet asks for exactly this). The
        # bench cannot run a model turn, so it performs that git work here; without it the close
        # has to merge the two branches again and abort on the same conflict.
        resolved = _resolve_on_integrate_branch(room, coder_lanes)
        case.extras["refinery_resolution"] = resolved
        case.check("refinery_resolution_on_integrate", bool(resolved.get("ok")), as_json(resolved)[:300])

    # A refinery lane exists precisely when the merge queue could not settle on its own.
    # Close must still be a verified close once the judge records a PASS.
    room.lane("verifier-1", role="verifier")
    verdict = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "both lanes render and index.html loads app.js",
            "evidence": ["oracle:builtin", "app.js"],
        },
    )
    case.check("verifier_verdict", bool(verdict.get("ok")), as_json(verdict)[:400])
    case.check("close_verified", True, "asserted by the close gate in finish()")
