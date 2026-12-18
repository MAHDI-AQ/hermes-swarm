# Architecture Deep-Dive 03: Execution Runner, Worktrees, Watchdog & EventHub

> **v24 post-decomposition addendum (2026-12-11):** `loop_driver.py` is now a 62 L facade over `_runner/*` (`state`, `spawn`, `wake_steer`, `wait_member`, `outer_loop`, `worktrees_*`, …). Line references below are **v23 baseline** pointers; see [`00-v24-decomposition-map.md`](00-v24-decomposition-map.md).
>
> **v0.29 refresh (Wave 29.5, 2026-12-18):** module maps and `file:line` pointers re-measured against the `v0.29` tree (canonical version `0.28.0`, base `0965588`); the v23 narrative below is retained as design rationale.

## 0. v0.29 Module Map & Verified `file:line` Pointers

| Module (`packages/plugin/`) | LOC | Verified pointers (`file:line`) |
|---|---:|---|
| `loop_driver.py` (facade) | 62 | re-exports `_runner/*` |
| `_runner/outer_loop.py` | 2808 | `select_scope_topology()` :161 · `record_topology_telemetry()` :298 · `_baton_verified_close()` :1499 · `on_step_completed()` :1984 |
| `_runner/child_turn.py` | 1862 | persistent-resume turns / auto-harvest |
| `_runner/work_packet.py` | 2648 | work packets / checklist gates |
| `_runner/spawn.py` | 2108 | lane spawn / wake |
| `_runner/wake_steer.py` | 2588 | event-driven wake + resumption retry queue |
| `_runner/wait_member.py` | 977 | member wait / scope-close watch |
| `_runner/worktrees_git.py` | 1848 | worktree git operations |
| `_watchdog/service.py` | 1098 | watchdog service / idle-exit notice |
| `_tools/scope_lifecycle.py` | 4217 | `_scope_action_close()` :616 · `resume_paused_scope()` :3108 |
| `_hooks/lifecycle.py` | 2536 | `_install_live_v295_scope_hooks()` :2452 (close-time hooks) |
| `_protocols/topologies.py` | 1662 | 12 canonical topologies |

Live wiring (Wave 29.5): `bus.scope_close` / `scope_cancel` (wrapped in `_hooks/lifecycle.py:2452`) run the close-time `repo_janitor` sweep, `.swarm/wiki` update, TDD tamper check, SSH devbox report and the async post-close `@steward` dispatch (`_hooks/live_wiring.py:673`, `ctx.register_idle_task`) off the critical path.

**Repository:** `hermes-swarm-native` (`v23.0.0`, branch `v23-production-hardening`, HEAD `87df413`)  
**Primary Modules Covered:**
- `packages/plugin/loop_driver.py` (7,669 lines)
- `packages/plugin/watchdog.py` (1,663 lines)
- `packages/plugin/domain_packs.py` (575 lines)
- `packages/plugin/event_hub.py` (1,368 lines)
- Cross-module interfaces in `packages/plugin/hooks.py`, `packages/plugin/bus.py`, `packages/plugin/tools.py`, and `packages/plugin/path_utils.py`

---

## 1. `PersistentRunner` & Hermes Subagent Integration

`hermes-swarm-native` runs persistent, wakeable, multi-turn teammates with **zero edits to Hermes core**. Because Hermes's built-in `ctx.inject_message` drops messages to finished subagents and `delegate_task(action="continue")` rejects children launched via `subagent_lifecycle.launch()`, `loop_driver.py` implements `PersistentRunner` directly atop Hermes's internal subagent primitives using lazy runtime binding.

### 1.1 Zero-Core-Edit Lazy Binding

To avoid circular imports and >10s plugin startup penalties, `loop_driver.py` resolves all Hermes core symbols dynamically at call time:

- `_resolve_dynamic_attr(module_path, attr)`: checks `sys.modules.get(module_path)` first, falling back to `importlib.import_module(module_path)` without caching `ImportError`. Used for:
  - `agent.subagent_lifecycle`: `get_active_subagent_parent`, `bind_subagent_parent`, `SubagentLaunchRequest`, `SubagentLifecycleError`
  - `tools.calls`: `suppress_post_tool_call_hook`
- `_lazy_hermes_attr(module_path, attr)`: uses `__import__(module_path, fromlist=[attr])` for:
  - `agent.subagents.results`: `_build_child_preserving_parent_tools`, `_run_child_lifecycle`
  - `agent.subagents.spawn`: `_build_child_agent` (inspected in `_build_child_kwargs` to filter unsupported kwargs)
  - `agent.subagents.sessions`: `stored_child_session`
  - `agent.subagents.registry`: `_active_subagents`, `_active_subagents_lock`, `steer_subagent`, `interrupt_subagent`
  - `agent.subagents.config`: `_load_config`
  - `agent.interrupt_control`: `request_hard_interrupt`
  - `agent.daemon_pool`: `DaemonThreadPoolExecutor` (falls back to `concurrent.futures.ThreadPoolExecutor`)
  - `persistence_assembly`: `open_persistence`, `profile_scope`
  - `persistence.conversation.messages`: `ConversationRequest`
  - `run_agent`: `AIAgent`

### 1.2 Parent Scope Ownership & Child Construction

- **Root Owner Weakref (`remember_scope_owner` / `bind_scope_owner`)**: When a depth-0 `AIAgent` (`_delegate_depth == 0`) spawns a swarm or runs `pre_llm_call`, `remember_scope_owner(root_swarm_id)` stores a `weakref.ref(parent)` in `_ROOT_OWNERS` (guarded by `_ROOT_OWNERS_LOCK`). During async wave advancement (`_on_subagent_stop`, `on_step_completed`, `wake_member`, `_submit_persistent_child_turn`), `bind_scope_owner(root_swarm_id)` verifies `getattr(root, "persistence", None) is not None` and re-binds the root parent via `agent.subagent_lifecycle.bind_subagent_parent(root)`.
- **Live Parent Resolution (`_resolve_live_parent_agent`)**: Checks (1) active depth-0 subagent parent, (2) `_ROOT_OWNERS[root_swarm_id]`, and (3) `ctx._manager._cli_ref.agent`, validating with `_is_real_ai_agent()`.
- **Parent Tool Inheritance (`_build_child_preserving_parent_tools`)**:
  - `spawn_step` (Path A) and `_submit_persistent_child_turn` call `build_fn(**_build_child_kwargs(...))` inside `with bind_scope_owner(root_swarm_id), _suppress_post_tool_call_hook(False), _with_parent_disabled_toolsets(parent, disallowed_mcp):`.
  - `_with_parent_disabled_toolsets` holds `_CHILD_BUILD_LOCK` while temporarily appending `disallowed_parent_mcp_toolsets(...)` onto `parent_agent.disabled_toolsets` and restoring it in `finally:`.
  - `_parent_enabled_toolsets` resolves root/host toolsets **before** any active subagent parent (so `@coordinator` stripping `vision`/`browser`/`web` does not strip those capabilities from children spawned underneath it).
  - `_resolve_child_max_iterations` ensures `max(250, int(cfg_val or parent_val or 250))`.
