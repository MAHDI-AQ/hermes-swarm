# v25 sprint plan — from “it works on my machine” to marketplace-ready

> **Goal:** `hermes-swarm 25.0.0` is installable by a stranger on Windows/macOS/Linux, runs as a
> 100% plugin-only package, passes an independent 101-question audit with zero open P0/P1, and ships
> with the evidence needed for an open-source marketplace listing.

---

## 0. The two flags you asked about

### “Why does the watchdog have a notice on it?”

In `docs/architecture/v24-plugin-map.html` the chip `watchdog · 1,792` is **amber** because the module
exceeds the 1,100-line guide, not because the watchdog is alerting at runtime. It grew from 1,663 L to
1,792 L when partitioned-root sweeping, legacy-root filtering, hourly `retention_pass`, and passive WAL
checkpoints moved into it. That is real **separation-of-concerns debt**: one file owns daemon lifecycle,
stall heuristics, nudges, retention, WAL policy, and partition discovery. V25.2 splits it.

The cockpit also has a persistent “Watchdog clean” status card; that is a status display, not a warning.
If it is visually noisy, V25.5 moves it behind the health popover.

### The red “plugin-only” flag

The only red item is the generic `defer="never"` capability in the installed `hermes-agent`
(`hermes_cli/plugins_context.py` + `tools/deferral.py`, 84 insertions, uncommitted). Everything else is
inside `packages/plugin/`. V25.1 removes the **dependency** on that patch; the patch becomes an optional
upstream acceleration, never a requirement.

---

## 1. Current color ledger (must reach zero amber/red)

| Item | Color | Why it is flagged | V25 workstream | Exit oracle |
|---|---|---|---|---|
| Core SDK `defer=never` patch | **RED** | plugin-only invariant depends on an uncommitted core edit | V25.1 | **code complete**: stock-host fallback + frozen-prompt delivery shipped; the released `v25.0.0` tree does not depend on the patch |
| `watchdog.py` 1,792 L | **AMBER** | six concerns in one module | V25.2 | **done**: 24 L facade + `_watchdog/` (7 modules, max 709 L) |
| `event_hub.py` 1,816 L | **AMBER** | pub/sub + live stream + sidecar + coalescing | V25.2 | **done**: 25 L facade + `_hub/` (4 modules, max 974 L) |
| `policies.py` 1,446 L | **AMBER** | profiles + aliases + config + capability in one file | V25.2 | **done**: 22 L facade + `_policies/` (4 modules, max 631 L) |
| Docs dossiers 01–06 | **AMBER** | v23 line numbers, addenda only | V25.6 | regenerated against the v25 tree; cited lines resolve |
| Live multi-agent behavior | **AMBER** | never exercised on v24 | V25.5 | one software task + one knowledge task on the release candidate |
| Real locked-file upgrade | **AMBER** | only simulated | V25.3 | real Windows handle held during install; exit 3; siblings intact |
| macOS/Linux install | **AMBER** | no real runner yet | V25.3 | CI matrix green on all three OS |

Anything that becomes red during the sprint blocks the release; it is not deferred to 25.1.

**V25.2 receipt:** `364 passed, 3 skipped` on the branch; facades are 22–25 L; max Python module 974 L;
every runtime module ≤1,100 L. Net +848 L is scaffolding plus the V25.4 security hardening, behavior-neutral.

---

## 2. V25.1 — 100% plugin-only core (remove the red flag)

### The constraint

Stock `hermes-agent` has no `defer` parameter on `PluginContext.register_tool`. Its
`is_deferrable_tool_name()` classifies every non-core, non-direct-surface toolset as deferrable, so
**all plugin tools** — including `hive_*` — are hidden behind `tool_search`/`tool_describe`/`tool_call`.
A plugin cannot mark itself direct through configuration: `tools.tool_search.defer` only **adds** names
to the deferred set.

### The plugin-only design

