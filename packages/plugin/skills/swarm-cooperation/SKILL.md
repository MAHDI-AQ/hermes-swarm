---
name: swarm-cooperation
version: "10.0.0"
description: "Shared collaboration norms for active multi-agent swarms: self-contained briefs, disjoint file paths, rich attachments, blinded verification, and clean closure."
license: MIT
---

# Swarm Collaboration Norms

When working inside an active swarm, keep coordination lightweight, verifiable, and easy for teammates to act on.

- **Write self-contained briefs:** Every spawned teammate starts in a fresh session without prior chat history. Put what it owns, what to leave untouched, relevant context, constraints, and what finished looks like inside `brief`.
- **Keep file paths disjoint:** Assign non-overlapping `paths` on `hive_spawn` (`read_only=True` when zero edits are needed) instead of sharing output directories. Widen access deliberately via `hive_post(..., grant_paths=[...])` only when required.
- **Name lanes and reply in thread:** Name teammates by function (`api`, `ui`, `docs`, `verifier`, `breaker`), group work with `workstream`, follow up via `hive_post(to=..., message=..., reply_to=...)`, and use `hive_inbox(pinned_only=True | thread_id=...)` to catch up cleanly.
- **Share rich evidence and artifacts:** Attach screenshots, diffs, logs, and files directly via `hive_post(..., attachments=[...])` and `hive_submit(..., attachments=[...])`. Inspect shared vault images with `vision_analyze` and files or diffs with `read_file`.
- **Verify independently and clean up:** Keep coordinators out of builders' source files. Have an independent `verifier` or blinded `breaker` test deliverables (`outcome="pass"`, `"fail"`, or `"needs_info"`), shut down temporary browsers or servers, attach final evidence, retire completed teammates with `hive_scope(action="retire", target="@name")`, and have `@coordinator` close the scope cleanly via `hive_scope(action="close", summary=..., attachments=...)`.
- **Tag only who acts next:** Mention only the teammate or coordinator acting next, keep blockers clear via `hive_post(..., decision=True)` with `resolves`, and end your turn cleanly after assigning a wave or calling `hive_submit` so your session pauses automatically.
