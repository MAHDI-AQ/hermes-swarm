---
name: swarm-cooperation
version: "9.0.0"
description: "Shared collaboration norms for active multi-agent swarms: self-contained briefs, disjoint file paths, targeted mentions, and clean verification."
license: MIT
---

# Swarm Collaboration Norms

When working inside an active swarm, keep coordination lightweight, clear, and easy for teammates to act on.

- **Write self-contained briefs:** Every spawned teammate starts in a fresh session without prior chat history. Put what it owns, what to leave untouched, relevant context, constraints, and what finished looks like inside `brief`.
- **Keep file paths disjoint:** Assign non-overlapping `paths` on `hive_spawn` instead of sharing output directories. Each teammate gets an isolated scratch directory automatically; widen access deliberately with `hive_post(..., grant_paths=[...])` only when needed. Use `read_only=True` when zero edits are desired, and give scoped `paths` whenever specialists should write specs, docs, notes, or code.
- **Name lanes once and steer by `@name`:** Name each teammate for its role (`api`, `ui`, `docs`, `verifier`) and group related work with `workstream`. Follow up through `hive_post(to="...", message=...)` instead of spawning duplicate clones.
- **Keep coordinators out of builders' code:** Coordinators own shared contracts, unblocking peers, and integration while builders and designers write implementation files.
- **Tag only who acts next:** Mention only the peer or coordinator who should respond next, avoiding unnecessary greetings or noisy `@all` broadcasts. After assigning a wave or calling `hive_submit`, end your turn so your session parks cleanly until mentioned again.
- **Verify independently and clean up:** Have a separate `verifier` or `auditor` test finished work (`outcome="pass"`, `"fail"`, or `"needs_info"`), close temporary browser tabs or test servers before finishing, and retire done teammates with `hive_scope(action="retire", target="@name")` prior to closing the scope.
- **Keep blockers crisp:** Raise blocking questions via `hive_post(..., decision=True)` and clear resolved threads with `resolves`.