| Surface | v25 behavior | Why it is enough |
|---|---|---|
| **Teammates** | Keep the current plugin-only promotion into `child.tools` / `child.valid_tool_names` plus the frozen snapshot. | Already direct, already zero core edits. |
| **Primary** | If the host supports `defer="never"`, use it (feature-detected). If not, register normally and inject one prompt sentence: *“`hive_*` are deferred on this host; invoke them with one `tool_call` hop; do not call `tool_search` first.”* | `tool_call` is core and direct. The schemas are complete Loose-In, so one hop replaces three. |
| **Entry** | Keep `/swarm <goal>` and `/swarm-goal` as direct slash commands. | The most common Primary action needs no tool at all. |
| **Fallback UX** | When a `tool_call` to `hive_*` fails validation, the error names the exact missing field and tells the model to retry `tool_call`, never `tool_search`. | Removes the failure loop the old session saw. |
| **Core patch** | Delete it from the local `hermes-agent` checkout before the 25.0.0 gate. Keep the feature detection so an upstream release that adds `defer` is used automatically. | The plugin no longer depends on an uncommitted edit. |

### Acceptance

1. Fake `PluginContext` whose `register_tool` has **no** `defer` parameter: all 9 tools register.
2. System prompt contains the one-hop `tool_call` instruction and no `tool_search` instruction.
3. A live host integration test calls each of the 9 tools through `tool_call` with minimal args; zero
   `tool_search`/`tool_describe` calls; typed errors name missing fields.
4. A teammate transcript shows `hive_post`/`hive_submit` directly, not through `tool_call`.
5. `hermes-agent` working tree is clean before the release; `git -C ... status --porcelain` is empty.
6. If upstream merges `defer="never"`, the plugin detects it and Primary calls the tools directly; the
   fallback remains tested.

### Why this is better than monkeypatching core

A runtime monkeypatch is still a core edit in disguise: it breaks on upgrade, violates the marketplace
contract, and cannot be audited as plugin code. The one-hop `tool_call` path is native, stable, and
visible in the transcript.

---

## 3. V25.2 — separation of concerns (clear the amber modules)

Use the same facade pattern proven in v24: a thin top-level module, cohesive submodules, monkeypatch
propagation, and a full-suite gate. No behavior change.

### `watchdog.py` (1,792 L) → `_watchdog/`

| Module | Owns |
|---|---|
| `_watchdog/state.py` | module globals, stop event, sweep lock, stats, config |
| `_watchdog/discovery.py` | partition roots, lineage active roots, legacy-root exclusion |
| `_watchdog/sweep.py` | `run_once`, S1–S5 heuristics, stall decisions |
| `_watchdog/nudges.py` | bounded nudge ladder, human-mute ceiling, escalation text |
| `_watchdog/retention.py` | hourly retention pass, passive WAL checkpoint, idle cleanup |
| `_watchdog/service.py` | `start`/`stop`/`ensure_started`, daemon thread lifecycle |
| `watchdog.py` | ≤150 L facade, all public names preserved |

### `event_hub.py` (1,816 L) → `_hub/`

| Module | Owns |
|---|---|
| `_hub/core.py` | `EVENT_HUB` pub/sub, subscribe/unsubscribe, coalescing |
| `_hub/live_stream.py` | `LiveMemberStreamStore`, active turns, dynamic text caps, settle |
| `_hub/sidecar.py` | `live_state.json` atomic write/read, pid/age/root fencing |
| `_hub/telemetry.py` | live telemetry/activity stores used by the bridge |
| `event_hub.py` | ≤150 L facade |

### `policies.py` (1,446 L) → `_policies/`

| Module | Owns |
|---|---|
| `_policies/profiles.py` | `RoleProfile` definitions, capability flags, judge/oracle flags |
| `_policies/aliases.py` | 104 aliases, normalization, merged legacy aliases |
| `_policies/config.py` | `CONFIG_CHOICES`, `CONFIG_DEFAULTS`, clamps, legacy key normalization |
| `_policies/capability.py` | effective write policy, path globs, toolset policy |
| `policies.py` | ≤150 L facade |

### Acceptance

- Full suite green (`315+` tests; new tests for each facade surface).
- No Python module >1,100 L; `event_hub.py`/`watchdog.py`/`policies.py` become facades.
- `hermes plugins doctor` passes on the installed package.
- Every public/private symbol still resolves; `monkeypatch.setattr` still propagates (test each).
- No change to Board API, schema, or wire payloads.

### Why not one giant “refactor”

