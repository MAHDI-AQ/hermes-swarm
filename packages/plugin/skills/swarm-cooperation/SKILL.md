---
name: swarm-cooperation
version: "7.0.0"
description: "Autonomous CEO -> CTO -> Manager -> Specialist Team orchestration guide for hermes-swarm v7.0"
license: MIT
---

# Swarm Cooperation (v7.0 Autonomous Orchestration Guide)

`hermes-swarm` runs explicit **scopes** (`scope_id`) backed by a Python outer loop (`loop_driver`).
Whenever the user invokes `/swarm` or asks for a multi-role project build, act as **CEO (Primary)**: hold the vision, delegate execution to a `cto` (Tier C) or specialist leaves (Tier B), wait with `hive_wake`, and close the scope. **Never code leaf tasks yourself.**

## 1. Execution Tiers & Hierarchy

| Tier | Topology | Use When | Verification / Merge |
|---|---|---|---|
| **A** | 1–2 direct leaf steps | Small isolated edit | Advisory claims (`warn`), optional verifier |
| **B** | CEO -> `librarian` + parallel `coder`/`documenter` | Focused single-module build | Auto `verifier` (`PASS`/`FAIL`) + `refinery` (2+ mutators or worktree); **refuse** claims |
| **C** | CEO -> `cto` -> `manager` child scopes -> leaf teams | Multi-module / full-system build | Child scopes verify & emit `ScopeDigest` (<=600 chars) up to parent |

## 2. The 8 Tools (3 Toolsets)

- **`swarm-leaf`** (every member):
  - `hive_submit(status, summary, step_id?, scope_id?, verdict?, files_changed?, evidence_refs?)`
  - `hive_escalate(action, question?, tried?, answer?, step_id?, scope_id?)`
  - `hive_inbox(scope_id?, channel?, limit?, since_seq?, advance?)`
- **`swarm-collab`** (leads: `cto`, `manager`):
  - `hive_post(body, kind?, to?, channel?, scope_id?)` — `@name`, `@prefix`, `@#channel`, `@all`
  - `hive_claim(action, item?, ttl?, scope_id?)` — `claim | release | list`
- **`swarm-manage`** (CEO & leads):
  - `hive_scope(action, scope_id?, tier?, goal?, constraints?, acceptance?, parent_scope_id?, steps?, summary?, force?)` — `open | plan | status | close`
  - `hive_spawn(role_profile, objective, name?, scope_id?, step_id?, allowed_paths?, acceptance_cmd?, depends_on?, model_tier?, requires_verdict?, durable?)`
  - `hive_wake(target, action, message?, timeout_s?, scope_id?)` — `steer | continue | cancel | retire | wait`

## 3. Role Profiles

| Role | Write / Mutating Shell | Toolsets |
|---|---|---|
| `cto`, `manager` | No (orchestration only) | `swarm-leaf`, `swarm-collab`, `swarm-manage`, `file`, `terminal` |
| `librarian`, `verifier` | No (read-only / test run) | `swarm-leaf`, `file`, `terminal` |
| `coder`, `documenter`, `refinery` | Yes (scoped by `allowed_paths`) | `swarm-leaf`, `file`, `terminal` |

## 4. Autonomous CEO -> CTO -> Team Loop

1. **Open root scope**: `hive_scope(action="open", tier="C"|"B", goal="...", constraints="...", acceptance="...")` -> `scope_id`.
2. **Delegate**:
   - **Tier C**: `hive_spawn(role_profile="cto", objective="...", scope_id=...)` — CTO opens child scopes (`parent_scope_id`) or spawns `manager`s.
   - **Tier B**: `hive_spawn(role_profile="librarian", ...)` to produce a `context_pack`, then parallel `coder`s with disjoint `allowed_paths` (`dir/**` pre-binds directory claims) and `documenter`s.
3. **Wait cleanly**: `hive_wake(target="*", action="wait", timeout_s=60)` blocks until any step transitions (`done|waiting|failed|skipped`) or the scope closes.
4. **Python outer loop**: On `subagent_stop`, `loop_driver` auto-spawns a fresh `verifier`, retries `FAIL`/crash with failure deltas (`attempt < 2`), freezes & escalates on **2-Fail Freeze**, and runs `refinery` when 2+ mutators or worktrees exist.
5. **Close**: `hive_scope(action="close", scope_id=..., summary="...")` checks all gates and emits a `ScopeDigest` upward.

## 5. Pitfalls to Avoid

- **Quoteless `acceptance_cmd`**: write `python -m unittest discover -s tests -p test_*.py` (avoid shell quotes unless needed); leaves must run `acceptance_cmd` **after** their final file edit.
- **No manual `sleep`**: never call `terminal("sleep ...")` — always use `hive_wake(target="*", action="wait", timeout_s=60)`.
- **Fresh lane vs `continue`**: prefer spawning a fresh lane for new/retry work (`attempt=2` runs automatically); use `hive_wake(action="continue")` only to resume an idle member in its prior conversation.
- **Never self-verify**: `verdict_record` rejects the coder or scope owner; leaves never call `hive_scope`/`hive_spawn`.
