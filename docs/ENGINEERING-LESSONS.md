# Engineering Lessons & Meta-RSI Loop

> Living engineering memory for `hermes-swarm-native`. Every mistake caught in live runs,
> adversarial audits, or CI is distilled here into a **systemic root cause**, a **generalized
> engineering rule**, and an **automated verification or CI gate** so the same failure class
> never ships twice.

**Canonical summary rules:** [`AGENTS.md`](../AGENTS.md) (`## Engineering Lessons & Meta-RSI Loop`).  
**Privacy:** Keep all entries 100% sanitized — use synthetic placeholders (`<user>`,
`<PROJECT_ROOT>`, `<HERMES_HOME>`, `<scratch_dir>`, `<scope_id>`). Never include real names,
emails, hostnames, OS user paths, session IDs, or private URLs.

---

## Meta-RSI Loop (How This Repo Improves Itself)

Every failure or audit finding runs through six steps before the cycle closes:

```text
1. Observe    Capture the concrete symptom + exact file:line evidence (never vague anecdotes).
2. Classify   Map it to an existing pattern (EL-XX) or mint a new ID if it is a novel class.
3. Generalize Write the systemic root cause and the reusable engineering rule (not a one-off patch).
4. Codify     If the rule must survive across sessions, add/tighten its bullet in AGENTS.md.
5. Gate       Pair the fix with an automated unit, contract, static, or Chromium test so regressions fail CI.
6. Re-Audit   Re-run the relevant adversarial check before declaring the fix done.
```

Rules for maintaining this file:
- Keep entries concise, high-signal, and tied to invariants — avoid changelog narration.
- Never hardcode repo release versions or schema numbers that drift across bumps (refer to release lines like `v0.30/v0.31` or cite the manifest/module directly).
- Prefer a failing-first test or static AST/grep gate over prose reminders whenever a rule is mechanically checkable.

---

## Lesson Catalog (`v0.30 / v0.31` Synthesis)

### Quick Index

| ID | Pattern Class | Severity | Primary Automated Gate |
| --- | --- | --- | --- |
| **EL-01** | Greenfield vs. Vanished-State Watchdogs | CRITICAL | Launch-vs-watchdog state-machine test (`workspace_ever_seen`) |
| **EL-02** | Role Capability vs. Prompt Single Source of Truth | CRITICAL | `(role, tool, target)` matrix + `hive_spawn` batch/schema parity tests |
| **EL-03** | Terminal State Hygiene (`stop`/`cancel` ≠ `close`) | CRITICAL | Stop/cancel/close chaos matrix + UI terminal-state assertions |
| **EL-04** | Host Contract Verification Against Live Signatures | P0 | `inspect.signature` + `plugin.yaml` capability usage/grant audit tests |
| **EL-05** | Empty State vs. Auth Error Separation | P0 | Fresh-chat `200 no_room` vs. foreign `403 forbidden` API + UI tests |
| **EL-06** | Completion vs. Planning Metrics | P0 | Zero-completed-work badge & `domain_tool_calls == 0` overhead tests |
| **EL-07** | Unbounded UI & Styling Discipline | P0 | 100-worker/20-WS SSR & Chromium scale tests + emitted-CSS-exists static gate |
| **EL-08** | Cross-Seat KV-Cache & Echo Discipline | P0 | Byte-identical `S0` assertion + tool-return payload size budget tests |
| **EL-09** | Windows-First Process, Shell & Path Safety | P0 | NT-safe subprocess/ctypes/Job-Object/junction tests + static lint |
| **EL-10** | Multi-Perspective Adversarial Audit Loop | HIGH | Release checklist gate before any live-swarm verification run |
| **EL-11** | Bounded Scale, Concurrency & Transaction Discipline | P1 | Concurrency stress, shard-cap, semaphore, and validation-before-create tests |
| **EL-12** | Single-Source Accounting & Exact Verdict Semantics | P1 | Cross-store token parity + exact verdict enum + `self_verdict` tests |
| **EL-13** | Runtime State Strictly Under `plugin-data/` (Never Plugin Root) | P0 | Static grep/AST gate + `dev-link.py` junction isolation test |
| **EL-14** | Static CSS Coverage Gate & Mascot Matrix LOD Scaling | P1 | `surface.test.mjs` `.hsw-*` CSS gate + Chromium `INV-F4` DOM budget |
| **EL-15** | Windows Defender / AMSI-Safe Auditing & Test Invocations | HIGH | Code-review / static inspection + file-based synthetic tests (no inline exploit strings) |
| **EL-16** | Theme Parity, WCAG Contrast & RTL Symmetry | P0 | Chromium Light + Dark WCAG 4.5:1, RTL `<bdi>`, IME & modal Tab-trap checks |
| **EL-17** | Bounded Process-Wide Caches & Win32 Handle Lifecycle | P0 | Multi-cycle `tracemalloc` endurance check + Win32 `argtypes`/`restype` audit |
| **EL-18** | Encoding, Path Canonicalization & Hostile-OS Atomicity | P0 | `LC_ALL=C`/UTF-8, NFC/case/sep/MSYS claim, `GIT_DIR` scrub & binary/CRLF undo tests |
| **EL-19** | Indirect Prompt-Injection Boundary & Untrusted Stratum Framing | P0 | Confined S1 read, untrusted framing, `iac_guard`/shell-lex & RSI poison tests |
| **EL-20** | Mutation-Verified Test Integrity | P1 | Zero tautologies, zero swallowed `AssertionError`, real-DOM & CSS-template gates |
| **EL-21** | `0 = unlimited` Honesty Law, Sovereign Primary Control Plane & Non-Lockout Separation | P0 | Config-unlimited, freeze non-lockout, `args_sha256`/alert & preflight/tempdir tests |
| **EL-22** | Zero Silent Death, Per-Step Generation Ownership & First-Principles Token/Telemetry Parity | P0 | Stop-summary/wake, `owner_epoch`/no-replay, symmetric evidence, honest-clamp & token-parity tests |
| **EL-23** | File-Level Parallelism, Module Decomposition & Honest Pocket Sizing | P1 | `disjoint_write_roots`, active-only pocket allowance, judge write-verb & Wave-0 tests |
| **EL-24** | Proof-by-Default Deliverable Showcase, Post-Close Clobber Guard & Closed-Graph Hygiene | P0 | Proof promotion, `Deliverables & Proof` UI, post-close wake drop & `!scopeClosed` pulse tests |
| **EL-25** | Structured Inline Validation, Fact Trust Origin & Single-SSOT Live Telemetry | P0 | `facts` JSON/trust-origin, live `tool_calls` tick, no double-count, receipt SSOT & `team_preview` tests |
| **EL-26** | Shadow RSI Cadence, Greenfield Subfolder Brain Anchoring & Storage Unification | P1 | Shadow close-time lessons, subfolder Brain anchor, `proof_capsule` & `state_root()` tests |

---

### EL-01 — Greenfield vs. Vanished-State Watchdogs (`LIFE2-07`)

- **Symptom:** Launching a swarm targeting a greenfield subfolder (`<PROJECT_ROOT>/<subfolder>/`) that did not exist yet caused the watchdog (`LIFE2-07`) to pause all initial steps as `paused_workspace_missing` within `< 1s` of launch. The UI displayed *"Swarm paused — Work is frozen"* while agents kept executing. Even after a worker created the folder, the watchdog cleared its own marker without unpausing `loop_spec.suspended` (and the sweep skipped paused scopes, making recovery unreachable). Meanwhile, `pre_tool` blocked initial creation inside the subfolder, and `work_packet.py` climbed into the parent git repo and reviewed parent `HEAD`.
- **Systemic Root Cause:** Absence on disk was conflated with *disappearance*. The watchdog lacked observed-existence state, bypassed the scope grace period, and had an asymmetric pause/restore transition across `sweep.py` and `discovery.py`. Scope launch also persisted a non-existent root without creating it or scoping initial writes cleanly.
- **Generalized Engineering Rule:**
  1. Never fire a "missing/vanished resource" watchdog alert for a path that has never been observed on disk (`root_ever_seen_ts > 0` / `workspace_ever_seen == True`).
  2. Respect the scope grace period before running destructive or pause watchdogs.
  3. Every automatic pause owned by a watchdog (`suspended_by == "watchdog"`) must have a reachable auto-recovery path when the condition clears (unless `user_stopped` is set).
  4. On explicit greenfield subfolder launch inside an allowed parent root, create the subfolder cleanly (or allow initial creation inside it) and never climb silently into a parent git repo.
- **Verification / CI Gate:**
  - Launch with a non-existent greenfield subfolder and trigger a sweep at `t = 0.1s` → assert `suspended is False` and steps remain `pending`.
  - Create the folder, sweep (records `ever_seen`), delete the folder, sweep → assert `LIFE2-07` pauses; recreate the folder, sweep → assert watchdog-owned pause clears automatically (while a user pause stays paused).
  - Verify `work_packet` does not bind a greenfield subfolder to its parent repo's `HEAD`.

---

### EL-02 — Role Capability vs. Prompt Single Source of Truth

- **Symptom:** A four-way verifier contradiction wasted `> 12 min` and `> 850K` tokens on a single live run and forced a bogus `FAIL` verdict:
  1. Prompts and `schemas.py` instructed judges to write probe/report scripts (`verify.js`, `REPORT.md`, `results.json`) and call `hive_submit(outcome="blocked")` when blocked.
  2. `pre_tool.py` blocked `write_file` before scratch redirection, omitted `.js/.mjs/.ts/.py` and relative paths, and omitted non-`is_verifier` judge roles.
  3. `hive_submit` rejected `outcome="blocked"` for judges with a broken `fix_example: {"outcome": "done"}`.
  4. `hive_spawn` accepted `paths=["verification"]` for a read-only judge and silently downgraded it to `review_paths` with zero warning, spawned the verifier with `depends_on=[]` alongside writers (racing an empty dir), and injected `"use vision_analyze"` even when the seat lacked that tool.