Each split is one package, one facade, one test commit. If a split regresses, revert that split only.
The audit treats “module over guide” as P1 structural debt, not as a runtime failure; it is fixed in a
dedicated wave so behavior fixes and structure moves never share a commit.

---

## 4. V25.3 — platform and install matrix

Run the install auditor on real runners, not simulations.

| Scenario | Windows | macOS | Linux |
|---|---|---|---|
| Fresh, normal user | required | required | required |
| Fresh, non-admin / no writable home | required | required | required |
| Upgrade from last release | required | required | required |
| Upgrade with one file locked | **real handle** | required | required |
| Uninstall, read-only files | required | required | required |
| Paths: spaces, Unicode, long, junction/symlink | required | required | required |
| Offline, missing prerequisite | required | required | required |
| Reinstall idempotency | required | required | required |

Exit oracle: `install.py` exit 0/3 as designed; `--verify` 0; no writes outside the chosen home; no
partial tree on exit 3; `doctor` proves import + registration + parity.

---

## 5. V25.4 — security red team

Run SEC-01..08 as adversarial tests, not code review:

- **Approval attacks:** coordinator self-approval, replay, comment/URL/PowerShell/execute_code bypass.
- **Content injection:** malicious post/artifact/review/playbook that asks an agent to exfiltrate or
  run a Tier-3 action; must be treated as data.
- **Path escapes:** `..`, symlink, junction, UNC, `file://`, disallowed extensions, TOCTOU.
- **Cross-room:** two roots, every route/WS/SSE/sidecar/artifact path; zero leakage.
- **XSS:** markdown, SVG, artifact HTML, file names, diff content in the cockpit.
- **Secrets/SSRF:** redaction in logs/errors/board; localhost/metadata URL corpus.

Every finding gets a failing test in `test_v25_security_*.py` before the fix.

---

## 6. V25.5 — scenario E2E (the rows tests cannot fake)

| Scenario | What must be proved |
|---|---|
| **New software project** | `@coordinator` plans, two workers edit disjoint files, QA verifies, merge queue lands a working tree, `pytest` passes. |
| **Existing repo with dirty state** | plugin refuses or isolates safely; no user changes lost; worktree paths correct. |
| **Knowledge work** | research → notes → artifact → review → close; no code writes; artifacts survive. |
| **Crash/restart mid-run** | process killed at 4 points; recovery replays or refuses exactly once. |
| **Scale** | 50 members in one root, 200 total; no SQLite busy, no stream eviction, UI responsive. |
| **Upgrade** | install 24 → 25 with an open scope; state survives; no mixed files. |
| **Disable/uninstall** | live scope disabled cleanly; no orphan threads; reinstall reopens. |

Each scenario is a scripted harness, not a manual demo, so it can run before every release.

---

## 7. V25.6 — marketplace and open-source packaging

Checklist, all evidence-backed:

- README cold start: exact commands, prerequisites, screenshots, 5-minute path.
- LICENSE, privacy/telemetry disclosure, data retention, support matrix, known limitations.
- Version lockstep + changelog + release notes; no “v24” leftovers.
- CI: Windows/macOS/Linux; tests, build, install, verify, doctor, namespace; artifacts retained.
- Secret/PII scan over tracked and installed files; no personal paths.
- Issue/PR templates, CONTRIBUTING, security policy, code of conduct.
- Zero runtime dependencies; dependency/supply-chain policy.
- Regenerate dossiers 01–06 against the v25 tree; every `file:line` resolves.
- A support bundle recipe that does not leak secrets.

---

## 8. V25.7 — release 25.0.0

1. Freeze the SHA; clean tree.
2. Full audit (`audit_score.py`) with zero P0/P1 and complete coverage.
3. Full suite + desktop build + surface + browser + live gateway + namespace + install matrix.
4. Install on a clean user profile; run the two live scenarios.
5. Bump version lockstep; rebuild `plugin.js`; regenerate docs.
6. One release commit or a short verified series; push `master` and the release branch; tag `v25.0.0`.
7. Write the receipt: source, gate, build, installed, live, pushed, `UNVERIFIED` rows.
8. Publish the marketplace listing only after the receipt is green.

