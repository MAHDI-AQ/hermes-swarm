"""Row 8 — non-git undo: the folder comes back byte-for-byte, not approximately."""

from __future__ import annotations

import json

from ..harness import lifecycle, shadow_git, tree_fingerprint, write_text
from .base import Case, as_json

NOTES = "# Plan\n\n- one\n"
INDEX = "# Index\n\n- plan\n"


def run(room, case: Case) -> None:
    write_text(room.project, "notes.md", NOTES)
    write_text(room.project, "index.md", INDEX)
    write_text(room.project, "keep.txt", "keep me\n")
    # `.swarm/` is durable swarm metadata (excluded by shadow_git itself); this row
    # proves byte-exact restore of the user's project content.
    ignore = (".git", ".swarm")
    before = tree_fingerprint(room.project, ignore=ignore)
    case.check("pre_state_captured", len(before) >= 3, f"files={sorted(before)}")

    shadow = room.shadow_repo("undo")
    git_dir, work_tree = str(shadow.get("git_dir") or ""), str(shadow.get("work_tree") or "")
    snap = shadow_git.snapshot(git_dir, work_tree)
    base_tree = shadow_git.tree_sha(git_dir, work_tree)
    case.check("baseline_snapshot", bool(snap.get("ok")) and bool(base_tree), as_json(snap)[:300])
    case.check(
        "shadow_created_by_product",
        bool(shadow.get("ok")) and not shadow.get("prepared_directly"),
        as_json({k: shadow.get(k) for k in ("ok", "created", "error", "prepared_directly")})[:300],
    )

    room.launch("Rewrite notes.md and add summary/changelog files", paths=["notes.md", "summary.md", "changelog.md"], profile="P5")
    case.profile = "P5"
    room.lane("coder-1", role="coder")
    room.write("coder-1", "notes.md", "# Plan\n\n- one\n- two (swarm)\n")
    room.write("coder-1", "summary.md", "# Summary\n\nswarm-authored\n")
    (room.project / "index.md").unlink()  # the lane also deletes a file
    submit = room.submit("coder-1", summary="rewrote notes, added summary, dropped index", files=["notes.md", "summary.md"])
    case.check("submit_ok", bool(submit.get("ok")), as_json(submit)[:300])

    mid = tree_fingerprint(room.project, ignore=ignore)
    case.check("work_changed_the_folder", mid != before, f"files={sorted(mid)}")
    case.check("undo_has_something_to_do", bool(shadow_git.changed_paths(git_dir, work_tree)), "shadow sees a delta")

    room.lane("coder-2", paths=["changelog.md"])
    cl = room.write("coder-2", "changelog.md", "# Changelog\n\n- swarm pass\n")
    case.check("second_lane_write_ok", bool(cl.get("ok")), as_json(cl)[:200])
    case.check("second_lane_submit", bool(room.submit("coder-2", summary="changelog entry", files=["changelog.md"]).get("ok")), "changelog added")

    room.lane("verifier-1", role="verifier")
    room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "notes.md rewritten and summary.md added",
            "evidence": ["oracle:builtin", "app.js"],
        },
    )
    room.close_scope(summary="non-git undo row")

    undo = lifecycle.undo_scope_git(room.conn, room.scope_id)
    case.extras["undo_scope_git"] = {
        k: undo.get(k) for k in ("ok", "method", "restored", "shadow", "error", "error_code", "removed") if k in undo
    }
    # /swarm undo has to handle a plain folder: it routes to the scope's shadow repository and
    # restores byte-exactly, instead of answering "not a repo".
    case.check("undo_routed_to_shadow", bool(undo.get("ok")) and bool(undo.get("shadow")), as_json(undo)[:400])
    case.check("undo_method_shadow_restore", str(undo.get("method") or "") == "shadow-restore", str(undo.get("method")))
    case.check("undo_removes_added_paths", sorted(undo.get("removed") or []) == ["changelog.md", "summary.md"], as_json(undo.get("removed"))[:300])
    case.check("undo_reports_restored_paths", "index.md" in str(undo.get("paths") or []), as_json(undo.get("paths"))[:300])

    after = tree_fingerprint(room.project, ignore=ignore)
    case.check("exact_restore", after == before, f"added={sorted(set(after) - set(before))} removed={sorted(set(before) - set(after))}")
    case.check("content_bytes_identical", after == before, "sha256 per path compared")