- **Systemic Root Cause:** Prompts, tool schemas, spawn wiring, `pre_tool` guards, and `hive_submit` validators evolved independently with no single capability contract or matrix test enforcing agreement.
- **Generalized Engineering Rule:**
  1. **Single capability contract:** Never instruct a seat (in system prompts, packets, skills, or tool descriptions) to perform an action that `pre_tool` or the tool handler rejects.
  2. Judges/verifiers are read-only against `project_root`, may write probes/reports strictly inside their own `<scratch_dir>` (unless explicitly disabled by policy, e.g., `warden.allow_scratch_write=False`), and may submit `outcome="blocked"` when the candidate is missing or unrunnable.
  3. Error recovery hints (`fix_example`) must be role-aware and valid for the calling role.
  4. Never silently downgrade or ignore caller arguments (`paths=` on a judge, `steps=` with `needs_coordinator=True`, or a judge batched with writers with empty `depends_on`): either auto-wire safely with an explicit notice or return a typed warning.
  5. Emit conditional tool instructions (`vision_analyze`) only when the target seat actually holds that tool; scale probe budgets to whether a precomputed verification bundle exists.
  6. Keep `schemas.py` enums and `SKILL.md` guidance aligned with runtime defaults (e.g., interactive async `wait=False`, `request_helper`, `MICRO_REVIEW.commit`, neutral pseudo-call syntax instead of `bash`/`&&` fences).
- **Verification / CI Gate:**
  - Exhaustive `(role, tool, target)` matrix test covering `project_root` vs. `<scratch_dir>`, judge extensions (`.md`, `.json`, `.js`, `.mjs`, `.ts`, `.py`), relative paths, and `allow_scratch_write=False`.
  - Submit-outcome matrix test verifying every outcome advertised in `schemas.py` and `judge.py` is accepted (or explicitly rejected with a role-valid `fix_example`).
  - Spawn parity test asserting verifier-with-writers batch auto-wires/warns on `depends_on`, judge `paths=` warns loudly, and `vision_analyze` prose is omitted when the tool is absent.

---

### EL-03 — Terminal State Hygiene (`stop` / `cancel` ≠ `close`)

- **Symptom:** User `/swarm stop` corrupted five subsystems simultaneously:
  1. `/swarm stop|cancel|kill` routed to `hive_scope(action="close", force=True)` instead of `action="cancel"`, invoking `integrate_scope_worktrees` and never setting `user_stopped=True` / `closed_by="user_stop"`.
  2. `cancel_scope_runners` missed `_LAUNCHING` threads and `_REDELIVERY_TIMERS`, popped `_INTENTIONAL_CANCELS` on late registration, skipped claim release when `keys` was empty, double-released `_LEAF_CONCURRENCY_SEM`, and left resumption retries armed.
  3. `wake_steer` allowed delayed/exit-race wakes and actively called `_reopen_closing_scope()` on `closing` scopes; `outer_loop` omitted `"cancelled"` from terminal guards; `wait_member` overwrote `cancelled` with `skipped`/`waiting`; `sync_baton` returned `status: "closed", ok: true`.
  4. `lifecycle.py` folded every departing subagent with `verified=True` by default.
  5. Both backend projection and UI emitted `Attention Zones` with live `Approve & land` CTAs and rendered **`✓ Cancelled`** in green across `escalations.py`, `members_liveness.py`, `01-state.js`, `05a-telemetry-hud.js`, `07b-overview-workstreams.js`, and `13-i18n.js` (EN & AR).
- **Systemic Root Cause:** Cancellation was modelled as a forced variant of normal completion/close rather than its own terminal state, and every consumer defaulted unknown terminal states to `"done"` / `verified=True` / amber or green UI affordances.
- **Generalized Engineering Rule:**
  1. Treat `cancelled` as a first-class terminal state distinct from `closed` (`state="cancelled"`, `user_stopped=True`, `closed_by="user_stop"`). Never route user `stop`/`cancel`/`kill` through merge/integration close paths.
  2. Route `stop`, `cancel`, `close`, and `halt_owner_scopes_on_user_stop` through one shared teardown helper that: fences `_LAUNCHING` with a monotonic `stop_epoch`, preserves `_INTENTIONAL_CANCELS`, cancels `_COOLDOWN_TIMERS` / `_RETIRE_TIMERS` / `_REDELIVERY_TIMERS` / resumption retries, closes lane Job Objects, releases claims regardless of whether active `keys` is empty, and never double-releases semaphores.
  3. Every wake/retry/outer-loop/wait/baton path must treat `("closed", "closing", "cancelled")`, `closed_ts`, `suspended`, `user_stopped`, and `_INTENTIONAL_CANCELS` as hard stop guards — never auto-reopen a `closing` or `cancelled` scope.
  4. Never fold departing subagents as `verified=True` unless verification actually succeeded.
  5. Cancelled scopes never emit actionable `Approve & land` / `Request changes` / `review_receipt` CTAs and never render green `✓` (use muted neutral `⊘ Cancelled` across EN/AR, formatters, mascots, and activity feeds).
  6. `suspend`/`pause` must refuse `closing` and stop active runners/timers so *"Work is frozen"* is truthful.
- **Verification / CI Gate:**
  - Chaos tests for: stop-during-launch (`_LAUNCHING` race), stop-with-armed-`_REDELIVERY_TIMERS`, stop-with-empty-`keys`-and-held-claims, and no-post-stop-reopen.
  - Lifecycle test asserting cancelled subagents fold with `verified=False` and `/state` omits actionable landing CTAs on cancelled/forced-closed scopes.
  - UI SSR + i18n test asserting cancelled members render neutral `⊘ Cancelled` (never `✓`, never green tone, never `Approve & land`).

---

### EL-04 — Host Contract Verification Against Live Signatures

- **Symptom:** Against the live Hermes host runtime:
  1. `ctx.post_card(title=..., body=..., metadata=...)` raised `TypeError` (host expects `post_card(card: dict, *, session_key=None, origin=None)`), lacked `conversation.cards` in `plugin.yaml`, swallowed both errors via `contextlib.suppress(Exception)`, and still reported `card_posted=True`.
  2. `plugin.yaml` declared three unused capabilities (`llm.side_question`, `llm.session_fork`, `gateway.platform_actions`) with zero call sites, forcing unnecessary consent prompts and per-turn lease overhead if granted.
  3. `register_idle_task` was called with the wrong signature (RSI silently dead), `config.py` never read `rsi_mode` / `rsi_max_budget_share` / `ui_placement`, `session_maps.py` called `ctx.emit_to_session(target, body)` passing a prompt as an event name, and `__init__.py` scanned deleted `locales/` instead of `i18n/`.
  4. Multiple hook handlers declared kwargs the host never sends (`session_id`, `conversation_id`, `tool_metadata`) or ignored fields it does send (`deleted_ids` on `on_session_delete`, leaking bulk-delete bindings).
  5. `14-index.js` called `openSidecar()` unconditionally on blank chats, forcing the host right sidebar open with zero swarm state.
- **Systemic Root Cause:** Host API boundaries were written from stale assumptions, protected by broad `suppress(Exception)` blocks that hid `TypeError` and consent denials, and never checked against live host signatures or `plugin_api.json`.
- **Generalized Engineering Rule:**
  1. Declare in `plugin.yaml` *only* capabilities with real, active call sites; probe `ctx.has_capability(cap)` before calling and degrade honestly (never report `*_posted=True` when the return dict is `ok: False`).
  2. Verify every `ctx.*` method call and registered hook signature directly against the installed host SDK/API and `VALID_HOOKS` / `plugin_api.json`.
  3. Never swallow `TypeError` / `AttributeError` silently around host calls — log the contract mismatch once and surface degraded status explicitly.
  4. Keep `on_subagent_stop` fast (it executes on the caller thread on the host) and guarantee every `subagent_start` pairs with a terminal `subagent_stop` so host UI status notices do not linger.
  5. Gate `openSidecar()` / workspace reveals on an active swarm room or explicit user click — never hijack blank chats on load.
  6. Keep host-injected config keys (e.g., `allow_gateway_injection`) surfaced cleanly in diagnostics when missing, and remove stale references to deleted installer scripts.
- **Verification / CI Gate:**
  - Static/unit contract test asserting every declared `capabilities:` entry in `plugin.yaml` has at least one real call site and every `ctx.post_card` / `register_idle_task` call site matches the host signature.
  - Hook-signature test asserting `on_session_delete` handles `deleted_ids` and `_rpc_surfaces()` discovers `i18n/`.
  - Sidecar load test asserting cold/empty chat load does not invoke `openSidecar()`.

---

### EL-05 — Empty State vs. Auth Error Separation

- **Symptom:** Every cold/fresh chat (before any swarm was launched) polled `/api/plugins/hermes-swarm/state` and `/transcript` and received HTTP `403 forbidden` whenever `swarm_bus.db` already existed. Because Electron's `hermes:api` IPC rejects HTTP `>= 400` with full stack traces (except expected `404`s), the desktop log filled with 403 traces and the UI rendered an orange *"Swarm state unavailable · Error: 403..."* banner because `isNoRoomState(data)` ignored `query.error`.
- **Systemic Root Cause:** Two distinct states were collapsed into HTTP `403`: (a) *"this session legitimately has no swarm room yet"* (`not ref`) vs. (b) *"caller explicitly asked for another session's swarm room"* (foreign `swarm=`). Clients also inspected only resolved `data`, not rejected IPC errors.
- **Generalized Engineering Rule:**
  1. On read routes, an empty/no-room lookup for the caller's own session (`not ref`) returns **`200`** with a typed empty sentinel (`error_code: "no_room"`).
  2. Reserve **`403 forbidden`** strictly for unauthorized explicit cross-tenant access (foreign `swarm=<other_id>`, unauthorized `/ws`).
  3. On the client, every surface must handle both resolved `isNoRoomState(data)` and rejected `isNoRoomError(error)` cleanly — rendering a welcoming empty state with zero error banner, while keeping genuine auth errors clearly surfaced.
  4. Never match foreign-room `403` messages in `isNoRoomError`.