**Status at the tag:** `v25.0.0` is an annotated tag at `d13d2d5` on `v25-production-readiness`. Steps
1–2 are done: the gate exits `0` with `records=101 passed=99 unresolved=2 blockers=0
accepted_exceptions=1` (OS-02 accepted P1 exception; `ARCH-08` a non-blocking P2). Step 3 is done for
the suite, desktop build, surface, namespace and the install matrix on all three OSes (CI run
`48961535052`), but browser verification and the live gateway E2E were only run locally / not at all.
Step 4 is partial: one live software scenario in WSL2, no clean-profile install and no knowledge-task
scenario. Steps 5–7 are done (lockstep `25.0.0`, receipt in
[`audit-ledger.md`](audit-ledger.md)). Step 8 has not started: GitHub Releases is empty and no
marketplace listing is published.

---

## 9. V25.8 — capacity, residency and deadlock freedom

### Target

- **The inference engine owns sessions, KV caches and decode slots.** The plugin must not manage model memory,
  KV-cache eviction, or a model runtime. Hermes reads a capacity profile the host reports.
- The host reports `active_sessions`, `decode_slots`, `context_limit`, `tps_class`, `max_parked` and
  `restore_latency_s`; the plugin holds **no built-in capacity numbers** and must work from tens to hundreds
  of sessions on whatever host serves it. An unconfigured host (`active_sessions = 0`) imposes no admission
  ceiling; the plugin claims no limit of its own.
- Profiles are **shapes**, not fixed sizes: a **Depth** shape trades decode parallelism for context, a
  **Breadth** shape trades context for parallel decode. Both sets of numbers come from the host.
- Active sessions above the host's `decode_slots` are legal but degraded by the host-reported factor;
  parked sessions are host-owned and restored by the host.
- **The plugin limits only logical active sessions**; role definitions, tasks, scopes and parked sessions are not capped.
- No worker or helper can starve the coordinator, a lead, or an independent verifier.

### Residency is engine-owned

| Layer | Owner | What the plugin sees |
|---|---|---|
| Inference engine | engine | active sessions, parallel decode slots, KV-cache readiness, parked/retired state, restore latency |
| Hermes harness | host | API capacity profile and session lifecycle |
| Plugin capacity governor | plugin | logical active/queued/parked agents, reservations, queue, preemption requests, wait-for graph |

The plugin does **not** page, evict, or pin KV caches. It reads the capacity profile and marks logical
sessions `active`, `queued`, `parked`, or `retired`. `park`/`unpark` are logical transitions requested
through the host, not memory operations.

### Decode profiles

| Profile shape | Decode slots | Context per agent | TPS class | Best for |
|---|---|---:|---|---|
| **Depth** | `<decode_slots>` | `<context_limit>` | host-reported, interactive | long-context codebases, research, control/verification, interactive work |
| **Breadth** | `<decode_slots>` | `<context_limit>` | host-reported, batch | many small tasks, parallel workers, batch work |
| **Oversubscribed** | `active_sessions > decode_slots` | profile-dependent | degraded | extra sessions parked/queued |

Admission is **context-aware**:

- An agent declares a `context_budget` and a `latency_class` (interactive or batch).
- A `context_budget` above the current profile's `context_limit` is only admitted to a wider profile the host
  advertises; it is never truncated to fit.
- Small, batch-tolerant tasks may run in **Breadth**; interactive control/verification prefers **Depth**.
- The plugin never truncates context to fit a profile. If no suitable profile is active, the spawn queues.
- Profile changes drain or wait for safe points; no mid-flight switch. Hysteresis prevents profile thrash.
- Control, verifier and lead reservations apply in both profiles; workers/helpers can be parked.
- The board exposes `profile`, `decode_slots`, `context_limit`, `tps_class`, and `queued_by_context`.

**Default policy:** choose the profile whose reported `context_limit` covers the work and whose `decode_slots`
match the concurrency. Prefer **Depth** for software engineering, architecture, review, verification and any
long-context work; switch to **Breadth** only when the queue is dominated by short, batch-tolerant tasks and
no long-context task is pending. Treat oversubscription (`active_sessions > decode_slots`) as parked/queued
capacity for offline batch work, never as an interactive profile. Use hysteresis and a drain before switching.

### Slot classes