- **Activity Isolation Proxy (`_ActivityIsolatedParentProxy`)**: When calling `_run_child_lifecycle(0, effective_wake_text, active_child, iso_parent)`, the parent is wrapped in `_ActivityIsolatedParentProxy(p_agent)` (`__slots__` + `_child_activity_lock`) so child `_Heartbeat` updates (`_touch_activity`, `_persist_session_activity_if_due`, `_turn_liveness_abort_claim`) never mutate Primary's `_last_activity_*` fields.

### 1.3 `state.db` Transcript Resume & Cold Headless Stand-In

On wake (`_submit_persistent_child_turn._run_worker` when `active_child is None`):
1. **Tip Resolution**: Opens Hermes persistence via `open_persistence(profile_scope())`, calls `stored_child_session(store, saved_sid, [root_parent_sid, canon_sid])` (falling back to `roster.tip_session_id` or `canon_sid`), and syncs any drifted tip via `_bus.roster_update_tip(conn, canon_sid, tip_sid, bump_compaction=False)`.
2. **Exact History Loading & `_DB_PERSISTED_MARKER` Preservation**: Calls `store.messages.read_conversation(tip_sid, ConversationRequest(repair_alternation=True))` and transforms via `[m.as_openai_message() if hasattr(m, "as_openai_message") else m for m in (raw_msgs or [])]`. Preserving the returned message dict object identities retains Hermes's internal `_DB_PERSISTED_MARKER` so `store.sessions.reopen(tip_sid)` + continuation writes zero duplicate transcript rows.
3. **Warm Resume (`_delegate_continue_history`)**: Builds a child `AIAgent` via `_build_child_preserving_parent_tools` using the immutable Turn-1 `goal`, `context`, `toolsets`, `model`, `provider`, and `expect_endpoint`, with `session_id=tip_sid`, then attaches:
   - `active_child._delegate_continue_history = history`
   - `active_child._delegate_run_origin = "continue"`
4. **Cold Headless Stand-In (`_build_stand_in_parent`)**: When no live `AIAgent` parent exists (e.g., Desktop UI `"Wake & Send"` or gateway restart replay) and `allow_stand_in=True`, `_can_persistent_resume` checks that `member` has persisted Turn-1 resume metadata (`goal` or `endpoint`, plus `tip_session_id` or `child_session`). `_build_stand_in_parent(member, scope)` opens `open_persistence(profile_scope())` and instantiates a headless `AIAgent(quiet_mode=True, verbose_logging=False, platform="gateway", gateway_session_key=route_key, skip_memory=True, skip_context_files=True, session_db=store, ...)` with `_end_session_on_close = False` and `_oneshot_session = False`. Both `stand_in_parent.release_clients()` and `stand_in_store.close()` are guaranteed in `finally:`.

### 1.4 `DaemonThreadPoolExecutor` Scaling

`_get_executor(ctx)` lazily instantiates `_PLUGIN_EXECUTOR` using `DaemonThreadPoolExecutor` (`_PLUGIN_EXECUTOR_CAP = 32` initial):
- When `max_concurrent_children == 0` (unlimited): `want_workers = min(512, max(64, _LEAF_CONCURRENCY_SEM.active_count() + queued_n + 24))` where `queued_n = len(_QUEUED_WAKES) + len(_ACTIVE_RUNNERS)`.
- When `max_concurrent_children > 0`: `want_workers = max(32, cap + 16, min(512, queued_n + 16))`.
- If `_PLUGIN_EXECUTOR` already exists and `want_workers > cur_max`, `_PLUGIN_EXECUTOR._max_workers` is dynamically ratcheted up to `want_workers` without recreating the pool.

### 1.5 Exact Steer / Withdraw / Tail-Drain Lifecycle

To guarantee **zero dropped and zero duplicate** messages when a wake/steer races a teammate's turn end:

```text
  wake_teammate() [target active/live]
        │
        ▼
  steer_or_wake_active_runner()
   ├─ ticket == 0? ──▶ allocate_wake_ticket() (negative synthetic seq, e.g. -1, -2)
   ├─ child.steer(text, ticket=tkt) ──▶ True: record in _IN_FLIGHT_STEERS + _IN_FLIGHT_STEER_TEXTS
   ├─ False & key in _QUEUED_WAKES? ──▶ append to _QUEUED_WAKE_TEXTS (merged before lifecycle start)
   └─ False (exit race)? ──▶ set roster.pending_wake=1 + schedule 1.5s _exit_race_rewake timer

  Turn Ends ──▶ hooks._on_subagent_stop()
        │
        ├─ 1. drain_steer_tickets_for_session(scope_id, canon_sid)
        │      ├─ sets rec["exiting"] = True (blocks concurrent steers)
        │      ├─ child.withdraw_steer(t) for each in-flight ticket:
        │      │    ├─ False -> consumed mid-turn
        │      │    └─ True  -> missed (arrived after final LLM/tool batch)
        │      ├─ missed negative tickets -> _schedule_missed_steer_redelivery (1.2s delay)
        │      └─ returns (consumed_pos_ids, missed_pos_ids)
        │
        ├─ 2. safe_wake_seq = max([prior_wake_seq] + [t for t in consumed_pos_ids if t < min(missed_pos_ids)])
        │
        ├─ 3. bus.roster_park(..., next_state='waiting'|'error', last_wake_seq=safe_wake_seq)
        │      ├─ updates roster.state, tip_session_id, last_turn_end_ts, last_wake_seq
        │      ├─ releases all file claims
        │      └─ calls unread_mentions_for(conn, scope_id, cs, after_seq=new_wake_seq, include_broadcast=False)
        │
        └─ 4. if park_res["unread_mentions"] non-empty (and clean exit):
               └─ single clean wake_teammate(..., reason="unread_tail_drain", ticket=latest["id"])
```

