---
name: swarm-cooperation
description: "@coordinator, helper roles, disjoint claims & verified QA"
version: "15.0.0"
---
# Swarm Cooperation Protocol

- **Vision-Only Primary stays hands-off**: `@coordinator` owns execution and never leaves Primary to patch, build, or self-verify — including after completion (Primary reopens `@coordinator` via `hive_post(to="coordinator", ...)`).
- **Write self-contained briefs**: `@coordinator` delegates via `hive_spawn` (batch-launching Wave 1 teammates in one `hive_spawn(workers=[...])` call, plus `lead` sub-swarms, `planner`, or `secretary` helpers), never editing code or sleep-polling.
- **Keep file paths disjoint**: workers claim non-overlapping `paths`, query shared discoveries via `hive_memory(action="query")`, and edit only within assigned boundaries.
- **End turns to park**: finish a turn after spawning or messaging to sleep cleanly until woken; use `hive_inbox(wait=...)` only when immediate peer coordination is required.
- **Verify independently and clean up**: run real build/test/browser checks via non-author verifiers, resolve decisions, call `hive_submit`, shut down temporary browsers or servers, and retire teammates before `hive_scope(action="close")`.
- **Profile hygiene**: never write swarm rules to `MEMORY.md`/`USER.md` or edit bundled skills/installed plugin files; never use role names as tool names or `delegate_task` inside a swarm.
