"""Row 9 — partial harvest: land the verified lanes, park the rest in the backlog."""

from __future__ import annotations

import json
from pathlib import Path

from ..harness import git, lifecycle, write_text
from .base import Case, as_json


def run(room, case: Case) -> None:
    write_text(room.project, "app.js", "export const a = 0;\n")
    write_text(room.project, "ui.md", "# UI\n\n- seed\n")
    write_text(room.project, "doc.md", "# Doc\n\n- seed\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    payload = room.launch("Add a math helper, a UI helper and a doc helper", paths=["app.js"], profile="P7")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P7")
    coders = [lane for lane in ((payload.get("team") or {}).get("lanes") or []) if str(lane).startswith("coder")]
    case.check("three_lanes", len(coders) >= 3, f"lanes={coders}")

    lane_paths = {coders[0]: ["app.js"], coders[1]: ["ui.md"], coders[2]: ["doc.md"]}
    for name in coders[:3]:
        room.lane(name, paths=lane_paths.get(name, ["app.js"]))

    room.write(coders[0], "app.js", "export const a = 1;\n")
    case.check("lane1_submit", bool(room.submit(coders[0], summary="a is 1", files=["app.js"]).get("ok")))
    room.write(coders[1], "ui.md", "# UI\n\n- button added\n")
    case.check("lane2_submit", bool(room.submit(coders[1], summary="ui notes added", files=["ui.md"]).get("ok")))
    room.write(coders[2], "doc.md", "# Doc\n\n- wip, waiting on design tokens\n")
    blocked = room.submit(
        coders[2],
        outcome="blocked",
        summary="needs the design tokens before this doc can be finished",
        files=["doc.md"],
    )
    case.check("lane3_blocked", not blocked.get("ok") or str(blocked.get("status")) in ("blocked", "waiting"), as_json(blocked)[:300])

    room.lane("verifier-1", role="verifier")
    for target in coders[:2]:
        verdict = room.act(
            "verifier-1",
            "hive_submit",
            {
                "outcome": "done",
                "verdict": "PASS",
                "target": target,
                "summary": f"{target} is verified",
                "evidence": ["oracle:builtin", "app.js"],
            },
        )
        case.check(f"verdict_{target}", bool(verdict.get("ok")), as_json(verdict)[:200])

    harvest = lifecycle.harvest_partial(room.conn, room.scope_id, reason="operator froze the doc lane")
    case.check("harvest_ok", bool(harvest.get("ok")), as_json(harvest)[:600])
    # A partial harvest cancels the scope: the run is terminal on purpose, with one lane parked
    # in the backlog. Closing it again would ask the close gate to bless work the operator chose
    # to defer, and its refusal is correct governance — not a production gap. The harness must
    # not force a close for teardown, so this row skips the close and asserts the terminal state.
    case.skip_close = True
    case.check("harvest_cancelled", bool(harvest.get("cancelled")), as_json({"cancelled": harvest.get("cancelled")}))
    landed = list(harvest.get("landed") or [])
    unverified = list(harvest.get("unverified") or [])
    case.check("two_lanes_landed", len(landed) >= 2, as_json(landed)[:400])
    # A lane that died before it produced a branch never reaches the merge queue, so the manifest
    # has to name it explicitly — otherwise the operator is never told which work is still owed.
    owed = [x for x in unverified if str(x.get("lane") or "") == coders[2]]
    case.check("branchless_lane_named", bool(owed), as_json(unverified)[:600])
    if owed:
        case.check(
            "branchless_lane_reason_typed",
            str((owed[0] or {}).get("queue_state") or "") == "no_branch" and "no branch" in str(owed[0].get("reason") or ""),
            as_json(owed[0])[:300],
        )
        case.check("branchless_lane_kept_its_step", int(owed[0].get("step_id") or 0) > 0, as_json(owed[0])[:200])
    case.extras["harvest"] = {
        "landed": [str(x.get("name") or x.get("lane") or x) for x in landed][:4],
        "unverified": [str(x.get("name") or x.get("lane") or x) for x in unverified][:6],
        "cancelled": bool(harvest.get("cancelled")),
    }

    app = (room.project / "app.js").read_text(encoding="utf-8")
    ui = (room.project / "ui.md").read_text(encoding="utf-8")
    case.check("verified_work_landed", "a = 1" in app and "button added" in ui, f"app.js={app.strip()!r} ui.md={ui.strip()!r}")
    doc_landed = (room.project / "doc.md").read_text(encoding="utf-8") if (room.project / "doc.md").exists() else ""
    if "wip" in doc_landed:
        case.gap(
            "the blocked lane's edit landed in the project root although its step was blocked: "
            "a lane with no provisioned worktree writes straight into the shared tree"
        )
    case.check("blocked_work_not_landed", "wip" not in doc_landed, f"doc.md={doc_landed.strip()[:80]!r}")

    manifest = harvest.get("manifest") or {}
    if not manifest:
        # The manifest is the artifact *body*; ``meta_json`` only carries the two counts.
        with __import__("contextlib").suppress(Exception):
            row = room.conn.execute(
                "SELECT body FROM artifacts WHERE scope_id=? AND name LIKE '%harvest%' ORDER BY id DESC LIMIT 1",
                (room.scope_id,),
            ).fetchone()
            manifest = json.loads(str(row["body"] or "{}")) if row else {}
    case.check("honest_manifest", bool(manifest), as_json(manifest)[:300])
    manifest_unverified = [item for item in (manifest.get("unverified") or []) if isinstance(item, dict)]
    case.check(
        "manifest_names_blocked_lane",
        any(str(item.get("lane") or "") == coders[2] for item in manifest_unverified),
        as_json(manifest_unverified)[:600],
    )
    # The scope is cancelled, not force-closed: state `closed`, closed by the cancel path.
    scope_row = room.conn.execute("SELECT state, closed_by FROM scopes WHERE scope_id=?", (room.scope_id,)).fetchone()
    scope_state = str((scope_row["state"] if scope_row else "") or "")
    scope_closed_by = str((scope_row["closed_by"] if scope_row else "") or "")
    case.check(
        "scope_cancelled",
        scope_state == "closed" and scope_closed_by == "cancelled",
        f"state={scope_state!r} closed_by={scope_closed_by!r}",
    )
    # The database is kept for inspection, and the scope row is still there to read it from.
    db_file = Path(str(room.db))
    case.check(
        "database_kept",
        db_file.is_file() and bool(scope_row),
        f"{db_file} exists={db_file.is_file()} row={bool(scope_row)}",
    )
