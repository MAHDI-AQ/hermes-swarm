# Changelog

One entry per release. Each entry names every behaviour that changed, so a
reader can tell a refactor from a semantic break.

## [12.0.0] - 2026-12-08 — Marketplace-Flagship ADE, 4 New Blackboard/Task/Artifact/Review Tools, 25 Roles, Visual Cockpit & Latency Fixes

- **9-Tool Orthogonal ADE Surface & 3 Idempotent Tables (`store_schema.py`, `bus.py`, `schemas.py`, `tools.py`, `plugin.yaml`, `__init__.py`).** Added `V12_TABLES` (`facts`, `artifact_annotations`, `reviews`) under `ensure_v12_schema(conn)` (`10` total tables, `0` triggers, `0` views) and expanded the static plugin surface from `5` to `9` disjoint `hive_*` tools (`9 + 7` disjoint against `antigravity-hermes-bridge`, zero collisions): `hive_memory` (`put|query|verify|retract` with monotonic `since_id` and cross-session `project_key` carryover), `hive_artifact` (`publish|list|fetch|slice|annotate` with line-range and bounding-box anchors), `hive_task` (`dag|claim|split|lease|checkpoint` with atomic SQLite WAL CAS self-claiming, subtask `depends_on` rewiring, and direct peer lease transfers), and `hive_review` (`open|critique|vote|resolve|status` with sealed-bid vote/critique blinding while `open` and automatic quorum convergence across rounds). Kept `25` canonical `ROLE_PROFILES` (`+ debugger, security, perf, devops, editor, critic, synthesizer`) across `HIVE_SPAWN`, registered both `"swarm"` and `"swarm-cooperation"` skills in `register(ctx)`, fixed `/swarm-status` launch guidance, and added static live-schema precedence guidance in `_ROOT_PROMPT_PREFIX`.
- **StarHop Root-Cause, Speed & Lifecycle Fixes (`policies.py`, `loop_driver.py`, `tools.py`, `bus.py`, `__init__.py`, `watchdog.py`).** Narrowed `policies.resolve_child_toolsets` to `profile.allowed_toolsets` plus explicit step opt-ins and added `disallowed_parent_mcp_toolsets` + `_with_parent_disabled_toolsets` so worker builds no longer inherit unrelated parent toolsets or MCP servers. Added `RoleProfile.default_reasoning_effort` and forwarded `override_reasoning_effort` / `override_service_tier` through `loop_driver._build_child_kwargs`. Fixed the teardown `is_live` race by marking exiting runners in `drain_steer_tickets_for_session` so `wake_teammate` never flips departing workers back to `active`; excluded the caller session in `cancel_scope_runners` / `_silence_scope_runtime` and added cooperative retire drain timers (`_schedule_retire_grace_cancel`) on terminal steps. Fixed `_infer_hive_tool_from_args` explicit action-enum precedence ahead of heuristic `summary+target`, blocked recursive empty nested `tool_call` envelopes in active swarms while preserving cold sessions, smoothly coerced non-reviewer self-step `hive_submit(outcome="pass")` to `"done"`, appended per-lane `scratch_dir` to explicit writable `allowed_paths`, deduplicated `artifact_add` / scope digests by `(scope_id, sha256)` + extensionless filename stem without appending `#sha8` suffixes, and excluded coordinator overhead steps from `Completed X/Y` scope digests.
- **Zero-Slop Calm Envelopes, `Files` / `Blackboard` / `Timeline` Projections & Enlarged `40×40` Cockpit (`tools.py`, `board_state.py`, `dashboard/plugin_api.py`, `packages/desktop/plugin.js`, `packages/desktop/.hermes-package.json`).** Removed internal DB/runtime keys (`vision_anchor_json`, `plan_json`, `loop_spec_json`, `watchdog_state_json`, `child_session`, `subagent_id`, `to_sessions`, `wake_results`, `attachments_json`, `git_tree_sha`, `scope_ids`, `session_ids`, and legacy `hive_scope(plan)`), pruned dead helpers (`kind_of_member`, `scope_tree`, `_clean_evidence_cmd`, `_int_list`, `_resolve_parent_session`, `_bridge_kanban`, `stream_snapshots_for_sessions`, `_live_telemetry_fn`, `_session_models_from_state_db`), aligned `STALL_AFTER_SECONDS = 120`, and removed `/transcript` `"source"`/`"note"` prose plus legacy note-app and coordinator role alias checks in `board_state.py`. Added `files`, `blackboard`, `graph.timeline.lanes`, and `graph.timeline.critical_path_steps` slices (resilient on pre-v12 DBs), `annotations` on `GET /artifact`, and `is_watchdog` scrubbed escalation summaries. Upgraded `packages/desktop/plugin.js` with enlarged `40×40` WAAPI workstation mascots across all `26` roles (`primary` + `25` specialists), `Files` tab, `Blackboard` panel, `Timeline` waterfall mode, `Ctrl+K` command palette + JSON bundle export, WebSocket-to-HTTP fallback, zero-slop standby badges (no `$0` labels), stripped redundant `Arguments` blocks below `InlineDiffBlock`, symmetric English/Arabic copy polish, and full isolated `test_v12_flagship_ade.py` + `tests/` verification.

## [11.0.0] - 2026-12-08 — Agentic Development Environment, Honest Statuses, Lazy Windowing & Persistent Watchdog

- **Persistent Watchdog Mute, Execution-Only Epochs & Full Runtime Silencing (`store_schema.py`, `bus.py`, `watchdog.py`, `loop_driver.py`, `tools.py`, `__init__.py`).** Added idempotent `_V11_COLUMNS` migrations on `scopes` (`watchdog_state_json`, `watchdog_muted`, `domain_profile`), exported `scope_watchdog_state_get`, `scope_watchdog_state_set`, `scope_set_watchdog_muted`, and tree-wide `scope_cancel`, and hardened `scope_close(force=True)` to skip non-terminal/`failed`/`blocked` steps, resolve open escalations, retire roster, clear claims, and mute watchdog checks. Updated `watchdog.py` to persist nudge budgets and muted state across restarts, ignore raw `MAX(messages.id)` in `_scope_progress_epoch`, omit superseded steps in S2/S5, and emit human `[Watchdog Pause]` escalations with persistent mute without waking Primary. Added `loop_driver._silence_scope_runtime` and `__init__.cancel_settled_timers_for_sessions`, wired scope-wide `hive_scope(action="cancel")` (and `close`), prevented `_delayed_wake` from waking closed scopes, unmuted watchdog strictly on explicit execution (`hive_spawn`, `steer`, blocked reactivation), and surfaced `gate_eval` blockers on completion.
- **Schema, Tool-Call Envelope, Shell Path Expansion & Relay Resilience (`schemas.py`, `bus.py`, `tools.py`, `__init__.py`).** Preserved 5 disjoint `hive_*` tools (`42` flat parameters): declared `force`/`domain` and optional/nullable `target` on `HIVE_SCOPE`, `step_id` + 18 roles on `HIVE_SPAWN`, `channel` + `"blocking"` urgency on `HIVE_POST` (in `bus.URGENCIES`), and `targets` + comma-separated `target` multi-verdicts on `HIVE_SUBMIT`. Fixed `hive_post(to="human", resolves=...)` to avoid conflicting with decision openings, improved role verdict rejection hints, hardened `_maybe_repair_tool_call_envelope` against repetition-noise tails (`1796023`), omitted `arguments` wrappers, and nested `{"arguments": {"calls": [...]}}` envelopes, blocked empty `{}` `tool_call` payloads inside active swarms while keeping cold non-swarm sessions untouched, anchored relative `cd` directories and POSIX `$VAR` / `$SCRATCH` / `$TMPDIR` expansions to `(base_cwd, project_root)` so `cd ../../outside` and `/etc` writes stay blocked, blocked mutating file/shell/`execute_code` writes to installed `plugins/hermes-swarm`, `desktop-plugins/hermes-swarm`, and bundled `swarm` / `swarm-cooperation` skills across active and post-close swarms, and suppressed benign `Hermes Relay session is closing` log spam via `_ClosingRelayNoiseFilter`.
- **Honest Live-First Workstream, Step & Judge Lifecycle (`bus.py`, `tools.py`, `loop_driver.py`, `board_state.py`, `watchdog.py`).** Added `step_supersede_lane_failures` (covering `failed`, `blocked`, and frozen `'waiting'` steps on replacement `hive_spawn` and `PASS` verdicts, aligned with `watchdog._is_superseded_step`), `step_reactivate_blocked_for_member` (and `'blocked'` reactivation across `_resolve_non_human_escalations_tx` / `wake_teammate`), `"frozen": True` metadata on `step_retry_or_freeze`, persisted `verify_of_step` + verdict-artifact fallback so dynamic `FAIL` verdicts trigger retries, and read-only no-command `gate_eval` immunity against invalidated pre-fix evidence. Updated `board_state.py` (`_step_is_superseded`, `_summarize_ws_state`) to enforce strict `active > review > blocked > waiting > done > queued` precedence with `has_issues`/`issue_count`, outrank stale failures with newer `done` steps, keep active unread workers in `triage_tier="active"`, preserve all 18 `avatar_role` values, and emit `workstream_id`/`workstream_ids` on members and messages.
- **Latest-100 Lazy Windowing, Tool Correlation & Cockpit Actions (`event_hub.py`, `loop_driver.py`, `board_state.py`, `dashboard/plugin_api.py`).** Wrapped child `tool_start_callback` and `tool_complete_callback` with `EVENT_HUB.stream_rekey_tool` to track canonical `tool_call_id`s, updated `EventHub.begin_iteration` to clear completed `recent_tools` while retaining active running tools and incrementing `iter_seq`, raised `/transcript` tool previews to `8000` chars, added chronological `before`/`limit=100` paging on `GET /transcript` and `board_before`/`board_limit=100` on `GET /state` (`board_has_older`, `board_oldest_id`, `board_total`), and added authenticated `action="dismiss_watchdog"` and `action="cancel_scope"` on `POST /say`.
- **Marketplace Generalization (`policies.py`, `tools.py`, `loop_driver.py`, `skills/swarm/*.md`, `tests/test_v11_ade.py`).** Added generalized `secretary`, `chore`, `planner`, and `analyst` roles (`18` total profiles) with word-boundary-safe `normalize_avatar_role`, `domain_profile` auto-inference (`auto|software|research|planning|design|writing|ops`), non-code / read-only task brief guidance, calm domain-neutral skills within line budgets (`LEAK_HITS=0`), aligned legacy assertions, and added `test_v11_ade.py`.
- **Desktop ADE Cockpit, Animated Pixel Avatars & Semantic Metric Chips (`packages/desktop/plugin.js`).** Upgraded `RoleAvatar` with a `32×32` pixel-art Hermes mascot portrait sprite engine across all 18 canonical roles + `primary` (`usePixelAvatarWaapi` with offscreen `IntersectionObserver` pause and `lite` parity), refined `AbsorbMetric` with compact frosted tapering chips across 7 `rgb()` tones (`TONE_PALETTE`), switched `Board` and `Live Session` (`buildLiveTurnEntries`) to chronological sticky-bottom feeds with `/state?board_before=...` and `/transcript?before=...` lazy loading and docked `Jump to latest` footers, rendered inline diffs and `+N lines` file creation blocks via `buildToolDiffMeta`, added clickable `workstreamFilter` pills across `Board`/`Members`, and enforced honest live-first workstream displays (`resolveWorkstreamDisplay`) with `Dismiss Watchdog` and `Cancel Swarm` actions.

