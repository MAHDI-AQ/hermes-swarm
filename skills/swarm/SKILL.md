---
name: swarm
description: Native multi-agent swarm orchestration over Hermes delegation with scaling topologies and dual workspace isolation
version: "1.0.0"
---
# Hermes Swarm Orchestration

Use Hermes Swarm to coordinate parallel specialist workers on multi-part software engineering, research, audit, and document workflows without duplicating Hermes core delegation or breaking prompt-cache prefixes.

## Core Workflow

1. **Plan (`swarm_plan`)**: Decompose the goal into disjoint work packets with explicit `worker_id`, `role`, `goal`, `owned_paths`, and `read_only_paths`. `swarm_plan` reads `M = delegation.max_concurrent_children` as the single source of truth for concurrency and selects either a flat 1-tier wave (`M <= 12`) or a proportional 2-tier pyramid (`M > 12`, `@coordinator -> @lead -> @worker`) bounded by `max_swarm_depth` and `max_total_packets_per_run`.
2. **Dispatch (`swarm_dispatch`)**: Provision isolated workspaces (`.swarm/worktrees/<run_id>/<worker_id>` for Git repositories, or scoped/copied `.swarm/workspaces/<run_id>/<worker_id>` for non-Git directories without running `git init`) and generate ready-to-call `delegate_task` task payloads.
3. **Delegate (`delegate_task`)**: Invoke Hermes native `delegate_task` with the generated payloads. When `advanced-delegation` is active, `swarm_dispatch` populates per-task `option` (`model_map`) or `profile` (`profile_routes`) from `role_routes`, and omits routing fields cleanly when running standalone.
4. **Submit (`swarm_submit`)**: Each worker reports a schema-validated `WorkPacketResult` (`status`, `summary`, `changed_files`, `produced_artifacts`, `verification`, `risks_or_blockers`, `artifact_report_path`). Parent yields are compacted to at most 600 tokens while full reports spill to `.swarm/artifacts/<run_id>/<worker_id>.md`.
5. **Integrate (`swarm_integrate`)**: Run dry-run conflict detection (`git merge-tree` for Git worktrees or SHA-256 manifest drift checks for non-Git workspaces) before applying changes and pruning temporary workspaces.
6. **Control (`swarm_control` & Slash Commands)**: Inspect progress via `swarm_status` or `/swarm-status`, pause/resume via `/swarm-pause` and `/swarm-resume`, and stop cleanly via `/swarm-stop` (preserving completed packets).

## Prompt-Cache & Resilience Invariants

- Keep the static `[tools + system]` prefix byte-identical across turns and sibling workers; dynamic per-turn swarm state is injected exclusively at the user-message tail.
- Never mutate `reasoning_content` or `<think>` blocks in conversation history.
- Terminal billing or authentication failures (`401`, `402`, `403`, quota exhaustion) immediately trip the circuit breaker while preserving all completed packets. Transient capacity limits (`429`, `502`, `503`, `504`, `529`) respect `Retry-After` / `x-ratelimit-reset-*` headers and step concurrency down adaptively.