| Class | Roles | Reservation | Preemptible | Can spawn |
|---|---|---|---|---|
| Control | Primary, coordinator, chief of staff, program office | 2 active-session reservations or 15–20% | No | Yes |
| Verify | Independent verifier/auditor | 1 active-session reservation or 10% | No | No |
| Lead | Active workstream leads | 1 active-session reservation per active lead | No | Workers |
| Worker | Engineers, designers, researchers, writers, testers | Elastic | Park at a safe point | Helpers |
| Helper | Depth-4 research/test/triage/format helpers | Elastic, lowest | Park immediately | No |

Workers may borrow unused control/lead active reservations, but a control/lead request preempts the borrower.
Helpers are never a dependency: if no helper session is available, the worker does the subtask itself.

### Admission and deadlock prevention

- Spawns **queue**, never fail for “too many roles”.
- Control/verify/lead requests jump the queue and preempt helpers first, then workers at safe points.
- A spawn request does not hold a slot while waiting; no hold-and-wait.
- Wait-for graph detection: cycle or control wait beyond threshold → park helper, then idle worker;
  if nothing is safely preemptible, return typed `capacity_deadlock` with a fallback instruction.
- Close always has a verifier slot; if verification capacity is genuinely unavailable, close returns
  `verification_capacity_wait`, never a false `verified:true`.
- `parallel_slots` is read from the host’s real limit (`delegation.max_concurrent_children`) and shown
  on the board. `max_spawn_depth` is depth policy only; depth 4 must work.
- Slot leases expire on crash; cancellation kills the process tree and releases the slot.

### Acceptance

- Fill all `decode_slots` with workers: coordinator, lead and verifier still act.
- Fill all `active_sessions` with helpers: a lead spawn parks a helper.
- All workers waiting on helpers: fallback completes; no deadlock.
- `active_sessions > decode_slots`: the host restores parked sessions; control latency unaffected; restore
  within the advertised `restore_latency_s`.
- Both profile shapes are exercised at the host's reported numbers; a task above the widest `context_limit`
  gets a typed fallback, never truncation.
- Profile switch drains/waits for a safe point; no mid-flight context truncation; hysteresis prevents thrash.
- Oversubscribed host: the plugin marks `latency_class=degraded`, keeps control/verify/lead reserved, and does
  not spawn helpers unless a worker explicitly needs one.
- 100-session simulation: one lead cannot monopolize; no role/tree/member cap.
- 200 role definitions against the host-reported active sessions: spawns queue; roles are not capped.
- Crash/restart: slot leases expire; queue resumes.
- Close during saturation: verifier reservation holds; no false verified close.

### Implementation slices

- [ ] `_bus/capacity.py`: logical slot classes, reservations, queue, leases, park/unpark requests,
  preemption, wait-for graph. It reads an engine capacity profile and routes by `context_budget` /
  `latency_class`; it does not manage KV cache or model memory.
- [ ] `hive_spawn` / lifecycle hooks: acquire/release a logical active session; return `queued` instead of rejecting.
- [ ] `_runner` capacity adapter: read the host/engine profile (`active_sessions`, `decode_slots`,
  `context_limit`, `tps_class`, `max_parked`, `restore_latency_s`, `latency_class`); request profile
  switches/park/unpark through the host; no page hooks.
- [ ] Board: `capacity` object (`profile`, `active`, `decode_slots`, `context_limit`, `tps_class`,
  `parked`, `queued`, `queued_by_context`, `latency_class`, `used_by_class`, `preemptions`, `wait_p95`).
- [ ] Watchdog: expired slot leases, starvation/deadlock alerts, profile-thrash guard.
- [ ] Tests: both profile shapes at the host's reported numbers, oversubscription, context routing,
  100-session simulation, 200 role definitions, helper fallback, crash/restart.
- [ ] Docs: support matrix and operator guide for capacity/residency.

---

## 10. Remaining work ledger (closed before the tag)

Every row below is closed in the tagged tree. The verdict, fix SHA and re-audit artifact per row are
in [`audit-ledger.md`](audit-ledger.md); the gate over the 13 final packages exits `0` at `d13d2d5`.