*Note on cooperative retire (`wake_member(..., action='retire')`):* If a teammate has already submitted (`done`/`waiting` step, no `active`/`pending` steps) and its closing turn is still draining (`post_submit_draining`), `wake_member` schedules `_schedule_retire_grace_cancel(..., delay_s=3.0)` instead of immediately hard-interrupting, allowing the final turn to finish cleanly before cancelling.

---

## 2. Work Packets, KV-Cache Hygiene & Warm Resumes

### 2.1 `compile_work_packet` vs Warm-Resume Delta Injection

`compile_work_packet(conn, scope_id, step)` (`WORK_PACKET_MAX_CHARS = 131,072`) builds a deterministic opening prompt:
- **Role-specific header & lifecycle guidance**: differentiated across child `@lead`, root `@coordinator`, judges (`profile.can_judge`), researchers/planners (`briefer`, `researcher`, `librarian`, `analyst`, `synthesizer`, `strategist`, `planner`), and writers/executors.
- **Structured sections**: `Workstream`, `Goal`, `Assignment`, `Constraints`, `Acceptance`, `Editable paths` / `Review scope (read-only)`, `Scratch directory` (`_lane_scratch_dir`), `Out of scope`, `Checks`, `Prior feedback` (`failure_delta`), `Shared notes` (last 10 `context_pack` artifacts, falling back to `parent_scope_id` if `<10`, clipped to 4,000 chars each), `Active hive_memory facts` (`_compact_packet_facts`, up to 12 newest `active`/`verified` facts), `Opt-in playbook tips` (when `playbooks_opt_in=True`, max 3 rules / 120 tokens), `Workspace files` (`_compact_workspace_tree`), `Tool hygiene`, and scaling/QA discipline rules.
- **Blinded review isolation (`is_blinded`)**: When `profile.blinded_review`, `profile.name == "breaker"`, or `packet.is_blinded` is true, `compile_work_packet` strips persuasive maker commentary (`maker summary:`, `builder claims:`, `author rationale:`, `why it works:`) from `objective` and omits `failure_delta`, `context_pack` shared notes, playbook tips, and `_compact_workspace_tree`.

**KV-Cache Hygiene on Warm Resume (`wake_teammate`)**:
- `wake_teammate` computes `session_has_history` from `tip_session_id`, `endpoint`, `stopped_ts`, `wake_count > 1`, or `step.child_session == canon_sid`.
- **Turn 1 (`session_has_history == False`)**: injects the full `compile_work_packet(...)` output.
- **Turn 2+ (`session_has_history == True`)**: skips `compile_work_packet` completely. `_submit_persistent_child_turn` reuses the **immutable Turn-1** `goal`, `context`, `toolsets`, `model`, and `endpoint` stored on `roster`—preserving prompt-cache prefix hits—and injects only a compact delta (`Resuming @role_name:`, clipped `Task #step_id` objective `<= 1200` chars if `reason != "reassigned"`, `failure_delta`, `claim_notes`, `wakeup_text`, and up to 20 `unread` mentions with attachment inspection hints).

### 2.2 `_compact_workspace_tree`

`_compact_workspace_tree(scope, packet, allowed_paths, review_paths, *, is_blinded=False, limit=12, max_depth=2)` generates a compact boot index of up to 12 relative file paths:
1. `_infer_packet_workspace_root` searches `worktree_path`, `project_root`, `cwd`, `workspace_root`, `repo_root`, and concrete non-glob `allowed_paths`/`review_paths`.
2. Explicitly refuses unsafe roots: user home `~`, `_hermes_home_root()` (including subpaths), and filesystem root `/`.
3. Walks up to `max_depth=2`, skipping `_SKIP_TREE_DIRS` (`.git`, `node_modules`, `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.venv`, `venv`, `dist`, `build`), `.git*`, `*.egg-info`, and `*.pyc`/`*.pyo`.

### 2.3 Pre-Claim Binding & Transfer (`_prebind_member_claims`)

Before spawning or waking a mutator with `allowed_paths`:
1. `_claim_prefix_for(pattern)` extracts the concrete path prefix before any glob character (`*?[`), rejecting empty/root/bare Windows drive (`C:`) prefixes.
2. `_prebind_member_claims` checks `bus.claim_conflicts_prefix(conn, scope_id, holder, concrete)`.
3. If conflicts exist and **all** conflicting claims are held by `caller_session` or `scope.owner_session` (`transfer_holders`), it atomically transfers them to `holder` via `bus.claim_transfer` (with a direct `UPDATE claims` fallback inside `_db_write`), then calls `bus.claim_upsert(..., ttl=600)` for remaining paths.
4. During `spawn_step`, if `child_session` is not yet known, claims bind temporarily to `pre_holder = f"step:{step_id}"` and transfer to `child_sid` once Path A promotes the roster row (or release via `_release_prebound_claims` on launch failure).

### 2.4 Boot Recovery (`replay_pending_wakes` & Empty `state.db` Fallback)

- `replay_pending_wakes(conn, root_swarm_id, *, ctx=None)` (invoked by `hooks.pre_llm_call` on owner turn and by `watchdog` S4):
  - Queries `roster` rows in open `root_swarm_id` scopes with `state IN ('waiting', 'idle', 'sleeping') AND pending_wake = 1`.
  - Checks if the member has an open step (`pending`/`active`/`waiting`) or `unread_mentions_for`. If neither exists, clears `pending_wake = 0`; otherwise dispatches `wake_teammate(..., reason="gateway_restart_replay", allow_stand_in=True, bypass_breaker=True)`.
