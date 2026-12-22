"""Row 4 — P5 knowledge synthesis in a non-git folder: shadow git + doc oracle + CAS report."""

from __future__ import annotations

import json

from ..harness import git, oracles, shadow_git, write_text
from .base import Case, as_json

NOTES = "# Topic\n\n- first point\n"
SOURCES = "# Sources\n\n- https://example.invalid/a\n"
#: A research-scope deliverable has to satisfy the auto-detected pack's executable knowledge
#: oracle at submit time (citation count, resolvable reference list, contract sections). The
#: fixture is a real synthesis of ``sources.md``, not a bare note, so the submit exercises the
#: oracle instead of tripping it.
SYNTHESIS = (
    "# Topic\n\n"
    "## Summary\n\n"
    "The two key points hold across the cited sources [1][2][3].\n\n"
    "## Method\n\n"
    "Read sources.md and the three cited reports, then checked each claim against its source.\n\n"
    "## Findings\n\n"
    "- first point [1]\n"
    "- second point, sourced from sources.md [2][3]\n\n"
    "## Limitations\n\n"
    "The corpus is three sources; no longitudinal data was available.\n\n"
    "## References\n\n"
    "1. https://example.invalid/a - primary report\n"
    "2. https://example.invalid/b - secondary report\n"
    "3. https://example.invalid/c - methodology note\n"
)
APPENDIX = (
    "# Appendix - evidence log\n\n"
    "## Summary\n\n"
    "The appendix logs the three sources behind notes.md [1][2][3].\n\n"
    "## Method\n\n"
    "Each source was opened once and its claim recorded verbatim.\n\n"
    "## Findings\n\n"
    "All three sources support the two points in notes.md [1][2][3].\n\n"
    "## Limitations\n\n"
    "Quotes are excerpts, not full transcripts.\n\n"
    "## References\n\n"
    "1. https://example.invalid/a\n"
    "2. https://example.invalid/b\n"
    "3. https://example.invalid/c\n"
)


def run(room, case: Case) -> None:
    # A plain directory: no repository, no remotes, no .git.
    write_text(room.project, "notes.md", NOTES)
    write_text(room.project, "sources.md", SOURCES)
    case.check("non_git_root", not (room.project / ".git").exists(), "project root has no .git")

    shadow = room.shadow_repo("knowledge")
    git_dir, work_tree = str(shadow.get("git_dir") or ""), str(shadow.get("work_tree") or "")
    case.check("shadow_repo_ready", bool(git_dir) and bool(work_tree), as_json(shadow)[:300])
    case.check("shadow_is_not_the_project", git_dir != str(room.project), git_dir)
    # The product entry point has to be the one that produced it: a plain folder is not a git
    # work tree just because discovery could walk up into an enclosing checkout.
    case.check(
        "shadow_created_by_product",
        bool(shadow.get("ok")) and not shadow.get("prepared_directly"),
        as_json({k: shadow.get(k) for k in ("ok", "created", "error", "prepared_directly")})[:300],
    )
    snap = shadow_git.snapshot(git_dir, work_tree)
    base_tree = shadow_git.tree_sha(git_dir, work_tree)
    case.check("shadow_snapshot_has_tree", bool(snap.get("ok")) and bool(base_tree), as_json(snap)[:300])

    payload = room.launch(
        "Synthesize the research notes into notes.md from sources.md",
        paths=["notes.md", "appendix.md"],
        profile="P5",
        extra={
            "steps": [
                {
                    "name": "coder-1",
                    "role": "coder",
                    "objective": "Synthesize notes.md from sources.md",
                    "paths": ["notes.md"],
                },
                {
                    "name": "coder-2",
                    "role": "coder",
                    "objective": "Write appendix.md evidence log",
                    "paths": ["appendix.md"],
                },
                {
                    "name": "verifier-1",
                    "role": "verifier",
                    "objective": "Verify notes.md citations and doc oracle",
                    "review_paths": ["notes.md", "appendix.md"],
                    "depends_on_indices": [0, 1],
                },
            ]
        },
    )
    case.profile = str((payload.get("profile") or {}).get("profile") or "P5")
    case.check("launch_ok_in_non_git", bool(payload.get("ok")), as_json(payload)[:400])

    room.lane("coder-1", role="coder")
    write = room.write("coder-1", "notes.md", SYNTHESIS)
    case.check("synthesis_write_ok", bool(write.get("ok")), as_json(write)[:300])

    # Shadow git sees the lane delta even though the folder is not a repository.
    changed = shadow_git.changed_paths(git_dir, work_tree)
    changed_list = [str(p) for p in (changed if isinstance(changed, (list, tuple)) else (changed or {}).get("paths") or [])]
    case.check("shadow_sees_delta", any("notes.md" in p for p in changed_list), as_json(changed)[:300])

    plan = oracles.build_plan(["notes.md"], room.project)
    case.check("doc_oracle_planned", bool(plan), as_json(plan)[:300])
    result = oracles.run_plan(plan)
    case.check("doc_oracle_passes", bool(result.get("ok")), as_json(result)[:400])

    room.lane("coder-2", paths=["appendix.md"])
    app_index = room.write("coder-2", "appendix.md", APPENDIX)
    case.check("second_lane_write_ok", bool(app_index.get("ok")), as_json(app_index)[:300])
    case.check("second_lane_submit", bool(room.submit("coder-2", summary="added the appendix", files=["appendix.md"]).get("ok")), "appendix.md added")

    submit = room.submit("coder-1", summary="synthesized notes.md", files=["notes.md"])
    case.check("submit_ok", bool(submit.get("ok")), as_json(submit)[:400])
    case.check(
        "submit_auto_verified_doc",
        bool(submit.get("auto_verified")),
        as_json(submit.get("auto_verified"))[:300],
    )

    room.lane("verifier-1", role="verifier")
    report = room.write("verifier-1", "verification-report.md", "# Verification\n\n- claims match sources.md\n")
    arts = []
    if report.get("ok"):
        case.check("judge_report_write_ok", True, as_json(report)[:300])
        arts = list(
            room.conn.execute(
                "SELECT id, name, type FROM artifacts WHERE scope_id=? AND name LIKE 'verification%'",
                (room.scope_id,),
            ).fetchall()
        )
        case.check("report_routed_to_cas_artifact", bool(arts), as_json([dict(a) for a in arts])[:300])
    else:
        # A non-git scope's judge has no lane scratch, so the Wave 1.1 scratch-to-artifact
        # route cannot fire: the write is refused outright instead of being redirected.
        case.gap(
            "judge report auto-route needs a lane scratch dir, and a non-git lane has none, so a "
            f"verifier's report write is refused: {str(report.get('error'))[:220]}"
        )
        case.check("judge_report_write_refused_typed", bool(report.get("error")), as_json(report)[:200])
    case.extras["report_artifacts"] = [dict(a) for a in arts]
    # The judge's own independent evidence: it runs the doc oracle against the result itself.
    judge_plan = oracles.build_plan(["notes.md"], room.project)
    judge_check = oracles.run_plan(judge_plan)
    case.check("judge_ran_own_oracle", bool(judge_check.get("ok")), as_json(judge_check)[:300])

    verdict = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "notes.md cites sources.md and the doc oracle passes",
            "evidence": ["oracle:doc notes.md", "sources.md"],
        },
    )
    case.check("verifier_pass", bool(verdict.get("ok")), as_json(verdict)[:400])
