# 04 — Tools, Deferred Schemas, Configuration & Bundled Skills

> **v24 post-decomposition addendum (2026-12-11):** `tools.py` is now a 70 L facade over `_tools/*`; handlers live in `common`, `confinement`, `scope*`, `spawn*`, `messaging`, `tasks`, `submit`, `collab`. Line references below are **v23 baseline** pointers; see [`00-v24-decomposition-map.md`](00-v24-decomposition-map.md).
>
> **v0.29 refresh (Wave 29.5, 2026-12-18):** module map and `file:line` pointers re-measured against the `v0.29` tree; the v23 narrative below is retained as design rationale.

## 0. v0.29 Module Map & Verified `file:line` Pointers

| Module (`packages/plugin/`) | LOC | Verified pointers (`file:line`) |
|---|---:|---|
| `tools.py` (facade) | 70 | 9 `hive_*` handlers re-exported from `_tools/*` |
| `schemas.py` | 695 | `ALL_SCHEMAS` / `TOOLSET_SCHEMAS` (9 public `hive_*` tools) |
| `__init__.py` | 794 | `register()` :545 · tool/hook/command registration |
| `_tools/scope.py` | 2719 | `_open_scope_impl()` :276 · `_scope_action_launch()` :1243 · `_hive_scope_body()` :1969 |
| `_tools/scope_lifecycle.py` | 4217 | `_scope_action_close()` :616 · `resume_paused_scope()` :3108 |
| `_hooks/db_queries.py` | 1014 | `_launch_spend_gate()` :459 · `is_swarm_opt_in_allowed()` :484 |
| `_hooks/live_wiring.py` | 845 | launch spend shield + proportional envelopes + close-time hooks |
| `_policies/config.py` | 706 | `interaction_overrides()` :287 · `resolve_interaction_mode()` :539 |
| `plugin.yaml` | — | `version: "0.28.0"` (canonical), `provides_tools`, `provides_locales` (`en`/`ar`), `config_schema` |
| `skills/swarm/SKILL.md` + `skills/swarm-cooperation/SKILL.md` | — | bundled read-only namespaced skills |
| `i18n/{en,ar}.yaml` | — | plugin-owned Cockpit catalogs registered with `ctx.register_locale` (`locales/*.yaml` stays host-compatible) |
| `scripts/check_tool_namespaces.py` | 109 | 9 `hive_*` + 7 `swarm_*`, 0 collisions |

> **Target:** `hermes-swarm` v23.0.0 (`v23-production-hardening`, `HEAD 87df413`)  
> **Primary sources:** `packages/plugin/schemas.py` (`383` lines), `packages/plugin/tools.py` (`9,103` lines), `packages/plugin/plugin.yaml` (`202` lines), `packages/plugin/policies.py` (`1,431` lines), `packages/plugin/runtime_state.py` (`3,321` lines), `packages/plugin/hooks.py` (`4,629` lines), `packages/plugin/__init__.py` (`769` lines), `scripts/check_tool_namespaces.py` (`80` lines), `packages/plugin/skills/swarm/**`, `packages/plugin/skills/swarm-cooperation/**`.

---

## 1. Tool Surface, Namespaces & Toolset Routing

### 1.1 Public Surface (`9` Tools) vs. Legacy Compatibility Handlers (`3` Tools)

`hermes-swarm` registers **9 orthogonal `hive_*` tools** via `ctx.register_tool(...)` in `packages/plugin/__init__.py` (`register()`), matching `plugin.yaml` `provides_tools`, `runtime_state.PUBLIC_HIVE_TOOL_NAMES`, `schemas.ALL_SCHEMAS`, and `tools.TOOL_HANDLERS`:

| Tool | Toolset | Schema Tokens (`len/4`) | Schema Props | Handler Lines (`tools.py`) | Primary Responsibility |
|---|---|---:|---:|---:|---|
| `hive_submit` | `swarm-leaf` | `490.5` | `14` | `L2442–3216` (`775`) | Leaf/reviewer task completion, structured verdict, evidence gate, handback |
| `hive_post` | `swarm-collab` | `341.5` | `11` | `L3777–4153` (`377`) | Directed `@name` / `@all` messaging, steers, decisions, `grant_paths` |
| `hive_inbox` | `swarm-collab` | `251.5` | `10` | `L3577–3722` (`146`) | Bounded, paged board message & attachment-pointer reader |
| `hive_memory` | `swarm-collab` | `273.5` | `16` | `L7449–7646` (`198`) | Scoped/project blackboard (`query`, `put`, `verify`, `retract`) |
| `hive_artifact` | `swarm-collab` | `265.0` | `14` | `L7649–7940` (`292`) | CAS blob & deliverable publish, list, fetch, line-slice, annotate |
| `hive_task` | `swarm-collab` | `473.5` | `19` | `L8080–8816` (`737`) | DAG inspection, task claim/split/plan/cancel/reparent/skip/requeue, leases, checkpoints, race winners |
| `hive_review` | `swarm-collab` | `393.0` | `20` | `L8819–9084` (`266`) | Blinded peer review, change requests, cross-family quorum voting |
| `hive_scope` | `swarm-manage` | `564.25` | `25` | `L4800–5913` (`1,114`) | Scope lifecycle, suspend/resume, fork, integrate, campaigns, backlog, audit, approvals |
| `hive_spawn` | `swarm-manage` | `513.0` | `17` | `L6553–7231` (`679`) | Single or batch worker launch, step adoption, warm reuse, worktree provisioning |

**Legacy Compatibility Handlers (`tools.LEGACY_TOOL_HANDLERS`, NOT registered as public tools):**

- `hive_wake` (`L7234–7274`), `hive_claim` (`L4156–4216`), and `hive_escalate` (`L3386–3574`) are **omitted** from `plugin.yaml:provides_tools`, `schemas.ALL_SCHEMAS`, and `ctx.register_tool(...)`.
- They remain in `tools.LEGACY_TOOL_HANDLERS` and `runtime_state._HIVE_TOOL_NAMES` (`9 + 3 = 12`) for internal helpers, regression tests (`test_v23_production_hardening.py` still invokes `tools.hive_claim`), and `hooks.py` envelope inference (`_infer_hive_tool_from_args`, `classify_tool_activity`).
- **Contract asymmetry:** `test_v14_vision_primary.py` and `test_v13_dynamic_session_isolation.py` forbid `"hive_wake"` in prompts, skills, schemas, and UI surfaces, yet `hooks.py` still routes inferred `"wake"/"steer"/"wait"` or `"items"` payloads to `hive_wake` / `hive_claim` / `hive_escalate`.

### 1.2 Namespace Disjointness (`scripts/check_tool_namespaces.py`)

Because the companion bridge plugin (`antigravity-hermes-bridge` / `hermes-swarm-bridge`) binds sessions dynamically via `bind_session` RPC after startup, its tools must exist unconditionally at Hermes boot. Tool names are therefore the sole isolation boundary between the two plugins:

- **`hermes-swarm` (`packages/plugin/plugin.yaml`):** 9 `hive_*` tools (`hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_submit`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review`).
- **`antigravity-hermes-bridge`:** 7 `swarm_*` tools (`swarm_channel`, `swarm_claim`, `swarm_post`, `swarm_read`, `swarm_release`, `swarm_status`, `swarm_wait`).
- **`scripts/check_tool_namespaces.py`:** Parses `provides_tools` from both `plugin.yaml` manifests (auto-locating `hermes-swarm-bridge` or `antigravity-hermes-bridge` under `~/.hermes/plugins` or `%LOCALAPPDATA%/hermes/plugins`) and fails (`exit 1`) if `set(ours) & set(theirs)` is non-empty (`exit 2` if a manifest is missing). Enforced in CI by `test_schemas_namespaces_v7.py::test_tool_namespaces_disjoint`.

### 1.3 Role-Based Toolset Gating Across the 26 Roles

`policies.py` defines **25 canonical `ROLE_PROFILES`** (matching `schemas._ROLES_ENUM` 1:1) plus **`primary`** as the 26th system/UI avatar role (`policies.normalize_avatar_role`), along with **104 `ROLE_ALIASES`** (`resolve_role_profile(..., strict=True/False)`).

`policies.resolve_child_toolsets(profile, parent_toolsets, explicit_toolsets)` computes every spawned child's effective toolsets:

1. **Mandatory Swarm Baseline:**
   - Management roles (`can_manage=True`: `coordinator`, `lead`): forcibly include `("swarm-leaf", "swarm-collab", "swarm-manage")`; `banned = {"delegate_task"}`.
   - All 23 leaf/specialist roles (`can_manage=False`): forcibly include `("swarm-leaf", "swarm-collab")`; `banned = {"delegate_task", "swarm-manage"}`.
2. **Parent Toolset Intersection & Root-Owner Resolution:**
   - Non-swarm toolsets (`file`, `terminal`, `web`, `browser`, `vision`) are intersected with `parent_enabled` via `intersect_toolsets(...)` (using Hermes's `_expand_parent_toolsets` when available).
   - `loop_driver._parent_enabled_toolsets` checks `_ROOT_OWNERS[root_swarm_id]` **before** the immediate subagent parent so `@coordinator` (which strips `web`/`browser`/`vision`) never starves downstream `verifier`/`critic`/`researcher` lanes of browser or vision tools.
3. **MCP Toolset Filtering:** `policies.disallowed_parent_mcp_toolsets` strips parent `mcp-*` / `mcp__*` toolsets unless explicitly listed in `profile.allowed_toolsets` or step `explicit_toolsets`.

| Role Group | Canonical Roles (25 + `primary`) | Swarm Toolsets | Non-Swarm `allowed_toolsets` | `can_manage` | `can_judge` | Default `write` / `mut_sh` / `evidence` | Default Tier / Effort |
|---|---|---|---|---|---|---|---|
| **Human Proxy** | `primary` *(host session)* | All host-enabled (Vision-Only hook-guarded while swarm open) | Host toolsets | N/A | N/A | Read-only during active swarm (unless `suspend`) | Host model |
| **Orchestrators (2)** | `coordinator`, `lead` | `leaf`, `collab`, `manage` | `file`, `terminal` | `True` | `False` | `True` *(clamped to docs/record)* / `False` / `False` | `reasoning` / `high` |
| **Builders (5)** | `coder`, `debugger`, `perf`, `refinery`, `chore` | `leaf`, `collab` | `file`, `terminal` *(refinery: `needs_refinery=False`)* | `False` | `False` | `True` / `True` / `True` | `coding` / `high` *(`chore`: `fast`/`low`)* |
| **Infra / Visual Builders (2)** | `devops`, `designer` | `leaf`, `collab` | `devops`: `+web`; `designer`: `+browser, vision` | `False` | `False` | `True` / `True` / `True` | `coding` / `medium` |
| **Architecture & Planning (3)** | `architect`, `strategist`, `planner` | `leaf`, `collab` | `architect`: `file, terminal`; `strategist/planner`: `+web` | `False` | `False` | `True` / `architect:True`, others:`False` / `False` | `reasoning` / `high` *(`planner`: `medium`)* |
| **Docs & Knowledge (4)** | `documenter`, `editor`, `librarian`, `synthesizer`, `secretary` *(5)* | `leaf`, `collab` | `documenter/secretary`: `file, terminal`; `editor/librarian/synthesizer`: `+web` | `False` | `False` | `True` / `False` / `False` | `documenter/librarian/secretary`: `fast`; `editor/synthesizer`: `reasoning` |
| **Read-Only Research (3)** | `briefer`, `researcher`, `analyst` | `leaf`, `collab` | `file`, `terminal`, `web`, `browser`, `vision` | `False` | `False` | `False` / `False` / `False` | `briefer/researcher`: `fast`; `analyst`: `reasoning` |
| **Judges / QA (5)** | `verifier`, `breaker`, `critic`, `security`, `auditor` | `leaf`, `collab` | `verifier/breaker/critic`: `file, terminal, browser, vision`; `security/auditor`: `+web` | `False` | `True` | `False` / `False` / `False` | `verifier/breaker`: `coding`; `security/auditor`: `reasoning`; `critic`: `vision` *(`blinded_review=True` on `security/breaker/critic`)* |

*(Note: `documenter`, `editor`, `librarian`, `synthesizer`, `secretary` = 5 roles; `2 + 5 + 2 + 3 + 5 + 3 + 5 = 25` `ROLE_PROFILES`, plus `primary` = 26.)*

### 1.4 Deferred-Tool Token Footprint

Measured directly from `schemas.py` via `len(json.dumps(...)) / 4.0` (the metric enforced by `test_schemas_namespaces_v7.py::test_toolset_layout_and_token_budgets`):

| Group | Tools Included | Char Count | Est. Tokens (`chars/4`) | Test Budget Ceiling |
|---|---|---:|---:|---:|
| `swarm-leaf` (`LEAF_SCHEMAS`) | `hive_submit` | `1,964` | `491.0` | `<= 500` tok |
| `swarm-collab` (`COLLAB_SCHEMAS`) | `hive_post`, `hive_inbox`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review` | `8,004` | `2,001.0` | — |
| `swarm-manage` (`MANAGE_SCHEMAS`) | `hive_scope`, `hive_spawn` | `4,313` | `1,078.25` | — |
| **All 9 (`ALL_SCHEMAS`)** | All 9 `hive_*` tools | **`14,281`** | **`3,570.25`** | **`<= 4,600` tok** |

Because Hermes defers tool schemas behind `tool_search` / `tool_describe`, leaf workers pay `0` upfront prompt tokens until they load `hive_submit` (`491` tok) or collaboration tools (`2,001` tok).

---

## 2. Manifest & Configuration Contract (`plugin.yaml`)

`packages/plugin/plugin.yaml` (`version: "23.0.0"`, `kind: standalone`, `requires_hermes: ">=0.21.4"`) declares `9` tools, `18` hooks, `6` slash commands (`/swarm`, `/swarm-status`, `/swarm-goal`, `/swarm-pause`, `/swarm-resume`, `/swarm-replay`), `2` skills (`swarm`, `swarm-cooperation`), and **27 `config_schema` keys**.

### 2.1 Complete `config_schema` Catalog (27 Keys)

| Key | Type | Default | Choices / Bounds | `0 = unlimited` | Runtime Consumers & Alignment Notes |
|---|---|---|---|---|---|
| `activation_mode` | `string` | `"dynamic"` | `[dynamic, explicit, slash_only]` | N/A | `runtime_state._ACTIVATION_MODE`; `policies.CONFIG_CHOICES` also permits `"off"`. |
| `max_concurrent_children` | `integer` | `16` | `min: 0` | Yes | `bus.set_limits(children_max=...)`, `loop_driver._max_concurrent_children_cap` (fallback `8` if unset). Leaf-only semaphore; coordinators bypass. |
| `tree_cap` | `integer` | `0` | `min: 0` | Yes | `bus.set_limits(tree_cap=...)`, `loop_driver._max_tree_active_workers_cap`, `hive_scope(open)` `loop_spec`. |
| `swarm_max_members` | `integer` | `0` | `min: 0` | Yes | `bus.set_member_cap(...)` & `set_limits(member_cap=...)`. Non-zero values clamp to `>= MEMBER_CAP_FLOOR`. |
| `max_spawn_depth` | `integer` | `0` | `min: 0` | Yes | `bus.set_limits(spawn_depth=...)`. Cycle detection runs unconditionally even when `0`. |
| `max_wakes_per_member` | `integer` | `0` | `min: 0` | Yes | `loop_driver.set_wake_limits(...)`, `_max_wakes_per_member_cap`. |
| `max_pair_bounces` | `integer` | `6` | `min: 0` | Yes | `loop_driver.set_wake_limits(...)`, `_record_and_check_breaker` (progress-aware reset). |
| `default_topology` | `string` | `"auto"` | `[auto, hub_spoke, workstream_pods, pipeline, adversarial, research_council]` | N/A | `runtime_state._RUNTIME_CONFIG`; `policies.CONFIG_CHOICES` also accepts legacy `[minimal, managed, triad]`. |
| `qa_gate_mode` | `string` | `"strict"` | `[strict, adaptive, advisory]` | N/A | `tools._read_qa_gate_mode` (also checks `swarm_qa_gate_mode`); `"advisory"` bypasses `sycophancy_guard`. |
| `require_visual_qa` | `boolean` | `true` | `true/false` | N/A | `runtime_state`, `skills/swarm/references/qa-and-verification.md` (critic visual inspection). |
| `mascot_motion` | `string` | `"smooth"` | `[smooth, minimal, "off"]` | N/A | Desktop UI mascot studio; `policies.CONFIG_CHOICES` also accepts `[reduced, full]`. |
| `default_members_density` | `string` | `"auto"` | `[auto, cards, matrix]` | N/A | Desktop UI Members grid; `policies.CONFIG_CHOICES` also accepts `[compact, expanded]`. |
| `collapse_completed_threshold` | `integer` | `12` | `min: 0` | `0` = never auto-collapse | `runtime_state`, `board_state` / Desktop UI collapsing settled members. |
| `max_cost_usd_default` | `number` | `0` (`0.0`) | `min: 0` | Yes | `policies` (`0.0`), `runtime_state._apply_config` (`clamp_nonneg_float`), campaign cost caps. |
| `default_epoch_cap` | `integer` | `10` | `min: 0` | Yes | `runtime_state._RUNTIME_CONFIG`, campaign epoch defaults (note: `hive_scope(campaign_open)` defaults `max_epochs` arg to `5` when omitted). |
| `retention_days` | `integer` | `14` | `min: 0` | `0` = keep forever | `bus.set_retention_days(...)` (note: `bus` internal fallback if `None` is `30`). |
| `claims_enforce` | `string` | `"auto"` | `[auto, "off", warn, refuse]` | N/A | `runtime_state._CLAIMS_ENFORCE_OVERRIDE`, `bus.set_claim_enforcement(...)` (`bus` fallback `"warn"`), `hooks._on_pre_tool_call` (Tier A defaults `"warn"`, Tier B/C `"refuse"` when `"auto"`). |
| `auto_model_routing` | `boolean` | `false` | `true/false` | N/A | Enables role-tier routing via `default_model_tier` (`reasoning`, `coding`, `fast`, `vision`). |
| `swarm_model_tiers` | `object` | `{}` | `{tier: {provider, model, reasoning_effort, service_tier}}` | N/A | `runtime_state._MODEL_TIERS`, `loop_driver._resolve_model_tier_spec`, `hooks._SwarmDelegationProvider`. |
| `notify_on_complete` | `boolean` | `true` | `true/false` | N/A | `runtime_state`, OS notification dispatch on swarm/campaign completion/pause. |
| `isolation_mode` | `string` | `"auto"` | `[auto, worktree, shared_claims]` | N/A | `tools.hive_spawn` (also checks `swarm_isolation_mode`), `policies.resolve_effective_capabilities`. |
| `tier3_overnight_policy` | `string` | `"queue"` | `[queue, block]` | N/A | `hooks._check_tier3_gate` during unattended overnight campaigns (`pending_external_actions`). |
| `oracle_anti_tamper` | `boolean` | `true` | `true/false` | N/A | `hooks._oracle_tamper_reason` blocking assertion weakening/skips in oracle paths. |
| `playbooks_opt_in` | `boolean` | `false` | `true/false` | N/A | `board_state._build_v20_metadata`, `tools.hive_scope(close)` (`playbooks.record_candidate_rule`), `loop_driver` injection (`<=3` bullets, `<=120` tok). |
| `enable_flamegraph_spans` | `boolean` | `true` | `true/false` | N/A | `hooks._check_budget_and_record_span` emitting `span.tool_execution` / `span.llm_execution` events. |
| `dynamic_topology_morph` | `boolean` | `true` | `true/false` | N/A | `loop_driver.should_morph_step_to_subgraph` (>=2 failed verifications or >=70% budget). |
| `record_globs` | `string` | `""` | comma-separated globs | N/A | `policies.set_record_globs(...)` overriding `.swarm/**` default record-write globs across writable lanes. |

### 2.2 Parity, Hot-Reload & Unlisted Config Keys

- **Strict Parity Gate:** `test_v23_needs_you_sse_config_parity_and_install_uninstall` asserts 100% key, default, and choice coverage across `plugin.yaml`, `policies.CONFIG_DEFAULTS`/`CONFIG_CHOICES`, and `runtime_state._RUNTIME_CONFIG_DEFAULTS`.
- **Hot-Reload (`runtime_state._maybe_refresh_config`):** Reads `ctx.get_config(key)` first, falling back to `HERMES_HOME/config.yaml -> plugins.hermes-swarm(.config)`. Refreshes lazily on `config.yaml` `st_mtime` changes (2.0s monotonic debounce) and unconditionally (`force=True`) on `hive_scope(action="open")`.
- **Unlisted / Legacy Config Keys Read in Code:** Several modules still probe shadow/legacy config keys directly via `ctx.get_config(...)` outside `plugin.yaml`:
  - `runtime_state.py`: `opt_in_mode`, `delegation` / `delegation.max_concurrent_children`
  - `loop_driver.py`: `max_tree_active_workers`, `max_scope_active_workers`, `max_active_workers`, `model_tier_<tier>`, `swarm_reasoning_effort`
  - `tools.py`: `swarm_qa_gate_mode`, `swarm_isolation_mode`
  - `watchdog.py`: `watchdog_<key>` / `<key>` stall thresholds

---

## 3. Complete Per-Tool Engineering Reference (`tools.py` + `schemas.py`)

### 3.1 Shared Execution Pipeline & Cross-Cutting Mechanics

Every `hive_*` invocation traverses a consistent four-stage pipeline across `hooks.py` and `tools.py`:

```text
LLM Tool Call
  │
  ▼  1. hooks._on_pre_tool_call
     ├─ _maybe_repair_tool_call_envelope()  (unwraps str/dict/calls/function; infers hive_* tool if unnamed)
     ├─ _repair_role_as_spawn_calls() [B1]  (rewrites role-named calls with brief/goal into hive_spawn)
     ├─ _check_budget_and_record_span()     (skipped for hive_post / hive_escalate / hive_scope)
     ├─ Loop-entropy circuit breaker        (>=3 identical-arg failures or normalized errors; skips hive_post/escalate)
     └─ Layer-3 Opt-In Gate                 (is_swarm_opt_in_allowed on hive_scope(open) and hive_spawn)
  │
  ▼  2. tools._unwrap_args() + _connect_for_session() + _resolve_scope_id()
     ├─ Unwraps {"arguments"|"input"|"args"|"params": ...} JSON strings or nested dicts
     ├─ Routes to caller's partitioned SQLite DB via bus.lineage_resolve / db_path_for_session (pooled=False)
     └─ Authorizes scope_id (_is_session_authorized_for_scope) or resolves session's active scope
  │
  ▼  3. Handler Validation & Bus/Driver Execution (Loose-In / Strict-Out)
     ├─ Type/list/bool coercion (_text, _int, _str_list, _parse_bool, _parse_json_dict_arg)
     ├─ Attachment confinement & CAS vault ingest (_allowed_attachment_roots [B5], _ingest_attachments)
     └─ SQLite mutation via bus.* + runtime side effects via loop_driver.* + signal_board_event()
  │
  ▼  4. Uniform JSON Response Envelope (never raises into agent loop)
     ├─ Success: _ok(...) -> {"ok": true, ...}
     └─ Failure: _fail(err, **extra) -> {"ok": false, "error": <scrubbed>, "error_code": ..., "retryable": bool, "hint": ...}
```

#### Error Classification (`_ERROR_CODE_RULES` in `tools.py:L642–698`)

`_fail()` scrubs local DB paths (`<bus-db>`) and matches error substrings (unless `error_code=` is explicitly overridden):

- **Pattern-matched codes:** `scope_id_conflict` (`already belongs to another session`), `invalid_param` (`depends_on cycle detected`, `must be`, `invalid`, `unknown`), `unauthorized` (`only an active @coordinator`, `only @coordinator or @lead`, `not authorized`), `bus_unavailable` (retryable), `bus_busy` (retryable), `timeout` (retryable), `internal_error` (retryable), `missing_param` (`required`), `not_found` (`not found`, `no matching`), `no_scope` (`no active scope`), `scope_closed` (`already closed`, `is closed`, `cancelled`), `coordinator_required` (`spawn @coordinator first`, `vision-only`), `verification_required`, `evidence_required`, `conflict` (`already active`, `held by`, `conflict`), `budget_exceeded`, fallback `rejected`.
- **Explicitly passed `error_code` overrides:** `active_unsubmitted_work`, `contract_incomplete`, `citation_oracle_failed`, `blind_visual_verdict`, `sycophancy_guard`, `dag_cycle`, `not_held`, `unsupported`.

#### Unified Attachment & Path Confinement (`_allowed_attachment_roots` **B5**, `tools.py:L1307–1972`)

Used identically by `hive_post`, `hive_submit`, `hive_scope(close)`, and `hive_artifact(publish)`:

1. **Accepted attachment items (`_ingest_attachments`):**
   - `int > 0`: references an existing `artifacts.id` in the same `scope_id`.
   - `swarm-blob://<scope_root>/<sha256>`: validated against `_safe_blob_root(root_id)` and 64-hex digest.
   - `http://` / `https://`: recorded as `kind="url"` pointer.
   - `{text/content}` inline text: stored via `bus.blob_store_bytes`.
   - Local file path (string or `{path, kind?, name?, caption?}`): confined via `_resolve_confined_attachment_path`.
2. **Confinement Allowlist (`_allowed_attachment_roots`, B5 fix):**
   - Workspace roots collected from `scope.loop_spec` / `vision_anchor` + ancestor scopes + `roster.worktree_path` + `step.work_packet_json` + `hive_memory` workspace keys (`_facts_workspace_roots`) + **B5 out-of-CWD granted paths** extracted from `policies.resolve_effective_capabilities(..., allowed_paths=step_granted_files)` (`granted_abs_roots`).
   - Caller's own lane scratch dir (`_lane_scratch_dir`) and scope CAS blob vault dirs (`blob_root_for_owner`, `blob_vault_dir`).
   - Workspace safety filter (`_is_safe_workspace_dir`) rejects `/`, system dirs, `Path.home()`, `tempfile.gettempdir()`, `HERMES_HOME`, and internal `plugin-data`/`cache`/`sessions`/`memories`/`blobs`/`scratch` roots as workspace roots.
3. **Security Exclusions:**
   - Rejects sibling workers' scratch directories (`_foreign_lane_scratch_roots`) for non-coordinator specialists.
   - Rejects NTFS Alternate Data Streams (`:` except drive letter) and Windows trailing dot/space evasions (`_has_ntfs_ads_or_trailing_junk`).
   - Rejects symlinks and NTFS junctions (`_has_reparse_or_symlink_ancestor`), **except** read-only dependency directories (`.venv`, `venv`, `node_modules`, `__pycache__`) when traversing to files beneath them (`allow_readonly_deps=True`).
   - Blocks internal SQLite files (`.db`, `.sqlite`, `.sqlite3`, `.db-wal`, `.db-shm`, `-wal/-shm/-journal`).

---

### 3.2 `hive_scope` (`swarm-manage` — `L4800–5913`)

**Schema:** `required: ["action"]`. `21` enum actions (`list` aliases to `status`).

| Action | Required Args | Optional Args (Schema + *Unlisted*) | Behavior, Side Effects & Return Shape |
|---|---|---|---|
| `open` | `action` | `scope_id`, `parent_scope_id`, `parent_step_id`, `goal`, `constraints`, `domain`, `domain_pack`, `record_globs`, `tree_cap`, *`tier`*, *`acceptance`*, *`workstream`*, *`owner`*, *`force_new`*, *`oracle_manifest`*, *`paths`/`allowed_paths`* | Enforces Layer-3 opt-in (`_check_opt_in_before_open`) and lineage conflict (`scope_id_conflict`) before creating SQLite files. Root opens bind `owner_session = caller` and reuse an open root scope unless `force_new=True`. Child opens require `@coordinator`/`@lead`. Infers `domain_profile`, resolves `domain_pack` + `oracle_manifest_json`, extracts workspace root (`project_root`/`cwd`), starts watchdog. Returns `{ok, scope_id, state, domain, domain_pack?, goal, parent_scope_id?, reused_existing? | orchestration_guidance, next}`. |
| `status` / `list` | `action` | `scope_id`, `compact`, `include_claim_history`, *`limit`*, *`include_vision`*, *`include_messages`* | Computes `budget`, `counts` (8 step states), `member_counts`, `orphaned` / `orphaned_count` (checks `runtime_liveness`: `live`/`parked`/`orphaned_pid`/`stale`), `claims` (**D1**: includes expired rows with `live: false`), `child_scopes`, `structured_verdicts` (up to 100). If `compact=True`: omits `steps`, `members`, `claims`, `structured_verdicts`, `claim_history` (unless `include_claim_history=True`). Includes `campaign_pending_backlog` if > 0. |
| `suspend` / `resume` | `action` | `scope_id`, *`reason`/`summary`* | **v23 Wave-1:** Owner or `@coordinator` only (`unauthorized` otherwise). Refuses `closed`/`cancelled` scopes. Sets `loop_spec_json.suspended` and `primary_unlocked` to `True`/`False`, mutes/unmutes watchdog (`scope_set_watchdog_muted`), updates `hooks.set_scope_suspended`. Unlocks Primary's normal write/shell tools without closing the swarm. Returns `{ok, scope_id, action, suspended, primary_unlocked, state}`. |
| `retire` | `action` | `target` (`@name` or `"all_settled"`), `targets`, `summary`, *`member`*, *`message`*, *`reason`* | Owner/`@coordinator` only. `target="all_settled"` batch-retires all non-coordinator, non-active members whose owned steps are all terminal (`done`/`skipped`/`cancelled`). Single target delegates to `loop_driver.wake_member(..., "retire")`. Returns batch `{ok, scope_id, action, retired, count, already_retired?, skipped?, errors?}` or single-target wake result. |
| `cancel` | `action` | `target`, `summary`, *`reason`/`message`* | When `target` is omitted or `*`/`scope`/`all`: cancels entire scope tree (`bus.scope_cancel`), silences runtime runners/timers, closes headless browser tabs, runs **`_handback_scope_worktrees` pre-cleanup** so unmerged worktree files are preserved before `cleanup_scope_worktrees`, emits `lifecycle.scope_cancel`, checkpoints DB. Otherwise cancels single target via `wake_member`. |
| `close` | `action` | `scope_id`, `summary`, `attachments`, `force` | Owner, ancestor owner (with `force=True`), or `@coordinator`. Unless `force=True`: blocks with `active_unsubmitted_work` if members have unsubmitted artifacts (`scope_active_unsubmitted_with_work`), and on root scopes blocks with `verification_required` if writer steps exist without a judge `PASS` or converged `hive_review`. Coordinator auto-marks its own step `done` if all non-coord steps are terminal. Marks closing (`scope_mark_closing`), cancels runners (`drain_s=1.5`), closes descendants with rollback (`_rollback_closing`) on failure, runs **`_handback_scope_worktrees` -> `integrate_scope_worktrees` -> `cleanup_scope_worktrees`**, mines `playbooks.db` candidate rules if `playbooks_opt_in`, rolls up child scope to parent, or sends one final `Completion Packet` (`final=1 kind=scope_closed`) to Primary. |
| `reopen` | `action` | `scope_id`, *`reason`/`summary`/`message`* | Root scope owner only. Rejects child scopes and `closed_by='cancelled'` scopes. Calls `bus.scope_reopen`, clears intentional cancel, starts watchdog, emits `lifecycle.scope_reopened`, and if `reason` provided, posts a `steer` message and wakes `@coordinator` (`bypass_breaker=True`). |
| `fork` | `action` | `scope_id`, `from_seq`, `steer_note`, `goal`, *`summary`* | Owner/`@coordinator` only. Defaults `from_seq` to `MAX(seq)` if omitted. Calls `bus.fork_scope_from_seq` to branch a counterfactual `scope_id` seeded with historical facts and `git_base_sha`. |
| `integrate` | `action` | `scope_id` | Owner/`@coordinator` only. Calls `loop_driver.integrate_scope_worktrees` to fast-path merge `merge_queue` branches onto `swarm/<scope>/integrate` and mirror handback deliverables. Returns `{ok, action, scope_id, integrate_branch, merged, conflicts, mirrored_handback_count, needs_refinery}`. |
| `campaign_open` / `campaign_status` / `campaign_next_epoch` / `campaign_pause` / `campaign_resume` | `action` | `scope_id`, `goal`, `mode`, `max_epochs`, `max_cost_usd`, `target_metric`, `backlog_items`, `summary`, *`campaign_id`* | Multi-epoch autonomous campaign control (`bus.campaign_*`, `epoch_start`/`close`, `check_epoch_breakers`). `campaign_next_epoch` auto-pauses and generates `morning_digest.md` + UI card (`ctx.post_card`) if circuit breakers trip; `campaign_pause` also generates `morning_digest.md`. |
| `backlog_add` / `backlog_list` | `action` | `backlog_items`, `summary`, *`campaign_id`* | Adds/lists campaign backlog items (`bus.backlog_add`, `bus.backlog_list`). |
| `audit_verify` | `action` | `scope_id` | Verifies SHA-256 `audit_chain` integrity (`bus.audit_verify`). |
| `approvals_list` / `approval_resolve` | `action` | `approval_id`, `summary`, *`status`/`decision`/`outcome`*, *`reason`* | Lists or resolves (`approved`/`rejected`) Tier-3 `pending_external_actions` (`bus.pending_action_list`, `pending_action_resolve`). `approval_resolve` restricted to owner/`@coordinator`. |

---

### 3.3 `hive_spawn` (`swarm-manage` — `L6553–7231`)

**Schema:** `required: []`. Supports single launch (`name`, `role`, `brief`, ...) and batch wave launch (`workers=[{name, role, brief, ...}]`).

- **Loose-In Aliases & Unlisted Parameters:** Accepts `team` for `workers`; `role_profile` for `role`; `objective`/`goal` for `brief`; `allowed_paths` for `paths`; `evidence_cmd` for `acceptance_cmd`; `isolation_mode` for `isolation`; plus unlisted `ephemeral`, `requires_verdict`, `tier`, `domain`, `constraints`, `acceptance`, and `_WS_ROOT_KEYS`.
- **Authority & Opt-In Gate:**
  - Single & batch (`_batch_primary_gate`) enforce opt-in (`_check_opt_in_before_open`) and **Vision-Only Primary** (`coordinator_required`) *before* creating a partitioned DB on disk: Primary can only spawn `coordinator`/`lead` at root; non-coordinator teammates receive `unauthorized`.
  - Auto-opens a root scope (`_open_scope_impl(..., auto_reuse_existing=True)`) if Primary spawns `coordinator` with no active scope, returning `auto_opened_scope: True` and `orchestration_guidance`.
- **Batch Mode (`_hive_spawn_batch`, `L6420–6550`):**
  - Validates unique `@name`s and strict role profiles across entries, runs `_order_batch_by_deps` (topological sort on in-batch `depends_on`; rejects cycles with `invalid_param`), merges `_SPAWN_BATCH_SHARED_KEYS`, and sequentially calls `hive_spawn(...)` so later dependent workers resolve earlier `@name`s to `step_id`s. Returns `{ok, scope_id?, spawned, skipped_existing, errors, next}`.
- **Wave-1 / v23 Critical Behaviors:**
  1. **Step Adoption (`C1`, `L6875–6932` & `_find_adoptable_pending_step` `L6351–6417`):** When `step_id` is omitted, checks `bus.find_existing_open_step_for_lane(conn, scope_id, lane_name)` and `_find_adoptable_pending_step(...)` (matching `status='pending'`, empty `child_session`, non-`auto_spawn_on_ready`, role compatibility, and either matching `lane_key`/`name` or a unique overlapping `allowed_paths` glob). Adopts the planned/split step in place (`adopted_step: True`) instead of creating a phantom duplicate step! If the lane already has an active/bound open step, returns `{ok: true, deduped: true, ...}`.
  2. **Warm Reassignment (`_launch_warm_reassignment`, `L6100–6281`):** If a non-retired teammate with matching `@name` (and compatible `can_manage`/`can_judge` role) already exists on the roster (either via `step_id` of a `done` step or `roster` lookup), calls `bus.step_reassign_warm` to create a follow-up step (`attempt` / `wave_num`), queues if `depends_on` are unmet, or wakes the warm session via `loop_driver.wake_teammate` (`reused: True, warm_reassigned: True`).
  3. **Caller Pre-Claim Transfer (`B4`, `_auto_transfer_caller_claims`, `L6284–6348` & `L7109–7131`):** Prevents claim-then-spawn self-deadlocks by transferring any matching active claims held by `[canon_caller, session_id, scope_owner, root_owner]` first to `step:{step_id}` before `spawn_step(...)`, and then from `[step:{step_id}, canon_caller, session_id]` to the spawned `child_session` once bound, logging to `claim_history`.
  4. **Worktree Isolation (`L6982–6997`):** Writable non-coordinator lanes resolve `isolation` (`"auto"|"worktree"|"shared_claims"`, defaulting `"ops"/"devops"/"verifier"/"auditor"` to `"shared_claims"`). On `"auto"`/`"worktree"` with a git repo, calls `loop_driver.provision_worker_worktree` and persists `roster.worktree_path` + `work_packet_json.{worktree_path, branch_name, base_sha}`.
  5. **`race_group` Guard:** Rejected unless the step is read-only (`read_only=True` or non-writable role); auto-sets `read_only=True` for `librarian`, `briefer`, `verifier`.
  6. **Rollback on Launch Failure (`L7197–7215`):** Deletes newly created unbound `pending` step if `spawn_step` fails (unless `deferred_to_parent`).

---

### 3.4 `hive_post` (`swarm-collab` — `L3777–4153`)

**Schema:** `required: []`.

- **Parameters & Aliases:** `to` (*`recipient`/`target`*), `message` (*`body`/`text`/`content`*), `attachments`, `reply_to`, `thread_id`, `channel` (default `"main"`), `urgency` (`"normal"|"high"|"blocking"`, internally maps `"blocking"` -> `"urgent"` if `bus.URGENCIES` lacks `"blocking"`), `pin`, `decision`, `resolves`, `grant_paths`, plus unlisted `kind` (`"info"|"need_decision"|"verdict"|"steer"`).
- **Auto-Reopen on Primary Pushback (`L3801–3838`):** If the scope is `closed` (and `closed_by != 'cancelled'`) and the root owner posts targeting `@coordinator`, a coordinator/lead handle, or `@all`, `_reopen_scope_runtime` automatically reopens the scope and sets `reopened: True`, waking `@coordinator` with `bypass_breaker=True`.
- **Decision / Escalation Routing:**
  - `resolves=<seq|msg_id>`: delegates to `_resolve_escalation_msg_impl` (`bus.escalation_resolve_msg`) and wakes the requester (`bypass_breaker=True`).
  - `decision=True` or `to="human"`: delegates to `_open_decision_escalation_impl` (`bus.escalation_open`). Non-root-owners are stripped of `to="human"` / `audience="human"` (enforcing 3-tier escalation).
- **Mention & Retired-Addressee Validation:** Parses `@name`, `@all`, `#channel`, and role-prefix groups (`@coder` -> `coder-1, coder-2`); rejects retired `@name` mentions with `_retired_addressee_hint` (suggesting active same-role & live teammates) and rejects leading unknown `@mentions`.
- **`grant_paths`:** Authority-only (`owner` or `@coordinator`/`@lead`), requires `kind="steer"` (inferred automatically when `grant_paths` is passed without `kind`) and a single live teammate target; merges writable paths via `bus.grant_member_paths` or `roster.allowed_paths_json`.
- **Auto-Resolution & Wakes:** When an authority sender (or addressee answering a direct `need_decision`) posts, calls `bus.escalation_resolve_for_session` and `bus.step_reactivate_blocked_for_member`, clears watchdog pause, and wakes concrete non-self targets via `loop_driver.notify_owner_or_wake`. `@all` posts without waking (`targets = [None]`).
- **Return:** `{ok, scope_id, message_id, board_seq, channel, woke, reopened?, granted_paths?, attachments?, thread_id?, reply_to?}`.

---

### 3.5 `hive_inbox` (`swarm-collab` — `L3577–3722`)

**Schema:** `required: []`.

- **Wave-1 / v23 Paging & Filtering (`E1`):**
  - `since_seq` (`>= 0`, `None` uses stored cursor), `before_seq` (`>= 1` reverse paging), `limit` (default `40`, clamped `[1, 200]`), `channel` (default `"main"`), `thread_id`, `pinned_only`, `kinds` (e.g. `["info", "steer", "verdict", "need_decision"]`), `from_member` (`@name` or session ID), `max_chars` (default `16000`, clamped `[200, 200000]`), `compact` (`bool`), and unlisted `advance` (default `True`).
- **Dual-Mode Execution:** Inspects `inspect.signature(_bus.inbox_bounded).parameters` and passes supported filter kwargs down to SQL; falls back to post-filtering in Python if older `bus.inbox_bounded` signatures omit any parameter.
- **Payload Bounding & Cursor Tracking:**
  - Strips `attachments_json`, injects `seq`/`board_seq` and per-attachment `hint`.
  - When `compact=True`, populates `preview` (`<= 320` chars) and pops raw `body` whenever `preview`, `attachments`, or `artifact_id` is present (`est_len = len(preview) + 80`).
  - Stops appending once `char_budget + est_len > max_chars` (always returning at least 1 message if available), sets `has_more = True`, computes `next_since_seq = max(seqs)`, and normalizes `head_seq` via `_root_board_head`.

---

### 3.6 `hive_submit` (`swarm-leaf` — `L2442–3216`)

**Schema:** `required: []`. Tool description explicitly warns: *"Report completion, verdict, or blocker (not chatter — use hive_post). End turn after."*

- **Parameters & Aliases:** `outcome` (*`status`*, *`verdict`*), `summary` (*`message`/`body`/`text`*), `target` (*`target_step_id`*) / `targets` (comma/list), `files` (*`files_changed`*), `evidence` (*`evidence_refs`*), `attachments`, `claims` (`[{text, source}]`), `verdict_data`, `checks`, `artifacts_produced`, `structured_output`, `contract_schema`, `required_fields`, plus unlisted `step_id`.
- **Role-Based Branching:**
  1. **Reviewer / Judge Path** (`step_prof.can_judge` or `caller_is_judge` or explicit `verdict`/`pass`/`needs_info` or `target` + `fail`):
     - Judges require `pass`, `fail`, or `needs_info` (`done` is rejected for judges; `pass` without target/verdict on a non-judge is coerced to `done` with `note`).
     - **Contract Validation (`E2`/`E3`, `L2391–2439`):** For verdicts != `NEEDS_INFO`, `_validate_contract_requirements` merges `required_fields` + `contract_schema.required` + `contract_schema.properties.<k>.type` across step `work_packet_json` and submit args, checking `verdict_data`, `structured_output`, `checks`, `artifacts_produced`, and standard args. Fails with **`error_code="contract_incomplete"`** and `missing=[...]`.
     - **`blind_visual_verdict` Guard:** Blocks `PASS` if a visual reviewer (`critic`, `verifier`, or UI/visual-named judge) admits lacking vision/screenshot access while image/screenshot artifacts exist in the scope.
     - **`sycophancy_guard`:** When `qa_gate_mode != "advisory"`, blocks `verifier`/`breaker`/`critic` from submitting `PASS` with zero `evidence_refs`, `attachments`, producer `artifacts`, or `evidence_runs` rows.
     - **`NEEDS_INFO`:** Parks step as `'waiting'`, opens `escalation_open` / `need_decision` directed to `@coordinator`/`@primary`, wakes coordinator, returns `{ok, scope_id, step_id, target_step_id, verdict: "NEEDS_INFO", message_id, board_seq}`.
     - **`PASS` / `FAIL`:** Calls `bus.verdict_record` (supports multi-target coalesced verdicts), patches structured bundle onto `verdict` artifact `meta_json`, supersedes lane failures on `PASS`, marks judge's own step `done`, triggers `on_step_completed` if standalone or wakes `@coordinator`.
  2. **Builder / Worker Path** (`done`, `fail`/`failed`, `blocked`):
     - On `done`: runs `_validate_contract_requirements` (`contract_incomplete`), then `_validate_citation_oracle_claims` (`citation_oracle_failed` if `scopes.oracle_manifest_json.oracle_type == "citations"` and `claims` lack valid HTTP/file/artifact/workspace sources).
     - **Evidence Gate (`L3000–3077`):** For writable non-coordinator, non-judge steps on `done`: checks `artifacts` (`type='evidence'`, `attempt=attempt_cur`, `valid != False`, `returncode == 0`) matching live `git_tree_sha` and `evidence_cmd` (via `_cmd_satisfies_compat`, which also accepts `_PROBE_CMD_RE` probes). Non-code roles (`briefer`, `synthesizer`, `documenter`, `researcher`, `auditor`, `secretary`, `editor`, `librarian`, `planner`, `strategist`, `analyst`) bypass when no `acceptance_cmd` is set or when non-evidence artifacts/attachments exist. Fails with `evidence_required` on missing/stale evidence.
     - Calls `bus.step_submit`, records `structured-output-{step_id}` report artifact, releases all member/step claims (`claim_release_for_member` / `claim_release_all`), collects worktree deliverables (`collect_worktree_handback_files`), rebases/enqueues worktree branch (`enqueue_and_rebase_worktree`), signals board, and wakes `@coordinator`. Returns `{ok, scope_id, step_id, status, note?, attachments?, handback_files?, merge_queue?, conflict?, conflict_files?, next}`.

---

### 3.7 `hive_memory` (`swarm-collab` — `L7449–7646`)

**Schema:** `required: []`.

- **Actions & Aliases:** Canonical `query`, `put`, `verify`, `retract` + 17 aliases in `_MEMORY_ACTION_ALIASES` (`list/get/read/search/find/lookup -> query`; `set/add/store/write/save/record/update -> put`; `confirm/dispute -> verify`; `delete/remove/forget -> retract`). If `action` omitted: defaults to `put` when `key`+`value` present, `verify` when `fact_id`+`verdict` present, else `query`.
- **Kinds (`8`):** `env`, `port`, `schema`, `contract`, `cmd`, `decision`, `artifact`, `convention` (default `"env"` on `put`).
- **Validation & Behavior:**
  - `confidence` / `min_confidence`: finite float in `[0.0, 1.0]`, booleans rejected (`ValueError`).
  - `put`: parses JSON-shaped string values (`{`/`[`), supports `supersedes_id` via `fact_id`, cross-scope `project_key`, `evidence_ref`, and triggers `loop_driver.wake_fact_subscribers(ctx, conn, scope_id, key, value)`.
  - `query`: uses `bus.fact_search` (FTS with `max_tokens` clamped `[100, 8000]`, default `1500`) if `query` string is non-empty, else `bus.fact_query` (`since_id`, `min_confidence`, `project_key`, `limit` default `50` max `100`), with prefix/substring post-filtering on `key`.
  - `verify`: `fact_id` + `verdict` (`confirmed` | `disputed`) + optional `evidence_ref`.
  - `retract`: `fact_id` + optional `reason`/`body`.

---

### 3.8 `hive_artifact` (`swarm-collab` — `L7649–7940`)

**Schema:** `required: ["action"]`. Actions: `publish`, `list`, `fetch`, `get` (alias -> `fetch`), `slice`, `annotate`.

- **`publish` (`L7672–7716`):** Requires `path` or `content` (limit `262,144` chars), optional `kind` (`diff`, `screenshot`, `image`, `visual_diff`, `report`, `table`, `log`, `file`, `data`; default `"file"`), `name`, `body` (caption). Routes through `_ingest_attachments` (`_allowed_attachment_roots` **B5** confinement + CAS blob vault + `artifacts` insert linked to active `step_id`). Returns `{ok, scope_id, artifact_id, name, kind, mime, bytes, sha256, path, uri, preview}`.
- **`list` (`L7718–7755`):** Optional `kind` filter and `limit` (default `30`, max `100`). Joins `artifact_annotations` counts; returns `{ok, scope_id, artifacts: [{artifact_id, name, kind, mime, bytes, version, step_id, producer, annotations_count, uri, preview}], count}`.
- **v23 Multi-Key Lookup (`fetch` / `slice` / `annotate`):** Resolves by `artifact_id`, **or** `name` (exact or basename match), **or** `uri`/`path`, optionally pinned by `version` (searches top `250` rows ordered by `version DESC, id DESC`).
- **`fetch` (`L7847–7880`):** Includes `annotations` list. For images (`image/*` or `image`/`screenshot`/`visual_diff`), returns `hint: "Image artifact — inspect visually using vision_analyze(image_path=path)."` without raw text. For text/blobs, reads up to `32,768` bytes via `_read_artifact_text`, clips `content` to `16,000` chars (`truncated: bool`), and suggests `slice` if truncated.
- **`slice` (`L7808–7845`):** Rejects image and binary artifacts (`_is_binary_artifact_bytes`). Reads up to `262,144` bytes, slices `start_line`..`end_line` (1-indexed, default 200 lines, hard cap **400 lines** per call).
- **`annotate` (`L7882–7929`):** Requires `artifact_id` (or `name`/`uri`) and non-empty `body` (max `16,000`). Parses `anchor` (`L10-L20`, `bbox:x1,y1,x2,y2`, JSON object, or ref string) and `severity` (`nit` | `blocker`, default `nit`) via `bus.artifact_annotate`.

---

### 3.9 `hive_task` (`swarm-collab` — `L8080–8816`)

**Schema:** `required: ["action"]`. `11` enum actions:

| Action | Auth | Key Args & Wave-1 / v23 Semantics |
|---|---|---|
| `dag` | Any member | `filter` (`"ready"|"mine"|"all"`, default `"all"`), `limit` (default `50`, max `100`). Computes `ready` (`pending`, unassigned, `_deps_satisfied_compat`), `blocked_by`, `paths`, `owner`. |
| `claim` | Any member (`paths` expansion coord-only) | `task` (`@name` or ID; optional — claims next ready task), `role`, `paths`. If `paths` supplied by non-coordinator, verifies containment via `_task_paths_within_globs` (`unauthorized`). Surfaces `warm_affinity_top` (`bus.score_warm_affinity`). Pre-binds claims and updates `steps`/`roster` `allowed_paths`. |
| `split` | Assigned owner or `@coordinator` | `task` (or active step), `subtasks` (non-empty list of `{name, objective, role?, paths?, depends_on?, edges?, subscribe_facts?}`). **C1/C2 Guard (`L8223–8229`):** Explicitly **refuses** splitting `@coordinator`'s own orchestration step (`error_code="invalid_param"`, directing to `plan_steps` or `hive_spawn`). Enforces strict path containment for non-coordinator callers, rejects forward/self cycles within `subtasks` and external `depends_on` cycles (`error_code="dag_cycle"`), and delegates to `bus.step_split`. |
| `plan_steps` | `@coordinator` / owner only | `steps` (unlisted!) or `subtasks` (`[{name, objective|brief, role?, paths?, read_only?, workstream?, acceptance_cmd?, contract_schema?, required_fields?, depends_on?}]`). Pre-declares DAG nodes (`bus.plan_steps` or `_create_step`) with intra-batch forward/self cycle detection (`dag_cycle`) so subsequent `hive_spawn` calls adopt them via **C1**. |
| `cancel` / `skip` | `@coordinator` / owner only | `task` or unlisted `step_id`, `summary`/`reason`. Calls `bus.step_cancel` / `bus.step_skip` (or `_mark_step_terminal`) and releases `step:{id}` claims. |
| `reparent` | `@coordinator` / owner only | `task` or unlisted `step_id`, `depends_on`. Resolves `@name`/ID refs, checks `_has_dag_cycle` (`dag_cycle`), updates `steps.depends_on_json` (`bus.step_reparent`). |
| `requeue` | `@coordinator` / owner only | `task` or unlisted `step_id`. **C5 Orphan Recovery:** Detects if an `active` step is orphaned (`steps.orphaned == 1`, `roster.orphaned == 1`, mismatched `boot_epoch_id`, or dead `owner_pid` via `_pid_is_alive`), refuses requeue only if truly live `active`. Resets `status='pending'`, clears `child_session`/`subagent_id`/`escalation_json`, sets `max_attempts = max(cur_max, cur_att + 1)`, returns `recovered_orphan: bool`. |
| `lease` | Caller / member | `op` (`"renew"|"release"|"transfer"|"history"`): `renew` upserts claims (`ttl_s` `[30, 3600]`, default `600`); `release` supports `paths=[...]`, `all=True` (bulk release via `claim_release_all_for_session`), or `task=<ref>` (releases `step:{id}` + owner claims), returning `error_code="not_held"` + `held_claims` on miss; `transfer` moves claims to `to=@name`; **`history` (`D2`)** queries `bus.claim_history_list` (optional `item=paths[0]`, `limit` default `50` max `200`). |
| `checkpoint` | Step owner | `task` (or active step), `summary`, `files`. Writes `checkpoint-{step_id}` artifact (`delta` if `files` else `report`) and updates `work_packet_json.checkpoint`. |
| `adopt_winner` | `@coordinator` / owner only | `winner_step_id` (or `task`), `race_group`. Marks winner `done`, marks sibling `race_group` steps `skipped`, and retires losing racers (`wake_member(..., "retire")`). |

---

### 3.10 `hive_review` (`swarm-collab` — `L8819–9084`)

**Schema:** `required: ["action"]`. Actions: `open`, `critique`, `vote`, `resolve`, `status`.

- **`open` (`L8843–8906`):** Requires `artifact_ref`. Computes quorum (`min_votes` if set, else `unanimous`=`of_n`, `super`=`ceil(2*of_n/3)`, `majority`=`of_n//2 + 1`). Defaults `blind=True`, `ab_swap=False`, `max_rounds=2`. **Cross-Family Judge Auto-Selection (`L8863–8878`):** If `reviewers` is omitted and `policies.infer_model_family` knows the author's model family, auto-selects the first non-retired roster member from a **distinct** model family (`cross_family_judge`).
- **`critique` (`L8908–8960`):** Requires `review_id` and `body`. Runs `_validate_contract_requirements` (**E2/E3**, `contract_incomplete`) against `verdict_data`, `checks`, `artifacts_produced`, `structured_output`, `contract_schema`, `required_fields`. Parses `target` via `_parse_anchor` and records change request (`severity`: `nit`|`blocker`).
- **`vote` (`L8962–9036`):** Requires `review_id` and `decision` (`approve`|`request_changes`|`abstain`). Validates declarative contract (`contract_incomplete`), records vote via `bus.review_vote`, persists a `review-{review_id}-vote` `verdict` artifact if structured bundle is non-empty, and wakes the artifact author when state transitions to `changes_requested`, `escalated`, or `converged`.
- **`resolve` (`L9038–9061`):** Marks change requests resolved (`bus.review_resolve(..., next_round=True)`), returning `open_change_requests`.
- **`status` (`L9063–9073`):** Returns blinded/unblinded review state (`bus.review_status`) for `viewer_session`.

---

## 4. Bundled Skills & Reference Architecture (`skills/swarm*`)

`packages/plugin/__init__.py` registers two bundled skills via `ctx.register_skill(...)` using a zero-PyYAML frontmatter parser (`_parse_skill_frontmatter`). Six deep-dive reference files sit under `skills/swarm/references/` and load strictly on demand via `skill_view('swarm', file_path='references/<file>.md')`.

### 4.1 Playbook Split & Token Footprint

| Skill / Reference File | Audience & Role | Chars | Est. Tokens (`chars/4`) | Lines | Loading Mechanism |
|---|---|---:|---:|---:|---|
| `skills/swarm/SKILL.md` | **Vision-Only Primary:** launch (`hive_scope(open)` + `hive_spawn(role="coordinator")`), open-ended vs concrete routing, pushback/auto-reopen, hygiene | `2,607` | `651.8` | `22` | On-demand via `skill_view('swarm')` |
| `skills/swarm-cooperation/SKILL.md` | **Shared Protocol:** Primary + `@coordinator` + workers (`plan_steps`, batch `workers`, disjoint `paths`, `hive_memory`, `hive_inbox`, non-author QA, `retire all_settled`, `close`) | `1,941` | `485.2` | `13` | On-demand via `skill_view('swarm-cooperation')` |
| `references/topologies.md` | 6 topology presets, cyclic `edges_json`, `integrate`, `0=unlimited` limits | `2,748` | `687.0` | `25` | `skill_view('swarm', file_path=...)` |
| `references/campaigns-and-epochs.md` | `bounded`/`metric`/`overnight` campaigns, 6 KB capsules, 4 breakers, 5D budget | `2,141` | `535.2` | `26` | `skill_view('swarm', file_path=...)` |
| `references/worktrees-and-oracles.md` | Worktree pool, auto-commit/handback, Tier-3 approvals, oracle anti-tamper, `audit_chain` | `1,823` | `455.8` | `18` | `skill_view('swarm', file_path=...)` |
| `references/domain-playbooks.md` | Full-stack web, CLI/systems, research fan-out, `env_runtime` facts | `1,703` | `425.8` | `22` | `skill_view('swarm', file_path=...)` |
| `references/qa-and-verification.md` | 3-tier QA protocol, read-only SWE/research QA, `strict`/`adaptive`/`advisory` | `1,698` | `424.5` | `18` | `skill_view('swarm', file_path=...)` |
| `references/ade-mission-control.md` | Replay/fork, flamegraph spans, pod steering, morphing, opt-in playbooks | `1,563` | `390.8` | `17` | `skill_view('swarm', file_path=...)` |
| **Total Skills Corpus** | `2` `SKILL.md` + `6` `references/*.md` | **`16,224`** | **`4,056.0`** | **`161`** | Max baseline if Primary loads `swarm`: `~652` tok |

### 4.2 Discovery Isolation (`A2`), Tamper Protection & Authority Precedence (`G2`)

- **Advisory Discovery (`A2`):** Calling `skill_view('swarm')` sets `mark_swarm_discovery(sid)` (queueing `_SWARM_DISCOVERY_HINT` in `hooks.py`), **never** `mark_swarm_opt_in`. Tools remain unblocked until the user arms a swarm via `/swarm <goal>` or explicit launch phrasing.
- **Unconditional Skill Protection (`hooks.py:L2797–2819`):** `skill_manage` edits targeting `swarm` or `swarm-cooperation`, as well as file/shell mutations targeting `$HERMES_HOME/skills/swarm*` or `plugins/hermes-swarm`, are blocked across all sessions; dev-repo skill edits are blocked whenever a swarm scope is open or recently closed.
- **Authority Precedence (`G2`, `runtime_state._AUTHORITY_ORDER`):** Injected into both `_ROOT_PROMPT_PREFIX` (`max_chars=1200`, Turn-1 sticky for KV-cache safety) and `_DYNAMIC_ORCHESTRATION_GUIDANCE` (returned by `hive_scope(open)` / `hive_spawn` auto-open):
  > `user's newest instruction > executable truth in the repo/system > runtime hooks > live hive_* tool schemas and loaded swarm skills > active config > older persistent memory`
  Explicitly prevents stale `MEMORY.md` entries or older skill text from overriding an active user directive or live schema (`test_v22_wave1.py::test_g2_owner_outranks_stale_strings`).

---

## 5. Architectural Tensions & Consultation Questions

### 5.1 `tools.py` Monolith (`9,103` Lines, `436 KB`)

`tools.py` currently houses all `9` public handlers, `3` legacy handlers, attachment confinement, workspace path safety, contract validation, and DB session plumbing in a single `9,103`-line module:

- **Concentration hotspots:**
  - Attachment/workspace security & CAS ingest: `L805–1989` (`~1,185` lines, including `305`-line `_allowed_attachment_roots` and `240`-line `_ingest_attachments`)
  - `hive_scope`: `L4800–5913` (`1,114` lines) + `~270` lines of scope helpers
  - `hive_submit`: `L2442–3216` (`775` lines) + `~115` lines of oracle/contract helpers
  - `hive_task`: `L8080–8816` (`737` lines) + `~135` lines of path-glob helpers
  - `hive_spawn` + batch/warm/adoption/claim-transfer: `L5916–7231` (`1,316` lines)
  - `hive_post` + escalations: `L3219–4153` (`~740` lines excluding `hive_escalate`)
  - `hive_artifact`, `hive_review`, `hive_memory`, `hive_inbox`: `146–292` lines each
- **Dead / un-adopted abstraction (`_ToolCtx`):** `_ToolCtx` and `_open_tool_ctx` (`L509–607`) were introduced to centralize `_unwrap_args` + `_connect_for_session` + `_resolve_scope_id` + cleanup, **but zero handlers call `_open_tool_ctx`**; all 12 handlers duplicate the same 15-line connection/auth/cleanup boilerplate.
- **Repeated `inspect.signature` probing:** Handlers repeatedly call `inspect.signature(_bus.*)` per tool invocation (e.g. `post_msg`, `inbox_bounded`, `step_submit`, `verdict_record`, `scope_open`, `scope_close`, `blob_store_file`, `claim_release`, `claim_history_list`) to tolerate older `bus` stubs, adding hot-path reflection overhead and masking interface drift.
- **Proposed modular split (`packages/plugin/tools/` package):** Split into `tools/common.py` (`_ToolCtx`, `_fail`, `_ok`, coercion), `tools/confinement.py` (workspace/symlink/ADS/`_allowed_attachment_roots`/`_ingest_attachments`), `tools/scope.py`, `tools/spawn.py`, `tools/messaging.py` (`hive_post`, `hive_inbox`, escalations), `tools/tasks.py`, `tools/submit.py`, `tools/collab.py` (`hive_memory`, `hive_artifact`, `hive_review`), and `tools/legacy.py`, re-exporting all symbols in `tools/__init__.py` so `_kit.load("tools")` and `importlib` test loaders remain 100% compatible.

### 5.2 Loose-In Schema vs. Handler Drift & Hermes `jsonschema` Validation

`test_v15_deferred_schemas_pass_hermes_validator` verifies that Hermes's `tools.deferral.validate_deferred_call_args` runs `jsonschema` against the deferred tool schemas at call time:
- Consequently, top-level `additionalProperties: false` is omitted across all 9 schemas and `required` is `[]` on 5 tools (`hive_submit`, `hive_post`, `hive_inbox`, `hive_memory`, `hive_spawn`) so runtime aliases (`body`, `files_changed`, `role_profile`, `team`, etc.) pass `jsonschema`.
- **Observed schema-vs-handler drift (verified in `tools.py` vs `schemas.py` & `test_v23`):**
  1. **Undeclared primary parameters actively used by handlers:**
     - `hive_task(action="plan_steps")` accepts `steps=[...]` (`L8593`), and `cancel`/`skip`/`reparent`/`requeue` accept `step_id` (`L8707`), yet `HIVE_TASK` only declares `subtasks` and `task`. Meanwhile, `hive_task(action="split")` reads `subtasks` only (ignoring `steps`).
     - `hive_scope` `approval_resolve` / `approvals_list` require `status`/`decision` and `reason`; `suspend`/`reopen` read `reason`; `campaign_*` reads `campaign_id`; `status` reads `limit`/`include_vision`/`include_messages` — none are in `HIVE_SCOPE.parameters.properties`.
     - `hive_post` reads `kind` (`info`/`need_decision`/`verdict`/`steer`), yet `kind` is absent from `HIVE_POST`.
     - `hive_submit` reads `step_id`, `status`, `verdict`; `hive_inbox` reads `advance`; `hive_spawn` reads `isolation_mode` (schema declares `isolation`) and `evidence_cmd`.
  2. **Test-exposed alias gap (`hive_artifact(annotate)`):** In `test_v23_production_hardening.py:L602`, the test passes `line_start=2` to `hive_artifact(action="annotate")`, which `tools.py:L7910` silently drops because `annotate` only reads `args.get("anchor")` (and `HIVE_ARTIFACT` only declares `anchor`).
  3. **Loose enum/type gaps:** Because `HIVE_SPAWN.workers.items.properties.role` lacks `enum: _ROLES_ENUM` (unlike top-level `HIVE_SPAWN.properties.role`) and `hive_scope` / `hive_task` omit `additionalProperties: false`, models discovering tools via `tool_describe` do not see `steps`, `campaign_id`, `status`, `reason`, `kind`, or `advance` in the schema, while typos in optional parameters pass `validate_deferred_call_args` silently.

### 5.3 Tool Payload Token Bloat

Despite tight schema budgets (`3,570` tok total), runtime **response payloads** can still bloat agent context windows:

- **`hive_scope(action="status")`:** Defaults to `compact=False` and `limit=0` (unlimited SQL rows!). On large 32-worker swarms (`test_v23` scale test), a single un-compacted `status` call returns every `steps` row, every `members` row, every live+expired `claims` row, up to `100` `structured_verdicts` (including full `checks`/`verdict_data`), up to `15` `claim_history` entries (`50` if `include_claim_history=True`), and up to `40` `320`-char `messages` previews if `include_messages=True`.
- **`hive_inbox`:** Defaults to `max_chars=16000` (`~4,000` tok) and `compact=False`, returning full `body` strings up to `limit=40`.
- **`hive_artifact(action="fetch")`:** Returns up to `16,000` chars inline (`~4,000` tok) plus the entire `annotations` array without pagination.
- **`hive_task(action="dag")`:** Returns up to `50` nodes (max `100`) with full `paths` arrays per node.

### 5.4 Consultation Questions

1. **Loose-In Schema Strictness vs. Discoverability:** Should `schemas.py` expose all active action parameters (`campaign_id`, `status`, `reason`, `steps`, `kind`, `step_id`) in `properties` (using `oneOf` or action-grouped descriptions) while keeping `additionalProperties` open for aliases, or should `tools.py` deprecate undocumented aliases and move toward strict `jsonschema` per-action sub-schemas?
2. **Default-Compact Read Tools:** Should `hive_scope(action="status")`, `hive_inbox`, and `hive_artifact(action="fetch")` flip to `compact=True` (or tighter defaults like `max_chars=6000` / `content_preview=2000`) by default to prevent coordinator context bloat on 32+ worker swarms, requiring explicit opt-in for full verbose dumps?
3. **Eliminating `LEGACY_TOOL_HANDLERS` & `hooks.py` Inference Debt:** Is it safe in v24 to remove `hive_wake`, `hive_claim`, and `hive_escalate` from `runtime_state._HIVE_TOOL_NAMES` and `hooks._infer_hive_tool_from_args` (migrating the remaining unit tests like `test_v23` `hive_claim` to `hive_task(action="claim"|"lease")`), or does cross-version replay/inference still require them?
4. **Modularizing `tools.py` & Replacing `inspect.signature` Probing:** When splitting `tools.py` (`9,103` lines) into `packages/plugin/tools/`, should we adopt `_open_tool_ctx` (`_ToolCtx`) uniformly across all handlers and replace per-call `inspect.signature(_bus.*)` checks with a single versioned bus capability adapter resolved once at import/boot?
5. **Skill vs. Schema Redundancy:** `skills/swarm/SKILL.md` (`652` tok) and `skills/swarm-cooperation/SKILL.md` (`485` tok) both repeat tool usage signatures (`hive_task(plan_steps|cancel|reparent)`, `hive_inbox(since_seq, limit, max_chars)`, `hive_scope(suspend|resume)`), duplicating `schemas.py` (`3,570` tok) and `_ROOT_PROMPT_PREFIX` (`~300` tok). Should `SKILL.md` strip parameter-level repetition and focus exclusively on behavioral invariants and decision heuristics?
