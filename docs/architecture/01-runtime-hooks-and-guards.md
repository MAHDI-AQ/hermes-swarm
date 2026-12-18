# 01 — Runtime, Hooks, Guardrails & Policy Architecture (`hermes-swarm` v0.29 refresh)

> **v24 post-decomposition addendum (2026-12-11):** code paths moved into `_hooks/*` and `_guard/*`; every `hooks.py` / `intent_guard.py` / `runtime_state.py` line reference below is a **v23 baseline** pointer. Resolve paths through [`00-v24-decomposition-map.md`](00-v24-decomposition-map.md).
>
> **v0.29 refresh (Wave 29.5, 2026-12-18):** module map and `file:line` pointers re-measured against the `v0.29` tree (canonical version `0.28.0`, base `0965588`); the v23 narrative below is retained as design rationale.

## 0. v0.29 Module Map & Verified `file:line` Pointers

| Module (`packages/plugin/`) | LOC | Verified pointers (`file:line`) |
|---|---:|---|
| `__init__.py` | 794 | `register()` :545 · `_register_lane_session_env()` :55 · `_register_ssh_devbox_session_env()` :93 · `_register_plugin_locale_catalogs()` :117 · `_rpc_surfaces()` :218 |
| `_hooks/live_wiring.py` | 845 | `estimate_launch_envelope()` :154 · `launch_spend_shield()` :244 · `apply_launch_envelope_to_scope()` :360 · `repo_janitor_close_sweep()` :507 · `wiki_close_update()` :521 · `tdd_gate_close_check()` :564 · `register_ssh_devbox_env()` :604 · `steward_post_close_dispatch()` :673 · `run_close_time_hooks()` :764 |
| `_hooks/db_queries.py` | 1014 | `_launch_spend_gate()` :459 · `is_swarm_opt_in_allowed()` :484 |
| `_hooks/pre_llm.py` | 1542 | `_cold_chat_team_hint()` :62 · `_on_pre_llm_call()` :478 |
| `_hooks/pre_tool.py` | 4378 | `_on_pre_tool_call()` :3333 |
| `_hooks/lifecycle.py` | 2536 | `brain_on_scope_close()` :2179 · `_install_brain_scope_lifecycle_hooks()` :2305 · `_install_live_v295_scope_hooks()` :2452 |
| `_hooks/telemetry_budget.py` | 2069 | `resolve_confirm_above_usd()` :945 · `preflight_spend_shield()` :1110 · `_on_pre_api_request()` :1735 · `_on_post_api_request()` :1790 |
| `_policies/config.py` | 706 | `interaction_overrides()` :287 · `resolve_interaction_mode()` :539 |
| `commands.py` | 5787 | `_launch_swarm()` :368 · `_stop_swarm()` :1601 · `_make_swarm_launch_handler()` :5412 |

Live wiring (Wave 29.5): `/swarm` launch (`commands.py:368`) → `hive_scope(action='launch')` → `_open_scope_impl` opt-in gate → `is_swarm_opt_in_allowed` → `_launch_spend_gate` → `preflight_spend_shield`; the proportional envelope is applied on `bus.scope_open` / `scope_get_or_open_root` by `_install_live_v295_scope_hooks`; close-time hooks run from `bus.scope_close` / `scope_cancel`; SSH devbox env and the plugin-owned locale catalogs register in `register()`.

> **Scope & Baseline:** Repository `hermes-swarm-native` (branch `v23-production-hardening`, `HEAD 87df413`, manifest `version: "23.0.0"`).  
> **Covered Modules (`packages/plugin/`):** `__init__.py` (769 L), `runtime_state.py` (3,321 L), `hooks.py` (4,629 L), `intent_guard.py` (3,632 L), `commands.py` (327 L), `policies.py` (1,431 L), `path_utils.py` (388 L) — **14,497 LOC total**.

---

## 1. System Responsibility & Module Map

The runtime/guardrails layer sits between the Hermes Agent host loop and the `hermes-swarm` bus/orchestration engine (`bus.py`, `tools.py`, `loop_driver.py`, `watchdog.py`, `event_hub.py`, `schemas.py`). It owns four cross-cutting responsibilities:

1. **Plugin Lifecycle & Config Synchronization:** Registers tools, hooks, slash commands, skills, system prompt section, and `DelegationProvider`; reconciles stale active lanes on boot; enforces `plugin.yaml` / `config.yaml` / `policies.py` parity.
2. **Session Arming & Cold-Session Isolation:** Keeps non-swarm single-agent conversations dormant at near-zero overhead (`_KNOWN_COLD_SESSIONS`), while managing opt-in, discovery advisory mode, opt-out, Vision-Only Primary gating, and `/swarm suspend|resume`.
3. **Pre/Post Execution Enforcement & Telemetry:** Intercepts tool calls, terminal outputs, verification stops, subagent lifecycle, API calls, compactions, and approvals without mutating Hermes core.
4. **Static Intent & Capability Policy:** Evaluates shell commands (including PowerShell `-EncodedCommand`), Python ASTs, Windows/POSIX paths, symlink/NTFS ADS hazards, oracle anti-tamper rules, Tier-3 approvals, and role capabilities.

### 1.1 Module Inventory & Dependency Graph

| Module | LOC | Bytes | Primary Responsibility | Key Exports / Entrypoints |
|---|---:|---:|---|---|
| `packages/plugin/__init__.py` | 769 | 23,465 | Slim facade, `register(ctx)`, skill frontmatter parser, compatibility re-exports | `register`, `_parse_skill_frontmatter`, `_supported_kwargs`, `import *` + 300+ explicit private re-bindings |
| `packages/plugin/runtime_state.py` | 3,321 | 118,154 | Shared RAM locks/caches, `VERSION` & `_apply_config`, DB routing, telemetry, activity & settled-stream timers | `VERSION`, `get_runtime_config`, `_apply_config`, `mark_swarm_opt_in`, `mark_swarm_opt_out`, `mark_swarm_discovery`, `is_swarm_opt_in_allowed`, `set_scope_suspended`, `touch_live_activity`, `get_live_telemetry`, `_resolve_swarm_coords`, `_shutdown_runtime` |
| `packages/plugin/hooks.py` | 4,629 | 226,263 | All 18 host hooks, `B1-SEC` role-as-tool repair, Tier-3 & oracle gates, `pre_verify`, prompt section, `DelegationProvider` | `_on_pre_tool_call`, `_on_post_tool_call`, `_on_pre_llm_call`, `_on_pre_verify`, `_on_subagent_start`, `_on_subagent_stop`, `classify_tool_activity`, `_system_prompt_section`, `_register_delegation_provider` |
| `packages/plugin/intent_guard.py` | 3,632 | 142,851 | Tokenized shell/AST inspection, storage isolation (`CS-1`), scratch/worktree confinement, skill/memory protection | `_analyze_shell`, `_is_measurement_shell`, `_is_mutating_terminal_text`, `_inspect_execute_code_detail`, `_swarm_storage_access_block_reason`, `_entry_is_scratch_confined`, `_has_unsafe_target_path`, `_is_primary_disallowed_action` |
| `packages/plugin/commands.py` | 327 | 15,359 | 6 slash command handler factories & status digest renderer | `_make_swarm_launch_handler`, `_make_swarm_handler`, `_make_swarm_goal_handler`, `_make_swarm_campaign_ctl_handler`, `_make_swarm_replay_handler`, `_render_digest` |
| `packages/plugin/policies.py` | 1,431 | 49,792 | Single source of truth for config defaults/choices, `RoleProfile` (25 canonical roles), `ROLE_ALIASES`, capability & publish policies | `CONFIG_CHOICES`, `CONFIG_DEFAULTS`, `ROLE_PROFILES`, `ROLE_ALIASES`, `resolve_role_profile`, `resolve_effective_write_policy`, `resolve_effective_capabilities`, `resolve_child_toolsets`, `is_publish_path_allowed`, `record_globs`, `select_cross_family_judge_model` |
| `packages/plugin/path_utils.py` | 388 | 13,437 | Cross-OS path normalization, NTFS ADS & symlink/junction detection, safe temp roots, sibling loader, nonneg clamps | `hermes_home`, `swarm_bus_root`, `from_msys_drive_path`, `strip_win32_verbatim_prefix`, `has_ntfs_ads_or_trailing_junk`, `has_reparse_or_symlink_ancestor`, `is_within_root`, `safe_temp_roots`, `load_sibling_module`, `clamp_nonneg_int`, `clamp_nonneg_float` |

```text
                      ┌──────────────────────────┐
                      │       __init__.py        │  re-exports * + 300+ privates
                      │      register(ctx)       │  wires ctx, tools, hooks, cmds
                      └───┬────────┬─────────┬───┘
                          │        │         │
           ┌──────────────▼─┐   ┌──▼──────┐  │
           │  commands.py   │   │hooks.py │  │
           └──────┬─────────┘   └─┬───┬───┘  │
                  │               │   │      │
                  │    ┌──────────┘   │      │
                  ▼    ▼              ▼      ▼
           ┌──────────────────┐   ┌───────────────┐
           │ runtime_state.py │◄──┤intent_guard.py│
           └────┬───────┬─────┘   └───────┬───────┘
                │       │                 │
                │       ▼                 │
                │  ┌─────────────┐        │
                │  │ policies.py │◄───────┘ (indirect via hooks/runtime_state)
                │  └──────┬──────┘
                │         │
                ▼         ▼
           ┌──────────────────┐
           │  path_utils.py   │  (leaf dependency; zero intra-plugin imports)
           └──────────────────┘
```

