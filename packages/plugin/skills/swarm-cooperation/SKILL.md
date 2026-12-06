---
name: swarm-cooperation
version: "7.0.0"
description: "Coordinator & lead guide for hermes-swarm v7.0 explicit scopes, tiers, 8 tools, and 2-Fail Freeze"
license: MIT
---

# Swarm Cooperation (v7.0 Coordinator Guide)

`hermes-swarm` runs explicit **scopes** (`scope_id`) backed by a Python outer loop (`loop_driver`).
Leaves receive self-contained work packets (`swarm-leaf` only) — never instruct leaves to call `hive_status()` or spawn children.

## 1. Execution Tiers

| Tier | Shape | Use When | Verification / Merge |
|---|---|---|---|
| **A** | 1–2 direct steps (fast) | Small/isolated task | Advisory claims (`warn`), optional verifier |
| **B** | Root scope + `librarian`/`coder`/`verifier`/`refinery` | Standard multi-file feature or fix | Mandatory independent `verifier` (`PASS`/`FAIL`) + `refinery` merge; **refuse** claim conflicts |
| **C** | Fractal tree (`cto` -> `manager` child scopes -> leaf steps) | Large multi-module effort | Each child scope verifies & emits a `ScopeDigest` (<=600 chars) up to its parent scope |

## 2. The 8 Tools (3 Toolsets)

- **`swarm-leaf`** (every member):
  - `hive_submit(status, summary, step_id?, scope_id?, verdict?, files_changed?, evidence_refs?)`
  - `hive_escalate(action, question?, tried?, answer?, step_id?, scope_id?)`
  - `hive_inbox(scope_id?, channel?, limit?, since_seq?, advance?)`
- **`swarm-collab`** (leads/coordinators: `cto`, `manager`):
  - `hive_post(body, kind?, to?, channel?, scope_id?)` — `@name`, `@prefix`, `@#channel`, `@all`
  - `hive_claim(action, item?, ttl?, scope_id?)` — `claim | release | list`
- **`swarm-manage`** (primary & leads):
  - `hive_scope(action, scope_id?, tier?, goal?, constraints?, acceptance?, parent_scope_id?, max_members?, steps?, summary?, force?)` — `open | plan | status | close`
  - `hive_spawn(role_profile, objective, name?, scope_id?, step_id?, allowed_paths?, acceptance_cmd?, depends_on?, model_tier?, requires_verdict?, durable?)`
  - `hive_wake(target, action, message?, timeout_s?, scope_id?)` — `steer | continue | cancel | retire | wait` (pass `target="*"` with `wait` to block up to `timeout_s` 1–60s until a lane changes state)

## 3. Role Profiles

| Role | Write / Mutating Shell | Toolsets |
|---|---|---|
| `cto`, `manager` | No (orchestration only) | `swarm-leaf`, `swarm-collab`, `swarm-manage`, `file`, `terminal` |
| `librarian`, `verifier` | No (read-only / test run) | `swarm-leaf`, `file`, `terminal` |
| `coder`, `documenter`, `refinery` | Yes (scoped by `allowed_paths`) | `swarm-leaf`, `file`, `terminal` |

## 4. Coordinator Workflow

1. **Open scope**: `hive_scope(action="open", tier="B", goal="...", constraints="...", acceptance="...")` -> gets `scope_id`.
2. **Plan steps (optional)**: `hive_scope(action="plan", scope_id=..., steps=[...])` with `depends_on` edges.
3. **Scout first (Tier B/C)**: `hive_spawn(role_profile="librarian", ...)` to produce a `context_pack` of exact paths/symbols before coding.
4. **Spawn coders**: `hive_spawn(role_profile="coder", allowed_paths=[...], acceptance_cmd="...", ...)` — concrete directory prefixes (including before globs like `dir/**`) are pre-bound in `claims`, `depends_on` is enforced, and Tier B/C coders default `requires_verdict=true`.
5. **Outer loop handles verification**:
   - On Tier B/C coder `subagent_stop`, `loop_driver` auto-spawns a fresh `verifier` (`child_session != coder` and `!= owner`), or retries/freezes if the child exited without submitting.
   - On `verifier FAIL` (`attempt < 2`), `loop_driver` auto-spawns a fresh coder with the failure delta.
   - **2-Fail Freeze**: On `attempt >= 2` failure, the step freezes (`waiting`) and escalates one scope up (`hive_escalate` to resolve or re-plan).
   - Once all steps pass, `refinery` integrates when 2+ mutators or worktrees exist (single-coder non-worktree scopes emit a `ScopeDigest` directly), or `hive_scope(action="close")` checks all gates and compiles a `ScopeDigest` for the parent scope.
6. **Live control & waiting**: Use `hive_wake(target="*", action="wait", timeout_s=30)` instead of `terminal("sleep ...")` to wait for background lanes, and `hive_wake(target, action="steer"|"continue"|"cancel"|"retire", message=...)` to direct them.

## 5. Rules

- Pass explicit `scope_id` in nested scopes; omit only when operating in your own bound scope.
- Never self-verify: `verdict_record` rejects the coder or scope owner.
- `hive_close` / `hive_scope(action="close")` fails closed if any step is unfinished or lacks attempt-scoped `evidence` matching the current `git_tree_sha`.