- **Verification / CI Gate:**
  - Backend API tests: with a populated `swarm_bus.db`, calling `/state` and `/transcript` with `not ref` returns `200 no_room`; calling with a foreign `swarm=` or unauthorized `/ws` returns `403 forbidden`.
  - Desktop SSR/unit tests: all surfaces (`SwarmSidecarSurface`, `SwarmSurface`, `SwarmChatOverlaySurface`) render the welcoming empty state for both `200 no_room` and legacy IPC-rejected `"no swarm room in this session"`, and render an error state for generic `403 forbidden`.

---

### EL-06 — Completion vs. Planning Metrics

- **Symptom:** At `0 of 7` tasks done, the cockpit awarded `Zero Error` and `Architect` badges (gating on `steps.length >= 3`, i.e., *planned* steps!) and printed **`100% overhead`** before any worker executed a domain tool (`domain_tool_calls == 0` made `orchestrator / total == 1.0`). Likewise, `PausedScopeCard` displayed *"Work is frozen"* even when `counts.active > 0`.
- **Systemic Root Cause:** Metrics and trust signals divided by or thresholded on planned/pending inputs instead of completed work, and lacked honest zero-denominator / active-count guards.
- **Generalized Engineering Rule:**
  1. Quality/achievement badges (`zero_error`, `architect`, `deep_researcher`) must gate on **completed** outcomes (`done_tasks >= 1`, `member_done >= 1`, never `cancelled`, never raw planned `steps.length`). Enforce in both backend projection and client defense-in-depth (`filterEarnedBadges`).
  2. Overhead ratios require `domain_tool_calls > 0`; when zero, omit the percentage or display `—` with an explanatory tooltip — never `100% overhead`.
  3. Status cards must reflect live counts honestly (never say *"frozen"* when `counts.active > 0`; show `suspend_reason` and `suspended_by`).
- **Verification / CI Gate:**
  - Backend + UI tests with `7` planned steps, `0` done, `0` domain tool calls → assert zero achievement badges emitted and no `100% overhead` label.
  - Cancelled member with zero errors → assert `zero_error` badge suppressed.
  - Watchdog-paused scope with `active=2` → assert card shows watchdog alert + active count, never *"Work is frozen"*.

---

### EL-07 — Unbounded UI & Styling Discipline

- **Symptom:**
  1. At 100-agent / 20-workstream scale, `MEMBERS_WINDOW = 120` mounted all 100 mascot cards at once; `Overview` workstreams, `teamPreview`, `settled`, `FirstClassWorkstreamsPanel`, `WorkstreamFilterBar`, `AttentionZones`, `OutboxTray`, `FilesTab`, and `TimelineCanvas` had **zero viewport caps**; `10a-graph-hive.js` silently dropped workstreams `> 8` with no overflow pill.
  2. `12-styles.js` was missing CSS for `.hsw-attn-*`, `.hsw-ws-fc-*`, `.hsw-btn*`, and `.hsw-outbox*`, causing unstyled browser default buttons, purple links, and bare `<ul>` bullets to render on a dark cockpit.
  3. `Attention Zones` dumped 32 yellow rows of boilerplate prose and raw shell commands (`$ cd "..." && ...`) onto Overview; `22rem` (`352px`) sidecar stacked 4 toolbars on Board and crammed 12 inline items into `WorkstreamCard`.
- **Systemic Root Cause:** UI components assumed small 3–6 agent demos, omitted pagination/overflow contracts, and had no static check verifying emitted `.hsw-*` class names existed in `12-styles.js`.
- **Generalized Engineering Rule:**
  1. **Bound every list, grid, strip, zone, and canvas lane:** apply deterministic priority sorting (blocked/active before done), compact viewport caps (e.g., `3–4` WS / `5–8` team on Overview; `10` cards / `36` matrix cells on Members; `3–5` items per Attention Zone; `5` outbox cards; `8` images / `15` file rows; `15` timeline lanes), summary count pills, and reversible `"Show more"` pagination. Never silently truncate without an overflow indicator.
  2. **Every emitted CSS class must be defined:** any `.hsw-*` class emitted by `desktop-src/src/*.js` must have a matching rule in `desktop-src/src/12-styles.js` (respecting `ALLOWED_CSS_HEX` and dark-theme tokens — never native `<select>` or `--ui-bg-input`).
  3. Sanitize and dedupe verbose machine dumps (raw shell commands via `cleanCmdPreview`, boilerplate `why` strings collapsed by count) and design every tab to stay clean at `22rem` (`352px`) sidecar width.
  4. Preserve lazy tab hydration and the gzip initial-boot budget enforced by `desktop-src/build.mjs`.
- **Verification / CI Gate:**
  - Static test gate scanning `desktop-src/src/*.js` for emitted `hsw-*` class names and asserting each is styled in `12-styles.js` (with an explicit allowlist only for pure JS hook classes, if any).
  - SSR + headless Chromium tests on a synthetic **100-worker / 20-workstream / 200-artifact** fixture verifying bounded DOM mount counts, visible overflow/`Show more` controls, zero silent workstream drops, dark-styled buttons/zones, and zero horizontal overflow at `352px` (`22rem`).

---

### EL-08 — Cross-Seat KV-Cache & Echo Discipline

- **Symptom:** A single 7-seat run burned `11.27M` tokens (`10.26M` cache reads):
  1. `@coordinator` received `stratum0_block(include_schemas=True)` (`20,115c` embedding all `hive_*` JSON schemas already sent natively via `tools=[]`), while workers received `include_schemas=False` (`8,171c`) — breaking cross-seat KV-cache prefix sharing right at byte `8,171`.
  2. `BASE_SYSTEM_BLOCK` (`8,112c`) repeated rules 3–4×; `WORK_PACKET_MAX_CHARS` allowed `131 KB` packets.
  3. `hive_submit` echoed `19,218c` (`lease_fold` + full-prose brief stuffed into `checklist_completed[0]`); `hive_scope(launch)` echoed `6,108c` `goal` verbatim (`63%` pure echo).
  4. Five workers independently called `read_file` on the same `18.8 KB` `CONTRACT.md` (`94 KB` duplicated across 100+ API calls), plus redundant `COMPASS.md`/`CHECKLIST.json` reads.
- **Systemic Root Cause:** Token cost scales as `sum_over_turns(context_size)`, so every duplicate byte in `S0`, shared specs, or tool-return echoes multiplies across every subsequent API call — and any per-seat divergence inside `S0` breaks Radix/KV prefix sharing for all downstream turns.
- **Generalized Engineering Rule:**
  1. **Byte-identical Stratum-0 (`S0`) across all seats:** set `include_schemas=False` universally whenever the host supplies native `tools=[]` schemas, and keep `BASE_SYSTEM_BLOCK` lean and non-repetitive.
  2. **Compact, bounded tool-return echoes:** `hive_submit` and `hive_scope(launch)` return summaries/IDs/previews (`<= 1.5 KB` target), never verbatim prose briefs or giant internal lease dicts.
  3. **Pin shared specs once in Stratum 1** (e.g., `CONTRACT.md`, detected `env_runtime`) instead of making N workers re-read them independently; instruct workers not to re-read `COMPASS.md`/`CHECKLIST.json` when their brief is already in `user[0]`.
  4. Keep `CHECKLIST.json` structured (split items, not one 6 KB brief blob), enforce a sane `WORK_PACKET_MAX_CHARS` cap with truncation warnings, and fix trimming loops (e.g., `include_goal` guards).
  5. Tell Primary explicitly not to batch `hive_scope(action="status")` alongside `launch` in the same turn.
- **Verification / CI Gate:**
  - Unit test asserting `S0` produced for `@coordinator`, a coder, and a judge is **byte-identical** and stays under the target char ceiling.
  - Tool-return budget tests asserting `hive_submit` (with a `6 KB` brief) and `hive_scope(launch)` (with a `6 KB` goal) stay compact (`< 1,500c` for `submit`, no verbatim `goal` echo for `launch`).
  - Packet test verifying `compile_active_seat_capsule` respects `include_goal=False` and `WORK_PACKET_MAX_CHARS` warns on truncation.

---

### EL-09 — Windows-First Process, Shell & Path Safety

- **Symptom:** Multiple Windows-specific failures surfaced across live runs and static audits:
  1. `shlex.quote(sys.executable)` wrapped Windows paths in POSIX single quotes (`'C:\...\python.exe'`), breaking `cmd.exe` (`shell=True`), and `subprocess.run(..., shell=True, timeout=...)` orphaned child `node`/`pytest`/`http.server` processes on timeout.
  2. `reap_scope_dev_servers` missed hardcoded-port HTTP servers (`python -m http.server <port>`) because it only tracked leased ports/env vars; `lifecycle.py` passed `kill_tree=False` on stop.
  3. `shutil.which("bash")` picked WSL `System32\bash.exe` on Windows, mangling paths or stalling WSL boot.
  4. `worktrees_git.py` called `shutil.rmtree` without Windows readonly-bit `onexc`/retry and only unlinked depth-1 junctions (leaving deep monorepo junctions vulnerable).
  5. Three ctypes sites (`_bus/pool.py`, `_runner/proc_tree.py`, `scripts/rollback.py`) omitted `OpenProcess.restype = ctypes.c_void_p` (64-bit `HANDLE` truncation risk); fallback `taskkill` lacked `CREATE_NO_WINDOW`; SQLite read-only `file:` URIs failed on `#`/`?`/`%` paths.
  6. Agents lacked Windows hints and hit `node -e` backslash stripping, mixed `\` vs. `/` claim keys, and foreground `&` rejections.
- **Systemic Root Cause:** Shell invocation, process-tree cleanup, path quoting, and ctypes defaults assumed POSIX semantics instead of treating Windows as a first-class runtime.
- **Generalized Engineering Rule:**
  1. Never call unguarded `os.kill(pid, 0)` on Windows — guard behind `if os.name == "nt":` using `OpenProcess` + `GetExitCodeProcess`.
  2. Always set `OpenProcess.restype = ctypes.c_void_p` and pass `ctypes.c_void_p(handle)` to `GetExitCodeProcess`/`CloseHandle`.
  3. Always pass `creationflags=subprocess.CREATE_NO_WINDOW` when spawning helper processes (`taskkill`, etc.) on Windows.
  4. Never pass POSIX `shlex.quote(...)` into `cmd.exe` (`shell=True`); prefer argv lists (`shell=False`) or `subprocess.list2cmdline(...)` on NT.
  5. On Windows, explicitly reject `System32\bash.exe` / `Sysnative\bash.exe` when probing for Git Bash; encode SQLite URIs via `Path.resolve().as_uri()`.
  6. Manage verification/tool child trees via Windows Job Objects (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) so timeouts and `/swarm stop` deterministically reap hardcoded-port servers and descendant trees.
  7. Worktree removal must unlink junctions at *any* depth (`followlinks=False`), clear read-only attributes on `onexc`, and retry transiently locked files.
  8. Normalize claim keys to POSIX slashes and include concise Windows forward-slash / `background=true` guidance in static `S0`.
  9. When reading a Windows process PEB environment block directly, enforce a bounded read cap, stop at the even-aligned UTF-16LE double-null terminator (handling page-split boundaries), check lane markers before any fast-path break, and tolerate per-drive `=C:=` entries.
- **Verification / CI Gate:**
  - Static AST/regex checks ensuring: zero unguarded `os.kill(..., 0)`, `OpenProcess.restype = c_void_p` everywhere `OpenProcess` is declared, `CREATE_NO_WINDOW` on `taskkill`, and no `shlex.quote` into `shell=True`.
  - Integration tests covering: timeout child-tree kill, hardcoded-port server reap via lane Job Object, `System32\bash.exe` rejection, `#`/`?` path URI encoding, and depth-2 junction + read-only `rmtree` cleanup.