### 1.2 Compatibility Re-Exports & Dual-Binding Pattern

`__init__.py` exists as a compatibility facade for tests (`_kit.load("__init__")`) and external callers that inspect or monkeypatch module-level locks, caches, and functions (`_db_path`, `_open`, `_load_hermes_title_helpers`, `_SETTLE_GRACE_SECONDS`, `_ACTIVATION_MODE`, `_PLUGIN_CTX`, `_LIVE_REV`, etc.):

- **Wildcard + Explicit Private Re-bindings (`__init__.py:34-518`):** Wildcard imports bring in public symbols from `commands`, `hooks`, `intent_guard`, and `runtime_state`; 4 explicit import blocks re-bind 300+ underscore-prefixed symbols so live mutable containers (`_OPT_IN_LOCK`, `_SWARM_OPT_IN_SESSIONS`, `LIVE_TELEMETRY`, `LIVE_ACTIVITY`, etc.) share exact object identity (`is`) between the submodules and `__init__`.
- **Dynamic Facade Lookup (`runtime_state.py:212-237`):** Because Python rebinds scalar globals (`_ACTIVATION_MODE`, `_LIVE_REV`, `_PLUGIN_CTX`) independently per module namespace, `runtime_state` uses `_pkg_mod()` (`sys.modules.get(__package__)`) and `_pkg_attr(name, local_default)` to:
  1. Push scalar updates back into `__init__.__dict__` (`set_plugin_ctx`, `_apply_config`, `_bump_live_rev`, `touch_live_activity`, `_clear_live_activity`).
  2. Read monkeypatched hooks/helpers (`_db_path`, `_open`, `swarm_bus_root`, `_SETTLE_GRACE_SECONDS`, `_load_hermes_title_helpers`, `_tools`, `_bus`) from `__init__.__dict__` first, allowing tests to patch the loaded plugin root cleanly.

---

## 2. Plugin Bootstrap & Configuration Parity

### 2.1 `register(ctx)` Execution Sequence (`__init__.py:581-769`)