| Item | Severity | Status |
|---|---|---|
| GIT-02 env/shell escape (`GIT_DIR`, `GIT_WORK_TREE`, `bash -lc`) | P0 | closed in `a73f05a`; **PASS** `final-git5.json` |
| Verifier self-PASS / coordinator step-skip | P0 | closed in `35620dd`; **PASS** `reverify3-core.json` |
| Tier-3 self-approval via `hive_scope(approval_resolve)` | P0 | closed in `35620dd`; **PASS** |
| No five-minute first-run path | P0 | closed in `35620dd`; **PASS** `reverify3-core.json` UX-01..03 |
| SCALE-04 WAL checkpoint throttle | P1 | closed in `35620dd`; **PASS** `reverify2-capacity-residuals.json` |
| COLD-03-R1 re-arm reuses suspended scope | P1 | closed in `35620dd`; **PASS** `reverify2-capacity-residuals.json` |
| Depth-4 helpers / spawn-depth off-by-one | P1 | closed in `35620dd`; **PASS** (one P3 input-source residual) |
| Verifier write ban opt-out / claims not ACLs | P1 | closed in `35620dd`; **PASS** |
| Primary self-suspend / dead coordinator replacement | P1 | closed before the tag; see the reliability rows in `audit-ledger.md` |
| Reliability P1s: stuck closing, cross-process liveness, nudge delivery, watchdog supervisor, cancellation, generation fence | P1 | **PASS** `reverify3-core.json` REL-01..05 (P3 residual R1) |
| API-06 artifact/attachment typed errors, 405, oversized replay seq | P2 | closed in `35620dd`; **PASS** `reverify3-core.json` |
| API WS unknown-scope root fallback | P2 | closed in `6614c3a`; **PASS** `reverify-api.json` |
| CI POSIX hook test (`chmod +x` fixture) | P1 release gate | closed; the suite passes on macOS and Linux in CI run `48961535052` |
| UI / OS / MKT / OPS audits (29 questions) | mixed | answered at `3857258`; **PASS** in `final-ui*` / `final-os7.json` / `final-mkt*.json` / reverify5-ops |
| Marketplace checklist 12 UNVERIFIED | release gate | now 4 UNVERIFIED rows (3, 29, 30, 33); see [`../MARKETPLACE-CHECKLIST.md`](../MARKETPLACE-CHECKLIST.md) |
| Version bump / desktop rebuild / final audit | release gate | done: lockstep `25.0.0`, gate exit `0`, tag `v25.0.0` at `d13d2d5` |

---

## 11. V25.9 — human attention adapters (optional, deferred)

When the Primary needs the human for a **level-4** vision or irreversible decision, it may notify the
owner through a Hermes-connected channel the owner already configured — Telegram, Discord, Slack, email,
SMS, push, or another host adapter. The default stays the in-chat `needs_you` badge; this feature is
opt-in and never required by the core.

Rules:

- **Primary-only, level-4 only.** Workers, leads and coordinators cannot trigger an external notification.
- **Host-mediated.** The plugin calls the Hermes connection/notification API; it does not embed provider
  SDKs or accept arbitrary webhook URLs.
- **Per-swarm settings.** Provider, target/chat id, severity, quiet hours, digest/cooldown, and a secret
  reference. Off by default.
- **Minimal payload.** Goal, scope, question, one next action, and a signed one-time approval link.
  No secrets, no commands, no raw peer content; paths and tokens are redacted.
- **Best-effort delivery.** Retries/backoff, dedupe, rate limit; failure falls back to in-chat
  `needs_you` and writes an audit row.
- **Reply path.** A signed one-time link or provider callback reaches the host approval path, not a
  free-form agent command.
- **No dependency.** Core coordination, escalation and `needs_you` still work with no channel configured.

Acceptance: worker/lead cannot trigger; Primary can; config validation and redaction; cooldown/dedupe;
fallback to in-chat; audit row per attempt; no duplicate approval.

---

## 12. V25.10 — consultation package (post-completion)

After every audit, fix, profile preset, live E2E and marketplace gate is closed, produce a new
consultation package: **1 to 3 reports only, comprehensive, self-contained, and generic** (no personal
paths, host limits, model routes or project notes).

Target: an external architecture consultant can understand every subsystem and trace a task end-to-end
without reading the code first.

### Reports (maximum 3)