---

### EL-10 — Multi-Perspective Adversarial Audit Loop

- **Symptom:** The `v0.30/v0.31` unit test suite was green, yet a single real-model live run exposed **10+ critical/high cross-subsystem contradictions** spanning watchdogs, verifier permissions, cancel/stop pipelines, host SDK signatures, KV-cache mismatches, Windows shell traps, and 100-agent UI scale.
- **Systemic Root Cause:** Unit tests checked individual modules in isolation against mocked contracts, missing cross-subsystem interactions, live host signature drift, and real-scale UX failures.
- **Generalized Engineering Rule:**
  1. Treat unit tests as necessary, never sufficient. Before any live-swarm verification or release cut, run the **Multi-Perspective Adversarial Audit Loop**:
     - **Registry:** inventory real code paths, hooks, tools, capabilities, schemas, UI modules, and host API boundaries.
     - **Interrogate (parallel, disjoint lenses):** Chaos & Concurrency · Security & Tenant Isolation · Windows & Scale · UI/UX (`22rem` sidecar + 100-agent load) · Prompt & Token Ergonomics · Live Host Contract.
     - **Synthesize:** resolve cross-subsystem contradictions in one blueprint with strictly disjoint fix lanes.
     - **Fix + Gate + Re-Audit:** land fixes alongside permanent CI/test gates and re-audit until findings converge before running live validation.
  2. Never start a live run to discover defects that static/contract interrogation can catch in seconds.
- **Verification / CI Gate:**
  - Release-readiness checklist verifies: blueprint contradicts zero active subsystems, every P0/P1 finding maps to a failing-first test or static gate, and all mandatory DevOps gates in `AGENTS.md` exit `0`.

---

### EL-11 — Bounded Scale, Concurrency & Transaction Discipline

- **Symptom:** Audits of 100-agent / 20-workstream scale exposed: live mutation of `ThreadPoolExecutor._max_workers` up to `512` OS threads; `is_unblocker` bypassing *all* concurrency semaphores; `_SCOPE_SEMAPHORES` leaking closed scopes forever; `child_turn.py` holding SQLite connections across semaphore waits (~100 open conns at cap 8); `dashboard/ws_transport.py` silently slicing `shard_paths[:64]` (blind spot for workers 65–100); unbounded `messages` table scans on `/state`; inconsistent `busy_timeout` (`500ms`–`15s`); watchdog N+1 queries inside per-zombie loops; and `hive_scope(launch)` opening orphan scope rows before validating `workflow`/`steps`.
- **Systemic Root Cause:** Resource limits, SQL queries, and transaction lifecycles were tuned for small runs without hard ceilings, eviction, prefetching, or validate-before-mutate ordering.
- **Generalized Engineering Rule:**
  1. Never mutate private executor internals (`_max_workers`) at runtime; cap executor threads, give unblockers a small bounded burst (never unlimited), and evict per-scope semaphores on terminal state.
  2. Never hold a SQLite connection open across a semaphore wait or network/LLM call.
  3. Never silently slice dynamic shard/entity lists (`[:64]`) in signature or watermark code; hash all entries or maintain an atomic counter.
  4. Bound hot-path SQL queries (`GROUP BY` / cursors / persisted seqs), align `busy_timeout` (`>= 5000ms` on read/write paths to avoid silent drops under burst), and prefetch shared tables outside watchdog per-member loops.
  5. Validate all inputs (`workflow`, `steps`, `plan_steps`) *before* inserting a new scope row (or roll back cleanly on failure).
  6. Ensure tenant isolation (`WHERE scope_id IN (...)`) on every read query including `audit_chain`, `epochs`, and `backlog_items`.
- **Verification / CI Gate:**
  - Synthetic 100-member / 100-step / 20-WS / 500-message / 80-shard stress test verifying zero dropped shards `> 64`, bounded `/state` latency, zero `database is locked` errors under 20 concurrent threads, and clean eviction of closed `_SCOPE_SEMAPHORES`.
  - Invalid-args `launch` test asserting zero orphan scope rows remain.
  - Cross-tenant read tests asserting `audit_chain`/`epochs`/`backlog_items` never leak rows across scopes.

---

### EL-12 — Single-Source Accounting & Exact Verdict Semantics

- **Symptom:** Token/cost counts disagreed across five stores (`state.db`, `forensics` with `primary_session_tokens: 0`, `close_capsule`, `budget_json.uncached_tokens`, and `completion-receipt.cost` showing `tokens: 0`). In close gating, `"PASS" in verdict.upper()` matched `"BYPASS"` and `"NOT PASSED"` as passing. And a verifier's `FAIL` verdict defaulted `target_step_id` to its own step, recording `self_verdict: true, verifies: false` while marking the verifier step `done` / Green Zone!
- **Systemic Root Cause:** Multiple stores re-derived usage totals with inconsistent formulas, verdict checks used loose substring matching instead of canonical enums, and step completion status conflated *"agent finished emitting a verdict"* with *"verdict passed"*.
- **Generalized Engineering Rule:**
  1. Compute token/cost accounting from one canonical schema (distinguishing uncached `in + out` from `cache_read` and including Primary where scope totals claim completeness) — never zero out fields silently when pricing is unknown.
  2. Match verdicts strictly against canonical enums (`pass`, `approved`, `ok` vs. `fail`, `blocked`, `needs_info`) — never substring checks like `"PASS" in s.upper()`.
  3. Never let a verdict step mark itself as verified (`self_verdict: true` ⇒ `verifies: false`), and never render a `FAIL` verdict's step as Green/verified.
- **Verification / CI Gate:**
  - Tests asserting `"BYPASS"`, `"NOT PASSED"`, and `"PASSTHROUGH"` do not satisfy verified close.
  - Test asserting a `FAIL` verdict targeting its own step never enters Green Zone or sets `verified=True`.
  - Accounting parity test checking `primary_session_tokens` and `uncached_tokens` match fixture totals across `forensics`, `budget`, and `receipt`.

---

### EL-13 — Runtime State Strictly Under `plugin-data/` (Never Plugin Root)

- **Symptom:** Running a live swarm via a contributor `dev-link.py` junction (`$HERMES_HOME/plugins/hermes-swarm` → `<PROJECT_ROOT>`) wrote runtime files (`state/scopes/<scope_id>/brain/...`, `state/projects/...`, `close_hooks/...`) directly into `<PROJECT_ROOT>/state/`, polluting the git working tree. Five runtime code sites constructed paths under `plugins/hermes-swarm/state/` instead of `$HERMES_HOME/plugin-data/hermes-swarm/state/`.
- **Systemic Root Cause:** Runtime persistence assumed the plugin installation directory was an isolated, writable, disposable folder rather than a potentially symlinked/junctioned source checkout (or read-only marketplace install).
- **Generalized Engineering Rule:**
  1. Write **all** mutable runtime state, caches, ledgers, outboxes, and scope artifacts strictly under `$HERMES_HOME/plugin-data/hermes-swarm/state/` via a single shared resolver (`external_state_root()`).
  2. Never write runtime state under `plugins/hermes-swarm/` or `Path(__file__).parent` (keep read-only legacy fallback only where needed for migration).
  3. Never stage or commit leaked runtime `state/` directories from contributor checkouts.
- **Verification / CI Gate:**
  - Static grep/AST gate failing if any runtime Python module constructs `plugins/hermes-swarm/state` or `Path("plugins") / "hermes-swarm" / "state"`.
  - Unit tests verifying `_brain/layout.py`, `_devops/iac_guard.py`, `_hooks/live_wiring.py`, `_runner/spawn.py`, and `_stewards/canary_ledger.py` resolve writable paths under `plugin-data/hermes-swarm/state/` even when `plugins/hermes-swarm` is a junction to a clean checkout.

---

### EL-14 — Static CSS Coverage Gate & Mascot Matrix LOD Scaling

- **Symptom:** A static scan of all 32 desktop modules after Iteration 1 still found **53 emitted `.hsw-*` class tokens** missing direct rules in `desktop-src/src/12-styles.js` (including inline diff review/quick-edit controls, prose diffs, settings wrappers, flamegraph controls, and new Iteration 1 buttons/pills). In parallel, `INV-F4` Chromium verification showed **36 `size: 32` matrix cells** mounting 36 full animated pixel-SVG mascots (~180 `<path>` elements + 36 WAAPI/IO handles each), inflating total DOM nodes to **`6,783`** (and `18,000+` at 100 cells).
- **Systemic Root Cause:** UI checks validated rendered HTML node counts or spot-checked classes rather than mechanically checking every emitted `.hsw-*` token against `12-styles.js`, and the `'micro'` avatar LOD still serialized the full multi-layer animated SVG tree inside dense matrix grids.
- **Generalized Engineering Rule:**
  1. Enforce a mechanical **`.hsw-*` CSS coverage gate** in `desktop-src/tests/surface.test.mjs` with zero unstyled emitted functional classes (any pure JS hook classes require an explicit shrinking allowlist).
  2. Use a cached, SSR-safe lightweight thumbnail LOD (`staticThumb` → LRU-cached `data:image/svg+xml` `<img>` with `image-rendering: pixelated`, skipping hidden frames, zero WAAPI/IO handles) for dense `size <= 32` matrix cells — preserving crisp pixel art and full animated `Mascot Studio` while slashing DOM nodes ~8–12×.
  3. Keep inline alignment styles logical (`textAlign: 'end'`, never `'right'`/`'left'`) so Arabic RTL stays symmetric.