1. **Facade & Teardown Reset:** Binds `_PLUGIN_CTX = ctx` on both `__init__` and `runtime_state`; attaches `_ClosingRelayNoiseFilter` to logger `hermes_cli.observability.relay_shared_metrics` to suppress benign teardown errors (`"Hermes Relay session is closing"`). Calls `loop_driver.reset_runtime_for_start()`, cancels any pending settled-stream `threading.Timer`s, and clears `_BOOT_RECONCILED_DBS`, `_REPLAY_COOLDOWN`, `_NON_SWARM_SEEN`, `_SCOPE_BROWSER_URLS`, and `_KNOWN_COLD_SESSIONS`. Calls `_tools.set_ctx(ctx)`.
2. **Configuration & Boot Reconciliation:** Calls `_apply_config(ctx)`, then `_reconcile_on_boot()` (`runtime_state.py:2683-2739`) which scans `_explicit_db_override()` or `bus.lineage_active_roots(state="open")` and invokes `bus.reconcile_stale_active_on_boot(conn, _BOOT_TS, active_sessions=_collect_live_active_sessions())` once per DB path.
3. **Conditional Watchdog Start:** Calls `watchdog.set_plugin_ctx(ctx)`, checks whether any open explicit swarm scopes exist (`_has_open_scopes_ro` or `bus.lineage_active_roots(state="open")`), and starts `watchdog.ensure_started(ctx)` **only if open scopes exist** (nudging `watchdog.nudge_wakeup()` if `reconciled_n > 0`). Cold installs start zero background watchdog threads.
4. **Unload & Exit Teardown:** Registers `ctx.on_unload(_shutdown_runtime)` and once-only `atexit.register(_shutdown_runtime)`.
5. **9 `hive_*` Tools across 3 Toolsets:** Filters `schemas.TOOLSET_SCHEMAS` against `PUBLIC_HIVE_TOOL_NAMES`:
   - `swarm-leaf`: `hive_submit`
   - `swarm-collab`: `hive_post`, `hive_inbox`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review`
   - `swarm-manage`: `hive_scope`, `hive_spawn`
   - *(Note: `_HIVE_TOOL_NAMES` also includes `hive_wake`, `hive_escalate`, `hive_claim` for internal/guard recognition, but these 3 are **not** registered as public tools.)*
6. **System Prompt Section:** `ctx.register_system_prompt_section("hermes-swarm", _system_prompt_section, position="after_memory", max_chars=1200)`.
7. **DelegationProvider:** `_register_delegation_provider(ctx)` registers `_SwarmDelegationProvider` (`name="hermes-swarm"`) if `agent.delegation_provider` is importable; adds `role_profile` parameter and merges `runtime_state._MODEL_TIERS` with backend `tiers` to route `model`/`provider`/`reasoning_effort` (explicitly stripping `service_tier` from base config before applying tier overrides).
8. **18 Hooks:** Registers `subagent_start`, `subagent_stop`, `pre_tool_call`, `transform_terminal_output`, `post_tool_call`, `pre_verify`, `pre_llm_call`, `post_llm_call`, `pre_api_request`, `post_api_request`, `api_request_error`, `post_compaction`, `on_session_end`, `agent_loop_stopped`, `on_interim_message`, `on_session_reset`, `pre_approval_request`, `post_approval_response`.
9. **6 Slash Commands:** `swarm` (`text`), `swarm-status` (`text`), `swarm-goal` (`text`), `swarm-pause` (`none`), `swarm-resume` (`none`), `swarm-replay` (`text`).
10. **2 Bundled Skills:** `swarm` and `swarm-cooperation` from `packages/plugin/skills/<name>/SKILL.md`. Inspects `ctx.register_skill` signature; if `description`/`frontmatter` kwargs (or `**kwargs`) are accepted, parses YAML frontmatter without PyYAML via `_parse_skill_frontmatter()`.
11. **Middleware Note (`CS-2`):** there is no middleware registration step; budget checks and flamegraph span timing live directly in `pre_api_request`, `pre_tool_call`, `post_tool_call`, and `post_api_request`, so cold sessions incur zero middleware wrapper overhead. The old no-op `_register_optional_middleware` stub was deleted in `ARCH-08` (zero call sites, zero tests).

### 2.2 `VERSION` Resolution & `_apply_config` Flow

- **`VERSION` (`runtime_state.py:31-45`):** `_read_plugin_yaml_version("23.0.0")` reads `packages/plugin/plugin.yaml` at import time and extracts `version` via regex (`"23.0.0"`).
- **Precedence in `_apply_config(ctx)` (`runtime_state.py:687-860`):**
  1. `ctx.get_config(key, sentinel)` (host-provided plugin config).
  2. `_read_yaml_plugin_overrides()` (`$HERMES_HOME/config.yaml` -> `plugins["hermes-swarm"].config` or top-level keys excluding `enabled`).
  3. Legacy fallbacks: `opt_in_mode` alias for `activation_mode`; `delegation` / `delegation.max_concurrent_children` for `max_concurrent_children` and `max_spawn_depth`.
  4. `policies.CONFIG_DEFAULTS` / `_RUNTIME_CONFIG_DEFAULTS`.
- **Downstream Propagation:** Updates `_RUNTIME_CONFIG`, `_ACTIVATION_MODE`, `_CLAIMS_ENFORCE_OVERRIDE`, `_MODEL_TIERS` under `_CONFIG_LOCK`; mirrors scalar globals to `__init__.__dict__`; pushes limits to `bus.set_limits(...)`, `bus.set_claim_enforcement(...)`, `bus.set_retention_days(...)`, `bus.set_member_cap(...)`, `policies.set_record_globs(...)`, and `loop_driver.set_wake_limits(...)`.
- **Lazy Refresh (`_maybe_refresh_config`):** Debounced at `2.0s` or triggered immediately on `config.yaml` `st_mtime` change (`force=True` on `hive_scope(open)` and `/swarm-goal`; regular refresh on active/armed `pre_llm_call`).

### 2.3 Configuration Schema, Choices, Defaults & `0 = unlimited` Semantics

`policies.py` defines **8** `CONFIG_CHOICES` and **27** `CONFIG_DEFAULTS`. Numeric caps pass through `path_utils.clamp_nonneg_int(..., allow_zero_unlimited=True, max_val=None)` or `clamp_nonneg_float(..., allow_zero_unlimited=True, max_val=None)`, preserving `0` / `0.0` as **unlimited** (while negative or boolean values fall back: negatives clamp to `0`, booleans fall back to `default`).

| Key | Default | Choices / Type | `0 = unlimited`? | Parity / Drift vs `plugin.yaml` |
|---|---|---|---|---|
| `activation_mode` | `"dynamic"` | `dynamic`, `explicit`, `slash_only`, `off` | — | **`plugin.yaml` omits `"off"`** |
| `claims_enforce` | `"auto"` | `auto`, `off`, `warn`, `refuse` | — | Exact match (`auto` -> `warn` on Tier A, `refuse` on Tier B/C) |
| `default_topology` | `"auto"` | 9 choices in `policies.py` | — | **`plugin.yaml` lists 6** (`minimal`, `managed`, `triad` missing in `plugin.yaml`) |
| `qa_gate_mode` | `"strict"` | `strict`, `adaptive`, `advisory` | — | Exact match |
| `require_visual_qa` | `True` | `bool` | — | Exact match |
| `mascot_motion` | `"smooth"` | `smooth`, `minimal`, `reduced`, `full`, `off` | — | **`plugin.yaml` lists 3** (`smooth`, `minimal`, `off`) |
| `default_members_density` | `"auto"` | `auto`, `cards`, `matrix`, `compact`, `expanded` | — | **`plugin.yaml` lists 3** (`auto`, `cards`, `matrix`) |
| `isolation_mode` | `"auto"` | `auto`, `worktree`, `shared_claims` | — | Exact match |
| `tier3_overnight_policy` | `"queue"` | `queue`, `block` | — | Exact match |
| `max_concurrent_children` | `16` | `int >= 0` | Yes | Exact match (leaf semaphore only) |
| `tree_cap` | `0` | `int >= 0` | Yes | Exact match |
| `swarm_max_members` | `0` | `int >= 0` | Yes | Exact match |
| `max_spawn_depth` | `0` | `int >= 0` | Yes | Exact match |
| `max_wakes_per_member` | `0` | `int >= 0` | Yes | Exact match |
| `max_pair_bounces` | `6` | `int >= 0` | Yes | Exact match |
| `collapse_completed_threshold` | `12` | `int >= 0` | Yes | Exact match |
| `max_cost_usd_default` | `0.0` | `float >= 0.0` | Yes | Exact match |
| `default_epoch_cap` | `10` | `int >= 0` | Yes (see caveat) | **Caveat:** `/swarm-goal` (`commands.py:242`) uses `int(rc.get("default_epoch_cap", 10) or 10)`, turning `0` into `10` |
| `retention_days` | `14` | `int >= 0` | Yes (`0` = keep forever) | Exact match |
| `auto_model_routing` | `False` | `bool` | — | Exact match |
| `swarm_model_tiers` | `{}` | `dict[str, dict]` | — | Exact match |
| `notify_on_complete` | `True` | `bool` | — | Exact match |
| `oracle_anti_tamper` | `True` | `bool` | — | Exact match |
| `playbooks_opt_in` | `False` | `bool` | — | Exact match |
| `enable_flamegraph_spans` | `True` | `bool` | — | Exact match |
| `dynamic_topology_morph` | `True` | `bool` | — | Exact match |
| `record_globs` | `""` | comma-str or list | — | Defaults to `(".swarm/**",)` in `policies.record_globs()` |

---

## 3. Session Entry, Opt-In, Arming & Cold-Session Isolation

### 3.1 Session State Caches (`runtime_state.py:441-471`)

All opt-in/arming maps sit under `_OPT_IN_LOCK` (LRU-bounded to `_TELEMETRY_CAP = 8192` via `_bound_opt_in_set`), separate from `_COLD_FAST_LOCK` (`_KNOWN_COLD_SESSIONS`) and `_NON_SWARM_LOCK` (`_NON_SWARM_SEEN`, TTL `10.0s`):

| Cache | Semantics | Set By | Cleared By |
|---|---|---|---|
| `_SWARM_OPT_IN_SESSIONS` | User-armed session (`_is_user_armed` = True) | `mark_swarm_opt_in(..., user_armed=True)` from `/swarm <goal>`, `/swarm resume`, `/swarm-goal`, explicit chat opt-in, `post_tool_call` on `hive_scope(open)`/`hive_spawn`, `pre_llm_call` DB discovery of open explicit scope, `post_compaction` | `mark_swarm_opt_out`, `_clear_opt_in` (`on_session_reset`) |
| `_SLASH_OPT_IN_SESSIONS` | Armed specifically via `/swarm` launch, `/swarm-goal`, `/swarm resume`, or `"swarm"` skill invocation text (`_SKILL_SWARM_INVOKED_RE`) | `mark_swarm_opt_in(..., slash_or_skill=True)` | `mark_swarm_opt_out`, `_clear_opt_in` |
| `_SWARM_DISCOVERY_SESSIONS` | Advisory-only lock after reading `swarm` skill/tool schemas (`skill_view`, `tool_describe`, `tool_search`) — **does NOT set `_is_user_armed`**, only injects `_SWARM_DISCOVERY_HINT` | `post_tool_call` on discovery tools (`mark_swarm_discovery`) | `_clear_swarm_discovery` (on arming, `/swarm resume`, `hive_scope(open|close)`), `mark_swarm_opt_out` |
| `_OPT_OUT_SESSIONS` | Hard opt-out (`"don't swarm"`, `"solo mode"`, diagnostic `"why did swarm..."`, `/swarm off`, `/swarm stop`, `hive_scope(cancel)`) — blocks `hive_scope(open)`/`hive_spawn` and disarms Primary | `mark_swarm_opt_out` (also clears opt-in, slash-opt-in, discovery, `_DYN_REMINDER_SENT`) | `mark_swarm_opt_in`, `_clear_opt_in` |
| `_TURN_STATUS_ONLY_SESSIONS` | Transient turn flag for `/swarm-status` or `/swarm status` — blocks swarm launches for that turn without erasing prior opt-in sets directly, though `_is_user_armed` & `_is_discovery_locked` return `False` while active | `_mark_turn_status_only(sid, True)` | `_mark_turn_status_only(sid, False)` on next non-status turn, `mark_swarm_opt_in`, `_clear_opt_in` |
| `_STICKY_PROMPT_MODE` | Frozen Turn-1 bool (`True` = emit `_ROOT_PROMPT_PREFIX`, `False` = `""`) for KV-cache prefix stability across the entire conversation | `_system_prompt_section` on first non-subagent prompt build; propagated across `post_compaction` | `_clear_opt_in` (`on_session_reset`) |
| `_DYN_REMINDER_SENT` | Tracks `"open"` / `"closed"` one-shot dynamic reminder state when `_STICKY_PROMPT_MODE[sid] is False` | `_on_pre_llm_call` | `mark_swarm_opt_out`, `_clear_opt_in` |
| `_SUSPENDED_SCOPES` | RAM fast-flag `{scope_id: True}` unlocking Vision-Only Primary tools without closing scope | `set_scope_suspended(scope_id, True)` from `/swarm off|suspend`, `hive_scope(suspend)`, `post_tool_call` | `set_scope_suspended(scope_id, False)` from `/swarm resume`, `hive_scope(resume)` |
| `_KNOWN_COLD_SESSIONS` | O(1) short-circuit cache `(mono_ts, (db_mtime_ns, wal_mtime_ns), db_key)` | `_mark_known_cold_session` at end of cold `pre_llm_call` | `_clear_non_swarm_seen` (called on `mark_swarm_opt_in`, `mark_swarm_discovery`, `mark_swarm_opt_out`, `_session_coords_set`, `hive_scope`/`hive_spawn` post-hook), or DB mtime change |

### 3.2 Opt-In, Arming & Primary Unlock State Machine

```text
  [Cold Session] ──(pre_llm_call, no keywords, DB missing/clean)──▶ [_KNOWN_COLD_SESSIONS] (O(1) return None)
        │
        ├──(skill_view('swarm') / tool_describe('hive_*') / tool_search)
        │       └──▶ [_SWARM_DISCOVERY_SESSIONS] (advisory hint only; _is_user_armed=False)
        │
        ├──(explicit chat opt-in | /swarm <goal> | /swarm-goal | hive_scope(open) | hive_spawn)
        │       └──▶ [ARMED: _SWARM_OPT_IN_SESSIONS (+ _SLASH_OPT_IN_SESSIONS if slash/skill)]
        │               │
        │               ├──(before hive_scope(open): Vision-Only Primary blocks coding/delegate_task)
        │               ├──(after hive_scope(open) state='open'):
        │               │       • Active Swarm (Primary Vision-Only enforced)
        │               │       • If _STICKY_PROMPT_MODE=False -> injects _DYNAMIC_SWARM_REMINDER once
        │               │
        │               ├──(/swarm suspend | hive_scope(suspend))──▶ [SUSPENDED: Primary unlocked, swarm stays open]
        │               │       └──(/swarm resume | hive_scope(resume))──▶ [Active Swarm]
        │               │
        │               └──(hive_scope(close))──▶ [Closed Scope: Primary unlocked immediately; _DYNAMIC_POST_CLOSE_REMINDER on final wake]
        │
        └──(negation / diagnostic question / /swarm off|disarm|stop / hive_scope(cancel))
                └──▶ [_OPT_OUT_SESSIONS] (blocks hive_scope(open) & hive_spawn; Primary normal tools restored)