## [10.0.0] - 2026-12-08 — Multi-Modal Swarm Vault, Autonomous Coordinator Close, 16-Parallel Cockpit & Stream Fixes

- **Iteration-Scoped Live Stream Reset, Commentary Collapsing & Non-Overlapping Footer (`event_hub.py`, `__init__.py`, `loop_driver.py`, `dashboard/plugin_api.py`, `packages/desktop/plugin.js`).** Added `EVENT_HUB.stream_begin_iteration` (`_on_pre_api_request`) to clear prior-round `assistant_draft` / `thinking_text` across LLM iterations while retaining `recent_tools` and `turn_started_ts`, separated semantic tool verb labels from `args_preview`, reset `LIVE_ACTIVITY` back to `kind="thinking"` whenever `_on_pre_tool_call` blocks a call, added `is_commentary` + `finish_reason` metadata on `/transcript` and `/ws` frames, rendered compact collapsible `TurnCommentaryCard` panels in `packages/desktop/plugin.js` without duplicating tool previews or hoisting stale drafts, and replaced the absolute `Jump to latest` overlay with flex-docked `.hsw-lane-footer` + `overflow-anchor: none`.
- **Clean Session Naming & `[System note: swarm ...]` Framing (`loop_driver.py`, `tools.py`, `__init__.py`).** Switched runtime wake headers to `[System note: swarm scope=... msg_id=...]` (and `step_ready=` / `final=1`), updated `_parse_swarm_notice` / `_parse_swarm_notice_details` while keeping backwards compatibility for `<!-- swarm ... -->` and `[swarm-notice ...]`, and invoked Hermes's native instant + async session titler once for `composer-pastes` `/swarm` openers in `_on_pre_llm_call` while stripping leading `/swarm `, preserving existing user/LLM titles, and leaving non-swarm sessions untouched.
- **Autonomous Coordinator Closure, `gate_eval` Alignment & DB/Skill Protection (`bus.py`, `tools.py`, `__init__.py`, `skills/swarm/*.md`).** Fixed `bus.gate_eval` and `_has_valid_verdict` to accept valid evidence/verdicts at `attempt >= step.attempt` while rejecting stale lower-attempt artifacts; enabled `@coordinator` to run `hive_scope(action="close", summary=..., attachments=[...])` autonomously and emit one `final=1` Completion Packet to Primary (allowed once on closed scopes and blocked on duplicate replay); routed child-scope freezes strictly to `audience="coordinator"`; blocked direct mutations to `swarm_bus.db` and bundled `swarm` / `swarm-cooperation` skills across Primary and worker sessions during active or recently closed swarms; and updated both skills with calm positive-framing closure guidance.
- **Content-Addressed Media Vault, Threaded Posts, Pit-of-Success Parsing & Room-Authenticated Media Endpoints (`store_schema.py`, `bus.py`, `schemas.py`, `tools.py`, `board_state.py`, `dashboard/plugin_api.py`, `packages/desktop/plugin.js`).** Added idempotent `_V10_COLUMNS` migrations (`steps.race_group`, `messages.attachments_json/reply_to/thread_id/urgency/pinned`, append-only versioned `artifacts` metadata); exported confined `blob_vault_dir`, `blob_store_file`, `blob_store_bytes`, and `blob_resolve` helpers with magic-byte MIME verification; auto-spilled `> MAX_BODY` messages to CAS blobs; expanded the 5 flat `hive_*` tools (`37` schema properties) with `attachments`, `reply_to`, `thread_id`, `urgency`, `pin`, `channel`, `pinned_only`, `parent_scope_id`, `parent_step_id`, and `race_group` plus `_unwrap_args`, `_parse_bool`, and JSON `_str_list`; allowed read-only `read_file`/`vision_analyze` inside the active scope's blob vault; and exposed room-authenticated `GET /artifact` + `GET /attachment` (`nosniff`, inert SVG text delivery, `10MB`/`2MB` caps) plus `AttachmentStrip`, `FileChip`, `InlineDiffBlock`, and `MediaLightbox` in Desktop UI.
- **16-Agent Scale, Relaxed Caps, Blinded `breaker`, Dynamic DAG Predicates, `race_group` & Cockpit Triage (`policies.py`, `bus.py`, `loop_driver.py`, `watchdog.py`, `board_state.py`, `packages/desktop/plugin.js`, `test_v10_next_level.py`).** Raised runtime caps (`MAX_BODY=64000`, `MAX_ARTIFACT_BODY=512000`, `RETAIN_MESSAGES=5000` with open-scope DELETE skip, `SWARM_MAX_MEMBERS=16`, `MEMBER_CAP_CEILING=32`, `DEPTH_LIMIT=6` enforced in `scope_open`, `MAX_ACTIVE_WORKERS=16`, `MAX_TREE_ACTIVE_WORKERS=24`, `/transcript` `512KB`/`2MB`, `FEED_LIMIT=600` backend / `160` UI); removed write sweeps from `claim_conflicts_prefix` and moved `bus.sweep_expired_claims` into `watchdog.run_once`; added blinded `breaker` role (`14` profiles) with maker-prose stripping, read-only `race_group` sibling cancel, `all`/`any`/`quorum`/`on_fail` DAG predicates across `bus.py` + `loop_driver.py`, fractal `scope_rollup_to_parent`, 3x normalized error-signature loop breaking, Desktop 3-pill Triage + sparklines + `Nudge`/`Pause`/`Resume` `/say` actions + 36-node `dep_edges` graph, and comprehensive `test_v10_next_level.py` coverage.

## [9.0.1] - 2026-12-08 — Hermes Desktop `composer-pastes` `/swarm` Opt-In Extraction

- **Strict `composer-pastes` Opt-In Parsing (`packages/plugin/__init__.py`, `test_v90_google_craft.py`).** Updated `_is_explicit_swarm_opt_in_message` with `_extract_message_text`, `_split_user_body_and_composer_pastes`, `_is_composer_paste_ref`, and `_is_opt_in_text_segment` so long `/swarm ...` prompts wrapped by Hermes Desktop into `--- Attached Context ---` under `@file:.../composer-pastes/pasted_content_*.txt` opt in cleanly across initial turns and history replays (including nested fences and Windows paths), while keeping non-paste `@file:` attachments (`README.md`, `docs/notes.md`), `..` traversal paths, non-`pasted_content_*` files, questions, and outer user negations strictly blocked. Added `test_v901_composer_paste_opt_in_and_file_attachment_isolation`.

## [9.0.0] - 2026-12-08 — Google-Grade 5-Tool Surface, Invisible Plumbing, Structural Coordinator Delegation & `owner="primary"` Healing

