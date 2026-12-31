---
name: swarm
description: Native multi-agent swarm orchestration over Hermes delegation with scaling topologies and dual workspace isolation
version: "1.0.9"
---
# Hermes Swarm Orchestration

Use Hermes Swarm to coordinate parallel specialist workers on multi-part software engineering, research, audit, and document workflows without duplicating Hermes core delegation or breaking prompt-cache prefixes.

## Core Workflow

1. **Plan (`swarm_plan`)**: Decompose the goal into disjoint work packets with explicit `worker_id`, `role`, `goal`, `owned_paths`, and `read_only_paths` (plus optional `depends_on`, `pattern` such as `pipeline`/`generator_critic`, `posture` — `light`/`standard`/`strict`/`adversarial`, and frozen Turn-0 `acceptance_criteria`). `swarm_plan` reads `M = delegation.max_concurrent_children` as the single source of truth for concurrency, selects flat 1-tier (`M <= 12`) or proportional 2-tier pyramid (`M > 12`) bounded by `max_swarm_depth` and `max_total_packets_per_run`, and surfaces advisory multi-language `coupling_warnings`.
2. **Dispatch (`swarm_dispatch`)**: Select Ready Frontier packets whose upstream wave dependencies are satisfied, inject bounded upstream digests and `.swarm/LANDMINES.md` cautions, provision isolated workspaces (`.swarm/worktrees/<run_id>/<worker_id>` for Git repositories, `.swarm/workspaces/<run_id>/<worker_id>` for non-Git directories without `git init`, or `remote_scoped` for SSH/Docker backends), and emit ready-to-call `delegate_task` payloads.
3. **Delegate (`delegate_task`)**: Invoke Hermes native `delegate_task` with the generated payloads. When `advanced-delegation` is active, `swarm_dispatch` populates per-task `option` (`model_map`) or `profile` (`profile_routes`) from `role_routes`, and omits routing fields cleanly when running standalone.
4. **Submit (`swarm_submit`)**: Each worker reports a schema-validated `WorkPacketResult` (`status`, `summary`, `changed_files`, `produced_artifacts`, `verification`, `risks_or_blockers`, `artifact_report_path`) with optional `fulfilled_criteria`, `failed_criteria`, `visual_checks`, and staged `outbox_actions`. Pure-stdlib artifact, numeric, and phantom-edit oracle gates run before compacting parent yields to at most 600 tokens and spilling full reports to `.swarm/artifacts/<run_id>/<worker_id>.md`.
5. **Integrate (`swarm_integrate`)**: Support Blinded Verifier checks stripping builder prose, run dry-run conflict detection (`git merge-tree` for Git worktrees or SHA-256 manifest drift checks for non-Git/`remote_scoped` workspaces), emit a 1-shot Conflict Refinery packet on Git merge conflicts, write `proof_capsule.json`, capture incremental rollback backups, and prune temporary workspaces cleanly. Blocked responses carry a literal `blocked_by` list (same strings as `conflicts[].summary`) and `skipped_verifiers` for multi-builder verifiers integrate deferred; once every upstream builder is `integrated`, re-dispatch the verifier so it provisions against the merged tree (Git: `HEAD`; non-Git: the run's integrated scope).
6. **Control (`swarm_control` & Slash Commands)**: Inspect progress via `swarm_status` or `/swarm-status`, pause/resume via `/swarm-pause` and `/swarm-resume`, stop cleanly via `/swarm-stop` (preserving completed packets), revert the last integration via `swarm_control(action="undo")`, or batch-process staged worker actions via `approve_outbox` and `dismiss_outbox`.

## Prompt-Cache & Resilience Invariants

- Keep the static `[tools + system]` prefix byte-identical across turns and sibling workers; dynamic per-turn swarm state is injected exclusively at the user-message tail.
- Never mutate `reasoning_content` or `<think>` blocks in conversation history.
- Terminal billing or authentication failures (`401`, `402`, `403`, quota exhaustion) immediately trip the circuit breaker while preserving all completed packets. Transient capacity limits (`429`, `502`, `503`, `504`, `529`) respect `Retry-After` / `x-ratelimit-reset-*` headers and step concurrency down adaptively.

## FinOps & Refusal Telemetry

`swarm_status` worker entries carry two delegation-admission flags: `refused` (the delegation backend refused the task, e.g. route/billing admission) and `fallback_activated` (the packet was retried on the host default delegation route after a refusal). Per-worker token/cost telemetry comes from host `ApiReceived` events: `cost_usd` reflects the host-reported `UsageCost.amount_usd` and stays `0.0` when the host reports no price (unknown or subscription-included routes) — costs are never fabricated. FinOps aggregates (`include_finops=true`) sum these per-call values.

## Declarative Blueprints

Consult these pure Markdown templates under `skills/swarm/blueprints/` when structuring recurring workflows:

- `multi-subsystem-engineering.md`: Wave-0 contract freeze, parallel disjoint subsystems, blinded verification, and conflict refinery.
- `strict-tdd.md`: `generator_critic` pattern with frozen Turn-0 criteria and adversarial verification.
- `document-production.md`: Non-Git office/data artifact production with deterministic integrity checks and undo backups.
- `research-synthesis.md`: Parallel investigation waves feeding bounded upstream digests into a synthesis packet.
- `incident-triage.md`: Read-only parallel diagnostics with Action Outbox staging for mutating operations.
