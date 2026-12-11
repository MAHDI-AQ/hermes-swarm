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
| Core SDK `defer=never` patch | **RED** | plugin-only invariant depends on an uncommitted core edit | V25.1 | **code complete**: stock-host fallback + frozen-prompt delivery shipped; core patch still installed, removal pending the v25 gate |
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

---

## 9. Cadence after v25

- **Every PR:** domain probes for changed files + full unit suite; no full audit.
- **Every release candidate:** full 101-question audit + scenario E2E + platform matrix.
- **Quarterly:** architecture pass (ARCH-01..08), dependency review, docs regeneration.
- **Every incident:** add the question that would have caught it to the bank; add the regression test;
  never close an incident without both.

The bank grows by incident, not by opinion. A question that has never failed anything is reviewed for
deletion; a question that failed once stays forever.
