---
name: swarm-cooperation
version: "7.0.0"
description: "Primary -> Coordinator -> Briefer + Task-Fitted Specialist Team orchestration guide for hermes-swarm v7.0"
license: MIT
---

# Swarm Cooperation (v7.0 Orchestration Guide)

`hermes-swarm` runs explicit **scopes** (`scope_id`) backed by a Python outer loop (`loop_driver`).
Whenever the user invokes `/swarm` or asks for a multi-role project build, act as **Primary**: hold the user's vision, open a scope, delegate execution to a `coordinator` (Tier C) or specialist leaves (Tier B), wait with `hive_wake`, and close the scope. **Never code leaf tasks yourself.**

## 1. Execution Tiers & Topology

| Tier | Topology | Use When | Verification / Merge |
|---|---|---|---|
| **A** | 1–2 direct leaf steps | Small isolated edit | Advisory claims (`warn`), optional verifier |
| **B** | Primary -> `briefer` + parallel specialists | Focused single-module build | Auto `verifier` (`PASS`/`FAIL`) + `refinery` (2+ mutators or worktree); **refuse** claims |
| **C** | Primary -> `coordinator` -> `lead` child scopes -> leaf teams | Multi-module / full-system build | Child scopes verify & emit `ScopeDigest` (<=600 chars) upward |

## 2. The 8 Tools (3 Toolsets)

- **`swarm-leaf`** (every member):
  - `hive_submit(status, summary, step_id?, scope_id?, verdict?, files_changed?, evidence_refs?)`
  - `hive_escalate(action, question?, tried?, answer?, step_id?, scope_id?)`
  - `hive_inbox(scope_id?, channel?, limit?, since_seq?, advance?)`
- **`swarm-collab`** (`coordinator`, `lead`):
  - `hive_post(body, kind?, to?, channel?, scope_id?)` — `@name`, `@prefix`, `@#channel`, `@all`
  - `hive_claim(action, item?, ttl?, scope_id?)` — `claim | release | list`
- **`swarm-manage`** (Primary, `coordinator`, `lead`):
  - `hive_scope(action, scope_id?, tier?, goal?, constraints?, acceptance?, parent_scope_id?, steps?, summary?, force?)` — `open | plan | status | close`
  - `hive_spawn(role_profile, objective, name?, scope_id?, step_id?, allowed_paths?, acceptance_cmd?, depends_on?, model_tier?, requires_verdict?, durable?)`
  - `hive_wake(target, action, message?, timeout_s?, scope_id?)` — `steer | continue | cancel | retire | wait`

## 3. Role Profiles & Dynamic Specialist Naming

Use descriptive `name` values for task-fitted roles (`env-briefer`, `architect`, `researcher`, `storage-engineer`, `cli-developer`, `readme-documenter`) backed by 7 capability profiles:

| Profile | Write / Mutating Shell | Toolsets | Domain Aliases |
|---|---|---|---|
| `coordinator`, `lead` | No (orchestration only) | `swarm-leaf`, `swarm-collab`, `swarm-manage`, `file`, `terminal` | `orchestrator`, `sub-coordinator`, `supervisor` |
| `briefer` | No (read-only) | `swarm-leaf`, `file`, `terminal` | `researcher`, `architect`, `strategist`, `analyst`, `planner`, `scout` |
| `coder`, `documenter`, `refinery` | Yes (scoped by `allowed_paths`) | `swarm-leaf`, `file`, `terminal` | `engineer`, `developer`, `builder`, `writer`, `integrator` |
| `verifier` | No (read-only / tests) | `swarm-leaf`, `file`, `terminal` | `reviewer`, `auditor`, `tester`, `qa`, `judge` |

## 4. Briefer-First Workflow & Outer Loop

1. **Open root scope**: `hive_scope(action="open", tier="C"|"B", goal="...", constraints="...", acceptance="...")` -> `scope_id`.
2. **Delegate**:
   - **Tier C**: `hive_spawn(role_profile="coordinator", name="coordinator", objective="...", scope_id=...)` — coordinator opens child scopes (`parent_scope_id`) or spawns `lead`s.
   - **Briefer-first**: Launch a `briefer` first (`hive_spawn(role_profile="briefer", name="env-briefer", ...)`) so the coordinator never bloats its own context. Briefer `hive_submit` automatically stores a `context_pack` artifact, which is auto-injected into downstream workers (including child scopes!).
   - **Build**: Spawn parallel `coder`/`engineer`/`documenter` lanes with disjoint `allowed_paths` (`dir/**` pre-binds directory claims) and quoteless `acceptance_cmd`.
3. **Wait & verify**: `hive_wake(target="*", action="wait", timeout_s=60)` blocks until a step transitions (repeat if `timed_out=true`). On `subagent_stop`, Python auto-spawns fresh `verifier`s, retries failures (`attempt < 2`), triggers **2-Fail Freeze**, and runs `refinery` for multi-mutator scopes.
4. **Close**: `hive_scope(action="close", scope_id=..., summary="...")` verifies all gates and emits a `ScopeDigest`.

## 5. Pitfalls to Avoid

- **Quoteless `acceptance_cmd`**: write `python -m unittest discover -s tests -p test_*.py`; leaves must run `acceptance_cmd` **after** their final file edit.
- **Lane-local `acceptance_cmd` only**: never put the full project test suite on early storage/CLI lanes before tests exist — give each build lane a check verifiable from its own files, reserving full-suite runs for the test lane and final verifier.
- **No manual `sleep`**: always use `hive_wake(target="*", action="wait", timeout_s=60)`.
- **Cancel obsolete pending steps**: skip superseded or unlaunched pending steps with `hive_wake(target="<step_id>", action="cancel")` so they do not linger in `pending`.
- **Fresh lane vs `continue`**: prefer fresh lanes for new/retry work; use `hive_wake(action="continue")` only to resume an idle member.
- **Never self-verify**: `verdict_record` rejects the coder or scope owner; leaves never call `hive_scope`/`hive_spawn`.