- **Empty `state.db` Cold Relaunch**: Inside `_submit_persistent_child_turn._run_worker()`, if `store.messages.read_conversation(tip_sid, ...)` returns empty `history` (e.g., `state.db` wiped, pruned, or missing after migration), it sets `cold_relaunch = True`, looks up the member's latest step, reconstructs `orig_ctx` from `compile_work_packet(conn, scope_id, dict(st_rec))` (built from durable `steps.work_packet_json`) plus `_compile_scope_digest(...)`, falls back to `roster.context`, and builds a fresh child (`session_id=None`, `expect_endpoint=None`) so the teammate recovers without manual intervention.

### 2.5 `notify_owner_or_wake` Coalescing

`notify_owner_or_wake` unifies coordinator and owner wake routing across `root_swarm_id`:
1. **Human audience short-circuit**: if `audience == "human"` or `target_session == "human"`, signals board event and returns without waking any LLM.
2. **Ticket deduplication**: for `ticket > 0` (unless `bypass_dedup=True`), `_RECENT_OWNER_NOTICES[(root_id, ticket)]` suppresses duplicate notices within a `300.0s` window (LRU capped at 512).
3. **Cross-hook coordinator coalescing**: when `by_session` is set and `ticket <= 0`, queries the sender's latest `(step_id, status, attempt)` signature and deduplicates against `_RECENT_COORD_WAKES[(scope_id, resolved_target, by_session)]` over `COORD_WAKE_COALESCE_WINDOW_S = 30.0s` (preventing double-wakes when `hive_submit` and `subagent_stop` fire back-to-back).
4. **Wake-level coalescing (`_should_coalesce_recent_wake`)**: inside `wake_teammate`, `_RECENT_WAKE_DISPATCH` deduplicates identical tickets, reactivation reasons with generic/identical text when no newer unread exists, and live/queued duplicate wakes within `WAKE_COALESCE_WINDOW_S = 3.0s`.
5. **Delivery**: routes to `wake_teammate` if `resolved_target` is a roster member, else falls back to `ctx.inject_message` using `loop_spec_json.owner_route_key` or `root_owner` (tagging `[System note: swarm scope=... msg_id=... final=1]`).

---

## 3. Uncapped Concurrency, Priority Queueing, AIMD & Loop Breaker

### 3.1 `_DynamicSemaphore`, Bypass Rules & `0 = Unlimited`

`_DynamicSemaphore` wraps a `threading.Condition` where `cap == 0` disables waiting completely:
- **Three-tier semaphore gating in `_submit_persistent_child_turn._run_worker()`**:
  1. `_GLOBAL_CONCURRENCY_SEM`: gated by `max_tree_active_workers` / `tree_cap` (default `0` = unlimited).
  2. `_LEAF_CONCURRENCY_SEM`: gated by `_effective_leaf_concurrency_cap(ctx)` = `min(max_concurrent_children, aimd_limit)` (default `max_concurrent_children = 8`; `0` = unlimited).
  3. `_scope_semaphore(scope_id)`: gated by `max_scope_active_workers` / `max_active_workers` (default `0` = unlimited).
- **Coordinator & Unblocker Priority Bypass**: Workers with `is_coordinator_role(role_profile)` (`coordinator`, `lead`) or `is_unblocker` (`work_packet.unblocker` truthy, `work_packet.priority in ("unblocker", "critical", "urgent")`, or `steps.escalation_json.state == "open"`) **bypass** AIMD cooldown sleeps, `_GLOBAL_CONCURRENCY_SEM`, and `_LEAF_CONCURRENCY_SEM`, and acquire `_scope_semaphore` with `cap=0`. This prevents pool/semaphore starvation deadlocks where blocked workers wait on a coordinator or unblocker that cannot acquire a slot.
- **Zero = Unlimited Config**: `_path_utils.clamp_nonneg_int(..., allow_zero_unlimited=True)` consistently treats `0` as unlimited across `max_concurrent_children`, `max_tree_active_workers`, `max_scope_active_workers`, `max_wakes_per_member` (default `80`), and `max_pair_bounces` (default `6`). `set_wake_limits(...)` updates module defaults dynamically from plugin config.

### 3.2 FIFO Dispatch of Ready Pending Steps (`on_step_completed`)

When a step finishes (`done`, `skipped`, `failed`, `blocked`, `cancelled`) in an open scope, `on_step_completed` (Step 2b):
1. Queries `SELECT * FROM steps WHERE scope_id = ? AND status = 'pending' AND (child_session IS NULL OR child_session = '') ORDER BY step_id ASC` (strict FIFO by `step_id`).
2. **Upstream failure cascade**: if a pending step references `failed`/`cancelled` dependencies and `_deps_satisfied_compat(ps, optimistic_nonfailed)` is False (i.e. not an `any`/`quorum`/`on_fail` recoverable branch), marks the pending step `skipped` with `work_packet.upstream_failed`.
3. **Auto-spawn vs Notify**: for steps whose `depends_on_json` predicate (`all`, `any`, `quorum`, `on_fail`, or integer list) is satisfied (`_deps_satisfied_compat(ps, st_by_id)` or empty deps):
   - If `work_packet.auto_spawn_on_ready` is set (populated when `spawn_step(..., queue_if_unmet=True)` deferred launch), immediately calls `spawn_step(ctx, conn, scope_id, ps["step_id"])`.
   - Otherwise collects `ready_names` and wakes `@coordinator` / `@primary` via `notify_owner_or_wake`.

### 3.3 AIMD `429` Rate-Limit Control & Quota Model Fallback

- `note_rate_limit_backoff(ctx, retry_after_s=0.0)` (under `_AIMD_LOCK`):
  - **Multiplicative decrease**: halves current `_AIMD_STATE["limit"]` (`max(1, (base_cap or 16) // 2)` on first hit, else `max(1, cur_lim // 2)`).
  - **Exponential cooldown**: sets `cooldown_until` to `now + max(0.25, retry_after_s or min(30.0, 2 ** min(4, consecutive_429 - 1)))`; leaf workers sleep `min(cd_rem, 5.0)` before acquiring semaphores.
