---
name: swarm-cooperation
version: "13.1.0"
description: "Shared collaboration norms for session-bound multi-agent swarms across software, research, planning, design, writing, and ops: crisp briefs, disjoint paths, shared memory, versioned artifacts, peer review, and clean closure."
license: MIT
---

# Swarm Collaboration Norms

Inside a session-bound swarm, follow **`Runtime Hooks > Live SKILL.md & hive_* Schemas > older memory notes`** across software, research, planning, design, writing, and ops workstreams. Never pass a role name (`researcher`, `designer`, `coder`, `verifier`) as a tool name — always spawn via `hive_spawn(name=..., role=..., brief=...)`.

- **Use the 9 swarm tools directly:** `hive_spawn(name,role,brief,paths?,read_only?,workstream?,depends_on?)` | `hive_scope(action=status|retire|cancel|open|close,target?,force?,goal?,summary?)` | `hive_post(to,message,decision?,resolves?,attachments?)` | `hive_inbox(since_seq?,channel?,pinned_only?,thread_id?)` | `hive_submit(outcome,summary,target?,files?,evidence?,attachments?)` | `hive_memory(put|query|verify|retract)` | `hive_artifact(publish|list|fetch|slice|annotate)` | `hive_task(dag|claim|split|lease|checkpoint)` | `hive_review(open|critique|vote|resolve|status)`.
- **Write self-contained briefs:** Spawned teammates start in fresh sessions with zero prior chat context; include ownership, boundaries, domain constraints, and acceptance criteria inside `brief`.
- **Keep file paths disjoint & use `patch`:** Assign non-overlapping `paths` on `hive_spawn` (`read_only=True` for QA or research), or coordinate dynamic tasks and file leases with `hive_task(dag|claim|split|lease|checkpoint)` and `hive_post(..., grant_paths=[...])`. Use `patch(path, old_string, new_string)` to edit existing files (avoid `write_file` overwrites on already-created files).
- **Match specialists to the task:** Pick focused roles across engineering (`coder`, `debugger`, `security`, `perf`, `devops`, `refinery`), QA (`verifier`, `auditor`, `breaker`, `critic`), design/writing (`designer`, `documenter`, `editor`, `synthesizer`), research (`researcher`, `librarian`, `briefer`, `analyst`), and planning/ops (`coordinator`, `lead`, `architect`, `strategist`, `planner`, `secretary`, `chore`).
- **Share verified memory & artifacts:** Record session discoveries via `hive_memory(put|query|verify)` instead of duplicate probing, and share versioned diffs, screenshots, reports, or tables via `hive_artifact` or `attachments=[...]`. Inspect attached images with `vision_analyze` and diffs or files with `read_file` (never inspect internal swarm DBs or other sessions' directories directly).
- **Verify independently and clean up:** Keep coordinators out of builders' deliverables. Verify via `verifier`/`auditor`/`breaker`/`critic` or blinded `hive_review(open|critique|vote|resolve)` (`outcome="pass"|"fail"|"needs_info"` for reviewers, `"done"|"blocked"` for builders), shut down temporary browsers or servers, retire idle teammates via `hive_scope(action="retire", target="@name")`, and close or stop cleanly via `hive_scope(action="close"|"cancel", ...)`.
- **Post updates & tag only who acts next:** Post brief wave kickoffs or blockers on the board via `hive_post`, mention only whoever acts next, surface user-facing trade-offs via `hive_post(..., decision=True)` with `resolves`, and end your turn after assigning work or calling `hive_submit` so your session rests cleanly at zero draw.