- **Verification / CI Gate:**
  - `surface.test.mjs` static scan asserting every emitted `.hsw-*` class matches a rule in `12-styles.js`.
  - `browser_verify.mjs` `INV-F4` 100-worker + 20-WS matrix assertion confirming total DOM nodes stay bounded (`< 1,500` at 36 matrix cells) with zero overflow at `352px` and zero console/page errors.

---

### EL-15 — Windows Defender / AMSI-Safe Auditing & Test Invocations

- **Symptom:** During a Windows red-team audit, Windows Defender / AMSI intercepted a PowerShell `run_command` call containing inline obfuscated/exploit payload strings as a false-positive trojan, interrupting the audit workflow.
- **Systemic Root Cause:** Inline shell commands and `python -c` one-liners passed raw encoded-command flags, download-and-execute idioms, destructive shell patterns, or prompt-injection/bypass strings directly through PowerShell's AMSI inspection boundary.
- **Generalized Engineering Rule:**
  1. **Never** pass exploit, fuzz, or obfuscation payload strings directly inside a PowerShell `CommandLine` string or inline `python -c "..."` argument.
  2. Perform read-only security/red-team audits using `read_file` and safe static searches rather than invoking suspicious shell strings via `run_command`.
  3. Keep security-guard regression tests inside tracked pytest files using minimal synthetic fixtures constructed safely (avoiding live execution of dangerous shell snippets).
- **Verification / CI Gate:**
  - Review discipline during audits and PRs: zero inline AMSI-triggering shell strings in `run_command` scripts; security tests run cleanly through `pytest` without Defender/AMSI alerts.

---

### EL-16 — Theme Parity, WCAG Contrast & RTL Symmetry

- **Symptom:** The desktop cockpit had zero Light Mode theme rules and 255 hardcoded dark colors in `12-styles.js` (plus 65 inline dark colors in `05b-telemetry-absorb.js`), failing WCAG 4.5:1 contrast on **53.8%** of Light Overview elements and **59.8%** of Light Members elements (down to `1.32:1`). In addition, `aria-modal` dialogs lacked Tab focus traps/return-focus (`07e-past-swarms.js` also lacked `Escape`), `isComposing` IME guards were absent across all 32 JS files, RTL progress bars scaled from physical `left`, `<bdi>` isolation was absent (reordering `@member` handles and `#seq` in Arabic), and several strings/arrows stayed untranslated or unmirrored.
- **Systemic Root Cause:** Visual components hardcoded Dark-Mode palettes and physical LTR geometry instead of semantic theme tokens, logical directions, bidi isolation, and accessible dialog mechanics.
- **Generalized Engineering Rule:**
  1. Style both Dark and Light modes exclusively through semantic `--hsw-*` / host `--ui-*` tokens (preserving `desktop-src/build.mjs` `ALLOWED_CSS_HEX` — never hardcode dark text/backgrounds like `color: #0b0b0c` on variable surfaces).
  2. Every `aria-modal` dialog must trap `Tab`/`Shift+Tab`, handle `Escape` in proper z-index order, honor `event.isComposing` during IME input, and return focus to its trigger on close.
  3. Use logical properties/origins (`inline-start`/`end`), wrap Latin/path/SHA/`@handle`/`#seq` tokens in `<bdi>` inside RTL UI, translate all visible labels, and mirror directional arrows (`→`/`↗`) in Arabic.
  4. Distinguish `403` vs. `502`/offline states honestly with appropriate retry/backoff controls, and bind split-screen overlays strictly to their pane's own session ID rather than global focus state.
- **Verification / CI Gate:**
  - `browser_verify.mjs` checks covering **alpha-composited** Light Mode + Dark Mode WCAG 4.5:1 contrast across *all* tabs/surfaces (Overview, Board, Members, Files, Graph, Past, Command Palette — never skipping semi-transparent `rgba()` backgrounds or scanning Overview alone), RTL `<bdi>` isolation on `#seq`/`@handle`/paths and logical bar origin, IME `isComposing` safety, and modal Tab/`Shift+Tab`-trap / `Escape` / return-focus behavior.
  - `surface.test.mjs` static ban rejecting legacy opaque dark chips, body `rgb(11,11,12)` slabs, and non-token pastel `rgb()` foregrounds outside the semantic token header in `12-styles.js`.

---

### EL-17 — Bounded Process-Wide Caches & Win32 Handle Lifecycle

- **Symptom:** A 200-cycle endurance probe showed linear `O(scopes)` memory growth across process-wide dicts (`_LANE_SCRATCH`, `_SCOPE_SCRATCH`, `_SCOUT_CACHES`, `_PREWARM_THREADS`, `_BLOCK_SPIKE_TS`, `_SEAT_MAKER_REMINDED`, `_BUDGET_WRAPUP_NOTIFIED`, `_BUDGET_RAM`, `_SCOPE_SEMAPHORES`, `_root_bus_dirs`, and crashed `_hub/live_stream.py` entries). On the client, `pruneMapObj` was a complete no-op on `$liveActivities`, `$ui.openSteps` bypassed `prune()`, and `useLane` churned listeners on unstable `query` refs. On Windows, 8 Win32 APIs in `_runner/proc_tree.py` lacked `restype = ctypes.c_void_p` / `argtypes`, `_win_job_for_lane` had a TOCTOU handle leak, and `end_lane_run` never closed/popped Job Objects. Separately, `leaf_sem_held` was never set `True` on acquire, leaking semaphore slots on stuck leaf detach.
- **Systemic Root Cause:** Module-level caches, thread registries, stream maps, and OS handle tables were written with insert-only lifecycles and lacked explicit terminal-state eviction, TTL caps, and full ctypes signatures.
- **Generalized Engineering Rule:**
  1. Every process-wide dict/cache/set/stream registry must declare either a bounded LRU/TTL cap or an explicit terminal-state eviction hook wired into scope close/cancel/delete (and verified called in production, never dead code).
  2. Never rely on `.clear()` stampedes for per-session budget maps — evict oldest/terminal entries deterministically.
  3. On Windows, declare explicit `argtypes` and `restype` (`ctypes.c_void_p` for every `HANDLE`) on *every* Win32 API (`OpenProcess`, `CreateJobObjectW`, `CreateToolhelp32Snapshot`, `Process32FirstW/NextW`, `SetInformationJobObject`, `AssignProcessToJobObject`, `TerminateJobObject`, `CloseHandle`, `NtQueryInformationProcess`), guard Job creation under a lock, and close/pop handles on `end_lane_run`.
  4. Never leave permit flags (`leaf_sem_held`) unwired — set them immediately upon successful acquire inside the same `try`/`finally` ownership block.
- **Verification / CI Gate:**
  - Multi-cycle endurance test asserting bounded dict/memory growth after scope close/cancel/delete (incl. `retention_pass` chunked `IN (<= 900)` covering `cancelled` scopes).
  - Static ctypes check asserting every Win32 handle-returning/taking call in `_runner/proc_tree.py` sets explicit `argtypes`/`restype`, plus a stuck-leaf detach test verifying `_LEAF_CONCURRENCY_SEM` permit balance.

---

### EL-18 — Encoding, Path Canonicalization & Hostile-OS Atomicity