- `note_request_success(ctx)`: resets `consecutive_429 = 0`; increments `consecutive_ok`, adding `+1` to `limit` every 2 clean worker completions until returning to `base_cap` (or clearing at `64` when `base_cap == 0`).
- **Single-shot quota model fallback**: if a worker throws `_is_quota_or_rate_error(exc)` (`429`, `quota`, `rate_limit`, `insufficient_quota`, `capacity`) and has not yet retried (`quota_retried` in `_RECENT_WAKE_DISPATCH`), `_run_worker()` updates `roster.model`/`provider` to the `"fast"` model tier (`_resolve_model_tier_spec(ctx, "fast")`) and re-wakes the teammate once.

### 3.4 Progress-Aware Sliding-Window Loop Breaker

`_record_and_check_breaker` prevents infinite wake/bounce storms while allowing long productive collaborations:
- **Member wake cap**: enforces `wake_count < max_wakes_per_member` (skipped if `0` or `bypass_breaker=True`).
- **Authority bypass**: skips bounce counting for `bypass_breaker=True` or authority senders (`owner`, `"coordinator"`, `"lead"`, `"primary"`, `"owner"`, `"ui"`, `"system"`).
- **Progress-aware sliding window**: `_PAIR_BOUNCES[(scope_id, frozenset({by_session, target_session}))]` retains bounce timestamps inside a `1800.0s` (30-minute) sliding window. Each check computes `_scope_progress_fingerprint(conn, scope_id) -> (max_artifact_id, done_steps, latest_git_sha)`:
  - If the fingerprint changed since the previous bounce, `timestamps` resets to `[]` (real artifact/step/git progress resets the breaker).
  - If `len(timestamps) > pair_cap`, trips and opens an escalation via `bus.escalation_open` notifying the coordinator/owner.

### 3.5 Contract-Net Affinity, Topology Morph & Multi-Epoch Campaigns

- **Contract-Net Affinity (`bus.score_warm_affinity`, invoked by `tools.py` `hive_task(action="claim")`)**: scores non-retired, non-spawning roster members: `+40` exact `role_profile` match, `+15` if `waiting`/`idle`/`dormant`, `-50` if currently holding an `active` step, `+min(30, done_steps * 10)`, and `+20` per overlapping path prefix against `roster.allowed_paths_json`.
- **Dynamic Topology Morph (`should_morph_step_to_subgraph`)**: when `dynamic_topology_morph` is enabled (default `True`), recommends morphing to `[scout -> 2x race_group -> critic] or @lead pod promotion` (emitting `topology.morph_recommended` on `EventHub`) whenever a step hits `>= 2` FAIL verdict artifacts (or `attempt - 1 >= 2`) or `budget_ratio >= 0.70`.
- **Multi-Epoch Campaigns (`bounded` | `metric` | `overnight`)**:
  - `bus.campaign_open` persists campaigns with `mode` (`bounded`, `metric`, `overnight`), `max_epochs`, `max_wall_seconds`, `max_cost_usd`, `target_metric`, `invariants`, and `backlog_items`.
  - `hive_scope(action="campaign_next_epoch")` closes the active epoch and evaluates `bus.check_epoch_breakers` across 4 deterministic circuit breakers: (1) **oscillation** (`A -> B -> A` files/error signature or alternating metric deltas `< epsilon`), (2) **diminishing returns** (`|metric_delta| < epsilon` over 3 consecutive closed epochs -> `converged`), (3) **2 consecutive failed/error epochs** (`paused`), and (4) **cost / epoch / wall caps**. In `overnight` mode, `hooks.py` enforces `tier3_overnight_policy` (`"queue"` routes Tier-3 external/irreversible actions to `pending_external_actions` Morning Approval Queue; `"block"` hard-blocks).

---

## 4. Git Worktrees, Isolation & Merge Queue

### 4.1 Provisioning, Windows `MAX_PATH` Hashing & Hydration

`provision_worker_worktree(project_root, bus_root, scope_id, lane_name, base_sha="")`:
1. Verifies `git rev-parse --is-inside-work-tree` and resolves `base_sha or "HEAD"` (`resolved_base`).
2. Creates branch `swarm/<sc_slug>/<ln_slug>` via `git worktree add -B <branch> <wt_dir> <resolved_base>`.
3. **Windows `MAX_PATH` Mitigation (`_worktree_dir_for_lane`)**:
   - Default path: `<bus_root>/worktrees/<sc_slug>/<ln_slug>`.
   - If `(os.name == "nt" and len(legacy_dir) > 140) or len(legacy_dir) > 180 or len(sc_slug) > 48 or len(ln_slug) > 48`, hashes `sha256(f"{scope_id}\0{lane_name}")[:12]` into `<bus_root>/wt/<digest>` and writes `<wt_dir>.meta.json` (`scope_id`, `lane_name`, `branch_name`) so `cleanup_scope_worktrees` can identify ownership even if git metadata is damaged.
4. **Dependency Hydration & Secret Filtering**:
   - Links `node_modules` and `.venv` via `cmd /c mklink /J` (Windows) or `os.symlink` (POSIX), skipping if source has a reparse/symlink ancestor (`_path_utils.has_reparse_or_symlink_ancestor`).
   - Copies files listed in `.worktreeinclude` while rejecting `..` traversal, `_SECRET_INCLUDE_RE` (`.env*`, `.git`, `*secret*`, `*credential*`, `*private_key*`, `*.pem/*.key/*.pfx/*.p12`), and NTFS ADS/trailing-dot/space names (`_path_utils.has_ntfs_ads_or_trailing_junk`).

### 4.2 Atomic Rollback & Multi-Outcome Handback Collection