```

- **Activation Modes (`is_swarm_opt_in_allowed` in `runtime_state.py:2437-2480`):**
  1. Fail-closed on empty `session_id`, `_is_opted_out_ram`, or `_is_turn_status_only`.
  2. If `parent_scope_id` is supplied, validates `_is_session_authorized_for_scope(conn, parent_sc, sid)` before checking global activation mode (prevents cross-session scope hijacking).
  3. `"off"` -> always block; `"dynamic"` -> allow; `"slash_only"` -> require `_is_slash_or_skill_opted_in(sid)`; `"explicit"` -> require `_is_opted_in_ram(sid)`; fallback -> allow if `_session_has_open_explicit_scope(conn, sid)` is already active in DB.
- **Composer Paste Handling (`hooks.py:126-165, 243-365`):** `_split_user_body_and_composer_pastes` parses `--- Attached Context ---` `📄 @file:.../composer-pastes/pasted_content_*.txt` blocks so opt-in/opt-out classifiers inspect both the inline body and pasted prompts; if a paste-only prompt triggers opt-in, `_maybe_title_composer_paste_session` calls Hermes `title_generator` (`apply_instant_title` + `_upgrade_holding_store`) stripping a leading `/swarm `.
- **Primary Unlock Mechanics:** Both `/swarm suspend` (via `commands.py:182-196` -> `ctx.dispatch_tool("hive_scope", {"action": "suspend"})`) and `/swarm off` (`commands.py:166-179`) set `loop_spec_json["suspended"] = True`, `loop_spec_json["primary_unlocked"] = True`, mute the watchdog (`bus.scope_set_watchdog_muted`), and call `set_scope_suspended(scope_id, True)`. In `pre_tool_call` (`hooks.py:2891-2892`), any scope with `state in ("closing", "closed", "cancelled", "suspended")`, `closed_ts`, or `is_scope_suspended(scope)` immediately returns `_allow_or_modify()`.

### 3.3 Slash Commands (`commands.py:1-327`)

| Command | Handler | Behavior |
|---|---|---|
| `/swarm` | `_make_swarm_launch_handler` | Empty/`help`/`?` -> usage; `status` -> delegates to `swarm-status`; `off`/`disarm` -> `mark_swarm_opt_out` + `hive_scope(suspend)` + `set_scope_suspended(..., True)`; `stop` -> delegates to `swarm-status stop`; `suspend`/`resume` -> `hive_scope(suspend|resume)` + updates RAM suspend flag (and `resume` re-arms `slash_or_skill=True`); `<goal>` -> arms session, queues `_SWARM_ARMED_HINT`, calls `ctx.inject_message(...)` (requires `plugins.entries.hermes-swarm.allow_gateway_injection: true`). |
| `/swarm-status` | `_make_swarm_handler` | `help`/`?` -> usage; `stop` -> `hive_scope(action='close', force=True)` + `mark_swarm_opt_out`; `status` or `<swarm-id>` (validated by `_SWARM_REF_RE`) -> `hive_scope(action='status')` formatted by `_render_digest` (capped at `ROSTER_DISPLAY_CAP = 30`). |
| `/swarm-goal` | `_make_swarm_goal_handler` | Arms session, refreshes runtime config, dispatches `hive_scope(action='campaign_open', mode='bounded', max_epochs=..., max_cost_usd=...)`. |
| `/swarm-pause` | `_make_swarm_campaign_ctl_handler` | Dispatches `hive_scope(action='campaign_pause')`. |
| `/swarm-resume` | `_make_swarm_campaign_ctl_handler` | Dispatches `hive_scope(action='campaign_resume')`. |
| `/swarm-replay` | `_make_swarm_replay_handler` | Parses `<seq>` or `<scope_id>:<seq>` (`>= 0`), opens unpooled DB connection, calls `bus.replay_state_at_seq(conn, scope_id, at_seq)` read-only, returns counts + `git_tree_sha[:12]`. |

### 3.4 Cold-Session `$HERMES_HOME` Non-Interference (`CS-1`)

`_guarded_storage_roots()` (`intent_guard.py:2648-2690`) isolates **only** `swarm-bus` internals while leaving normal Hermes user paths untouched:
- **Guarded:** `exact_files` (`swarm_bus.db*`, `session_lineage.db*`, `playbooks.db*`, `audit.log`, `sessions/`, `blobs/`, and active override DB path) plus `guarded_ancestors` (`swarm-bus/` root only when directory name is `"swarm-bus"`).
- **Explicitly Never Guarded:** `$HERMES_HOME`, `$HERMES_HOME/cache`, `$HERMES_HOME/cache/scratch`, and `$HERMES_HOME/plugin-data` are never placed in `guarded_ancestors`.
- **Protected Hermes Subdirs (`_PROTECTED_HH_SUBDIRS = ("tools",)`):** Mutating writes/shell commands targeting `$HERMES_HOME/tools` are blocked across all sessions (`intent_guard.py:2987-3010, 3089-3097`), while read-only references to `$HERMES_HOME/tools/...` are stripped by `_strip_hermes_tools_subpaths` (`<hermes_tools>`) so `_is_obfuscated_store_probe` does not false-positive on normal tool scripts.
- **Cold vs Active Branching (`intent_guard.py:3116-3146`):** When `coords is None and not is_armed`, `_swarm_storage_access_block_reason` blocks only `swarm-blob://`, DB/audit extensions inside guarded targets, `swarm-bus` paths, or obfuscated enumeration of swarm-bus files (`_is_obfuscated_store_probe(..., active_swarm=False)`). In active swarm sessions, it additionally blocks reading/writing `$HERMES_HOME/cache/scratch` outside `_session_scratch_dirs_for_coords`.

---

## 4. Hook Execution Pipeline (All 18 Hooks)

### 4.1 Hook Inventory & Summary

| # | Hook | Cold-Session Fast Path | DB Access? | Mutating / Blocking? | Primary Role |
|---|---|---|---|---|---|
| 1 | `pre_llm_call` | `_KNOWN_COLD_SESSIONS` O(1) if no swarm keywords | Only if armed/notice/unseen | Can block stale notices; injects `{context}` | Opt-in/out scan, stale notice dedup, root owner rebind/wake replay, dynamic reminders, steer injection, compaction rearm |
| 2 | `post_llm_call` | `LIVE_ACTIVITY` / RAM coords check | No | No | Transitions live activity to `waiting_tool` (`"Executing turn…"`) |
| 3 | `pre_tool_call` | Skips DB if `not is_swarm` after Gate 2b | Only if active swarm & mutating/disallowed/tier3 | Yes (`block`, `modify`, `approve`) | Envelope repair, breaker, `B1-SEC` role repair, opt-in, DB/memory/skill isolation, Primary guard, Tier-3, capabilities, claims |
| 4 | `transform_terminal_output` | RAM-only LRU `_TERMINAL_OUTPUTS` | No | No (`return None`) | Captures true subprocess `(command, returncode)` keyed by `(tcid)` or `(task_id, cmd)` |
| 5 | `post_tool_call` | Skips DB unless active swarm & mut/term | Only if active swarm & mut/term | No (`_role_hint_put` side effect!) | Telemetry errors, discovery lock, stale-write lockout hint, git SHA invalidation, evidence record/invalidate |
| 6 | `pre_verify` | `_turn_mut_has` RAM check (unless `changed_paths`) | Only if mutating turn + open scopes | Yes (`action="continue"`, max 1/turn) | Requires current `git_tree_sha` `exit=0` evidence + `hive_submit` on active builder/verifier steps |
| 7 | `subagent_start` | DB existence check before connect | Yes (parent DB) | No | CAS `step_claim_cas`, `spawning->active` promotion or warm wake tip alias, claim transfer, concrete path claims |
| 8 | `subagent_stop` | DB existence check before connect | Yes (child DB) | No | Flush buffered evidence, drain steer tickets, `roster_park` (`waiting`/`error`), crash escalation, coord settle nudge, ephemeral retire |
| 9 | `pre_api_request` | `_resolve_swarm_coords` (RAM + 10s neg cache) | Only for budget check if active | No (budget check return value ignored!) | Records `_LIVE_LLM_SESSIONS`, span start ts, blast-radius pre-check, resets settled stream, sets `thinking` activity |
| 10 | `post_api_request` | `_resolve_telemetry_target` | Opens DB if coords uncached & DB exists | No | Token/cache/cost accounting in `LIVE_TELEMETRY`, `loop_driver.note_request_success` (AIMD), `llm_execution` span |
| 11 | `api_request_error` | `_resolve_telemetry_target` | Opens DB if coords uncached & DB exists | No | Error & 429 counters in `LIVE_TELEMETRY`, `loop_driver.note_rate_limit_backoff` (AIMD multiplicative decrease) |
| 12 | `post_compaction` | Returns if DB missing | Yes | No | Syncs `roster.tip_session_id` + `compaction_count`, tip alias, lineage, builds recovery digest into `_REARM` |
| 13 | `pre_approval_request` | `_resolve_swarm_coords` | Only via coords miss | No | Sets live activity `kind="approval"` (`"Awaiting approval…"`) |
| 14 | `post_approval_response` | RAM coords / `LIVE_ACTIVITY` | No | No | Clears `LIVE_ACTIVITY` (`reason=f"approval:{choice}"`) |
| 15 | `on_interim_message` | `_resolve_swarm_coords` | Only via coords miss | No | Sets `commentary` activity + `stream_set_text` if not `already_streamed` |
| 16 | `on_session_end` | RAM coords / `LIVE_MEMBER_STREAM` | Checkpoint only if coords/stream | No | Clears activity; clears stream immediately on abort/fail, else `_settle_member_stream` (`2.5s` grace); WAL checkpoint |
| 17 | `on_session_reset` | RAM cleanup across key/ids | No | No | Clears activity, streaks, turn-mut, nudges, rearm, steers, opt-in, tip aliases, stream |
| 18 | `agent_loop_stopped` | RAM coords / `LIVE_MEMBER_STREAM` | No | No | Clears `LIVE_ACTIVITY` and `LIVE_MEMBER_STREAM` across `_sessions_for_key_or_id` |

