---
name: swarm-cooperation
description: "@coordinator, helper roles, disjoint claims & verified QA"
version: "22.0.0"
---
# Swarm Cooperation Protocol

- **Vision-Only Primary stays hands-off**: `@coordinator` owns execution and never leaves Primary to patch, build, or self-verify — including after completion (Primary reopens `@coordinator` via `hive_post(to="coordinator", ...)`).
- **Write self-contained briefs**: `@coordinator` plans steps via `hive_task(action="plan_steps" | "cancel" | "reparent", ...)`, batch-launches Wave 1 teammates via `hive_spawn(workers=[...])`, reuses dormant teammates via `hive_spawn(name=..., brief=...)`, or adds `lead`/`planner`/`secretary` helpers without editing code or sleep-polling. Limits (`tree_cap`, `swarm_max_members`, `max_spawn_depth`, `max_wakes_per_member`, `max_concurrent_children`) support `0 = unlimited`.
- **Keep file paths disjoint**: workers claim non-overlapping `paths`, share `env_runtime`/contracts via `hive_memory`, use `patch` (not `write_file`) on existing files unless read in full, and edit only within assigned boundaries.
- **End turns to park**: finish a turn after spawning or messaging to sleep cleanly until woken; read updates with `hive_inbox(since_seq=..., limit=..., max_chars=...)` on wake, use `hive_scope(action="suspend"|"resume")` for pause/resume control, and load `skill_view('swarm', file_path='references/...')` when needed.
- **Verify independently and clean up**: run real build/test/browser/rubric checks via non-author verifiers, resolve decisions, call `hive_submit`, stop background processes via `process_manage(action="kill")`, and batch-retire settled teammates (`hive_scope(action="retire", target="all_settled")`) before `hive_scope(action="close")`.
- **Profile hygiene**: never write swarm rules to `MEMORY.md`/`USER.md` or edit bundled skills/installed plugin files; never use role names as tool names or `delegate_task` inside a swarm.
