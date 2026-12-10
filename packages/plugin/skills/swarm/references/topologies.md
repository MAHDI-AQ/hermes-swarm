# Swarm Topologies & Team Sizing

Choose the smallest topology that gives independent ownership and an adversarial verification pass.

## Topology Presets (`default_topology` in `plugin.yaml`)

- **`hub_spoke`**: Dedicated `coordinator` fanning out independent specialists with direct hub reporting. Best for clean 2–4 way parallel tasks.
- **`workstream_pods`**: Dedicated `coordinator` + workstream `@lead` sub-swarms owning cohesive subsystems (`backend`, `frontend`, `docs`, `qa`). Best for larger multi-module builds.
- **`pipeline`**: Ordered stage DAG (`researcher` -> `architect` -> `coder` -> `verifier` -> `documenter`) wired via `depends_on` and `edges_json`.
- **`adversarial`**: Builder (`coder`/`strategist`) paired with independent `verifier`, `critic`, or `auditor` / `breaker` lanes (`hive_review`) for high-risk or contested changes.
- **`research_council`**: Multi-perspective `researcher` / `analyst` / `critic` panel synthesized by `synthesizer` / `briefer` for open-ended exploration and decision briefs.
- **`auto`** (default): Starts compact (`hub_spoke`) for small tasks and scales into `workstream_pods` / `adversarial` when work spans multiple independent boundaries or risk tiers.

## Cyclic `edges_json`, Integration & Limits

- **`hive_task` DAGs & Lifecycle**: Use `hive_task(action="plan_steps", ...)` to declare `depends_on` ordering and `edges` (`[{on: "fail", target: "coder", max_loops: 2}]`) for zero-turn QA->Fix cycles; adjust mid-flight with `hive_task(action="cancel" | "reparent", ...)`.
- **Canonical Spawning & Paging**: Batch-launch waves with `hive_spawn(workers=[...])`, inspect unread traffic safely with `hive_inbox(since_seq=..., limit=..., max_chars=...)`, and pause/resume cleanly with `hive_scope(action="suspend" | "resume")`.
- **Integrate without manual `ops`**: Call `hive_scope(action="integrate")` to fast-path merge `merge_queue` branches onto `swarm/<scope>/integrate` in Python; spawn `@refinery` only when conflicts occur.
- **Concurrency & Tree Limits (`0 = unlimited`)**: `max_concurrent_children` (default `16`, `0 = unlimited`), `tree_cap` (default `0 = unlimited`), `swarm_max_members` (default `0 = unlimited`), `max_spawn_depth` (default `0 = unlimited`), `max_wakes_per_member` (default `0 = unlimited`), `max_pair_bounces` (default `6`, `0 = unlimited`).

## Coordination Rules

1. **Disjoint `allowed_paths`**: Never assign overlapping writable globs to two `coder` lanes; coordinate shared interfaces via `hive_task` and `hive_post`.
2. **Event-driven turns**: Never run `sleep` loops in `terminal`; end your turn cleanly to wake on `hive_post` / `hive_submit`.
3. **One-line handoffs**: Keep `hive_post` updates concise (`scope`, `changed_files`, `checks_run`, `blocker`).