- **Calm 5-Tool / 24-Parameter Public Surface (`packages/plugin/schemas.py`, `plugin.yaml`, `tools.py`, `__init__.py`).** Consolidated the 8-tool / 64-parameter API into 5 self-explanatory tools (`hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_submit`) registered across `swarm-manage`, `swarm-collab`, and `swarm-leaf` (keeping `hive_wake`, `hive_claim`, and `hive_escalate` as internal-only compatibility handlers in `tools.py` `LEGACY_TOOL_HANDLERS`). Removed internal DB parameters (`owner`, `tier`, `step_id`, `parent_step_id`, `max_members`, `force`, `include_messages`, `steps`, `requires_verdict`, `ephemeral`, `durable`, `model_tier`, `acceptance_cmd`, `wait`) and `OPT-IN ONLY` screaming from LLM tool descriptions; enforced `is_swarm_opt_in_allowed` strictly on runtime sessions (including `platform="subagent"` children and cold `_on_pre_verify` zero-DB/zero-thread checks) and added atomic per-session root auto-open (`bus.scope_get_or_open_root` + `_session_open_lock`). Unified `hive_post(decision=True, to=..., resolves=..., grant_paths=...)` (with canonical compacted coordinator resolution and non-root `to="human"` downgrade), `hive_submit(outcome="done"|"pass"|"fail"|"blocked"|"needs_info", target="@name")` with full `'blocked'` lifecycle persistence across `store_schema.py`/`bus.py`, `hive_scope(action="retire"|"cancel", target="@name")`, and queued `hive_spawn(depends_on=["@name"])` steps that auto-launch upon dependency completion.
- **`owner="primary"` Immunity & `board_state.resolve_room` Healing (`packages/plugin/tools.py`, `board_state.py`).** Prevented `hive_scope(action="open")` from overwriting root `scopes.owner_session` with literal role aliases (`"primary"`, `"owner"`, `"user"`, `"coordinator"`, `"lead"`), raised `goal`/`constraints`/`acceptance` caps to `16000` chars, and updated `board_state.resolve_room` + `_viewer_belongs_to_root` + `state_payload` to resolve viewers via `roster.root_parent_session_id` and `loop_spec_json.owner_route_key` while keeping partial-suffix and unknown-viewer isolation intact.
- **Structural Coordinator Clamping, Smoke-Check Compatibility & Softened Primary Guard (`packages/plugin/policies.py`, `loop_driver.py`, `__init__.py`).** Clamped `coordinator`/`lead` `resolve_effective_write_policy` (when `not allow_code_writes`) to coordination files (`docs/**`, `*CONTRACT*.md`, `*HANDOFF*.md`, `*SPEC*.md`, `*RFC*.md`, `README.md`) plus explicit lane scratch (`HERMES_HOME/cache/scratch/<scope>/<lane>`), setting `can_mutating_shell=False`, rejecting `..` traversal / bare `/scratch` repo escapes, always preserving coordinator access to its own lane scratch directory even when spawned with empty `paths`, and closing V4A `patch` (`Patch`), AST `getattr(builtins, 'open')` / `subprocess` / `importlib` `execute_code`, and `terminal` (`sed -i` / `python -c`) bypasses. Replaced `_is_coordinator_sleep_poll` to allow bounded `(python server.py &) && sleep 3 && curl` readiness probes while blocking infinite loops, and allowed active-team Primary sessions calm read-only spot-checks (`read_file`, `search_files`, `vision_analyze`, `ls`, `git status`).
- **Audience-Isolated Zero-Leakage Skills, Untruncated Packets & Calm Runtime Copy (`skills/swarm/SKILL.md`, `skills/swarm-cooperation/SKILL.md`, `loop_driver.py`, `watchdog.py`, `__init__.py`, `bus.py`).** Rewrote `swarm/SKILL.md` (`24` lines, Primary launcher guidance banning user-facing plumbing leaks) and `swarm-cooperation/SKILL.md` (`18` lines, active collaboration norms), collapsed `_ROOT_PROMPT_PREFIX` to 2 lines and `_SWARM_LAUNCH_TEXT` to 1 calm sentence, stopped `compile_work_packet` (`WORK_PACKET_MAX_CHARS = 32000`) from clipping goals/constraints/acceptance while explicitly reassuring depth-1 coordinators that turn-end parking auto-wakes on peer activity, switched owner/escalation notices to compact `<!-- swarm scope=... msg_id=... [bseq=...] -->` HTML framing (vetoing resolved multi-scope notices cleanly in `_stale_notice_block_reason`), rewrote `watchdog.py` S1–S5 alerts in calm prose, updated `_hermes_home_dir` Windows fallback (`hermes_constants.get_hermes_home()` + `%LOCALAPPDATA%/hermes`), and added `test_v90_google_craft.py` regression + anti-leak prompt-hygiene coverage.

## [8.2.2] - 2026-12-08 — Non-Closing Digest Wave Locks, Resume-Safe Coordinator Claims & Headless Chrome Cleanup

- **Non-Closing Digest `wave_fingerprint` Locks & Stranded-`closing` Recovery (`packages/plugin/bus.py`, `loop_driver.py`).** Replaced the overloaded `scopes.state='closing'` side-effect in `scope_claim_digest` with an atomic SHA-256 `wave_fingerprint` persisted in `artifacts.meta_json` (`loop_driver._upsert_digest_artifact`), keeping multi-wave scopes `state='open'` after emitting a wave digest while preserving single-winner idempotency for identical step sets. Updated `scope_mark_closing` to distinguish active two-phase closes (`_ACTIVE_CLOSING_MARKS`) from stranded `'closing'` rows so crashed closes self-recover cleanly, and added regression tests in `test_scopes_loop_v7.py` and `test_v82_watchdog_antistall.py`.
- **Coordinator No-Root-Claim on Initial Spawn & Resume Wake (`packages/plugin/__init__.py`).** Extended `_claim_concrete_allowed_paths` and `_on_subagent_start` (including resume wakes) to skip auto-claiming coordinator `allowed_paths`, preventing root folder claims from deadlocking child file spawns across multi-wave wakes.
- **Scoped Headless Chrome Tab Cleanup & Artifact/Server Hygiene (`packages/plugin/__init__.py`, `tools.py`, `skills/swarm-cooperation/SKILL.md`).** Tracked per-scope loopback/`file://` browser targets in `_SCOPE_BROWSER_URLS` (with zero tracking on non-swarm sessions) and added `cleanup_scope_headless_tabs` invoked on `hive_scope(action="close")` and `_shutdown_runtime()`, reading `HERMES_HOME/browser-profile{/chrome}/DevToolsActivePort`, verifying `/json/version` `webSocketDebuggerUrl` against `DevToolsActivePort`, and closing only matching non-blank `type=='page'` tabs. Added Rule 8 (`Disjoint Artifact Folders`) and Rule 9 (`Browser & Server Cleanup`) to `packages/plugin/skills/swarm-cooperation/SKILL.md`.

## [8.2.1] - 2026-12-08 — Top-Layer WAAPI Arcade Gamification, Reduced-Motion Immune Physics & Stable `/ws` Telemetry

