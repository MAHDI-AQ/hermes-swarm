# Topologies, Workstreams & Claims

Use `hive_task(action='plan_steps')` to turn a goal into workstreams and steps, then `hive_spawn` to cast teammates. Pick the smallest topology that fits the coupling:

- `solo` for one lane; `sequential` for ordered handoffs; `parallel` / `fanout_gather` for disjoint files.
- `hierarchical` / `pyramid` adds `@lead` pods per workstream; `router` sends one request to the best specialist.
- `generator_critic`, `iterative_refinement` and `handoff` fit quality loops and baton passes.
- `group_chat`, `magentic` and `blackboard` fit open-ended research and shared-fact boards.

Rules:
1. Split work by file/symbol coupling so lanes never edit the same paths. Claim paths with `hive_task(action='lease', paths=[...])` before editing; check claims with `hive_task(action='dag')`.
2. A workstream has one `@lead` and disjoint workers. Parallel workers need explicit contracts in `hive_memory` (interfaces, ports, schemas) before they start.
3. Statuses flow `pending -> active -> done/failed`; partially integrate a finished workstream with `hive_scope(action='integrate')` (or `/swarm harvest`) when other lanes are still running.
4. Cast helpers (`briefer`, `secretary`, `chore`, `toolsmith`) only when a lane is blocked or needs a small stateless task.

Anti-patterns: spawning two builders on the same file without a claim; sequential chains for independent work; extra topology layers that add latency without reducing risk.