- **Atomic Rollback (`_rollback_worktree` in `spawn_step`)**: If budget check, `_prebind_member_claims`, `roster_try_reserve_spawn`, or all launch paths (Path A/B/C) fail, `_rollback_worktree` verifies no other active/waiting roster row uses `wt_path_sp`, calls `_remove_single_worktree` (`git worktree remove --force`, `shutil.rmtree`, removes `.meta.json`, `git branch -D`), and clears `worktree_path`/`branch_name` on `steps.work_packet_json`.
- **Universal Handback Harvesting (`collect_worktree_handback_files`)**:
  - Invoked in `on_step_completed` across **all** terminal/paused outcomes (`done`, `failed`, `blocked`, `waiting`, `skipped`, `cancelled`) and by `_collect_scope_worktree_handbacks` before integration or cleanup.
  - `_git_changed_rel_paths` runs `git status --porcelain=v1 -z -uall --ignored` (properly advancing past `R`/`C` rename/copy NUL pairs and walking untracked directories) plus `git diff --name-only -z --diff-filter=ACMR <base_sha>..HEAD`.
  - Filters out `_HANDBACK_SKIP_DIRS`, `_SECRET_INCLUDE_RE`, NTFS ADS/trailing junk, symlinks/reparse points, paths escaping `wt_abs`, and files exceeding `worktree_handback_max_file_bytes` (default 20 MiB).
  - Deduplicates against `step.work_packet_json["handback_files"]` by `(size, mtime, artifact_id)`, publishes new/changed files via `bus.artifact_add(..., type_value=_classify_handback_kind(ext))`, and mirrors them safely back to `project_root`.

### 4.3 Merge Queue, Integration & Cleanup

- `enqueue_and_rebase_worktree(...)`:
  1. Enqueues `(scope_id, step_id, lane_name, branch_name, base_sha, state='queued')` via `bus.merge_queue_enqueue`.
  2. Provisions/reuses integration worktree `_integrate` on branch `swarm/<sc_slug>/integrate`.
  3. Auto-commits any uncommitted tracked/untracked edits in `worktree_path` (`git add -A && git commit`).
  4. Runs `git merge --no-edit <branch_name>` in `int_wt`. On success, updates `merge_queue` to `state="merged"`. On conflict, collects `git diff --name-only --diff-filter=U`, runs `git merge --abort`, updates `merge_queue` to `state="conflict"`, and returns a `refinery_packet` for `@refinery` resolution.
- `integrate_scope_worktrees(store, scope_id, ...)`: harvests pending handbacks across the scope, drains all `queued`/`pending` `merge_queue` entries onto `swarm/<sc_slug>/integrate`, mirrors recorded `handback_files` to `project_root`, and returns `needs_refinery = len(conflicts) > 0`.
- `cleanup_scope_worktrees(project_root, bus_root, scope_id, conn=None)`: harvests any remaining handbacks, removes both `<bus_root>/worktrees/<sc_slug>/*` and matching `<bus_root>/wt/<hash>` directories (matched by `.meta.json` sidecar or `git rev-parse --abbrev-ref HEAD` prefix `swarm/<sc_slug>/`), deletes sidecars, and runs `git worktree prune`.

---

## 5. Anti-Stall Watchdog, `DomainPack`s & `EventHub`

### 5.1 Deterministic Anti-Stall Watchdog (`watchdog.py`)

`watchdog.py` runs a single daemon thread (`hermes-swarm-watchdog`, default `POLL_DEFAULT_S = 10.0`, early wakeup via `nudge_wakeup()`), serialized across sweeps with non-blocking `_SWEEP_LOCK.acquire(blocking=False)` over open DBs discovered via `bus.lineage_active_roots(state="open")` (plus test/env overrides).

**Opt-In, Grace & Muting Guards (`_run_scope`)**:
- Skips closed scopes, non-explicit swarm scopes (`is_explicit_swarm_scope_row`), scopes younger than `SCOPE_GRACE_S = 20.0`, scopes with open `audience="human"` escalations, scopes idle past `IDLE_ABANDONMENT_S = 86400.0`, and muted scopes (`scopes.watchdog_muted == 1` or `scope_watchdog_state_get().muted == True` set by `hive_scope(action='suspend')`).

**Five Stall Heuristics (`S1–S5`)**:
| Rule | Target Condition | Key Threshold & Safeguards | Action |
|---|---|---|---|
| **S1** `zombie_active_member` | `roster.state IN ('active', 'spawning')`, not `_session_is_live`, age > `MEMBER_START_GRACE_S (15s)` | Dead `owner_pid`, `boot_epoch_id` mismatch, or `last_seen_ts` > `ZOMBIE_ACTIVE_STALE_S (45s)`. Distinguishes `restart_orphan` vs `stale_active`. | Releases claims, parks roster to `waiting`; if `is_restart_orphan` and `attempt >= max_attempts`, cleanly re-queues step to `pending` without burning/freezing; else `step_mark_failed_if_active` + `step_retry_or_freeze`. Wakes ONE unsticker. |
| **S3** `parked_active_step` | `step.status == 'active'` (no open escalation) & owner parked (`waiting`/`idle`/`sleeping`/`error`) | `last_turn_end_ts` > `PARKED_ACTIVE_STEP_STALE_S (30s)`. **Exempts** coordinators while `has_open_worker_work` (open worker steps or `_has_busy_child_scope`). | Nudges member to submit or escalate via ladder. |
| **S4** `pending_wake_or_unread_mention` | Parked member with `pending_wake == 1` or unread direct `@mention` | `pending_wake` > `PENDING_WAKE_STALE_S (15s)` (or `boot_replay` via PID/boot timestamp) -> `replay_pending_wakes` deduped once per `root_id` via `replayed_roots`; unread direct mention > `UNREAD_MENTION_STALE_S (30s)`. | Replays pending wake or delivers unread mention via ladder. |
| **S5** `stale_non_human_escalation` | Open `steps.escalation_json` or `messages.kind='need_decision'` (`audience != 'human'`) | Age > `STALE_ESC_S (60s)`; skips `_is_superseded_step`. Reassigns missing/self/retired/error holder via `_resolve_unsticker_target`. | Nudges escalation holder via ladder. |
| **S2** `all_parked_scope_*` | All workers & owner idle, no busy child scopes, **only if no S1/S3/S4/S5 fired or deferred** | `_last_scope_activity_ts` > `ALL_PARKED_STALE_S (35s)`. | Wakes unsticker with `all_parked_scope_ready` or `all_parked_stranded_steps`. |