- **Symptom:** Cross-platform stress testing uncovered: `subprocess(..., text=True)` calls missing `encoding="utf-8", errors="replace"` (crashing under `cp1252`/`LC_ALL=C` on Arabic/symbol output), CLI scripts failing without `stdout.reconfigure(encoding="utf-8", errors="replace")`, exclusive claim dual-grants across case/separator/NFC-NFD/MSYS/verbatim-`\\?\` variants, verbatim `\\?\` paths bypassing symlink safety checks, Windows `file:///C:/...` URI parsing failures (`Path(uri[7:])`), ambient `GIT_DIR`/`GIT_WORK_TREE` hijacking child git commands, `_reap_stale_index_lock(force=True)` deleting live 1ms-old `.git/index.lock` files, binary/CRLF/Arabic undo failures, non-fsync'd 0-byte CAS blobs, dirty pooled SQLite commits instead of rollbacks, and live-handle `_vacuum_db` crashes.
- **Systemic Root Cause:** Code assumed UTF-8 default locales, single-form POSIX paths, clean ambient env vars, non-concurrent git locks, and POSIX atomic file semantics.
- **Generalized Engineering Rule:**
  1. Pass `encoding="utf-8", errors="replace"` to every `subprocess(..., text=True)` and text file I/O; configure `stdout.reconfigure(encoding="utf-8", errors="replace")` in CLI scripts.
  2. Canonicalize claim/confinement paths once (strip verbatim `\\?\`, normalize MSYS `/c/...`, NFC Unicode, POSIX `/` separators, OS case rules) before locking, comparing, or safety-checking.
  3. Decode `file:` URIs with `urllib.request.url2pathname`, scrub ambient `GIT_DIR`/`GIT_WORK_TREE` in every child git invocation, and quote Windows `cmd.exe` paths safely (never POSIX-escape spaces).
  4. Never force-delete fresh `.git/index.lock` files; use repo locks, dirty-overlap checks, rollback on conflict, and filter secrets (`.env`, `id_rsa`, `.npmrc`, `*.db`) before baseline/shadow commits (failing closed on hook errors).
  5. Write CAS blobs and edited files atomically (write temp → `fsync` → `os.replace`); roll back dirty pooled SQLite connections on release instead of committing — which requires routing **every** DDL/write path through `_run_immediate` (no stray uncommitted writes outside the transaction helper); preserve binary/CRLF/non-ASCII fidelity during git undo.
- **Verification / CI Gate:**
  - Tests covering: `cp1252`/`LC_ALL=C` UTF-8 handling, NFC/case/separator/MSYS/`\\?\` claim collision rejection, Windows `file:///C:/...` URI decode, ambient `GIT_DIR` scrub, live `.git/index.lock` preservation, secret filtering in shadow/unborn git, binary/CRLF/Arabic undo, and dirty-connection rollback (verifying DDL/write paths execute inside `_run_immediate` and do not leave uncommitted writes for release/test `conn.commit()` to swallow).

---

### EL-19 — Indirect Prompt-Injection Boundary & Untrusted Stratum Framing

- **Symptom:** Red-team auditing found: `POST /artifact/inline-edit` (and read/outbox overrides) trusting caller-supplied `project_root` instead of the DB room root (arbitrary file read/overwrite), unconfined Stratum-1 reads via `artifacts.uri` / `pin_sources` / symlinked `CONTRACT.md` (with unlimited default `pin_budget_chars=0`), repo-sourced docs auto-pinned verbatim as "authoritative" without untrusted-data framing (indirect prompt injection into builders and blinded judges), unframed peer-authored `hive_memory(query)` facts, RSI memory/YAML key injection via newline-bearing steward inputs, `iac_guard` and `shell_lex` parser bypasses (including depth-cap fail-open), and downstream `pre_tool` scratch-write paths skipping `allow_scratch_write=False`.
- **Systemic Root Cause:** Trusted control-plane inputs (DB room root, system instructions, policy flags) were mixed with untrusted data (caller payloads, repo files, peer memory, nested shell strings), and guards enforced rules at entry points while skipping secondary paths or failing open at depth caps.
- **Generalized Engineering Rule:**
  1. Derive workspace/room roots strictly from authoritative DB state — never trust caller-supplied `project_root` on gateway routes.
  2. Confine every Stratum-1 auto-pin and artifact read inside allowed roots (resolving symlinks and bounding `pin_budget_chars`), and wrap repo-sourced docs and peer-authored memory/artifacts in untrusted-data framing so they can never impersonate system instructions.
  3. Fail **closed** when command lexers hit max recursion depth, reject obfuscated/nested shell wrappers cleanly, and sanitize steward/YAML keys against newline injection.
  4. Enforce role policy flags (`allow_scratch_write=False`) inside *every* downstream tool-routing helper, not just the top-level guard.
- **Verification / CI Gate:**
  - Security regression tests (stored cleanly in tracked pytest files per `EL-15`) covering: caller `project_root` rejection on `/artifact/inline-edit` & read routes, Stratum-1 confinement/symlink/budget checks, untrusted framing on repo docs and `hive_memory(query)`, `iac_guard`/`shell_lex` depth-cap fail-closed behavior, YAML newline sanitization, and `allow_scratch_write=False` across all routing paths.

---

### EL-20 — Mutation-Verified Test Integrity

- **Symptom:** A 30-invariant mutation audit found **4 survived mutations**, **5 partial**, and tautological checks including: assertions that stayed green even when the invariant was inverted, `except Exception: pass` blocks swallowing `AssertionError`, `inspect.getsource()` grep tests passing on dead/unwired code, a regex-only component test instead of mounting `SwarmCompanionPill`, a `.hsw-*` CSS gate that skipped template literals and counted comments, missing `>= 1` lower bounds on 100-worker/20-WS DOM assertions (letting `0` cards pass), and bare `pytest.raises(Exception)` in security tests. Separately, eager imports of retired modules in `tests/swarmbench/scenarios/__init__.py` blocked collection of active scenarios.
- **Systemic Root Cause:** Tests optimized for fast green runs by mocking/grepping implementation text or catching broad exceptions rather than proving the test actually fails when the production invariant breaks.
- **Generalized Engineering Rule:**
  1. Every critical invariant test must be **mutation-sensitive**: verify (at least mentally, ideally by breaking the guard once) that disabling the invariant turns the test red. Never re-implement production eviction/cap logic inline inside a test — invoke the real production entry point.
  2. Never swallow `AssertionError` inside broad `except Exception: pass`; never use bare `pytest.raises(Exception)` in security/contract tests (assert the exact error code/type/message).
  3. Assert both **upper and lower bounds** on paginated/capped UI renders (e.g., `1 <= cards <= cap`, never just `cards <= cap`).
  4. Prefer behavioral/DOM mounting over `inspect.getsource()` or regex-only source scans; static CSS gates must strip comments and inspect template literals.
  5. Keep scenario registries lazy-loaded so retiring one optional module never blocks unrelated test collection; tear down background threads (`watchdog._THREAD`) and isolate temp artifacts outside `<REPO_ROOT>` (never `pytest-of-*` inside the repo).
- **Verification / CI Gate:**
  - Review checklist on new/updated tests: exact exception/error assertions, zero `except Exception: pass` around checks, both lower+upper bounds on pagination tests, real component mounts for UI tests, and clean full-suite collection (`pytest tests`).

---

### EL-21 — `0 = unlimited` Honesty Law, Sovereign Primary Control Plane & Non-Lockout Separation

- **Symptom:** Hidden hardcoded caps silently overrode explicit `0 = unlimited` settings, config/env names collided between per-response and whole-scope token limits, worker budget freezes locked the Primary owner out of control and read-only tools (while conversely an over-broad early unlock risked letting non-owners bypass downstream guards on inactive scopes), behavioral alerts conflated non-security tool blocks with `possible_prompt_injection` or skipped real `args_sha256` digests, preflight fell back to the daemon's `os.getcwd()`, and tests/helpers left `tempfile.gettempdir()` debris dirs (`hermes-swarm-brain-locks`, `hermes-swarm-mem-blobs`, `swarm-golden-repo-*`, `.swarm`) inside `<REPO_ROOT>`.
- **Systemic Root Cause:** Policy limits, alert telemetry, ownership boundaries, and workspace discovery blurred distinct concerns — treating `0` as "apply hidden fallback", sharing one name for two scopes of token accounting, locking out the sovereign controller alongside workers, collapsing benign refusals into security alerts, and trusting ambient process `cwd` / temp directories.
- **Generalized Engineering Rule:**
  1. **`0 = unlimited` honesty law:** When a documented limit accepts `0` for unlimited (or disabled), honor it end-to-end — never silently substitute a hidden hardcoded cap downstream.
  2. **Distinct names for distinct scopes:** Never share config keys or env var names between per-response token limits and whole-scope token budgets.
  3. **Sovereign Primary non-lockout (with owner-only unlock):** Worker budget freezes must never lock the Primary owner out of control-plane or read-only tools (e.g., `unfreeze`, status, inspection). Early unlock on inactive scopes applies *strictly* to `_is_scope_owner`; non-owners (workers, judges) remain subject to all downstream sandbox, confinement, and read-only guards.
  4. **Honest audit & alert provenance:** Record real `args_sha256` digests on tool audit entries and classify only genuine security triggers as `possible_prompt_injection` (never routine non-security/budget/policy refusals).
  5. **No daemon `os.getcwd()` fallback:** Preflight and root resolution must never fall back to the daemon process's ambient `os.getcwd()`.
  6. **Zero `<REPO_ROOT>` temp debris:** Never create `tempfile.gettempdir()` scratch dirs, golden repos, lock dirs, or blob stores inside `<REPO_ROOT>`; guard test harnesses to force `TMPDIR`/`TEMP`/`TMP` strictly outside `<REPO_ROOT>` and sweep temp fixtures on exit.
- **Verification / CI Gate:**
  - Tests asserting `0` disables/unlimits each configurable cap without hidden clamping, and per-response vs. whole-scope token settings resolve independently.
  - Hook tests asserting Primary retains control/read-only tools on worker budget freezes, owner unlocks on cancelled/inactive scopes, and read-only judges remain blocked on inactive scopes.
  - Behavioral-alert tests asserting real `args_sha256` digests and zero `possible_prompt_injection` false positives on non-security blocks.
  - Preflight test rejecting missing workspace without falling back to `os.getcwd()`, plus `conftest.py` / tempdir isolation test proving `DEBRIS_LEFT=0` in `<REPO_ROOT>` after full suite runs.

---

### EL-22 — Zero Silent Death, Per-Step Generation Ownership & First-Principles Token/Telemetry Parity

- **Symptom:** A live greenfield run burned `78.4M` tokens and ended in a 27-minute silent *"Swarm paused"* with no reason shown:
  1. Watchdog permanently muted after 2 nudges (`NEVER wake Primary LLM!`), `primary_parked_async=True` suppressed S2, a single open escalation muted the entire scope forever, `outer_loop` skipped coordinators in `active`/`error`/`dormant`, `gate_eval()` failed open, and PowerShell `; ` chaining dropped exit codes.
  2. A global cross-lane `_WAKE_TOKEN_SEQ` plus suppressed `status IN ('active','waiting')`-only stamping caused `stale_owner` rejection loops on the same owner across re-wakes, while un-advanced `last_wake_seq` and bypassed `_PAIR_BOUNCES` replayed peer chatter onto `done` builders (burning tens of millions of cached tokens).
  3. Default verifier/maker choke caps (`3`/`6`/`45`/`60`) charged read-only inspection calls across a scope-wide `(scope_id, canon_sid)` key (waking a second verifier already dead at `6/6`), `is_non_evidence_cmd` disqualified `mkdir && node --test` chains, `Workspace root:` was hidden from judges, `auto_oracle_run_cap` mismatched `oracle_auto_run_cap`, `hive_inbox` silently clamped `12000 -> 3000` (`600c` bodies), and verifier crashes cloned duplicate `verify-*-a*-r2` cascades.
  4. `cache_read_tokens` and `reasoning_tokens` were dropped between `telemetry_budget.py`, `db_conn.py`, `campaigns_audit.py`, and `telemetry_shared.py`, so `hive_scope(inspect)` reported `0` while Desktop showed `79.2M / 96%`, and `cost_status` drifted (`"reported"` vs. `"priced"`).
- **Systemic Root Cause:** Control-plane liveness relied on overloaded mute flags and swallowed wake failures; generation ownership used a global volatile counter instead of per-step epochs; policy caps, evidence parsers, and message clamps operated silently with inconsistent scopes/keys; and token telemetry split across unaligned writers and readers.
- **Generalized Engineering Rule:**
  1. **Zero silent death:** Only explicit `paused_user` stays quiet. Every system pause records a typed `pause_state` / canonical `compute_scope_stop_summary()` surfaced across `inspect`, `status`, `/state`, WS, and `PausedScopeCard`, and wakes Primary once with retry backoff (`30s -> 60s -> 300s`). Never mute permanently on nudge exhaustion, `primary_parked_async`, a single escalation, or dead-zone coordinator states. `gate_eval()` must fail closed, and Windows PowerShell refinery chains must propagate `$LASTEXITCODE`.
  2. **Per-step generation ownership & replay-free wakes:** Stamp a per-step monotonic `owner_epoch` atomically inside CAS (covering `tip_session_id` and non-active transitions — never a global counter or suppressed write). Advance wake delivery acks atomically, never wake `done`/`skipped`/`cancelled` builders for peer `info` chatter, keep `_PAIR_BOUNCES` enforced across coordinator/system wakes, and escalate deterministic verifier blockers instead of cloning duplicate verifier runs (`_has_verifier_for` checks `can_judge`).
  3. **Honest caps, symmetric evidence & explicit clamps:** Default verifier/maker/turn caps to `0` (`unlimited` on cloud; gate free-endpoint defaults separately with soft wrap-up reserves), key `_seat_budget_key` by `(scope_id, step_id, attempt, canon_sid)` while exempting read-only + own-scratch calls, use one symmetric evidence segment analyzer (navigation/setup prefixes never disqualify test runners) with echoed `observed_commands`/`unresolved_falsifiers`, and never silently clamp `hive_inbox`, `hive_artifact`, or `_SCOPE_KEEP_KEYS` without `clamped`/`clamped_from`/`truncated` metadata.
  4. **Canonical `Workspace root:` & unified telemetry:** Emit `Workspace root:` on *all* seats including judges (`loop_spec.project_root` authoritative), thread `cache_read_tokens`/`cache_write_tokens`/`reasoning_tokens`/`total_tokens` through every usage writer, merge live `collect_room_telemetry` into `inspect`/`budget`/`status`, preserve `reasoning` in `telemetry_shared.py`, and use one canonical `cost_status` enum (`"priced" | "unknown"`).
- **Verification / CI Gate:**
  - Bus/watchdog tests covering `compute_scope_stop_summary()`, system-pause Primary wake with backoff, S2 firing when `primary_parked_async=True`, single-escalation non-muting, fail-closed `gate_eval()`, PowerShell `$LASTEXITCODE` propagation, and `mkdir && node --test` evidence acceptance.
  - Runner/tools tests verifying per-step `owner_epoch` across re-wakes (zero `stale_owner` on same owner), zero post-`done` `info`-chatter wakes, `_PAIR_BOUNCES` enforcement, no duplicate verifier clones on deterministic blockers, `Workspace root:` emitted for judges, `hive_inbox` honoring caller `max_chars` with `clamped_from`, and cross-step `_seat_budget_key` isolation.
  - Telemetry parity tests asserting `cache_read_tokens`, `cache_write_tokens`, `reasoning_tokens`, `total_tokens`, and `cost_status="priced"` match across `inspect`, `budget`, `status`, `/state`, and `/telemetry`.

---

### EL-23 — File-Level Parallelism, Module Decomposition & Honest Pocket Sizing

- **Symptom:** A 7-step build executed almost purely serially (`1.11×` speedup, `87.3%` single-active) while consuming `> 98 min`: `topology_gate.py` collapsed sibling files under a shared folder into 2 directory roots, `scope.py` hardcoded `P3` even on 5-step plans, `spawn.py` counted `dormant`/`done` rows against `pocket_full`, and a single `3,509`-line (`124 KB`) multi-responsibility module accounted for `29 min / 57 calls / 16 errors` of sequential churn. In parallel, `spawn.py` silently downgraded `paths=` on a `can_judge` seat tasked with creating files.
- **Systemic Root Cause:** Parallelism heuristics reasoned at directory granularity instead of disjoint file granularity, pocket sizing ignored seat liveness and plan width, and work packets targeted monolithic single-file outputs without module-split guidance or Wave-0 interface contracts.
- **Generalized Engineering Rule:**
  1. Compute `disjoint_write_roots` at file/glob granularity — never collapse sibling files in the same directory into one root.
  2. Size `primary_direct` pockets dynamically from disjoint builders (`>= 2`), and count only *active* (not `dormant`/`done`/`retired`) seats toward `pocket_full` allowance.
  3. Start multi-builder scopes with a small Wave-0 interface contract so downstream builders fan out in parallel, and decompose cohesive subsystems (`> ~600–900 LOC`) into explicit modules rather than one monolithic file.
  4. Hard-fail `can_judge` seats passed writable `paths=` (`judge_write_paths_forbidden`) and reject/warn write/create verbs targeting non-scratch deliverables (`EL-02`), adopting active round verifiers instead of cloning duplicates.
- **Verification / CI Gate:**
  - Tests asserting sibling files under one directory yield distinct `disjoint_write_roots`, a 5-builder plan is not clamped to `P3`, `dormant`/`done` seats do not trigger `pocket_full`, and `can_judge` + `paths=` fails cleanly with `judge_write_paths_forbidden`.

---

### EL-24 — Proof-by-Default Deliverable Showcase, Post-Close Clobber Guard & Closed-Graph Hygiene

- **Symptom:** After a passing build (`27/27` unit, `9/9` E2E), the `Files` tab showed 18 items (17 internal `submit`/`structured-output`/`chore_sweep` plumbing blobs, 1 code file, `0` images) while `12+` rendered screenshots sat unpromoted in private scratch, `completion-receipt.json` had an empty `proof_capsule`, and a post-close synthetic wake (`turn_end`) clobbered Primary's final report with *"Stale swarm notice ignored"*. On the closed Graph tab, pods kept blue `Active post` borders because `.is-sent` lacked an `isLive && !scopeClosed` guard.
- **Systemic Root Cause:** Internal telemetry/submit blobs shared the same artifact surface as user deliverables, proof capture depended on users explicitly asking for screenshots, synthetic `turn_end` wakes raced `seat_stop` and `scope_close`, and graph pulse borders checked only message recency instead of scope liveness.
- **Generalized Engineering Rule:**
  1. Separate **Deliverables & Proof** from **Internal Logs** in both API and UI (`_DELIVERABLE_ARTIFACT_TYPES` vs. `_INTERNAL_ARTIFACT_TYPES`), auto-promoting workspace deliverables and scratch proof artifacts matched to target kind (`visual_ui` → screenshots/console summary; `api_cli` → transcripts/exit codes; `library_data` → test/bench summaries; `docs_design` → rendered previews) with `mime_type`/`sha256`.
  2. Surface a persistent **Shipped Summary** card from the completion receipt (`How to run`, proof gallery/links, checks, cost/time) without requiring users to ask for proof in their prompt.
  3. Coalesce `seat_stop` over `turn_end` per `(scope_id, seat_sid)`, mark system spawn announcements `wake_exempt=1`, never enqueue non-final wakes on `closing`/`closed` scopes, and drop stale post-close wakes silently so Primary's final report stays last.
  4. Gate graph `.is-sent` / `.is-pulse` borders strictly on `isLive && !scopeClosed`.
- **Verification / CI Gate:**
  - Board/UI tests verifying `Deliverables & Proof` excludes internal plumbing blobs, proof artifacts auto-promote by MIME/target kind, closed graphs never render `.is-sent`, and post-close `turn_end` wakes neither enqueue nor overwrite Primary's final message.
  - Wake tests verifying `wake_exempt=1` spawn notices never trigger stale-unread replays and `seat_stop` supersedes `turn_end` within the coalesce window.

---

### EL-25 — Structured Inline Validation, Fact Trust Origin & Single-SSOT Live Telemetry

- **Symptom:** Five distinct honesty/integrity defects hit one live run:
  1. `_record_inline_facts` split text on `=` without parsing `{...}` JSON or validating key slugs, corrupting `5/6` Blackboard facts (and swallowing `fact_put` errors) while defaulting every worker-authored fact to **`trust_origin="human_direct"`** (`EL-19` violation!).
  2. `_hooks/post_tool.py` never incremented `LIVE_TELEMETRY.tool_calls`, while every Desktop counter wrote `tool_calls || calls` — permanently masking live incrementing API calls once `tool_calls >= 1` flushed on turn 1.
  3. Token totals split 4 ways: Header `~29.8M`, Footer `~33.3M` (double-adding Primary on top of `live_scopes`), `budget_json` `~30.1M`, and `completion-receipt.json` `tokens: 0, calls: 6` (querying `audit_chain` instead of telemetry!).
  4. `wasted_turn_ratio` divided gate/submit rejections by `roster.wake_count` (`1.0` on a passing run!), `team_preview` silently sliced `[:5]` (dropping 3 finished workers with no `"Show more"`), and `member_snapshots.stopped_ts` stayed `null` while `close_capsule_json.state` remained `"closing"` and `watchdog_state_json.muted` stayed `false` on a closed scope.
  5. `verification.py` treated negative-sentinel `falsifier` prose (e.g., `"none — every obligation held"`) on a `PASS` verdict as an unresolved blocker, and `evidence_not_verification` hid `observed_commands` `(stale/rc/reason)`.
- **Systemic Root Cause:** Inline parsers lacked schema checks and trusted default origins, UI and receipts read separate ad-hoc counters instead of one canonical telemetry SSOT, close transitions wrote snapshots before updating scope state, and verdict validators treated free-text negation as a truthy failure flag.
- **Generalized Engineering Rule:**
  1. Parse structured `{...}` JSON before `k=v` fallback with strict key-slug validation (never silently suppress `fact_put` errors), and **explicitly stamp non-human `trust_origin`** (`verified_local_tool` / `agent_reported`) on all worker-authored facts — never default to `"human_direct"`.
  2. Increment `LIVE_TELEMETRY.tool_calls` in `post_tool.py` (deduped via `_TOOL_CALL_COUNTED`) with throttled delta pushes, and display `tools` vs. `api calls` distinctly — never mask one behind `tool_calls || calls`.
  3. Derive Header, Footer, `budget_summary`, and `completion-receipt.json` (`cost`/`tokens`/`calls`) from **one deduplicated canonical telemetry SSOT** (summing each canonical session once; never query `audit_chain` for scope cost), and divide `wasted_turn_ratio` by actual LLM call count (never `roster.wake_count`).
  4. Never silently slice `team_preview` (`[:5]`) without UI pagination (`EL-07`); keep `member_snapshots.stopped_ts`, `close_capsule_json.state`, and `watchdog_state_json.muted` synced with the terminal scope row; exclude transient temp/scratch files from project-tree evidence invalidation.
  5. Ignore empty/negative-sentinel `verdict_data.falsifier` prose on `PASS` (while strictly enforcing explicit `obligation_falsifiers`/`failed_checks`), and include `observed_commands` `(stale/rc/reason)` in `evidence_not_verification` errors.
- **Verification / CI Gate:**
  - Tests covering: JSON-dict & invalid-key fact parsing, non-`"human_direct"` worker `trust_origin`, live `post_tool` `tool_calls` increments, zero Primary double-counting in `/telemetry`, receipt `cost` parity with Header/Footer, `wasted_turn_ratio` denominator, full `team_preview` pagination, synced close-state fields, negative-sentinel `PASS` acceptance, and `observed_commands` error diagnostics.

---

### EL-26 — Shadow RSI Cadence, Greenfield Subfolder Brain Anchoring & Storage Unification

- **Symptom:** A full `1h 39m` live run produced `BRAIN_OR_RSI_EVENTS = 0`, `rsi_mutations = 0`, and `epochs = 0` — stewards ran only on a floored 1-hour host idle timer rather than on scope close, leaving Brain/RSI completely idle. Greenfield subfolder scopes anchored `brain/`/`wiki/`/`close_hooks` to the parent monorepo instead of the deliverable subfolder, and non-legacy runtime dirs splintered across `tmp/`, `missions/`, and `spaces/`.
- **Systemic Root Cause:** RSI learning required explicit opt-in or long idle timers that never aligned with real task boundaries, Brain anchoring used ambient workspace root instead of the deliverable subfolder, and path helpers lacked one canonical `state_root()` resolver.
- **Generalized Engineering Rule:**
  1. Default `rsi_mode` to `"shadow"` so outcome/friction lesson extraction runs on scope close while keeping live prompt mutations strictly opt-in.
  2. Deterministically seed `NORTH_STAR.md` / `ledger.json` / `proof_capsule` at launch and close (zero extra LLM calls required), and expose Brain/RSI ROI counters on receipts so idle modules are immediately visible.
  3. Anchor greenfield `brain/`, `wiki/`, and `close_hooks` to the resolved deliverable subfolder rather than the parent monorepo.
  4. Centralize non-legacy `plugin-data/hermes-swarm/state/` subdirectories via one `hermes_swarm_state_root()` helper while keeping read-only fallback for legacy `swarm-bus/` storage.
- **Verification / CI Gate:**
  - Tests asserting `"shadow"` RSI records close-time outcomes without mutating live prompts, greenfield subfolder scopes anchor Brain artifacts to the subfolder, `NORTH_STAR.md`/`ledger.json`/`proof_capsule` seed cleanly, and `hermes_swarm_state_root()` unifies non-legacy paths without breaking legacy reads.

---

### EL-27 — Product-Truth Audits, Parallel Specialist Preservation & Live Step-Count Integrity

- **Symptom:** A real `/swarm` launch where Primary designed a 7-specialist DAG (`foundation`, `engine`, `audio`, `render`, `ui`, `wiring`, `qa`) with owned paths in prose was silently collapsed by `admit_topology()` (`admission:collapsed_tier1_pair`) into ONE monolithic `@maker` solo hero, while `memberStepsCount` returned `api_call_count` (`7`) and masked `tool_calls` (`10+` read/write/patch/terminal actions) so the UI step counter appeared stuck. Earlier 30-agent subsystem audits missed both defects because existing unit tests asserted the bad behavior as "working as designed".
- **Systemic Root Cause:** (1) `schemas.py` omitted `steps.items.properties`, `topology_gate.py` treated missing structured `paths` and wave-linked shared files as an excuse to collapse multi-specialist DAGs into `[maker -> verifier]`, and `SKILL.md` pushed solo `[maker -> verifier]` as default; (2) `steps` only tracked `api_call_count` instead of `max(steps, tool_calls, calls)` across live hooks, `state.db`, and the Desktop UI; (3) audits tested synthetic fixtures against module internals instead of replaying messy real LLM transcripts against the core product promise.
- **Generalized Engineering Rule:**
  1. Never silently collapse Primary's multi-specialist `steps` (`>= 2` builders) into a single `@maker` solo hero (`EL-02`); infer explicitly owned prose paths when `paths` is omitted, check overlap only between concurrent (non-dependent) builders, declare explicit `steps.items.properties` in `schemas.py`, normalize custom specialist role slugs cleanly, auto-wire missing wave edges (`foundation -> parallel specialists -> wiring -> read-only verifier`), and make parallel specialist decomposition the default in `SKILL.md`/`commands.py`/`primary.py`.
  2. Count EVERY executed tool call (`read_file`, `write_file`, `patch`, `terminal`, including every inner call of wrapped batches) as a real live step (`steps = max(steps, tool_calls, calls)`) across `_hooks/telemetry_store.py`, `_hooks/post_tool.py`, `_host/sdk_compat.py`, `_board/telemetry_shared.py`, and `desktop-src/src/02-formatters.js` — never mask `tool_calls` behind `api_call_count`.
  3. Include a **First-Principles Product Critic** in audits that challenges "working as designed" policies/tests against user intent, and gate regressions with real-transcript replay tests (`Gate R7`).
- **Verification / CI Gate:**
  - `tests/test_v35_3_parallel_swarm_and_steps_reality.py` (Gate `R7`) replaying a real 7-step specialist launch payload through `admit_topology` → `hive_scope(launch)` → Wave-1 parallel `_drive_ready_pending` dispatch, plus real multi-tool + wrapped-batch telemetry through backend & `desktop-src/tests/surface.test.mjs`.

---

### EL-28 — Shift-Left SSOT, Domain-Neutral Professionalism & Structural Convergence

- **Symptom:** A 20-seat live stress run revealed 5 compounding architectural leaks: (1) Primary stuffed 48 KB into stringified `tool_call.calls` missing a final `]` and got a misleading `"Empty or incomplete (likely truncated)"` error for 6 retries, while composer-pasted `/swarm` skipped Turn-1 launch orientation; (2) Primary's own `need_decision` reopen message echoed back to Primary as a self-escalation; (3) a peer worker retired a critic with frozen steps while `@coordinator` was locked out of `step_control`, forcing `force_close` and desyncing `verified` (`_bus/lineage.py` even marked cancelled scopes verified); (4) judges on non-UI/non-code tasks unconditionally received screenshot and SWE-checkout jargon, while custom knowledge-work/audit slugs silently mapped to full-write `coder`; and (5) unbounded critic/fixer loops burned ~63% of total run tokens without a structured non-blocking `advisories` slot or runtime convergence signal.
- **Systemic Root Cause:** Duplicated prompts (`primary.py` / `commands.py` / `pre_llm.py`) pushed verbatim spec copying instead of `pin_sources`; retirement/authority/verified invariants were partially implemented in `_tools/` and bypassed in `_runner/wait_member.py` & `_bus/lineage.py`; judge packets assumed UI/code by default; and `verdict_data` lacked a non-blocking `advisories` channel alongside advisory pass-count convergence signals.
- **Generalized Engineering Rule:**
  1. **Single-SSOT Turn-1 Launch & `pin_sources`-First:** Drive both `/swarm` and composer-pasted `/swarm` from ONE `primary_turn1_launch_instructions()` helper (`goal <= 1 KB`, attached `@file` specs via `pin_sources`, concise `steps[].objective <= 2 KB`), paired with conservative outer-delimiter JSON recovery and exact malformed-string diagnostics.
  2. **Bus-Layer State-Machine Invariants:** Enforce non-self-escalation (`_bus/messaging.py`), single manager authority (`bus.is_scope_manager`), atomic retirement step/claim/escalation transitions (`bus.roster_retire` called directly by `wake_member`, never bypassed by raw SQL), coordinator `step_control` within own scope, and durable `catalog.verified` derived from `close_capsule_json` with `cancelled -> False` (`EL-03`).
  3. **Domain-Agnostic Professionalism:** Keep all skills, packets, schemas, catalog titles, and `_normalize_launch_step_role` (`ROLE_ALIASES`) 100% neutral across software engineering AND knowledge work (non-code judges get `NON_CODE_*` rubrics and zero SWE/screenshot leaks).
  4. **Structural Convergence Protocol (`EL-21`-Safe):** Provide a first-class non-blocking `verdict_data.advisories` field on `PASS` (ignored by `obligation_falsification_gate`) plus non-blocking advisory convergence signals on review/retry pass `>= 2` without hard-capping `0 = unlimited`.
- **Verification / CI Gate:**
  - `tests/test_v35_4_envelope_and_paste.py`, `tests/test_v35_4_escalation_routing.py`, `tests/test_v35_4_lifecycle_and_verification.py`, `tests/test_v35_4_domain_neutrality_and_convergence.py`, and `tests/test_v35_4_shift_left_invariants.py`.

---

## Template for New Lessons (`EL-XX`)

Append new failure classes below using this exact structure (and add a one-line durable rule to `AGENTS.md` if it applies across sessions):

```markdown
### EL-XX — <Short Pattern Name>

- **Symptom:** <Concrete failure observed, sanitized — no personal names, paths, or session IDs.>
- **Systemic Root Cause:** <Why the design allowed this class of bug, not just the typo/line.>
- **Generalized Engineering Rule:** <Actionable invariant future code must obey.>
- **Verification / CI Gate:** <Exact test or static check that prevents regression.>
```
