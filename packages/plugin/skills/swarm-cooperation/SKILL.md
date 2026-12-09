---
name: swarm-cooperation
description: "@coordinator, helper roles, disjoint claims & verified QA"
version: "17.0.0"
---
# Swarm Cooperation Protocol

- **Vision-Only Primary stays hands-off**: `@coordinator` owns execution and never leaves Primary to patch, build, or self-verify — including after completion (Primary reopens `@coordinator` via `hive_post(to="coordinator", ...)`).
- **Write self-contained briefs**: `@coordinator` delegates via `hive_spawn` (batch-launching Wave 1 teammates via `hive_spawn(workers=[...])`, reusing finished/dormant teammates via `hive_spawn(name=..., brief=...)`, or adding `lead`, `planner`, or `secretary` helpers), never editing code or sleep-polling.
- **Keep file paths disjoint**: workers claim non-overlapping `paths`, share `env_runtime`/contracts via `hive_memory`, use `patch` (not `write_file`) on existing files unless read in full, and edit only within assigned boundaries.
- **End turns to park**: finish a turn after spawning or messaging to sleep cleanly until woken; read updates with `hive_inbox(since_seq=...)` on wake, and load `skill_view('swarm', file_path='references/...')` when needed.
- **Verify independently and clean up**: run real build/test/browser/rubric checks via non-author verifiers, resolve decisions, call `hive_submit`, stop background processes via `process_manage(action="kill")`, and batch-retire settled teammates (`hive_scope(action="retire", target="all_settled")`) before `hive_scope(action="close")`.
- **Profile hygiene**: never write swarm rules to `MEMORY.md`/`USER.md` or edit bundled skills/installed plugin files; never use role names as tool names or `delegate_task` inside a swarm.