**Liveness, Long Tools & Bounded Escalation Ladder**:
- `_session_is_live` checks: `active_sessions`, `subagent_registry_active`, `_is_fresh_activity` (hook RAM map), `_has_live_stream_activity` (queries `event_hub.stream_snapshot(sid)` for active `phase` or `active_tools` and fresh `updated_ts`), `active_runners`, `queued_wakes`, `cooldown_timers`.
- **Long-tool heartbeats**: `HEARTBEAT_DEFAULT_S = 120.0`, extended to `HEARTBEAT_LONG_TOOL_S = 300.0` when active tool is in `_LONG_RUNNING_TOOLS = {"terminal", "browser_exec", "execute_code"}`.
- **Bounded Nudge Ladder (`_dispatch_with_ladder`)**: Tracks nudge budgets in `_BUDGETS` (LRU `2048`, persisted in `scope_watchdog_state`) keyed by `(scope_id, progress_epoch, target)` where `_scope_progress_epoch` depends strictly on `(MAX(artifact_id), tuple((step_id, status, attempt)))`—never reset by chat messages. Sends up to `MAX_NUDGES_PER_TARGET = 2` nudges (`30s` -> `60s` backoff) before escalating one tier up (`worker -> coordinator -> parent_coordinator -> primary -> human`). At `human`, opens **one** `audience="human"` escalation and persists `muted=True` (never waking the Primary LLM).
- **Freeze Dedupe**: `(scope_id, step_id, attempt)` is recorded in `_FROZEN_NOTIFIED` and persisted under `scope_watchdog_state["frozen_notified"]` so repeated sweeps never re-notify on an already-notified freeze.

### 5.2 Cross-Disciplinary `DomainPack`s (`domain_packs.py` & `tools._infer_domain_profile`)

