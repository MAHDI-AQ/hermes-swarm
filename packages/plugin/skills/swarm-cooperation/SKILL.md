---
name: swarm-cooperation
description: Coordinator and teammate collaboration protocol for self-contained briefs, disjoint file claims, helper roles, and verified swarm delivery.
version: "14.0.0"
---
# Swarm Cooperation Protocol

- **Vision-Only Primary stays hands-off**: `@coordinator` owns execution and never leaves Primary to patch, build, or self-verify — including after completion (Primary reopens `@coordinator` via `hive_post(to="coordinator", ...)`).
- **Write self-contained briefs**: `@coordinator` delegates execution via `hive_spawn` (and uses `lead` sub-swarms, `planner`, or `secretary` helpers on large builds), never editing files or sleep-polling.
- **Keep file paths disjoint**: workers claim non-overlapping `paths` and edit only within assigned boundaries using `hive_memory` for shared discoveries.
- **End turns to park**: finish a turn after spawning or messaging to sleep cleanly until woken; use `hive_inbox(wait=...)` only when immediate peer coordination is required.
- **Verify independently and clean up**: run real build/test/browser checks via non-author verifiers, resolve decisions, call `hive_submit`, shut down temporary browsers or servers, and retire teammates before `hive_scope(action="close")`.
- **Profile hygiene**: never write swarm rules to `MEMORY.md`/`USER.md` or edit bundled skills/installed plugin files; never use role names as tool names or `delegate_task` inside a swarm.