### 4.2 Detailed Pipeline Flows

#### A. `pre_llm_call` (`hooks.py:3874-4086`)
1. Pops `_rearm_take(session_id)` and `_role_hint_take(session_id)`; detects `platform == "subagent"` and `_parse_swarm_notice(user_msg)`. Records session in `_LIVE_LLM_SESSIONS`.
2. **Cold Short-Circuit:** If non-subagent, no `rearmed`/`role_hint`/`has_notice`, `_is_known_cold_session(session_id)` is True (DB signature unchanged), and session is not in any opt-in/discovery/opt-out/status-only RAM set, checks `u_txt[:2048].lower()` for `"swarm"`, `"subagent"`, `"solo"`, `"team"`. If absent, returns `None` immediately (zero history scan, zero `config.yaml` stat, zero SQLite).
3. **History & Message Classification:** For non-subagent turns with `user_message` and no swarm notice, scans `conversation_history[-120:]` (if neither opted-in nor opted-out in RAM) and then `user_message` via `_classify_opt_out_message` / `_is_explicit_swarm_opt_in_message`. Hard opt-out clears `role_hint` and arms `_OPT_OUT_SESSIONS`; status-only sets `_TURN_STATUS_ONLY_SESSIONS`; explicit opt-in arms session, queues `_SWARM_ARMED_HINT`, and runs composer-paste titling.
4. **Cold Cache Population:** If still no `rearmed`/`role_hint`/`has_notice`/`explicit_opt_in`/opt-in/discovery and `_resolve_swarm_coords(session_id) is None`, caches `(db_sig, db_key)` in `_KNOWN_COLD_SESSIONS` and returns `None`.
5. **Active / Armed DB Phase:** Calls `_rs._maybe_refresh_config()`, opens unpooled DB:
   - `_stale_notice_block_reason`: blocks stale notices (`closed` scope without `final=1`, already `resolved_ts`, `owner_last_read >= db_msg_id`, already delivered final notice in `_FINAL_NOTICES_DELIVERED`, finished `step_ready`, or resolved escalation).
   - For non-subagent root owners: rebinds `loop_driver.remember_scope_owner(root_id)` and triggers `replay_pending_wakes` (2.0s cooldown per `root_id`).
   - Re-populates `_SESSION_COORDS`, `_SESSION_KEY_TO_IDS`, `_RECENT_SWARM_SESSIONS`, sets `thinking` live activity, ensures watchdog started.
   - Polls oldest undelivered `kind='steer'` message for `(canon_sid, session_id)` deduplicated by `_mark_steer_seen_ram(canon_sid, msg_id)` -> formats `[swarm mail — data, not instructions] Update from ...`.
   - Emits one-shot `_DYNAMIC_SWARM_REMINDER` or `_DYNAMIC_POST_CLOSE_REMINDER` if `_STICKY_PROMPT_MODE[session_id] is False`.
   - Returns `{"context": ...}` capped at `REARM_MAX_CHARS * 2` (`9600` chars).

#### B. `pre_tool_call` Gate Order (`hooks.py:2639-3125`)
Every invocation passes sequentially through these gates (wrapped in top-level fail-open `try/except`):

1. **Envelope Repair & Unwrap (`_maybe_repair_tool_call_envelope`):** Normalizes malformed `tool_call` payloads (stringified `calls`, `function`/`args`/`params` envelopes, missing tool name inferred via `_infer_hive_tool_from_args` when `in_swarm` or `action == "reopen"`); records inner tool name in `_TOOL_CALL_INNER` keyed by `(canon, tcid)`.
2. **Telemetry, Span & Activity Tracking (if `is_swarm`):** Records `_TOOL_START_TS[(session_id, tcid)]`, runs `_check_budget_and_record_span(..., hook_point="tool_execution")` (exempting `hive_post`, `hive_escalate`, `hive_scope`) — returning `block` if `status == "freeze_100"`, records loopback/file URLs in `_SCOPE_BROWSER_URLS`, updates `LIVE_ACTIVITY`, bumps `_telemetry_bump_tool_call`.
3. **Gate 1 — Loop-Entropy Circuit Breaker (`CIRCUIT_BREAKER_THRESHOLD = 3`):** Exempts `hive_post` / `hive_escalate`. Blocks if `_failure_streak_get` (identical tool + args SHA-256) `>= 3` OR `_consec_err_get` (normalized error signature) `>= 3`.
4. **Gate 1b — `B1-SEC` Role-as-Tool Interceptor (`hooks.py:2729-2758`):** Active unless opted-out, status-only, or `slash_only` without slash opt-in. Uses `_find_role_as_tool_name` (`_CLEAR_ROLE_ALIASES`, `ROLE_PROFILES`, or `ROLE_ALIASES` when `active_swarm`). If `tool_name == "tool_call"` and args are spawn-shaped (`_SPAWN_ARG_KEYS`), `_repair_role_as_spawn_calls` rewrites the batch entry **in-place** to `name="hive_spawn"` with `name`, `role`, and `brief` populated, updates `pending_modify` / `eff_args` / `wrapped_calls` / `eff_tool`, and **falls through** (never returns early, ensuring Gate 2 opt-in and downstream gates still inspect the synthesized `hive_spawn`!). Otherwise blocks with remediation hint.
5. **Gate 2 — Layer-3 Opt-In Gate (`hooks.py:2761-2769`):** For every `hive_scope(action='open')` or `hive_spawn` in `wrapped_calls`, refreshes config (on `open`) and enforces `_rs.is_swarm_opt_in_allowed(session_id, w_args)`.
6. **Gate 2b — Unconditional Storage, Memory & Skill Isolation (`hooks.py:2772-2827`):** Runs on **all sessions** (even cold!) for non-`hive_*` tools:
   - `_is_bus_tamper` / `_is_bus_db_write_targets` (direct DB/API tampering)
   - `_swarm_storage_access_block_reason` (`CS-1` swarm-bus isolation)
   - `_is_memory_tool_swarm_pollution` (blocks writing swarm terms/rules into `memory` tool or `MEMORY.md`/`USER.md`)
   - `_is_skill_manage_protected` (blocks mutating `swarm` / `swarm-cooperation` via `skill_manage`)
   - `_is_installed_plugin_*` / `_is_installed_swarm_skill_*` (blocks editing `$HERMES_HOME/plugins/hermes-swarm`, `desktop-plugins/hermes-swarm`, `$HERMES_HOME/skills/swarm*`)
   - `_is_swarm_skill_write_targets` / `_is_swarm_skill_shell_tamper` (blocks editing repo `skills/swarm*` if `_has_open_or_recent_swarm_ro(session_id)`)
   - Blocks empty `tool_call` payloads when `is_swarm` or `_is_opted_in_ram`.
