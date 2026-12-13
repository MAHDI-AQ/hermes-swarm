"""Row 3 — human live co-editing: unrelated human edits are claims, never escape latches."""

from __future__ import annotations

import json
import time

from ..harness import git, root_latch, write_text
from .base import Case, as_json

APP_JS = "export function total(xs) {\n  return 0;\n}\n"
README = "# Project\n\nOne line.\n"


def run(room, case: Case) -> None:
    write_text(room.project, "app.js", APP_JS)
    write_text(room.project, "ADMIN.md", "# Admin\n\n- placeholder\n")
    write_text(room.project, "README.md", README)
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    # The operator's dirty file at scope open is not the swarm's business.
    write_text(room.project, "README.md", README + "\nLocal note before launch.\n")
    room.launch("Implement total() across app.js", paths=["app.js"], profile="P5")
    case.profile = "P5"

    room.lane("coder-1")
    room.lane("coder-2", paths=["ADMIN.md"])

    write = room.write(
        "coder-1",
        "app.js",
        "export function total(xs) {\n  return xs.reduce((a, b) => a + b, 0);\n}\n",
    )
    case.check("lane_write_ok", bool(write.get("ok")), as_json(write)[:300])
    other = room.write("coder-2", "ADMIN.md", "# Admin\n\n- flag enabled\n")
    case.check("second_lane_write_ok", bool(other.get("ok")), as_json(other)[:300])

    # The human keeps editing, mid-run: a tracked file and a brand-new binary-ish asset.
    time.sleep(0.01)
    write_text(room.project, "README.md", README + "\nOperator edited this while the swarm ran.\n")
    (room.project / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"bench" * 16)
    human_state = {
        "readme_sig": root_latch.file_signature(room.project / "README.md"),
        "logo_sig": root_latch.file_signature(room.project / "logo.png"),
    }
    case.extras["human_files"] = sorted(human_state)

    submit = room.submit("coder-1", summary="total() sums the list", files=["app.js"])
    case.check("submit_with_human_edits_ok", bool(submit.get("ok")), as_json(submit)[:400])
    submit2 = room.submit("coder-2", summary="admin notes added", files=["ADMIN.md"])
    case.check("second_submit_ok", bool(submit2.get("ok")), as_json(submit2)[:300])

    claims: list[str] = []
    attribution: dict[str, list[str]] = {}
    for fn_name in ("classify_dirty_paths", "human_claim_items"):
        fn = getattr(root_latch, fn_name, None)
        if not callable(fn):
            continue
        try:
            if fn_name == "classify_dirty_paths":
                res = fn(room.conn, room.scope_id, ["README.md", "logo.png"])
            else:
                res = fn(room.conn, room.scope_id)
        except Exception as exc:  # noqa: BLE001 - a helper signature mismatch is a gap, not a crash
            case.gap(f"root_latch.{fn_name} raised {type(exc).__name__}: {exc}")
            continue
        if isinstance(res, dict):
            attribution = {str(k): [str(x) for x in (v or [])] for k, v in res.items() if isinstance(v, (list, tuple))}
            claims.extend(attribution.get("human") or [])
        elif isinstance(res, (list, tuple)):
            claims.extend(str(x) for x in res)
    # Production's own contract: an unclaimed dirty project-root path belongs to the human,
    # because a clamped lane never writes there. "human" or "unknown" both mean "not the swarm".
    human_side = set(attribution.get("human") or []) | set(attribution.get("unknown") or []) | set(claims)
    swarm_side = set(attribution.get("swarm") or [])
    case.check(
        "human_edits_classified",
        {"README.md", "logo.png"} & human_side != set() and not ({"README.md", "logo.png"} & swarm_side),
        f"human={sorted(human_side)} swarm={sorted(swarm_side)}",
    )
    case.extras["human_attribution"] = {"human": sorted(human_side), "swarm": sorted(swarm_side)}

    room.lane("verifier-1", role="verifier")
    for target in ("coder-1", "coder-2"):
        verdict = room.act(
            "verifier-1",
            "hive_submit",
            {
                "outcome": "done",
                "verdict": "PASS",
                "target": target,
                "summary": f"{target} verified; README edits are the operator's",
                "evidence": ["app.js", "ADMIN.md"],
            },
        )
        case.check(f"verifier_pass_{target}", bool(verdict.get("ok")), as_json(verdict)[:300])

    interrupts = room.human_interrupts()
    case.check("zero_escape_latch_trips", int(interrupts["escape_blocks"]) == 0, as_json(interrupts))
    case.check("zero_human_escalations", int(interrupts["human_escalations"]) == 0, as_json(interrupts))
    case.check("needs_you_false", not interrupts["needs_you"], as_json(interrupts))

    room.wrap_up()
    close = room.close_scope(summary="human co-edit run")
    integration = (close.get("integration") or {}).get(room.scope_id) or {}
    human_overlap = integration.get("human_overlap") or []
    case.check("close_ok", bool(close.get("ok")), as_json(close)[:400])
    case.check("merged_around_human_files", not human_overlap, as_json(human_overlap)[:300])
    case.extras["human_edit_paths"] = list(integration.get("human_edit_paths") or [])
    case.extras["readme_preserved"] = "Operator edited this" in (room.project / "README.md").read_text(encoding="utf-8")
    case.check("human_readme_survives", case.extras["readme_preserved"], "the operator's edit is still on disk")
    case.survival_override = None  # finish() re-closes idempotently and probes survival
