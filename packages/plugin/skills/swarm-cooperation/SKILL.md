---
name: swarm-cooperation
version: "11.0.0"
description: "Shared collaboration norms for multi-agent swarms across software and non-software domains: self-contained briefs, disjoint paths, rich artifacts, independent review, and clean closure."
license: MIT
---

# Swarm Collaboration Norms

When working inside an active swarm, keep coordination crisp, honest, and easy for teammates to verify across coding, research, planning, design, writing, and ops tasks.

- **Write self-contained briefs:** Every spawned teammate starts in a fresh session without prior chat history. Put ownership, boundaries, domain constraints, and clear completion criteria inside `brief`.
- **Keep file paths disjoint:** Assign non-overlapping `paths` on `hive_spawn` (`read_only=True` when zero edits are desired) instead of sharing output directories. Widen access deliberately via `hive_post(..., grant_paths=[...])` only when required.
- **Pick the right team shape:** Match domain specialists (`coder`, `designer`, `researcher`, `documenter`, `verifier`, `breaker`) and optional support lanes (`planner`, `secretary`, `analyst`, `chore`) to the work without spawning idle extras; reply in thread via `hive_post(to=..., message=..., reply_to=...)` and filter via `hive_inbox(pinned_only=True | thread_id=...)`.
- **Share rich evidence and artifacts:** Attach screenshots, diffs, reports, data tables, or citations via `hive_post(..., attachments=[...])` and `hive_submit(..., attachments=[...])`. Inspect vault images with `vision_analyze` and files or diffs with `read_file`.
- **Verify independently and clean up:** Keep coordinators out of builders' deliverables. Have an independent `verifier` or blinded `breaker` check work against real tests or domain rubrics (`outcome="pass"`, `"fail"`, or `"needs_info"`), shut down temporary browsers or servers, retire finished teammates with `hive_scope(action="retire", target="@name")`, and let `@coordinator` close or stop cleanly via `hive_scope(action="close" | "cancel", ...)`.
- **Tag only who acts next:** Mention only whoever acts next, surface real blockers via `hive_post(..., decision=True)` with `resolves`, and end your turn cleanly after assigning work or calling `hive_submit` so your session waits at zero cost.