1. **Architecture and runtime**
   - planes, module map, facades, dependency direction
   - lifecycle hooks, tool handlers, runner/child turns, loop driver
   - SQLite bus, schema, migrations, claims, messages, artifacts, events
   - board projection, Board API v3, SSE/WS, Desktop cockpit
   - capacity governor, profiles, queueing, park/unpark, deadlock handling
   - security boundaries, untrusted content, path confinement
   - call flows, sequence diagrams, state machines, data model

2. **Governance and operations**
   - roles, capabilities, claims as write ACLs, reporting lines
   - escalation ladder worker → lead → coordinator → Primary → human
   - independent verification, per-step verdicts, close gate, force-close semantics
   - watchdog, leases, orphan/stall recovery, cancellation, submit generation fence
   - install/upgrade/uninstall, OS matrix, marketplace posture, privacy/security
   - failure matrix: fail-closed vs recover, operator actions

3. **Evidence and residual risks**
   - invariants and where each is enforced
   - audit ledger, test matrix, profile E2E results, CI evidence
   - known residuals, accepted tradeoffs, deferred features
   - open questions for the consultant, with exact file references
   - glossary and reading order

Each report must use `file:line` references, diagrams (Mermaid/ASCII), concrete examples and a clear
“what this does / why / failure modes / how to verify” structure. No report may exceed the three-report
limit; an index page is allowed but is not a fourth report.

### Process

- Freeze the release-candidate SHA first.
- Dispatch three read-only report agents with disjoint files:
  `docs/consultation/01-architecture-and-runtime.md`,
  `docs/consultation/02-governance-and-operations.md`,
  `docs/consultation/03-evidence-and-residual-risks.md`.
- Each reads code, audit ledger, reviews, profile ladder and tests; no code edits.
- One independent consistency pass checks links, contradictions, missing subsystems and personal-data
  leakage.
- The package references the frozen SHA and is regenerated only when that SHA changes.

### Acceptance

- A reader can explain the bus, hooks, tools, board, desktop, capacity, profiles, governance, verification,
  close, watchdog, install and marketplace from the reports alone.
- Every subsystem has logic, architecture, failure modes and evidence.
- No personal data, host-specific limits, model routes or project notes.
- 1–3 reports only; no sprawling dossier set.
- The package is written after the final release candidate, not before.

---

## 13. Cadence after v25

- **Every PR:** domain probes for changed files + full unit suite; no full audit.
- **Every release candidate:** full 101-question audit + scenario E2E + platform matrix.
- **Quarterly:** architecture pass (ARCH-01..08), dependency review, docs regeneration.
- **Every incident:** add the question that would have caught it to the bank; add the regression test;
  never close an incident without both.

The bank grows by incident, not by opinion. A question that has never failed anything is reviewed for
deletion; a question that failed once stays forever.

---

## 14. After v25.0.0

`v25.0.0` is the last release in this plan, not the last release. The next horizon is written down so
that this sprint can finish without anyone designing it mid-gate:

- **[`docs/ROADMAP.md`](../ROADMAP.md)** — the durable horizon index: `v25.0.0` (tagged at `d13d2d5`),
  `v25.1`, `v25.2`, `v26.0`, v27 discovery, and SwarmBench. Its one rule — **no v26 code exists before
  the `v25.0.0` tag** — is satisfied: the tag is cut and `v25.1` is next.
- **[`docs/v26/AUTONOMIC-SWARM-PLAN.md`](../v26/AUTONOMIC-SWARM-PLAN.md)** — the full plan for the
  waves after this one: invisible plumbing, cross-session memory and host resilience, elastic
  auto-sizing with reversible landing, and the SwarmBench end-to-end suite. It carries the same hard
  invariants this plan enforces — nine public tools, zero core edits, zero coupling to the bridge
  package, additive schema migrations, no module over 1,100 lines — plus the quantitative targets each
  wave must move.
- **[`docs/v26/README.md`](../v26/README.md)** — short index into the above.
- **[`docs/v27-discovery/README.md`](../v27-discovery/README.md)** — the read-only 120-question
  discovery that begins only after `v26.0` is closed; its reports and scorecard feed the external
  consultant's v27 master plan.

Nothing in those documents changes this sprint's scope or gate. If a v26 idea would simplify a v25 fix,
record it there and fix v25 on its own terms; do not pre-build it behind a flag.