- **11 Built-in Packs (`BUILTIN_DOMAIN_PACKS`)**: `software`, `science.lit`, `quant.ml`, `legal.compliance`, `strategy.product`, `creative.studio`, `ops.sre`, `edu.curriculum`, `l10n.global`, `hw.engineering`, and `exec.cos`. Each pack defines `ui_vocabulary`, `recommended_roles`, `artifact_schemas`, `verification_oracles` (`deterministic`, `rubric_axes`, `adversarial`), `epoch_metric`, and `keywords`.
- **Custom YAML Packs**: `_load_custom_yaml_packs` loads `*.yaml` manifests from `<hermes_home>/plugins/hermes-swarm/packs/` (supporting custom `workstreams` buckets).
- **Two-Layer Domain Detection**:
  - `tools._infer_domain_profile(goal, constraints, acceptance, explicit_domain, ctx)` quickly resolves the 6 core presets (`software`, `research`, `planning`, `design`, `writing`, `ops`) via `_DOMAIN_ALIASES`, keyword scans, and repo root marker checks (`.git`, `package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, `Makefile`).
  - `domain_packs.auto_detect_domain_pack(goal, domain_hint)` resolves exact IDs, `_LEGACY_DOMAIN_MAP` aliases, or keyword-scores across all 11+ packs (defaulting to `software`).
- **Workstream Taxonomy & Vocabulary Lookup**: `_FAMILY_WORKSTREAMS` defines per-family buckets (e.g., `engineering` -> `verification`, `docs`, `research`, `ui`, `integration`, `core`). `get_workstream_taxonomy`, `normalize_explicit_workstream`, `classify_workstream`, `workstream_labels_for_domain`, and `infer_workstream` map explicit tags, `role_profile`, and step names/goals to `(workstream_id, workstream_label)` without hardcoded SWE regexes in UI/board code.

### 5.3 Real-Time Pub/Sub & Stream Ring (`event_hub.py`)

`event_hub.py` installs a process-wide singleton box in `sys.modules["_hermes_swarm_shared_event_hub_v8"]` so module reloads/aliases share a single `EVENT_HUB` (`EventHub`) and `LIVE_MEMBER_STREAM` (`LiveMemberStreamStore`).

- **`EventHub` Pub/Sub & Coalescing Desktop Bridge**:
  - Maintains monotonic global `rev` and per-root `root_rev`, plus monotonic `(stream_gen, seq)` cursors per `session_id` (stale-generation stream events are dropped on publish and ahead of dispatch).
  - Supports async `asyncio.Queue` subscribers (`subscribe`, cross-loop dispatch via `loop.call_soon_threadsafe(_enqueue_coalesced)` dropping `_LOW_PRIO_EVENTS` on queue saturation) and sync `threading.Event` subscribers (`subscribe_sync` for SSE waiters).
  - Dedicated `_bridge_worker_loop` daemon thread drains `_bridge_queue` (max `1024` entries, priority-victim shedding on overflow) and invokes `_broadcast_desktop` (`hermes_cli.plugin_events.emit_plugin_session_event` scoped to `root_owner_session`) with **zero locks held**:
    - Priority `0`: `stream.clear` and `scope.*`, `board.*`, `lifecycle.*`, `step.*`, `escalation.*` (`0.0s` delay).
    - Priority `1`: tool/lifecycle events (`0.0s` delay; flushes same-gen coalesced deltas immediately on `tool.start`/`tool.complete`/`stream.settled`).
    - Priority `2`: `stream.delta`, `reasoning.delta`, `thinking.delta` coalesced per `(session_id, event_type)` over `0.10s` (`_MAX_COALESCED_CHUNK = 16,384` chars).
    - Priority `3`: `activity.update` (`0.12s`) and `telemetry.delta` (`0.40s`).
- **`LiveMemberStreamStore` Ring & TTL Eviction**:
  - Bounded `OrderedDict` LRU (`_MAX_STREAM_SESSIONS = 128`) storing `thinking_text` and `assistant_draft` (tail-capped at `_MAX_TEXT_CHARS = 65,536`), `active_tools`, `recent_tools` (`_MAX_RECENT_TOOLS = 24`), `iter_seq`, and cursor metadata.
  - `begin_iteration` resets draft/thinking/completed tools cleanly between LLM rounds; `rekey_active_tool` swaps synthetic `tool_progress_callback` IDs with canonical `tool_start_callback` IDs; `settle_session` transitions to `"settled"` with lazy TTL eviction after `_SETTLED_TTL_S = 6.0s` on `snapshot` / `snapshots_for_sessions`.

---

## 6. Architectural Tensions, Scale Limits & Consultation Questions

### 6.1 Concrete Scale Limits & Tensions Observed in Code

1. **Thread-per-Active-Worker Memory & GIL Pressure (50–200 Concurrent Agents)**:
   - `_get_executor` scales `DaemonThreadPoolExecutor._max_workers` up to `512` when `max_concurrent_children == 0`. At 50–200 concurrent agents, each worker thread holds a full Python stack, an `AIAgent` instance, tool registries, HTTP client pools, and its full `history` list in RAM (`_delegate_continue_history`). Because `_run_child_lifecycle` runs synchronously per OS thread, CPython GIL contention during JSON parsing, regex/AST checks, and `EventHub` locking rises nonlinearly, while concurrent SQLite `BEGIN IMMEDIATE` writes serialize on a single connection lock per DB.
   - **Stream Ring Eviction Cliff at `>128` Active Agents**: `LiveMemberStreamStore._max` defaults to `_MAX_STREAM_SESSIONS = 128` (`event_hub.py:28, 726`). Above 128 concurrent active teammates, active workers' stream entries evict each other in LRU order on every token delta—causing Desktop stream resets and preventing `watchdog._has_live_stream_activity` from seeing active streams (falling back to `_ACTIVE_RUNNERS`).
2. **`loop_driver.py` Monolith (7,669 Lines) Coupling**:
   - Six separable concerns currently share global locks (`_RUNNERS_LOCK`, `_AIMD_LOCK`, `_PAIR_BOUNCE_LOCK`, `_COOLDOWN_LOCK`, `_RETIRE_TIMERS_LOCK`, `_ROOT_OWNERS_LOCK`) in one module:
     1. Hermes runtime bridge & `PersistentRunner` (`_resolve_dynamic_attr`, `_build_stand_in_parent`, `_submit_persistent_child_turn`, `_ActivityIsolatedParentProxy`)
     2. Wake/steer/coalescing engine (`wake_teammate`, `steer_or_wake_active_runner`, `drain_steer_tickets_for_session`, `notify_owner_or_wake`, `replay_pending_wakes`)
     3. Concurrency, AIMD & loop-breaker controls (`_DynamicSemaphore`, `note_rate_limit_backoff`, `_record_and_check_breaker`)
     4. Work-packet & workspace-tree compiler (`compile_work_packet`, `_compact_workspace_tree`, `_prebind_member_claims`)
     5. Git worktree & merge queue (`provision_worker_worktree`, `enqueue_and_rebase_worktree`, `collect_worktree_handback_files`, `integrate_scope_worktrees`, `cleanup_scope_worktrees`)
     6. Outer-loop DAG/QA/Refinery state machine (`spawn_step`, `on_step_completed`, `_retry_or_freeze_coder`, `should_morph_step_to_subgraph`)
3. **Git Worktree Disk Footprint & Windows NTFS Edge Cases**:
   - Hashing into `<bus_root>/wt/<digest>` triggers when `len(legacy_dir) > 140` on Windows, which protects git internals only partially if nested `node_modules` or build artifacts push individual paths near 260 chars without LongPathsEnabled.
   - `mklink /J` junctions for `.venv`/`node_modules` eliminate dependency copy overhead, **but** if a build step or `shutil.rmtree` traverses a junction carelessly (or if a worker `pip install`s inside `.venv`), workers mutate the shared parent environment concurrently.
   - `enqueue_and_rebase_worktree` runs `git add -A` in `worktree_path` before merging; any unignored temp artifacts outside `.gitignore` get committed into the integration branch unless excluded. Moreover, `git worktree add` and `git merge` against `.git/worktrees` share repository-level git locks (`index.lock`, `packed-refs.lock`), creating serial bottlenecks under parallel completion bursts.
4. **Volatile In-Memory Control State vs Durable SQLite State**:
   - `_AIMD_STATE`, `_PAIR_BOUNCES`, `_IN_FLIGHT_STEER_TEXTS`, `_RECENT_WAKE_DISPATCH`, `_RECENT_COORD_WAKES`, `_RECENT_OWNER_NOTICES`, and `_ROOT_OWNERS` live strictly in process RAM. A gateway restart resets AIMD backoff (risking immediate 429 bursts during `replay_pending_wakes`), clears ping-pong bounce history, and drops synthetic missed-steer redelivery buffers if the process dies before `1.2s` timer fire.

### 6.2 Consultation Questions for Independent Frontier Review

1. **Async/Process Hybrid Execution vs Thread-per-Agent**: At 50–200 concurrent agents, should `PersistentRunner` migrate LLM HTTP streaming and tool I/O to an async event-loop worker pool (or multi-process sharded runner pools per `root_swarm_id`) while keeping Hermes's synchronous `AIAgent` contract intact—and how should `_DynamicSemaphore` + `LiveMemberStreamStore` (`_MAX_STREAM_SESSIONS = 128`) scale without dropping liveness signals?
2. **Decomposition Boundaries for `loop_driver.py` (7,669 L)**: What is the cleanest 4–5 module split (e.g., `runner.py`, `worktrees.py`, `work_packet.py`, `concurrency.py`, `outer_loop.py`) that preserves backward-compatible monkeypatch surfaces for existing tests while eliminating shared global lock sprawl?
3. **Worktree Lock Contention & Junction Safety on Windows**: Should `provision_worker_worktree` mark hydrated `.venv`/`node_modules` junctions read-only or isolate writable overlays, and should `enqueue_and_rebase_worktree` serialize per-repo git mutations through an explicit per-`project_root` lock/queue rather than relying on transient `git` lock failures?
4. **Durable AIMD & Steer Buffers**: Which volatile RAM states (`_AIMD_STATE` cooldowns, `_IN_FLIGHT_STEER_TEXTS`, `_PAIR_BOUNCES`) justify lightweight SQLite persistence or WAL-backed recovery so `replay_pending_wakes` after a crash neither triggers immediate 429 storms nor loses unconsumed synthetic steers?
5. **Watchdog vs `LiveMemberStreamStore` Coupling**: When `LiveMemberStreamStore` evicts entries at high concurrency (`>128`), `watchdog._has_live_stream_activity` returns `False`. Should `LiveMemberStreamStore` separate active-turn tracking (unbounded or sized to `max_concurrent_children`) from bounded text buffers, or emit periodic lightweight liveness timestamps directly?