- **Top-Layer Fixed Overlay & Reduced-Motion-Immune WAAPI `<AbsorbMetric>` (`packages/desktop/plugin.js`).** Replaced CSS `@keyframes` counter flight (which Windows `SPI_GETCLIENTAREAANIMATION=0` and Electron's `0.01ms !important` `@media (prefers-reduced-motion: reduce)` rule collapsed silently) with Web Animations API (`element.animate()`) + `rAF` 4-beat synchronized choreography anchored inside a singleton `popover="manual"` / fixed top-layer `.hsw-fx-layer` (`z-index: 2147483000`). Escapes host `.composer-fade` (`overflow-hidden`), `.hsw-rows` (`overflow-y: auto`), and card `overflow-x: clip`; tracks `_activeChips` to stack colliding neighbor pills cleanly into opaque dark-tinted vertical tiers; triggers Beat 4 arrival-synced `rAF` odometer roll-up, WAAPI spring bounce, resetting semantic glow, and pill-hugging radial impact halo; adds scroll-viewport clamping inside `.hsw-rows` / `.hsw-feed-body`; and adds a persisted `FX` / `FX Lite` toggle in `Head` (`localStorage['hsw:fxMode']`, zero `prefersReducedMotion()` silent kill-switch).
- **High-Precision Counters, Universal Coverage & Clean Collapsed/Expanded Parity (`packages/desktop/plugin.js`).** Increased `num()` precision (`>=1M` -> 3 decimals, `10K–1M` -> 2 decimals, `<10K` -> integer) so mid-turn increments visibly tick; added WAAPI `<StatusPulse>` on `Foot` status transitions + `<FootUpdated>` ticker; kept `/ws` telemetry active while collapsed and rendered adaptive telemetry counters on collapsed `Band` (`animate: !expanded` to prevent duplicate chips when `Panel` is open); merged live `telFor` member telemetry into `WorkstreamCard`; and wrapped `Overview` `skippedTasks` + `GraphHoverInspector` counters cleanly.
- **Stable `slice_revs["overview"]` & `cacheHitRate` Signature (`board_state.py`, `plugin_api.py`).** Stripped volatile per-second `claims_summary.active[*].expires_in` ticks from `_slice_hash` while keeping `expires_in` in payloads (stopping spurious `WS_CATCHUP_S` full-overview patches), and included totals/per-member `cacheHitRate` in `_tele_signature` so standalone cache-% shifts emit live `/ws` patches.
- **Electron-Reduced-Motion Real-Chromium & SSR Regression Coverage (`packages/desktop/tests/browser_verify.mjs`, `surface.test.mjs`).** Expanded `surface.test.mjs` (`76` checks) and upgraded `browser_verify.mjs` (`52` checks) to enforce `reducedMotion: 'reduce'` + Electron's `.01ms !important` rule across consecutive burst flights, top-layer `.composer-fade`/`.hsw-rows` escape, `WorkstreamCard` live `telFor`, `StatusPulse`, collapsed `Band` telemetry, `FX` / `FX Lite` reload persistence, zero horizontal overflow across `280px–1200px`, Graph progression, and `LaneDetail` live streams.

## [8.2.0] - 2026-12-07 — Google-Swarm Self-Healing Watchdog, Anti-Hijack Guards, Dynamic `grant_paths` & Verifier Fallback

- **Self-Healing Background Watchdog (`packages/plugin/watchdog.py`, `bus.py`, `__init__.py`, `loop_driver.py`).** Added a deterministic `$0`-LLM-cost daemon monitor (`hermes-swarm-watchdog`) wired safely across `register(ctx)`, active `pre_llm_call` / `hive_scope(open)` / `spawn_step`, and `_shutdown_runtime()` (`stop(timeout_s=2.0)` with teardown respawn guard). Recovers dead-PID/stale active zombies (`S1`), wakes single unstickers on all-parked open scopes (`S2a` `[Watchdog: Scope Ready]` / `S2b` stranded steps, skipping `spawning`/`error` coordinators and never `@all`), nudges parked mid-step workers (`S3`), replays boot/post-restart `pending_wake=1` flags and unread direct DMs (`S4`, once per `root_id` per sweep), and reassigns stale non-human escalations on retired/broken holders (`S5`). Enforces a bounded LRU `(scope_id, progress_epoch, target)` 2-nudge ladder with `30s`/`60s` backoff before escalating strictly one tier (`worker -> coordinator -> parent_coordinator -> primary -> [Watchdog Pause]`), auto-resolves `[Watchdog Pause]` on owner `hive_spawn`/`steer`, and stays strictly dormant on cold profiles (`0` DB files / `0` threads), closed/human-paused scopes, fresh `LIVE_ACTIVITY` heartbeats, `$0`-parked coordinators with busy workers/child scopes, legacy non-opt-in scopes, and `>24h` abandoned scopes.
- **Step-Hijack Prevention & Coordinator Root-Claim Non-Deadlock (`tools.py`, `loop_driver.py`, `__init__.py`, `skills/*/SKILL.md`).** Rejects explicit `step_id` spawns targeting `active`, `done`, or `skipped` steps (even after assignee retirement) or mismatched `role_profile`/`lane_key`, persists `role_profile`/`lane_key`/packet BEFORE `compile_work_packet` (eliminating shifted `lane=` headers), matches `lane_key` placeholders cleanly in `_on_subagent_start`, and stops auto-binding prefix directory `claims` on `coordinator`/`lead` spawns so root `allowed_paths` no longer deadlocks child file spawns.
- **Standalone Verifier Completion, `M3`/`M9` Recovery & Primary Guard (`bus.py`, `tools.py`, `loop_driver.py`).** Fixed `_has_valid_verdict` to accept standalone `can_judge` verdicts and `_cmd_satisfies` to resolve `cd <dir> && <rel>` against `acceptance_cmd`; defaulted standalone judge steps to `requires_verdict=False`; added `@primary` fallback in `_wake_coordinator_on_leaf_submit` and invoked `on_step_completed` on standalone verifier submit; extended crash retry/freeze recovery (`M3`) to non-writer roles; persisted `pending_wake=1` before wake cooldown timers (`M9`); added `bypass_dedup` support; and normalized Windows backslash/case overlap checks in the Primary orchestrator guard.
- **Scoped `grant_paths`, AST `execute_code` Inspector, Stale-Notice Fix & Catchup Privacy (`schemas.py`, `bus.py`, `tools.py`, `loop_driver.py`, `__init__.py`).** Added validated authority-only `grant_paths` on `hive_post(kind="steer")` and `hive_wake(action="steer")` (rejecting empty auth, multi-target/non-steer, wildcards, `..`, system/out-of-workspace paths, live claims, and read-only roles). Replaced regex heuristics in `execute_code` inspection with an AST analyzer (`_inspect_execute_code`) preventing nested-paren/Path/sqlite3/zipfile bypasses while eliminating math/comment false positives. Prevented sibling escalation resolution from wiping unread `need_decision` reports (`_stale_notice_block_reason`), added cold-DB zero-write guard on `_system_prompt_section`, and preserved private direct DM privacy on `hive_inbox(since_seq=0)`.

## [8.1.0] - 2026-12-07 — Zero-Freeze 148× Realtime Speedup, Zero-Overflow Chromium-Verified UI, Live `<AbsorbMetric>` & Generalized Brownfield Discovery

- **148× Backend Speedup (`1,735ms -> 11.7ms`), Non-Blocking `EventHub` & `stream.settled` Handoff (`board_state.py`, `plugin_api.py`, `event_hub.py`, `__init__.py`).** Eliminated the `O(len(sys.modules))` Win32 `Path.resolve()` syscall storm via `O(1)` `_SIBLING_CACHE` / `sys.modules.get()` module resolution and cached `_plugin_modules()`. Slimmed `/state` patches by bounding embedded artifact previews (`<=200`/`400` chars) and moving verbose streaming blobs (`thinking_text`/`assistant_draft`) out of `members[]` and `slice_revs["activity"]`, cutting payload size ~82%. Replaced blocking `_broadcast_desktop` lock holds in `event_hub.py` with a non-blocking daemon bridge worker + bounded priority queue (`100ms` delta / `400ms` telemetry-activity coalescing), tuned `/ws` coalescing (`WS_COALESCE_S=0.25`, `WS_CATCHUP_S=8.0`), ignored raw `*.delta` hub wakes on `/ws`, defaulted `include_tools=True` on `lane_delta`, exposed shared monotonic `(stream_gen, seq)` cursors, and added `stream.settled` `2.5s` turn-end grace in `__init__.py` so member streams never blink empty before `state.db` commits.
- **Zero-Freeze Persistent `/ws` + `StreamingProse`, Unclustered Graph Synthesis & Visible Repeat-Flashing `<AbsorbMetric>` (`plugin.js`).** Removed `watchedSession` from `useSwarmEvents` dependencies so expanding, tab-switching, or clicking members never tears down or re-dials `/ws` or Electron IPC tickets. Fixed `{type:"ready", ok:false}` throttling startup polling to `25s`, enforced monotonic server `(stream_gen, ts)` fencing in `setLiveStreamSnapshot` / `applyLiveStreamEvent`, bypassed heavy settled-Markdown parsing during live deltas via `StreamingProse`, and synthesized fallback workstream clusters in both `board_state.py` and `HiveCanvas` so Graph never freezes on a lone `Coordinator` node even before worker `steps` exist. Fixed `<AbsorbMetric>` / `<DualAbsorbMetric>` permanent `.is-imp-*` color lock via transient `440ms` flash reset, lengthened `@keyframes hsw-absorb-dive` (`680ms` readable apex hover + dive + impact pop), escaped host `composer-fade` (`overflow: hidden`) via `Band` `placement={expanded ? 'compact' : 'below'}`, added `metricKey` cross-tab/collapse continuity + 2-decimal millions (`3.68M`), and rebuilt card/drawer/scrubber CSS (`@container hsw-card`, `overflow-x: clip; overflow-y: visible`, global flex/ellipsis containment) for `0px` horizontal overflow across `280px–1920px`.
- **Permanent Real Headless Chromium Gate & Hardening (`packages/desktop/tests/browser_verify.mjs`, `surface.test.mjs`, `test_v81_realtime_brownfield.py`).** Added Playwright Chromium verification asserting `0px` horizontal overflow across `340px`, `480px`, `760px`, and `1200px`, live multi-update `<AbsorbMetric>` spawn/dive/flash/reset-to-rest physics without host clipping, live `Volt Cascade` Graph progression, and 10KB streaming deltas.
- **100% Vendor-Neutral 4-Path Vision Triage & Archetype 0 Brownfield Discovery (`skills/*/SKILL.md`, `loop_driver.py`, `__init__.py`).** Stripped all brand-specific wording across skills, work packets, and root prompts; added **Path 1–4 Adaptive Vision Triage** (`Path 3` Brownfield Discovery with `read_only=True` and `@primary [discovery_ready]`, `Path 4` Warm Discovery → Execution handoff `@coordinator [approved]` keeping `$0`-parked teammates alive in the same scope), prepended **Archetype 0 (Brownfield Discovery & Sprint Planning)**, and updated `_reuse_existing_member` to sync `roster.role_profile`, `allowed_paths_json`, `toolsets_json`, and explicit `[ROLE/STEP ASSIGNMENT]` wake banners on cross-role promotion.

## [8.0.0] - 2026-12-07 — Marketplace 8.0: Realtime Live Sessions, Game-Feel Absorb Counters, Flexible 13-Role Playbook & Zero-Zombie Hardening

- **Zero-Freeze Realtime EventHub, Async `/ws`, Desktop `ctx.onEvent` & Upgraded `/transcript` (`event_hub.py`, `plugin_api.py`, `board_state.py`, `plugin.js`).** Built a singleton process-wide `EVENT_HUB` + `LIVE_MEMBER_STREAM` with priority-aware coalescing and sequence-gated `stream.clear` delivery to Hermes Desktop `plugin.hermes-swarm.*` events (`ctx.onEvent`). Eliminated event-loop blocking in `/ws` and `/events` via `asyncio.to_thread(...)`, sending `{type: "ready"|"hello"|"patch"|"lane_delta"|"heartbeat"}` diffs with structural query-cache reuse, automatic HTTP(S) `EventSource` fallback, `tool_calls` + `cost_usd` in `/telemetry` totals, `host.openSession(sid, { intent: "tab" })`, and incremental `/transcript?after=...&include_tools=true` returning structured `reasoning`, `tool_calls`, and `ToolLabel[]` metadata.
- **Hermes-Native Alive `LaneDetail` (`Live Session` | `Board Posts`, `plugin.js`).** Chronological sticky-bottom stream (fixing inverted order and REST storms), collapsible `ThinkingAccordion` (`startedAtByKey` persistent timer + calm resting opacity), paired `ToolRunGroup` / `ToolExecutionCard` (`calls[]` multi-call + `ToolLabel[]` unpacking, isolated `LiveElapsedTimer`, `GlyphSpinner`, `Command`/`Arguments`/`Stdout`/`Stderr`/`Result` + `CopyButton`), `stream.clear` tombstone protection, and retired-member live guards.
- **Universal AAA `<AbsorbMetric>` & `<DualAbsorbMetric>` Counter Physics (`plugin.js`).** 3-phase GPU-composited chip-dive physics (staggered spawn above counter -> downward `@keyframes hsw-absorb-dive` -> touchdown `rAF` count-up + CSS `linear()` spring pop `.is-impact-a/.is-impact-b` + semantic color/glow flash) wired across Band, Tabs, Breadcrumbs, Footer (`agents`, `posts`, `tool runs`, `tokens`, `$cost`, `% cache saved`), Overview (`done_only`/`active_total`, `WorkstreamCard`, `TeamCard`), `Members`, `LaneDetail`, and `GraphTab`, preserving `overflow: visible` anti-clipping and `@media (prefers-reduced-motion: reduce)`.
- **Named `@container` Responsive Architecture (`320px..1440px+`), Narrow/Zoomable Graph & Plain-English UX (`plugin.js`, `board_state.py`).** Added named inline-size containers (`hsw-root`, `hsw-panel`, `hsw-drawer`) with 2-row narrow cards, `<pre>` containment, wide desktop 2-col grids & side-by-side `Members` master-detail split, `@starting-style` card transitions, `<460px` Compact Graph layouts + `[−] [Fit] [+]` zoom + bottom-left `GraphHoverInspector` + `slice_revs["graph"]` state hashing, generalized domain workstream classification, honest `summary_progress`, zero `seq N` / raw enum jargon in EN & AR, and auto-hiding `Pending handoffs` without `@@`.
- **13-Role `policies.py` Flexible Scoped Writes, Toolset Inheritance & Coordinator Playbook of Playbooks (`policies.py`, `skills/*/SKILL.md`, `loop_driver.py`, `tools.py`, `schemas.py`, `bus.py`).** Unified 13 canonical roles (`coordinator`, `lead`, `briefer`, `architect`, `strategist`, `librarian`, `researcher`, `coder`, `designer`, `documenter`, `auditor`, `verifier`, `refinery`) + aliases (`inspector`, `forensics`, `curator`, `leaf`, etc.), empowering scoped writes across `allowed_paths`, conditional `read_only=True` locks, and explicit `workstream` / `owner` parameters while preserving parent marketplace toolsets (`vision`, `obsidian`, `web`, `browser`, MCP servers) and strict `$0` Opt-In Isolation + Primary Iron Wall.
- **Deep Lifecycle, Escalation, SQLite WAL & Hook Hardening (`__init__.py`, `bus.py`, `loop_driver.py`, `tools.py`).** Unpooled hook SQLite hygiene + `_TX_DEPTH` `(id(conn), thread_id)` locking, true `$0` non-swarm isolation across telemetry/activity/`tool_call` hooks (`_NON_SWARM_SEEN`), `register(ctx)` reload safety, `pre_tool_call` malformed `tool_call` envelope repair + unwrapped `post_tool_call` evidence/streak tracking, Two-Phase bottom-up `scope_close` (`scope_mark_closing` + `scope_reopen_from_closing` rollback + closing-scope `_on_subagent_stop` guard), retired-assignee `step_clear_assignee` respawn + `spawn_step` Path-A rollback, dead-PID `'spawning'` vs `'active'` boot reconcile + `pending_wake` replay retry, `_COOLDOWN_TIMERS` tracking without double-counting bounces, atomic non-human `need_decision` auto-resolution across `hive_post` (coordinator/lead/addressee)/`step_submit`/`roster_retire`/`hive_escalate(up)`/`verdict_record`, mandatory judge `verdict`, `usage_pricing` real `cost_usd`, and 6 safe turn/interrupt/reset lifecycle hooks (`18` hooks total, zero `on_stream_*`).

## [7.2.2] - 2026-12-07 — Clean Zero-Token Coordinator Park, Step-Ownership Safety & Escalation Delivery

- **BUG-G1 — Clean `@coordinator`/`@lead` turn-end parking != crash (`__init__.py`).** `_on_subagent_stop` no longer treats a clean (`completed`/`done`/`ok`) non-`max_iterations` departure of `@coordinator`/`@lead` as a crash: leaves its step `'active'`, parks `roster` cleanly in `'waiting'` (`$0` tokens), opens zero phantom `need_decision` escalations, and suppresses false Primary wakes (`Teammate 'coordinator' exited with completed:...`). Adds a 1-shot `_COORD_SETTLE_NUDGED` safety-net wake if all non-coordinator steps are already terminal when `@coordinator` parks, and preserves real `step_id` on genuine crash escalations.
- **BUG-G2 — Leaf `hive_submit` wakeup preserves leaf step ownership (`tools.py`, `loop_driver.py`).** Added `reassign_step: bool = True` to `wake_teammate`; `notify_owner_or_wake` passes `reassign_step=False`, `_wake_coordinator_on_leaf_submit` passes `step_id=0`, and `wake_teammate` refuses to overwrite `steps.child_session` or bind `assigned_step` onto a `coordinator`/`lead` or different owner.
- **BUG-G3 — Scoped `board_seq` vs global `messages.id` notice checks (`__init__.py`).** Removed unscoped `WHERE id=?` lookups from `_stale_notice_block_reason`; structured `[swarm-notice scope=...]` checks strictly inside the target `scope_id`, and legacy `[sender #N]` / `[Escalation ... #N]` notices resolve the caller's session scope first and query `WHERE scope_id=? AND (id=? OR board_seq=?)`.
- **BUG-G4 — Escalation target & `board_seq` resolution (`tools.py`, `loop_driver.py`).** `hive_escalate(action="open")` delivers non-human wakes including `holder="owner"`/`"primary"` (resolved via `route_key` or `root_owner`) with `step_id` and `board_seq`; `notify_owner_or_wake` respects `bool(ctx.inject_message(...))`; and `hive_escalate(action="resolve", message_id=...)` resolves by `(id=? OR board_seq=?)` inside `scope_id` and wakes `sender_session`.
- **BUG-G5 — Gate consistency, wake auto-resolve & end-of-run settlement (`tools.py`, `loop_driver.py`).** `hive_submit(status="done")` fails top-level (`ok=False`) when `gate.evidence_ok` is `False` for mutating workers (and recognizes existing valid `evidence` artifact rows); `wake_member(action="wake"|"steer"|"continue")` auto-resolves open escalations on the target session; and `on_step_completed` wakes a parked `@coordinator` once all non-coordinator steps settle.

## [7.2.1] - 2026-12-07 — Marketplace 3-Layer Opt-In Isolation & Zero `delegate_task` Hijack

- **Layer 1 — Zero unsolicited prompt pollution & zero `delegate_task` hijack (`__init__.py`, `loop_driver.py`).** Removed `_bus.scope_open(...)` auto-open from `_on_subagent_start` completely so plain `delegate_task` subagents leave 0 rows in `swarm_bus.db` and stay 100% invisible to `hermes-swarm`. Made `_system_prompt_section` return `""` for all subagents and non-swarm sessions (including legacy phantom `local-*` scopes without explicit `sw-*` / `opt_in` / steps), updated `_ROOT_PROMPT_PREFIX` & `_SWARM_LAUNCH_TEXT` to v7.2 Zero-Token Turn-End, and tagged `[Scope Ready]` notices with `[swarm-notice scope=... kind=scope_ready]` so closed-scope `[Scope Ready]` replays are blocked at 0 API calls in `_on_pre_llm_call`.
- **Layer 2 — Strict `OPT-IN ONLY` doctrine across schemas, manifest & skills (`schemas.py`, `plugin.yaml`, `skills/*/SKILL.md`).** Updated `plugin.yaml`, both `SKILL.md` frontmatters, `HIVE_SCOPE`, `HIVE_SPAWN`, and all `hive_*` schemas to state `OPT-IN ONLY` (activate strictly on `/swarm` or explicit swarm launch request; never unprompted for normal questions, research, or `delegate_task`), updated `HIVE_POST` `body` limit doc to `<=6000 chars`, and removed proactive multi-file/cold-start nudges from `swarm-cooperation/SKILL.md`.
- **Layer 3 — Hard deterministic opt-in gate (`__init__.py:is_swarm_opt_in_allowed`, `tools.py:hive_scope`, `_on_pre_tool_call`).** Tracks live non-subagent sessions (`_LIVE_LLM_SESSIONS`) and explicit opt-ins (`_SWARM_OPT_IN_SESSIONS` via `/swarm` skill scaffold, leading `/swarm`, non-negated/non-interrogative explicit launch phrases, prior `/swarm` turns in `conversation_history`, or persisted `open` `sw-*` scopes across Gateway restarts). Blocks unprompted `hive_scope(action="open")` and `hive_spawn` at both `_on_pre_tool_call` (direct & `tool_call`-wrapped) and `tools.hive_scope`, while restricting the Primary Iron Wall strictly to `open` explicit swarm scopes with live team members.

## [7.2.0] - 2026-12-07 — Per-board seq, zero-token waits, Wave-2 alignment & live activity engine

- **Per-board sequential numbering (`#1..#N` per `root_swarm_id`) & `MsgRef` compat.** Added `messages.board_seq` with `store_schema.migrate` backfill (`SCHEMA_VERSION = 8`) and atomic per-root monotonic allocation in `post_msg` (`#1..#N` per root swarm across child scopes), `MsgRef` backwards-compatible `int`/dict formatting (`board_seq`, `global_id`, `seq`), and `board_state.py` `seq` normalization + root-wide `head_seq`.
- **Zero-token wait & stale notice interception.** Intercepts stale `[swarm-notice ...]` wakes (`resolved_by` / `scope_closed`) in `_on_pre_llm_call` with `action="block"` (0 API calls), coalesces/skips closed-scope notifications in `notify_owner_or_wake`, triggers leaf `hive_submit` → `@coordinator` coalesce-wake when no human-visible `@primary` mention exists, and surfaces anti-polling hints on repeated `hive_wake(action="wait")` timeouts.
- **Strict 3-tier escalation routing & `@`-prefix normalization.** Preserves `roster.parent_session` as the caller (`@coordinator`) on `hive_spawn`, routes leaf `hive_escalate(action="open")` without `to=` strictly to `@coordinator` (never leaking to `@primary`), and normalizes explicit `to="@coordinator"` / `to="@name"` mentions cleanly across `hive_escalate` and `hive_post`.
- **Post-done Wave-2 evidence, submit alignment & `step_id=0` isolation.** Binds `hive_submit` evidence checks to the matching active/reopened step, fixes `_cmd_satisfies` shell command normalization (`pytest`/`vitest`/whitespace/`python -m`), preserves `step_id=0` artifacts without contaminating unassigned/new steps, and enables clean Wave-2 reopen/evidence attachment on existing teammates.
- **Find-or-Spawn reuse at cap, read-only verifier `review_paths` & runtime guards.** Reuses existing named teammates via `hive_spawn` even when `roster` is at `8/8` cap while merging `allowed_paths`, distinguishes read-only verifier `review_paths` (`allowed_paths=[]`), blocks `@coordinator` from `delegate_task` and blocking `sleep` loops, guards `transform_terminal_output` on `returncode=None`, and raises `bus.MAX_BODY = 6000`.
- **Live Activity Engine, enriched `board_state`, WebSocket `/ws` & Desktop cockpit upgrades.** Unwraps `tool_call({"calls":[...]})` in `pre_tool_call` into `LIVE_TELEMETRY.tool_calls` + live activity snapshots (`get_live_rev()`), adds `pre_api_request` / `post_llm_call` hooks (12 hooks total), enriches `board_state.state_payload` (`rev`, `slice_revs`, `members[].live_activity`/`telemetry`, `overview.workstreams[].members`/`telemetry`/`active_activity`, suppressing parked `live_activity`, merging across all loaded plugin modules), adds authenticated FastAPI `@router.websocket("/ws")` (6 HTTP/WS routes), switches Desktop `plugin.js` to `ctx.socket('/ws', ...)` with tick-free `queryKey`s, adds `WorkstreamCard` `.hsw-ws-members` + `.hsw-ws-tele`, `LiveActivityPill` + `.hsw-eq-bars`, `.hsw-parked-chip`, `FootMetric` + `.hsw-stat-delta` + `@keyframes hsw-float-up`, `cursorSeq` GPU scrubber (`scaleX`/`translate3d`), `prefers-reduced-motion`, zero `--ui-bg-input`, and zero native `<select>`.

## [7.1.0] — Antigravity-style persistent teammates, board @mention wakeups & 3-tier escalation

Transforms `hermes-swarm` from ephemeral single-shot bots into persistent, wakeable domain teammates (`spawning -> active <-> waiting/error -> retired`) while keeping the 8 + 7 disjoint tool surface untouched (`antigravity-hermes-bridge` unaffected).

- **Persistent teammates & true `state.db` KV-cache resume (`PersistentRunner`).** Specialists default to `ephemeral=False`, park cleanly in `waiting` (\$0 tokens, 0 held threads) on turn completion, and resume their exact `state.db` conversation (`stored_child_session` + `read_conversation(repair_alternation=True)` + `sessions.reopen` + immutable Turn-1 `goal`/`context`/`toolsets`/`model`/`endpoint`) with full history and prompt KV-cache prefix continuity, backed by a dedicated `DaemonThreadPoolExecutor`, bounded concurrency semaphore/queue, and `_stand_in_parent` cold UI recovery.
- **Exact-once ticketed steer & atomic tail-drain.** `hive_post` targeting an `active` teammate delivers via `child.steer(text, ticket=msg_id)`; `_on_subagent_stop` withdraws tickets (`child.withdraw_steer`) so consumed steers advance `last_wake_seq` (0 duplicates) and missed end-of-turn steers are caught atomically by `roster_park(..., release_claims=True)` + `unread_mentions_for` for a single clean follow-up wake (0 drops).
- **Reshaped 8-tool ergonomics & reduced over-automation.** `hive_spawn` acts as Find-or-Spawn by `@name` (reusing existing teammates instead of spawning `*-patcher` clones) with `requires_verdict=False` by default; `hive_post` auto-wakes parked `@name` targets while queuing `@all` unread without wake storms; `hive_wake` supports `wait | wake | steer | cancel | retire`; throwaway per-delta auto-verifiers and disjoint-file refineries are dropped in favor of milestone `@verifier` checks and in-place retries.
- **Strict 3-tier escalation (`Needs you` is human-only).** Worker blockers (`audience="coordinator"`) wake `@coordinator`; coordinator blockers (`audience="primary"`) wake `@primary`; **only** `@primary` explicitly targeting `to="human"` (`audience="human"`) triggers `awaiting.needs_you` (`"Waiting on you"`). Closed scopes suppress human and internal escalation banners, and non-fatal `waiting` steps no longer paint red `BLOCKED`.
- **Cockpit UI, `POST /say` actions & Graph upgrades.** Calm 6-state badges (`Working`, `Waiting`, `Review`, `Waiting on @coordinator/@primary`, `Blocked`, `Retired`), `Wake & Send` + `Retire` controls in `LaneDetail` on the preserved 5-route HTTP API (`POST /say`), and `Graph` fixes (`@primary` authority node in `MentionsCanvas`, retirement-only `ended_ts` for multi-wave replay, multi-mention `to_ids` fan-out).
- **All 14 Red-Team concurrency, security & migration guards.** Atomic `_run_immediate` SQLite transactions (`roster_try_reserve_spawn`, `roster_try_wake`, `roster_park`, `scope_close` child guard & cascade), `MAX_PAIR_BOUNCES=4` ping-pong breaker, tree-wide `@coordinator` wakeup (`roster_find_in_tree`), `post_compaction` `tip_session_id` canonical aliasing across all hooks & telemetry, Turn 2+ `git_tree_sha` `pre_verify` (including `terminal`-only sub-repo edits), `verdict_record` `coder`/`documenter` role ban, boot reconciliation (`reconcile_stale_active_on_boot`), and lossless v7.0 → v7.1 additive columns (`SCHEMA_VERSION = 7`).

### Live-run hardening & native /swarm skill

- **Native `/swarm` skill & Desktop composer integration.** Shipped `packages/plugin/skills/swarm/SKILL.md` (installed to `skills/swarm`) and renamed the utility command to `/swarm-status`, keeping `/swarm <vision>` as a visible user chat bubble with a `/swarm` skill pill across Desktop, CLI, and Gateway, paired with `composer.middleware` (routing `/swarm status|stop|<scope_id>` to `/swarm-status`) and a `Swarm` quick-action pill in `composer.actions`.
- **Live runner & concurrency fixes (`Orbital Drift` audit).** Fixed `_build_child_kwargs` to invoke `_build_child_preserving_parent_tools` via pure keyword arguments (`max_iterations >= 250`) in both initial spawn and resume; added `owner_pid` liveness checks + `active_sessions` protection in `reconcile_stale_active_on_boot` and `roster_touch` heartbeats so background `discover_plugins()` never resets live agents; added `parse_mentions=False` in `step_submit` + anti-self-wake guards; pinned `_ACTIVE_TURN_EPOCH` on turn start to stop mid-turn `wake_count` bumps from causing double submits; fixed relative `allowed_paths` matching against project roots when `cwd` differs; and added `roster_rollback_wake` + runner error escalation.
- **Primary Iron Wall & leaf isolation.** Root Primary is blocked from direct edits, `browser_exec`, QA/mutating shells, and spawning leaf workers behind an active `@coordinator`; leaf workers are blocked from calling `delegate_task`.
- **UI/API `All scopes`, Graph & domain classification fixes.** Normalized `scope_id="all"` across `/transcript` and `/say` (plus loading/API error states in `LaneDetail`, `1.0s` SSE ticks, and `12s` fallback polling); counted `'spawning'` in active counts; excluded empty coordinator wrapper hexagons from `graph.clusters`; fixed word-boundary domain workstream classification (`"ui"` no longer matches `"build"`); stripped repeated `Project root:` boilerplate from `members[].objective`; and hid spurious `PRIMARY` chips on flat 1-scope swarms.

### Completed-run coordination & lifecycle polish (Wave D1)

- **Owner-only `hive_scope(action="close")` & closed-scope guards.** Prevents `@coordinator` from closing `@primary`'s root scope (`depth == 0`) while allowing child-scope close (`depth >= 1`) and ancestor `force=True`; adds explicit `"already closed"` guards on `hive_post` and `hive_scope(action="plan")`.
- **Rich, non-blind `hive_wake(action="wait")`.** Returns `change_reason`, `head_seq`, `members`, and up to 8 resolved `new_messages` (eliminating silent polling loops); step/member-targeted waits wake immediately on `roster.state == "error"` or relevant messages.
- **Resolved names & `member_counts`.** Resolves `sender_name` through `roster` / scope owners in `bus.py` (`verdict_record`, escalations, `step_submit`) and `hive_scope(action="status", include_messages=True)`, and exposes `member_counts`.
- **Intentional cancel/retire & cursor parity.** Tracks `mark_intentional_cancel` / `consume_intentional_cancel` so `hive_wake(action="cancel"|"retire")` skips open steps and releases claims without triggering crash auto-retry; advances `roster.last_wake_seq` and `steer_delivered_ts` via `roster_advance_wake_seq` inside `wake_teammate` to suppress phantom tail wakes.
- **Iron Wall & shell parser polish.** Allows read-only `2>/dev/null` / `$null` / `NUL` redirects for Primary and `@verifier`, blocks Primary `sleep` / `Start-Sleep` / `execute_code` once a team exists, forbids verifier `terminal` polling loops, and advises against `%TEMP%` greenfield paths in `/swarm` `SKILL.md`.

## 7.0.0 — fractal scopes, deterministic outer loop, and 8-tool surface

Major architectural simplification and hardening for hierarchical cheap-model swarms.

### Breaking changes

- **`packages/mcp` is removed.** The stdio MCP door (8 board tools, `--session` join) no longer ships, is not
  installed, and is not supported. Preserved at tag `v6.0.0-pre-v7` for anyone who needs it back.
- **`packages/board` (the standalone canvas page) is removed.** The board is the desktop cockpit plus the gateway's
  Board API v3 only; there is no self-contained HTML page any more.
- **The 21-tool surface is gone.** `hive_brief`, `hive_result`, `hive_step`, `hive_plan`, `hive_close`, `hive_status`,
  `hive_read`, `hive_trace`, `hive_diff`, `hive_board`, `hive_members`, `hive_register`, `hive_retire`, `hive_kill`
  and `hive_rename` are retired in favour of the 8 flat `hive_*` tools. A skill or prompt that calls them will fail.
- **`antigravity-hermes-bridge` is unaffected.** It is a separate plugin with its own namespace (`swarm_*`); this
  release touches neither its code nor its data. `scripts/check_tool_namespaces.py` still proves the two are disjoint
  (8 + 7, 0 collisions).

- **7-table store (`SCHEMA_V7`) & lossless migration.** Collapsed 14 tables + `trail` view + triggers into 7 tables (`scopes`, `steps`, `roster`, `messages`, `cursors`, `claims`, `artifacts`) with thread-local WAL connection pooling (`bus.connect`), `BEGIN IMMEDIATE` CAS, and automatic `migrate_v6_to_v7`.
- **Nested fractal scopes (`scope_id`) & `ScopeDigest`.** Isolated sub-swarms with immutable `vision_anchor`, parent-child `scope_id` trees, `scope_close` gate verification, and deterministic `<=600`-char `ScopeDigest` artifacts rolled upward.
- **8 flat `hive_*` tools across 3 toolsets.** `swarm-leaf` (`hive_submit`, `hive_escalate`, `hive_inbox`; ~559 tok), `swarm-collab` (`hive_post`, `hive_claim`), `swarm-manage` (`hive_scope`, `hive_spawn`, `hive_wake`); total ~1,564 tok. Removed standalone `packages/mcp` and `packages/board` surfaces.
- **Deterministic Python outer loop (`loop_driver.py`).** Enforces `Tier A/B/C` workflows, `depends_on`, pre-bound normalized prefix claims, async `SubagentLaunchRequest` launching (`delegate_task` fallback), fresh-context auto-verifier, retry-with-delta, **2-Fail Freeze** (`max_attempts=2`), Refinery integration, and optional `kanban_db` durability.
- **KV-cache-safe hooks & non-bypassable gates (`__init__.py`).** Removed `transform_tool_result` unread mutation and `pre_llm_call` wake counters; added `ROLE_PROFILES` write/mutating-shell/glob enforcement, loop-entropy circuit breaker, `transform_terminal_output` + `post_tool_call` `git_tree_sha` evidence + write invalidation, `pre_verify` edit-turn Stop gate, and `post_api_request` live telemetry.
- **Authenticated Board API v3 & 5-tab Desktop Cockpit.** Strict `resolve_room` (no empty-viewer leak or `?viewer=` spoofing), multi-table `head_seq_for_root` SSE, deterministic `overview` + `needs_you`, recursive per-scope `/telemetry`, and 5-tab UI (`Overview`, `Agents`, `Steps`, `Inbox`, `Claims`) with scope breadcrumbs and nested step accordions.
- **Live Hermes runtime & wave hardening.** Unsuppressed child `post_tool_call` via `suppress_post_tool_call_hook(False)` + cross-`task_id` `tool_call_id` correlation + non-pooled hook DB reads; wave advancement moved to post-exit `_on_subagent_stop` bound to the live depth-0 `AIAgent` (`inject_message` fallback); un-submitted/crashed `active` steps marked `failed` prior to loop recovery (covering `coder`, `verifier`, and `refinery`); Tier B/C `requires_verdict=1` default + glob prefix claims + read-only `python -c` support + single-coder refinery skip + `hive_wake(action="wait")`.

## 6.0.0 — steps, evidence, and a ceiling the tree can trust

The release that makes "done" mean something. Nothing is removed; every 5.x
tool keeps its job.

- **One timeline.** Messages, tool calls, claims and artifacts now share a
  single monotonic `trail_seq`, stamped by trigger for messages and events and
  in code for the upserting tables. Without it there was no way to say that a
  tool call happened *after* the message that asked for it — no trajectory, no
  replay, no ordering at all across tables.
- **Artifacts.** A typed output (`result`, `report`, `patch`, `verdict`,
  `evidence`, …) addressed to a step, with `UNIQUE(producer, step, name,
  attempt)`: a retried result **replaces** instead of doubling, which is the
  documented failure of resuming a run mid-tool-call.
- **Steps.** `slots` rows are steps with a state machine
  (`pending → active → waiting → done|failed|skipped`, `failed → pending` on a
  retry), an `outputs` contract, and a `gate` as a closed-set JSON spec —
  `artifact`, `all`, `verdict`. Not an expression language: the moment a gate
  can carry code, the plugin is a scheduler with an evaluator.
- **`hive_brief`.** One call returns the step, its output contract, the gate it
  must pass, the artifacts it consumes, who to report to, and the moves that are
  legal from here. It replaces reading the room, and it is the answer to "what
  counts as done".
- **`hive_result` / `hive_step`.** Post the typed output; move the step.
  `complete` is refused while the gate is open, and the refusal names what is
  missing. Repeating a move is a no-op, not an error.
- **`hive_close` refuses an unfinished wave.** A step that is `active` or
  `waiting` blocks it; a step that declared a gate and has neither an artifact
  nor a tool call behind it blocks it too. A legacy plan slot with no gate does
  not, so old rooms still close. `force=true` closes anyway and the board says
  so.
- **Three shapes, as plan presets.** `hive_plan(template='chain'|'fanout'|
  'review-loop', lanes=[…])` lays out steps that already carry their output and
  gate: a pipeline, a fan-out with a join gate, and a producer judged by a lane
  that did not do the work. No fourth shape until a real task asks for one.
- **`hive_escalate`.** The ladder as data: one holder at a time, one rank up per
  hop (lane → coordinator → primary → owner), `tried` carried along, the answer
  delivered back to the asker as a directive, and the asking step `waiting`
  until it lands.
- **The tree has a ceiling.** Hermes caps children *per parent*, so depth 3
  allows 1 + 6 + 36. `swarm_max_members` (default 8, clamped 2–24, per-room
  override) counts every live member regardless of depth, and `delegate_task` is
  refused past it with the way forward named.
- **Evidence means a command.** A gate of `{"kind":"evidence","match":"pytest"}` passes
  only when an event the *tool call* wrote matches that command and exited clean.
  "Tests pass" with no run behind it no longer completes a step, and a failing run
  does not count. `hive_close` now refuses a done step whose declared gate does not
  pass, naming the gate and what it wanted.
- **Metrics, read-only and honest.** `metrics` rides in `/state`: steps done/total,
  `unverified_completion_rate`, `redundant_work_rate`, `verdict_fail_rate`, and
  `messages_per_done_step`, each with its denominator, plus a note that none of it
  proves the work was right.
- **The transcript is readable.** A lane's conversation is one row per item: tool
  calls and long/JSON bodies collapse to a single line with a chevron and expand
  on click, instead of pasting a 4 000-character blob into the pane.
- **The panel shows the wave.** A **Steps** tab renders each step with its role,
  state and gate; the band gains a `⏳ N` pill when something is waiting on you.
  `/state` carries `waves`, `steps`, `escalations` and an `awaiting` count
  (`steps`, `escalations`, `mine`, `total`) — additive keys, same payload
  version, so an older client is unaffected.
- **`POST /resolve`.** The human's end of the ladder: owner-only, rate-limited,
  audited, and it wakes the lane that asked.
- **Tools by rank.** `swarm-bus` (14 tools: post, inbox, read, trace, diff,
  board, claim, release, status, members, brief, result, step, escalate) for
  every member; `swarm-manage` (7: register, retire, wake, close, plan, kill,
  rename) for the coordinator and the primary. A leaf stops paying for schemas it
  may never call.

## 4.9.0 — scale and cost

- **Tool events are batched.** `record_event` buffers in process and writes at 20
  rows or 2 s; every read of the ring flushes first, so the window is never
  stale. Measured: one child tool call cost **9.99 ms** before,
  **1.74 ms** after. A retired lane's ring is dropped with it.
- **`synchronous=NORMAL` + an 8 MB journal cap.** WAL stays; an application
  crash (a killed turn) is still safe. The write rate is one small commit per
  tool call, so FULL bought latency, not safety.
- **Retention.** A room past `SWARM_ROOM_TTL_DAYS` (default 30, `0` disables)
  is archived to `plugin-data/swarm-bus/archive/<room>.jsonl` and then trimmed;
  the room row survives. Notes keep the newest 50 per room. The pass runs on
  write paths (spawn, close, retire) at most once an hour, and `VACUUM` runs
  only when more than a fifth of the file is free pages.
- **`budget` tells the truth about the ceiling.** `children_max`, `workers_max`
  and `spawn_depth` come from `delegation.*` in config (`limits_source:
  config`), with 6/2 as the published fallback.
- **Per-rank toolsets are not shipped.** The registry keys a tool by name in one
  scope, so the same handler cannot sit under both `swarm-bus` and a narrower
  `swarm-leaf`; the second registration replaces the first, and a child's
  toolset must be a subset of the parent's tools. Measured: the union is 15,833
  bytes (~4.0k tokens), the eight a leaf uses are 7,312 (~1.8k) — 46%.
  `delegate_context` now names `toolsets=["swarm-bus"]` explicitly.

## 5.0.0 — a human can act on the board

- **`POST /api/plugins/hermes-swarm/say`** `{viewer, to, kind, body}` posts into
  the room as its primary. Allowed only when `viewer` is the room's parent,
  bounded to 30 messages a minute, one audit line in
  `plugin-data/swarm-bus/audit.log`. `POST /release|/retire|/close` are the same
  door for the panel's other actions; `/close` keeps the verdict gate.
- **The panel can message a lane.** `plugin.js` grew a real send box in the lane
  view (Enter sends, errors are shown), on top of the existing "ask this lane"
  composer insert.
- **The board is served by the gateway, not by a second server.** `/state` is
  read from the store inside the gateway process (`board_state.py`,
  `?mode=ro`), `/canvas.html` serves the same board from the same origin, and
  `/events` streams a counts frame whenever the room's head seq moves. One
  `EventSource` per window invalidates the pane's queries; polling stays as the
  fallback. There is no loopback listener of the plugin's own, no per-start
  token, no port file, no lockfile, no idle timer and no stop route — every one
  of those was a second thing to configure, secure and reap for a document the
  gateway already knows how to serve.
- **`hive_close` leaves a handoff digest.** One line per lane — state, the
  `task_done` seq and subject, the verdict and its verifier, claims still held —
  written as note `handoff` and returned as `digest`/`handoff_key`.
- **`hive_register(n=…, fork_from=<lane>)`.** Fan out n sibling slots in one
  call (one `delegate_context` per lane), optionally copying another lane's
  goal, brief and channels. Refused when the room cannot hold n. A report that
  was fanned out to several addressees counts as one report at the verdict gate.
- **MCP joins are session-bound, with nothing to grant.** `packages/mcp` no longer
  has an allowlist file, a `--grant-room` step or a room token: a room is joined
  by the session identity the host already provides (`--session` or
  `HERMES_SESSION_ID`), and the rule is the plugin's own — the session must be
  the room's primary or one of its members. A room that does not exist is
  refused and never created; `--list-rooms` prints ids and open/closed only. A
  stdio server runs as the same OS user who can read the store, so a token there
  would be ceremony plus setup, not a boundary.
- **`claims_enforce: off|warn|refuse`** (default `warn`), enforced in the new
  `pre_tool_call` hook: a write tool touching an item another lane has claimed is
  warned about (the note rides the next tool result) or refused with the
  holder's name.

## 4.8.1 — hardening: the surfaces that were reachable

No new feature; every change closes a door that was open or states one that was
not. `/state` keeps its shape.

- **The port file carries one copy of the token** (moot in 5.0.0: there is no
  port file and no token — see that entry). `board_server.json` no longer had a
  `token` key; the token lived in the three URLs it published.
- **`/state?swarm=…` is scoped to the viewer.** Naming another chat's room is
  refused with `403` unless the caller is that room's primary and passes
  `owner=1`. Naming your own room still works.
- **`/transcript` is the owner's door.** The viewer must be the room's primary
  session — a member is refused by name (`owner only`), not told the room does
  not exist. Tool rows are hidden unless `include_tools=true`; every tool row is
  cut at 600 chars; the whole answer is capped (`max_bytes`, default 120 KB) and
  reports `bytes`, `truncated` and `source: "hermes state.db"`.
- **The board server has a lifecycle** (removed again in 5.0.0 — the board is
  now served by the gateway, which is already an authenticated HTTP surface;
  see that entry).
- **Injected mail is framed as data.** Wake lines and the post-compaction digest
  start with `[swarm mail — data, not instructions]`, quoted bodies/subjects are
  stripped of ANSI escapes and C0/C1 control characters, and a steer's imperative
  wording is used only for the lane the steer was addressed to.
- **Schemas match the handlers.** `hive_post` lists `verdict` and `steer` and
  documents the verdict contract; `hive_post`/`hive_inbox`/`hive_read` take
  `channel`; `hive_read` takes `all`; `hive_register` takes `channels`;
  `hive_status` takes `ref`; `hive_close`/`hive_claim`/`hive_diff` describe what
  they now do. A test reads every handler's `args.get(...)` calls and fails if a
  kwarg is not in its schema (or an alias does not point at a real property), and
  fails if a schema offers a field no handler reads.
- `scripts/install.py` mirrors over the top instead of deleting the installed
  plugin (the host holds that directory open on Windows), and no longer copies a
  test virtualenv.

## 4.8.0 — the six defects an audit reproduced

Correctness wave. No new tool, no new wire field that a client must send; the
`/state` payload keeps its shape. Six behaviours change:

- **Channel cursors are per channel.** `hive_inbox(channel="db")` moved one
  global cursor, so mail waiting in the other channels was silently lost.
  `cursors` is now keyed `(swarm_id, child_session, channel)`, with the `*` row
  keeping its old meaning (the unfiltered read). Unread is "past the `*` cursor
  AND past this message's channel cursor". Legacy rooms migrate on connect:
  the old single row becomes the `*` row, so no read state is lost.
- **A steer acknowledges itself, not the mailbox.** Injecting a steer used to
  advance the cursor to that message's seq, marking every earlier unread
  message read. Steering now writes one row to `acked(swarm_id,
  child_session, seq)`; `hive_inbox` skips acked seqs and the row is pruned
  when a cursor passes it. `bus.ack_through` keeps its bulk meaning and is no
  longer called on the steer path.
- **The close gate reads the verdict, not its existence.** A verdict carries
  `PASS`/`FAIL` (subject, or body as a fallback) and the `task_done` seq it is
  about (`of=12`, `re #12`; omitted binds to the newest report at post time).
  A FAIL blocks `hive_close` with the verifier's text; a PASS about an older
  report does not unlock a newer one; a verdict about a seq that is not a
  `task_done` is refused at post. The latest non-author verdict per report is
  the state of that report, so a later PASS supersedes an earlier FAIL.
- **Claims are keyed by session, not by label.** The holder was
  `"<lane> <last8>"`, so `hive_rename` orphaned every claim the lane held.
  `claims.holder` is now the holder's session id; the lane label is rendered
  from the roster as `holder_label` (`hive_claim`, `hive_claim list`, `/state`).
  Existing rows are re-keyed by their trailing short id on connect.
- **`hive_read` is fenced.** It returned the whole room to everyone, including
  a worker reading the primary's private mail. It now defaults to the caller's
  visibility (broadcasts, mail to it, its own posts) and `all=true` is refused
  below the coordinator. The reply says which scope answered (`scope:
  mailbox|room`).
- **`hive_diff` is confined and hardened.** `workdir` must resolve inside the
  session's cwd or `HERMES_SWARM_DIFF_ROOTS` (`os.pathsep`-separated), and the
  git calls carry `--no-textconv`, `-c diff.external=`, `-c core.hooksPath=`,
  so a repository cannot name a program for the board to run.
- `scripts/check_tool_namespaces.py` finds the bridge under either installed
  name (`hermes-swarm-bridge` or `antigravity-hermes-bridge`), so the gate can
  actually run on a box where the bridge is installed under the repo's name.

Tests: `packages/plugin/tests/test_audit_regressions.py` — one test per defect,
each red on 4.7.0. Three existing tests changed deliberately: the claim-holder
assertion in `test_swarm_v41` (label → session id + `holder_label`) and the two
`hive_diff` tests in `test_swarm_v43` (they now set the allowlist variable).