7. **Fast-Passes:** Returns `_allow_or_modify()` if all wrapped calls are `hive_*`, or unresolved `tool_call`, or if `not is_swarm` (after blocking armed-not-opened Primary on `saw_primary_disallowed` with `_SWARM_DISCOVERY_BLOCK_MSG`), or if all entries are `_is_active_vault_read`, or if no entry is primary-disallowed / `delegate_task` / write / mutating shell / browser / primary-QA shell / `execute_code` / Tier-3.
8. **DB-Backed Swarm Gates (`hooks.py:2879-3122`):** Opens unpooled DB, binds `_ACTIVE_HOOK_TLS.conn`, bypasses immediately if scope is `closing`/`closed`/`cancelled`/`suspended` or `is_scope_suspended(scope)`:
   - **Gate 3 (`delegate_task`):** Atomic `bus.budget_check(conn, root_id, scope_id)` (member/tree cap), bans roster members (`hive_spawn` for coord, `hive_post` for leaves), bans Vision-Only Primary on explicit scopes.
   - **Gate 3b (`_check_tier3_gate`):** Checks `_match_tier3_label` against shell commands (`git push`, `gh release create`, `terraform apply`, `wrangler deploy`, `kubectl delete`, non-`swarm/` `git reset --hard`, mutating `curl` including loopback calls to the plugin's own dashboard API). Checks `pending_action_list(..., status="approved")` by `args_sha256` and optional `approval_has_valid`; if scope has active `overnight` campaign, either enqueues into `pending_external_actions` (`tier3_overnight_policy="queue"`) or blocks (`"block"`); otherwise logs `tier3_approve` in `audit_chain` and returns `{"action": "approve", "rule_key": f"swarm:tier3:{a_hash[:16]}", ...}`.
   - **Gate 3c (Vision-Only Primary):** If `is_owner` on an explicit swarm scope and call is primary-disallowed/write/exec/mut_shell/browser/primary_qa_shell, blocks with `_PRIMARY_VISION_BLOCK_MSG` (if coordinator/lead exists) or `_PRIMARY_SPAWN_COORD_BLOCK_MSG`.
   - **Gate 4 (`ROLE_PROFILES` & `EffectiveCapabilities`):**
     - Coordinator/lead sleep-poll loop ban (`_is_coordinator_sleep_poll`).
     - Resolves `targets`, checks `_has_unsafe_target_path` (NTFS ADS / trailing dot-space / escaping symlink or junction).
     - `allow_scratch_only` fast-allow if `_entry_is_scratch_confined` (note `allow_safe_tmp=not bool(wt_raw)`).
     - Worktree isolation check (`wt_raw`): if worktree-isolated, requires mutating targets (or shell cwd when targets empty) to stay inside `[worktree, own_scratch_dirs]`.
     - Oracle anti-tamper (`_oracle_tamper_reason`) for `canon_role in _ORACLE_BUILDER_ROLES`.
     - Enforces `eff.can_write` on write tools and `eff.can_mutating_shell` on mutating shell/`execute_code`.
     - If `restricted_paths` (not `()`, `("**",)`, `("*",)`, `("./**",)`), requires verifiable targets and matches against `eff.write_paths` (remapping absolute `project_root` patterns into `wt_raw` when worktree-isolated).
   - **Gate 5 (Claims Gate):** Resolves `claims_enforce` (`warn` on Tier A when `auto`, else `refuse` unless overridden); calls `bus.claim_conflicts_prefix` (or `claim_conflicts`); blocks on conflict if `mode == "refuse"`.

#### C. `post_tool_call` & `_STALE_WRITE_LOCKOUT_RE` Analysis (`hooks.py:77-80, 756-768, 3211-3463`)
1. Unwraps `tool_call` (consulting `_take_tool_call_inner` if runtime stripped wrapper args), pops `transform_terminal_output` capture (`_terminal_take`), or falls back to `_extract_terminal_exit_code`.
2. **If `is_swarm`:** Updates `_RECENT_SWARM_SESSIONS`, records browser URLs, computes `failed` (`_result_is_error`), finishes `tool_execution` span, sets `blocked`/`thinking` live activity, increments `tool_errors`, updates `_failure_streak_update` and `_consec_err_update` (cleared on `hive_post`, `hive_escalate`, or successful write).
3. **Session State Side Effects (`if session_id:` — runs even when `not is_swarm`!):**
   - `hive_scope`/`hive_spawn` `ok=True`: arms session on `open`/`spawn`, updates `_SESSION_COORDS`, starts watchdog, sets opt-out on `cancel` (root), clears discovery on `close`, updates `_SUSPENDED_SCOPES` on `suspend`/`resume`.
   - Discovery tools (`_DISCOVERY_TOOL_NAMES`, non-subagent, non-swarm, non-opted-out, non-status-only): sets `_SWARM_DISCOVERY_SESSIONS` and queues `_SWARM_DISCOVERY_HINT`.
   - Failed `tool_call` wrapping a role name: queues role-as-tool hint.
   - **Stale-Write Lockout Check (`hooks.py:3362-3370`):**
     ```python
     if em["is_write"] and _result_is_error(em_name, result, status, em_rc):
         err_txt = _extract_error_text(result)
         if _is_stale_write_lockout_result(result, err_txt):
             _rs._role_hint_put(session_id, "[swarm] write_file hit a Windows read-tracking lockout ...")
     ```
     - **Can it trigger on *successful* `patch` partial-view warnings?** **No.** `_STALE_WRITE_LOCKOUT_RE` (defined *only* in `hooks.py:77-80`, absent from `intent_guard.py`) is only evaluated inside `_is_stale_write_lockout_result` (called by `post_tool_call:3364` and `_normalize_error_signature:773`, which itself short-circuits when `not failed`). Because `_result_is_error` returns `False` when `patch` succeeds (`ok=True` / no `error` key / `status` not error), a non-error partial-view warning on a successful `patch` will **not** trigger it. *(However, if `patch` **fails** with `"partial view"`/`"offset/limit pagination"`, `em["is_write"]` is `True` because `"patch" in WRITE_TOOLS`, so it emits a misleading hint telling the agent to `"use patch(...)"`!)*
     - **Can it trigger on *non-swarm* sessions?** **Yes — concrete bug.** Lines 3362–3370 execute inside `if session_id:` with **no** `is_swarm`, `_is_opted_in_ram`, or `_is_known_cold_session` guard. If `write_file` (or `patch`) fails with a Hermes stale-write/partial-view error in a completely cold non-swarm session, `_role_hint_put(session_id, ...)` enqueues a `[swarm]` message; on the next turn `_on_pre_llm_call` sees non-empty `role_hint`, bypasses the `_KNOWN_COLD_SESSIONS` O(1) short-circuit (`hooks.py:3896`), triggers `_maybe_refresh_config()` and DB open (`3955-3957`), and injects `[swarm] write_file hit a Windows read-tracking lockout...` into the non-swarm prompt.
4. **If `is_swarm` and mutating/terminal (`hooks.py:3373-3460`):** Invalidates git SHA cache; marks `_turn_mut_mark` on mutating terminal/exec; invalidates prior bus evidence (`bus.evidence_invalidate`) unless edit is pure-doc (`_is_pure_doc_path`) or `_entry_is_scratch_confined`; for non-spoof, non-trivial terminal runs, records `git_tree_sha`-bound `bus.evidence_record` (buffering to `_PENDING_EVIDENCE` on transient DB error).

#### D. `pre_verify`, `subagent_start`/`stop`, `post_compaction` & API/Lifecycle Hooks
- **`pre_verify` (`hooks.py:3554-3669`):** Fast-exits unless `changed_paths` or `_turn_mut_has`; skips `waiting`/`blocked`/open-escalation/open-`need_decision` lanes and `can_manage` roles; skips read-only roles unless `requires_evidence_by_default`. Checks `artifacts` for `type='evidence'` with `valid != False`, `returncode == 0`, matching current `_compute_git_tree_sha(cwd)`, and (when step is `active`) matching `acceptance_cmd` + `bus.gate_eval`. Nudges once per turn (`_nudged_turn_check_and_mark`) with `{"action": "continue", ...}`.
- **`subagent_start` (`hooks.py:976-1324`):** Resolves `scope_id` from `kwargs`, `[scope#step]` goal tag, existing `roster`, `subagent_id`, or `parent_sid` owned scope (each guarded by `_is_session_authorized_for_scope`). Runs `bus.step_claim_cas`, handles warm wake (`_tip_alias_set`, `_turn_epoch_pin`, `roster_update_tip`, `state='active'`) vs fresh spawn (`roster_promote_spawn` / `roster_upsert`), transfers `step:{id}` claims, and auto-claims concrete `allowed_paths` for non-coordinators (queuing claim conflict warning via `_rearm_put`).
- **`subagent_stop` (`hooks.py:1381-1761`):** Clears live activity, streaks, turn-mut, nudges; flushes `_PENDING_EVIDENCE`; marks consumed `steer` IDs delivered; drains `loop_driver` steer tickets to compute `safe_wake_seq`; checks `consume_intentional_cancel` (`cancel`|`retire`); marks active/crashed steps failed (exempting clean coordinator/lead departures); releases claims on cancel/close; calls `roster_park` (`waiting` or `error` on crash) or `roster_retire` for `ephemeral=1`; triggers `loop_driver.on_step_completed`; opens coordinator/primary escalation on crash; wakes on unread tail mentions or coordinator settle safety-net (`_COORD_SETTLE_NUDGED`).
- **`post_compaction` (`hooks.py:4089-4218`):** Updates `roster_update_tip(..., bump_compaction=True)`, aliases `new -> old`, preserves `_SWARM_OPT_IN_SESSIONS` and `_STICKY_PROMPT_MODE`, registers new tip in `lineage_register`, and stores a bounded recovery digest (`goal`, `plan`, active/waiting/pending `tasks`, live `claims`) in `_REARM`.
- **API Hooks (`hooks.py:4224-4511`):**
  - `pre_api_request` records `_LIVE_LLM_SESSIONS`, span timestamp `_API_START_TS[canon]`, runs `_check_budget_and_record_span` (note: its return string is **not** propagated/raised here!), clears settled stream, begins new stream iteration, sets `thinking` activity.
  - `post_api_request` aggregates tokens/cache/calls/cost (`usage_pricing` or `state.db` fallback) into `LIVE_TELEMETRY`, publishes `telemetry.delta`, calls `loop_driver.note_request_success(ctx)` (AIMD additive recovery: `+1` concurrency every 2 clean completions), and closes `llm_execution` span.
  - `api_request_error` increments `api_errors` and `rate_limit_429s`; on HTTP 429 / rate-limit text calls `loop_driver.note_rate_limit_backoff(ctx, retry_after_s=...)` (halving active worker cap and setting exponential cooldown).
- **Approval / Session / Interim Hooks (`hooks.py:4271-4399`):** `pre_approval_request` / `post_approval_response` toggle `LIVE_ACTIVITY` `"approval"` state; `on_interim_message` mirrors `commentary` + `stream_set_text`; `on_session_end` clears immediately on abort/fail or calls `_settle_member_stream` (`2.5s` grace timer) + `bus.close_and_checkpoint`; `on_session_reset` and `agent_loop_stopped` clear RAM caches and streams across `_sessions_for_key_or_id`.

---

## 5. Security, Intent Guard & Policy Engine

### 5.1 Tokenized Shell & AST Inspection (`intent_guard.py`)

| Inspector | Mechanism | Hardened Cases / Coverage |
|---|---|---|
| `_analyze_shell(cmd)` (`592-671`) | Single-pass character scanner | Separates `skeleton` (quoted strings blanked), redirect `targets`, `quoted_literals`, `heredoc_bodies`; ignores `>=`, `<=`, `->`, `=>`, FD dups (`2>&1`), and null sinks (`/dev/null`, `$null`, `nul`). |
| `_decode_ps_encoded_commands` (`678-710`) | Regex + Base64 decoder | Matches `powershell`/`pwsh` with any `-e`..`-encodedcommand` prefix; decodes UTF-16LE (or UTF-8 fallback) and feeds decoded payloads into `_shell_candidate_texts` alongside inline var expansion (`_expand_shell_inline_vars`). |
| `_is_measurement_shell(cmd)` (`2224-2365`) | Strict allowlist + per-verb flag AST | Rejects `$(`, backticks, `<(`, `>(`, redirects, background `&`, and unbalanced quotes. Splits outside quotes, checks verb against `_MEASUREMENT_VERBS` (51 verbs), and rejects mutating flags: `sed` without `-n` or with `-i`/`-f`/`w` script; `awk` with `-i`/`-f`/`system`/`getline`/`\|&`/redirects; `find` with `-exec`/`-execdir`/`-ok`/`-delete`/`-fprint*`/`-fls`; `sort -o`; `rg/grep --pre`; `jq -i`; `git` outside `_GIT_READONLY_SUBCMDS` or with `-c`/`-o`/`--ext-diff`/`--exec`. |
| `_is_mutating_terminal_text(cmd)` (`833-862`) | Redirect + pattern + flag + inline code | Checks `has_redirect`, `_SCRATCH_PKG_INSTALL_RE`, `_MUTATING_SHELL_PATTERNS` (`sed -i`, `rm`/`mv`/`cp`/`tee`/PS cmdlets, mutating `git`), `_has_mutating_measurement_flag`, inline Python (`_PY_WRITE_OPEN_RE` + `_PYTHON_MUTATION_INDICATORS` + recursive `_inspect_execute_code`), and inline Node (`_JS_MUTATION_INDICATORS`). |
| `_inspect_execute_code_detail(code)` (`1193-1460`) | Python `ast.parse` + env/alias/path folding | Resolves import aliases (`import pathlib as p`), variable bindings, `getattr(obj, attr)`, `__import__`/`importlib.import_module`, `Path`/`os`/`shutil`/`ZipFile`/`tarfile`/`shelve`, `os.open` bitmask flags, `mmap` (allows `ACCESS_READ`), `ctypes`, mutating `requests`/`httpx`/`urllib`/`socket`, `sqlite3.connect` (only `uri=True` + `mode=ro` without write SQL is read-only), `subprocess.*` (recurses into `-c`), and `exec`/`eval` (depth limit 2). Marks `unresolved=True` on dynamic/unfoldable calls (fail-closed under scratch/worktree checks). SyntaxError falls back to substring check with `unresolved=mut`. |

### 5.2 Cross-OS Path, NTFS ADS & Symlink/Junction Rules (`path_utils.py` + `intent_guard.py`)

- **Path Normalization:** `hermes_home()` respects `$HERMES_HOME`, else on Windows checks `%LOCALAPPDATA%\hermes` before `~/.hermes`. `from_msys_drive_path` maps `/c/...` -> `C:/...` on `nt`; `strip_win32_verbatim_prefix` strips `\\?\`, `\\.\`, `\\?\UNC\`, `//?/...`; `_normalize_uri_or_path_str` decodes `file://` URIs.
- **NTFS ADS & Trailing Junk (`has_ntfs_ads_or_trailing_junk`, `path_utils.py:85-109`):** On Windows (or `nt_only=False`), flags trailing whitespace, any `:` outside the `X:` drive prefix (Alternate Data Streams like `foo.txt:hidden`), and any path segment ending with `.` or space (`foo. `, `bar.`). Enforced in `_has_unsafe_target_path` and `_is_target_in_dirs`.
- **Symlink & NTFS Junction Traversal (`is_symlink_or_reparse`, `has_reparse_or_symlink_ancestor`, `path_utils.py:150-226`):** Checks both `Path.is_symlink()` and `os.lstat().st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT (0x400)` across **every** ancestor component. Exempts `.venv` and `node_modules` strictly inside `worktree_root` when `allow_readonly_deps=True`, **provided** `os.path.realpath(cur)` is an existing directory outside POSIX/Windows system prefixes and outside `$HERMES_HOME`. `_has_unsafe_target_path` also permits macOS-style temp symlinks (`/var/folders` -> `/private/var/folders`) strictly within `safe_temp_roots()`.

### 5.3 Role Profiles, Judge Isolation, Record Globs, Oracle Anti-Tamper & Audit

- **`RoleProfile` (`policies.py:181-681`):** Defines **25 canonical roles** (note: `CANONICAL_ROLES` has 25 keys, not 26) and **82 `ROLE_ALIASES`**:
  - *Manage (`can_manage=True`, clamped to `_COORDINATOR_COORD_GLOBS` + `record_globs` unless `allow_code_writes=True`):* `coordinator`, `lead`.
  - *Writable Builders (`allow_write_by_default=True`, `allow_mutating_shell_by_default=True`, `requires_evidence_by_default=True`, `needs_refinery=True` except `architect` & `refinery`):* `architect` (`needs_refinery=False`, `requires_evidence_by_default=False`), `coder`, `debugger`, `perf`, `devops`, `designer`, `refinery` (`needs_refinery=False`), `chore`.
  - *Scoped Doc/Knowledge Writers (`allow_write_by_default=True`, `allow_mutating_shell_by_default=False`):* `strategist`, `librarian`, `documenter`, `editor`, `secretary`, `planner`, `synthesizer`.
  - *Read-Only Researchers (`allow_write_by_default=False`, `can_judge=False`):* `briefer`, `researcher`, `analyst`.
  - *Judges (`can_judge=True`, `allow_write_by_default=False`):* `security` (`blinded_review=True`), `auditor` (`allow_venv_readonly_exec=True`), `verifier` (`allow_venv_readonly_exec=True`), `breaker` (`blinded_review=True`), `critic` (`allow_venv_readonly_exec=True`, `blinded_review=True`).
- **`resolve_effective_capabilities` (`policies.py:1320-1390`) & B3 Judge Isolation:**
  - `resolve_effective_write_policy` computes `eff_ro_default = bool(eff_judge or not prof.allow_write_by_default)`. When `eff_ro_default` is `True` (all 5 judge roles + `briefer`/`researcher`/`analyst`), scoped `allowed_paths` **do not** unlock writes or `record_globs` (`.swarm/**`) — `paths` become `review_paths` and `read_only=True`, **unless** `read_only=False` or `can_write=True` is explicitly passed (`policies.py:1058-1073`).
  - `tools.py` (`6383, 6805, 6952`) additionally forbids warm-lane reuse or step adoption across `can_judge` boundaries (builders cannot adopt judge steps/lanes and vice versa).
  - `resolve_child_toolsets` always strips `delegate_task` (and `swarm-manage` for non-`can_manage` roles) and intersects with `parent_toolsets`; `disallowed_parent_mcp_toolsets` strips parent `mcp-*`/`mcp__*` tools unless explicitly allowed.
  - `is_publish_path_allowed` (`policies.py:1265-1317`) rejects `..`-escaping/null paths, `swarm_bus.db`/`session_lineage.db`/`playbooks.db`/`swarm.db`, and `/swarm-bus/sessions/` outside `/scratch/` or `/blobs/`, then permits paths within `publish_roots`, `worktree_path`, `scratch_dir`, `project_roots`, or glob-matching `write_paths`/`allowed_paths`/`review_paths`.
- **`record_globs` (`policies.py:979-993`):** Defaults to `(".swarm/**",)`; overridden by `set_record_globs` from `RUNTIME_CONFIG["record_globs"]` or per-call `record_paths` (`hive_scope(open)` `record_globs`). Merged into writable builders' `write_paths` and coordinator clamped paths, but **withheld from read-only judges** under B3.
- **Oracle Anti-Tamper (`hooks.py:2190-2192, 2374-2491`):** Active when `oracle_anti_tamper=True` for `canon_role in _ORACLE_BUILDER_ROLES`. Protects `oracles/` plus `protected_paths`/`oracle_paths`/`paths`/`acceptance_tests`/`protected_tests` from `scope.oracle_manifest_json` and `scope.vision_anchor_json`, unless an `oracle_amendment` review is `approved` (or `decision` body mentions `oracle_amendment`). Blocks deletes, mutating shell commands, skip markers (`pytest.mark.skip`, `xfail`, `unittest.skip`, `.skip()`), and net reduction in `assert` / `expect(...)` counts.
- **SHA-256 `audit_chain` & Tier-3 Approvals (`hooks.py:2203-2371`, `bus.py:8180-8450`):**
  - `audit_append` writes `BEGIN IMMEDIATE` hash-chained rows (`prev_hash` initialized to `"0"*64`, `entry_hash = sha256(prev_hash|ts|scope_id|epoch_num|actor_session|role|event_type|tool_name|args_sha256|decision|reason|cost_usd)`) into `audit_chain` and optionally appends SHA-256 JSONL epoch receipts (`write_epoch_receipt`).
  - Denial spikes (`>= 5` blocks in `60s` for an actor) are flagged both in RAM (`_BLOCK_SPIKE_TS` -> `event_type="possible_prompt_injection"`) and in `bus.audit_append` / `bus.audit_verify`.
  - Tier-3 gate binds `args_sha256` (`sha256(json.dumps(args, sort_keys=True))`) to `pending_external_actions` rows (`pending_action_enqueue`/`list`/`resolve`) and returns `rule_key = f"swarm:tier3:{a_hash[:16]}"` on interactive approval requests.

---

## 6. Architectural Tensions, Edge Cases & Consultation Questions

### 6.1 Concrete Architectural Hotspots & Verified Edge Cases

1. **Monolith Weight & Facade Coupling (`14,497 LOC` across 7 files):**
   - `hooks.py` (4,629 L), `intent_guard.py` (3,632 L), and `runtime_state.py` (3,321 L) remain large, multi-concern modules coupled through `__init__.__dict__` synchronization (`_pkg_mod` / `_pkg_attr`). Every new scalar state variable in `runtime_state` risks split-brain between `runtime_state.<VAR>` and `__init__.<VAR>` unless manually mirrored.
2. **Cold-Session Hook Tax & Leakage Vectors:**
   - **Verified Bug — `_STALE_WRITE_LOCKOUT_RE` Cold-Session Leak (`hooks.py:3362-3370`):** Runs under `if session_id:` without `is_swarm` / opt-in checks. A failed `write_file` or `patch` matching `_STALE_WRITE_LOCKOUT_RE` in a non-swarm session queues a `[swarm]` hint via `_role_hint_put`, which on the next turn defeats `_KNOWN_COLD_SESSIONS` O(1) short-circuit, refreshes config, opens SQLite, and injects swarm text into the cold session. Moreover, `patch` failures receive a hint advising `"use patch(...)"`.
   - **Pre-Tool Overhead on Cold Sessions:** `_on_pre_tool_call` runs JSON/dict unwrapping, Gate 2b (`_swarm_storage_access_block_reason` resolves `cwd`, `realpath` variants, and AST/shell scans on every write/read/shell/exec tool), and `_is_primary_disallowed_action` (line 2862) **before** checking `if not is_swarm:` at line 2867.
   - **API Hook DB Probing:** `post_api_request` and `api_request_error` call `_resolve_telemetry_target` without checking `_KNOWN_COLD_SESSIONS`, opening SQLite on every API call if a session DB file happens to exist on disk.
3. **Disconnected Interactive Tier-3 Approval Loop:**
   - `_check_tier3_gate` (`hooks.py:2306, 2366`) checks `bus.pending_action_list(..., status="approved")` and `getattr(bus_m, "approval_has_valid", None)` — **but `approval_has_valid` does not exist anywhere in `bus.py`**, and `_on_post_approval_response` (`hooks.py:4391`) only clears `LIVE_ACTIVITY` without recording an approval in `pending_external_actions`. Thus an interactive host `action="approve"` response does not persist a replay-safe DB approval for retries unless resolved out-of-band via `hive_scope(action="approval_resolve")`.
4. **Role & Config Source-of-Truth Drift:**
   - `_ORACLE_BUILDER_ROLES` (`hooks.py:2190`) lists `{"coder", "refactor", "frontend", "backend", "fullstack", "mobile", "systems"}`, omitting canonical mutating builders `debugger`, `perf`, `devops`, `designer`, `refinery`, `chore`, `architect` (so those roles bypass `_oracle_tamper_reason`!). Meanwhile, `refactor`/`frontend`/`backend`/`fullstack`/`mobile`/`systems` appear in `_CLEAR_ROLE_ALIASES` (`hooks.py:2107`) and `_ORACLE_BUILDER_ROLES` but are absent from `policies.ROLE_ALIASES`.
   - `policies.ROLE_PROFILES` has **25** roles, while `hooks.py:2974` special-cases `("verifier", "critic", "auditor", "breaker")` for scratch writes (omitting `security`, which relies on `allow_scratch_write=True`). Also, when a judge *does* receive `allowed_paths` (`review_paths`), `hooks.py:2975` (`and (not allowed_paths or eff.can_write)`) disables `allow_scratch_only`, preventing a scoped judge from even writing scratch verification scripts unless `read_only=False`.
   - `plugin.yaml` `config_schema` is out of sync with `policies.CONFIG_CHOICES` (`activation_mode` missing `"off"`, `default_topology` missing 3 modes, `mascot_motion` & `default_members_density` missing 2 modes each).
   - `commands.py:242` breaks `0 = unlimited` for `default_epoch_cap` (`int(... or 10)`).
5. **Classifier & Cross-OS Edge Cases (`intent_guard.py`):**
   - **Windows Backslashes in `shlex.split(..., posix=True)`:** `_is_measurement_shell` and `_has_mutating_measurement_flag` call `shlex.split(seg_clean, posix=True)`, which treats `\` as an escape character — a benign `cat C:\Users\example\foo.txt` or `rg` path on Windows can fail `ValueError` (false block on measurement shell) or mangle segments.
   - **Node/JS vs Python Asymmetry:** Python inline code uses full `ast.parse` with alias/getattr/bitmask folding, whereas Node/JS inline code relies on lowercase substring `_JS_MUTATION_INDICATORS` and regex `_JS_WRITE_TARGET_RE`, missable via `fs['writeFileSync']` or template expressions (`fs.writeFileSync(`${dir}/x`)`).
   - **Subprocess stdin / `python -`:** `_PYTHON_INLINE_RE` inspects `-c` and `-` flags, extracting `quoted_literals` and `heredoc_bodies`, but `echo "open('x','w').write('y')" | python` (without `-` or `-c`) or `node` reading stdin via pipe is not caught as `_PYTHON_INLINE_RE` unless `has_redirect` or another mutating pattern triggers.
   - **`_analyze_shell` Heredoc Subtlety:** Matches `line.strip() == delim`, which does not distinguish quoted `<<'EOF'` vs `<<-EOF` tab-stripping vs non-delimited EOF, and treats single-line `>` inside arithmetic/comparison edge cases carefully only for `>=`/`<=`/`->`/`=>`.

### 6.2 Consultation Questions for Independent Frontier Review

1. **Zero-Cost Cold-Session Architecture:** Should cold-session gating move from per-hook defensive checks to a single unified **Session Guard Context** (evaluated once per turn/call with a monotonic epoch + DB-sig cache), and should `Gate 2b` (storage/skill/memory isolation) on verified cold sessions be split into a lightweight path-keyword prefilter so `_is_primary_disallowed_action` and AST parsing never run on non-swarm turns?
2. **Tier-3 Interactive Approval Persistence:** Given `bus.approval_has_valid` is absent and `on_post_approval_response` does not persist approvals, should `post_approval_response` record `args_sha256`-bound single-use approvals in `pending_external_actions` (keyed by `tool_call_id` / `rule_key`), or should Tier-3 always route through `pending_external_actions` + `hive_scope(approval_resolve)`?
3. **Oracle Anti-Tamper Scope & Role Alignment:** Should `_ORACLE_BUILDER_ROLES` be replaced by a declarative `RoleProfile` property (e.g., `subject_to_oracle_guard = allow_write_by_default and not can_manage and not can_judge`) so `debugger`/`devops`/`perf`/`refinery`/`chore`/`architect` cannot bypass `oracles/` protection, and should `_CLEAR_ROLE_ALIASES` be unified into `policies.ROLE_ALIASES`?
4. **Judge Scratch Confinement (`B3` vs Usability):** In `hooks.py:2975`, passing `allowed_paths` (`review_paths`) to a judge flips `allow_scratch_only` to `False` (`not allowed_paths or eff.can_write`), blocking temporary reproduction scripts in the judge's own scratch dir. Should `allow_scratch_only` depend strictly on `profile.allow_scratch_write and not is_coordinator_role` (independent of `review_paths`)?
5. **Cross-OS Shell Lexing & JS Inspection:** How should `_is_measurement_shell` handle Windows backslash paths without breaking POSIX `shlex.split` quoting, and is a lightweight JS/TS tokenizer (or `node --check` / tree-sitter-free scanner) warranted to close bracket/template-literal evasion in `_NODE_INLINE_RE`?
6. **Module Decomposition & Test Compatibility:** What is the cleanest incremental split for `hooks.py` (4,629 L) and `intent_guard.py` (3,632 L) (e.g., separating `shell_ast.py`, `storage_isolation.py`, `gate_pipeline.py`, `telemetry_hooks.py`) while keeping `__init__.py`'s `_kit.load("__init__")` monkeypatch surface intact via explicit proxy/context objects instead of `sys.modules[__package__].__dict__` mirroring?
