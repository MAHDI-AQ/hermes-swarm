# Host Contract, Desktop SDK & Verification Playbook

Read this playbook BEFORE modifying `swarm_delegation.py`, `swarm_config.py`, `swarm_hooks.py`, `dashboard/plugin_api.py`, `desktop-src/`, `surface.test.mjs`, or any test/oracle harness.

Related playbooks: [AGENTS.md](../../AGENTS.md) | [security-and-concurrency-invariants.md](./security-and-concurrency-invariants.md) | [swarm-operations-and-kaizen.md](./swarm-operations-and-kaizen.md)

## 1. Upstream `NousResearch/hermes-agent` Host Contract Checklist

Verify every contract below against BOTH the pinned Hermes release AND upstream `NousResearch/hermes-agent` `main` before calling host APIs or writing mocks.

### `delegate_task` Schema & Child Correlation
- **Strict key allowlist:** Emit ONLY keys declared in host `RESERVED_TASK_PARAMETERS` plus active delegation backend metadata (e.g., `option` / `profile` when `advanced-delegation` is present). Never emit undeclared keys such as `"key"`.
- **Refusal retry stripping:** On delegation refusal/schema error, strip all undeclared/non-reserved keys before retrying on the default route.
- **Deterministic child correlation:** Embed `[pkt:<packet_id>]` in the child task `goal` and parse it back on hooks/results. Never correlate child callbacks by positional `active_wave_packets[task_index]`.
- **Required oracle:** Validate generated task dicts against real `RESERVED_TASK_PARAMETERS` on both pinned release and upstream `main`; fail on any unknown non-`None` key.

### Child CWD Inheritance & Relative-Path Write Guards
- **Host reality:** Spawned child agents inherit the coordinator's CWD (`project_root`), NOT the isolated worktree `ws_path`.
- **Mandatory invariant:** Whenever `ws_path != project_root`, treat relative paths passed to `_FILE_WRITE_TOOLS` as unsafe. Either rewrite the argument onto `ws_path` via `tool.edit_args` / `ModifyArgs`, OR return `ToolBlock` with an explicit instruction to use `ws_path`-anchored absolute paths.
- **Fail-closed hook:** Keep `on_tool_before_call` fail-closed; never pass an unrewritten relative write through when `ws_path != project_root`.
- **Required oracle:** Integration test invoking the child write hook with a relative path and `ws_path != project_root`, asserting either a `ws_path`-anchored rewrite or `ToolBlock`.

### `remote_scoped` Cross-OS Path Semantics
- **Forbid local host resolution:** Under `remote_scoped`, NEVER call local `Path.resolve()` or local `policy.check_write()` on remote POSIX target paths (on Windows hosts, `Path.resolve()` corrupts `/workspace/...` into `C:\workspace\...`).
- **POSIX-only normalization:** Normalize remote paths strictly via `PurePosixPath`, run string-only `owned_paths` checks against `changed_files`, and garbage-collect `store.db_path.parent / "remote_artifacts"` on run cleanup/prune.
- **Required oracle:** Cross-OS unit test simulating `nt` host + POSIX remote root asserting `/workspace/app/src/a.py` remains POSIX and cleanup removes stale `remote_artifacts`.

### `services.redaction`, Disposed Services & `HOST_SETTINGS`
- **Explicit per-call `services`:** Pass `services` explicitly on every store/tool/hook/redaction call. Never cache mutable `_services` on `SwarmStore` (plugin reloads dispose prior service instances).
- **Redaction markers:** Always pass `services` into redaction helpers so host `services.redaction` markers apply alongside local patterns, with a fail-closed local fallback if the SDK helper raises `ImportError`/`RuntimeError`.
- **`HOST_SETTINGS` resolution:** Every config-resolution branch in `resolve_max_concurrent_children` must be tested for live execution; ban dead `try/except` probes that silently raise `ValueError` on every call.
- **Required oracle:** Plugin reload / disposed-services lifecycle test plus branch-execution tests asserting which `HOST_SETTINGS` resolution step succeeded without swallowed exceptions.

## 2. Real Desktop `@hermes/plugin-sdk` Contracts

Verify all Desktop cockpit components against real `@hermes/plugin-sdk` types, runtime shells, and host CSS layers.

### `StatusDot` Tone Enum & CSS Layer Safety
- **Strict tone enum:** Pass ONLY `'good' | 'muted' | 'warn' | 'bad'` to `StatusDot`. Never pass color names like `'red'`, `'blue'`, `'green'`, or `'yellow'`.
- **CSS cascade rule:** Never declare an unlayered `.hsw-dot { background: ... }` rule that overrides Tailwind `bg-*` tone classes from the host SDK.
- **Required oracle:** `surface.test.mjs` stub MUST throw on any `StatusDot` tone outside `{'good', 'muted', 'warn', 'bad'}` plus a static CSS check banning unlayered `.hsw-dot` background overrides.

### `DialogContent` Portal Shell & `ConfirmDialog` Lifecycle
- **Respect host `DialogContent` shell:** Do NOT apply unlayered `overflow: hidden`, `max-height > 85vh`, or duplicate outer padding inside `DialogContent`; do NOT let `.hsw-mono` shrink `DialogTitle`; propagate `dir={dir}` explicitly into every portaled dialog root.
- **`ConfirmDialog` throw-on-error:** `onConfirm` MUST throw when the backend returns an error (`409`/`500`) so the SDK dialog stays open and displays a single inline error without duplicating panel error chrome. Retrying after recovery must succeed, and Undo confirmation copy must persist cleanly on close.
- **Required oracle:** Portal-simulating `DialogContent` + interactive `ConfirmDialog` harness asserting 409/500 throw keeps dialog open with one inline error, retry succeeds, and close preserves state.

### Light-Mode Selector Parity
- **Real host selectors:** Scope Light-mode CSS custom property overrides strictly to `[data-hermes-mode="light"]` and `:root:not(.dark)`. Never rely on nonexistent `[data-theme="light"]`, `.light`, or `.theme-light` selectors.
- **Required oracle:** Automated DOM/CSS contract test verifying `--hsw-*-fg` tokens resolve to dark WCAG-readable ink when `data-hermes-mode="light"` is set (and `.dark` is absent), even when `prefers-color-scheme: dark` is active.

### Frozen `KanbanCard` & Contribution Area Hygiene
- **Frozen host payloads:** Host kanban payloads are frozen objects (`Object.freeze({id, status, tenant, assignee})`). Only register `KANBAN_CARD_AREAS` contributions that consume fields guaranteed present on frozen host payloads, and remove dead/unrendered contribution areas.
- **Required oracle:** Pass `Object.freeze({id, status, tenant, assignee})` to every registered `KANBAN_CARD_AREAS` renderer in `surface.test.mjs` and assert zero throws and non-empty meaningful output (or explicit removal if unused).

## 3. Dashboard-vs-Store `/state` & `_standalone_undo` Parity

Because `dashboard/plugin_api.py` is standalone (zero plugin imports for `host_ready: true`), drift between `dashboard/plugin_api.py` and `swarm_store.py`/`swarm_workspace.py` is a recurring P1 failure class.

- **Schema parity:** `/api/plugins/hermes-swarm/state` worker objects, run summaries, outbox counts, and undo flags must match `build_state_payload` / `swarm_store.py` schemas field-for-field.
- **Standalone undo parity:** `_standalone_undo` must match `swarm_workspace.py` on `_clean_git_env`, Windows `CREATE_NO_WINDOW`, 64-char SHA-256 manifest refs, `armed_sessions` cleanup, and circuit-breaker cooldown expiry.
- **Error semantics:** On transient SQLite lock (`sqlite3.OperationalError`), return **HTTP 503** with retryable status — NEVER swallow `sqlite3.Error` into HTTP 200 `{run: null}`.
- **Required oracle:** Cross-layer schema parity test (`build_state_payload` vs `/state` JSON) + locked-DB HTTP 503 test.

## 4. Anti-Test-Theater & Verification-Instrument Design Laws

### Strict Contract-Enforcing Stubs
- Every SDK/host test stub MUST enforce real contract boundaries: throw on invalid prop enums, `Object.freeze` host payloads, exercise async callbacks and error throws, and simulate portal wrappers.
- Ban monkeypatching security gates (`sanitize_memory_context`, `policy.check_write`) with permissive no-ops unless an adjacent fail-closed fallback test executes the real failure path (`ImportError`/`RuntimeError`).

### Two-Verdict & Four-Mode Fail-Capable Oracles
- **Two-verdict rule:** A probe or gate is unproven until it produces BOTH verdicts: known-bad input -> `FAIL` (`must_catch`) and known-good input -> `PASS` (`must_pass`). Silence (`0 findings` from an empty parse, unmatched glob, or swallowed exception) manufactures false confidence.
- **Three-way guard proof:** Prove (1) real gate **accepted**, (2) trivial non-check **refused**, and (3) failing gate **recorded as failed**.
- **Verdict ownership & exit codes:** Read the owning structured artifact (exit code, JUnit XML, JSON driver report, parsed counts) — never grep prose for `"OK"` or `"passed"`. Standardize check exit codes: `0` = scanned & clean, `1` = findings, `2` = nothing scanned / missing input. Always print the denominator (`scanned N, flagged M`) and name traversal semantics (`glob` vs `rglob`, symlinks).
- **Falsification & negative controls:** Run the negative control first; confirm the sabotage mutation landed (hash/byte/count diff) inside the instrument's traversal; confirm the denominator moved; restore via `git checkout -- <path>` (never string rewrite, which mutates CRLF). Never pipe self-tests through stdout filters (`grep`) that hide tracebacks — capture `${PIPESTATUS[0]}` / `set -o pipefail`.
- **Kill weak checks:** Delete or harden any check that cannot fail when its target guard is removed.

### Anti-Tautology, Entry-Point & Dead-Branch Rules
- **Independent derivations:** Never assert `X == {v for v in X}`. Inspect real column/value types (`PRAGMA table_info` + raw row) before aggregating.
- **Drive real entry points:** Exercise CLI, HTTP router, constructor, hook, or middleware entry points — never bypass guards by mutating internal attributes directly. Prove middleware/hook guards were ENTERED via invocation trace.
- **Ban dead branches & silent `except`:** Never swallow host SDK errors, DB lock errors, or `git` subprocess errors (`inspect_git_worktree_changes` must propagate failure, not return `changed_files=[]`). Wire single-source predicates (`CircuitBreakerState.is_blocking()`) instead of duplicating logic inline.
- **Instrument traps to avoid:**
  - Never pin literal wrapped-gate counts (`"13/13"`); assert `passed == total and total >= baseline`.
  - Refuse unparseable syntax and missing/empty/out-of-range inputs (fail closed).
  - Key guard state per session/task (never host-wide); retry budgets count consecutive failures and reset on success.
  - Compare naive timestamps in their recorded clock; subtract live sets from archive-derived forbidden sets; reuse grader predicates inside auto-repairers and re-run the grader afterwards.
  - Hand-verify 5 random findings before trusting a new scanner's headline; separate instrument defects from corpus defects before editing files.
  - Verify credential-shaped edits via byte hex/hash/boolean script (tool output redaction masks literal secrets).
  - On Windows, prove unchanged files via `git diff --quiet <base>..<tip> -- <paths>` or `git hash-object`, not worktree byte counts (CRLF drift).
  - Re-run gates only after tree changes (`HEAD` + `git status --porcelain -uall`) and record the exact verified SHA.
  - Treat flaky gates as gate defects: measure variance, fix the root cause or widen bounds with an explicit note — never delete the gate.

### Gate 1.5 Eval-Integrity Auditor (For Scorers, Oracles & Benchmarks)
1. **Offline golden-fixture unit tests** with negative controls (`regex_fallback_rate <= 0.05`, zero silent pass defaults, verified refusal/irrelevance polarity).
2. **Live wire-parameter echo:** Confirm `temperature`, `top_p`, `reasoning_effort`, `enable_thinking`, `seed`, CLI `--help` flags, and `max_tokens >= thinking_budget + ANSWER_ROOM_MIN_CAP` (so reasoning traces never clip final answers).
3. **`N=5` canary transcripts:** exact-correct -> `PASS`, wrong -> `FAIL`, truncated -> `FAIL`, empty/refusal -> expected polarity, malformed tool-call/JSON -> `FAIL` cleanly.
4. **Fail-closed parity first:** Run parity checks first (`check=True`) and abort before long evaluation phases unless explicitly tagged `DIAGNOSTIC_ONLY`.

## 5. Browser & UI Verification Laws

When verifying the Desktop cockpit or web dashboard in a real browser:

1. **Four mandatory checks:** (1) visit every affected route/tab, (2) zero console errors, (3) screenshot confirms **visible** rendered content, (4) zero 404s on JS/CSS/font/image assets.
2. **Reachability != rendering:** Verify asset `Content-Type` (`text/css`, not `text/plain`), non-zero bytes, `document.doctype`, `document.styleSheets.length`, shell selectors, and a unique new-build DOM marker before judging UI.
3. **Evidence classification:** Label browser proof strictly as `LIVE_RUNTIME_BROWSER_PROOF`, `DISPOSABLE_APP_BROWSER_PROOF`, or `BOTH`. Identical screenshot byte sizes across distinct routes indicates a captured redirect/login screen (`UNVERIFIED`, never `PASS`).
4. **Real interaction & DOM geometry:**
   - Stay in one browser context per auth flow; re-snapshot before clicks (`@eN` refs go stale).
   - Verify viewport visibility + `elementFromPoint(cx, cy)`; verify keyboard reachability via `el.focus()` + `document.activeElement === el`; drive real input events (`click`/`type`/`fill`) and keep JS `evaluate` strictly read-only.
   - Measure nested overflow (`scrollWidth <= clientWidth`, `scrollHeight <= clientHeight`), real DPR (`innerWidth`, `devicePixelRatio`, `visualViewport.scale`), and non-ASCII input in DOM — never rely on vision estimates for layout geometry.
5. **UI safety & frontend hygiene:**
   - Snapshot/restore byte-for-byte (or use disposable records) before clicking autosaving controls.
   - Never fan parallel testers into one shared browser or touch the user's personal desktop browser processes.
   - Harness go/no-go takes typed signals only (never regex-parsed prose).
   - Enforce theme-aware Dark/Light tokens, `e.source` guard on `postMessage`, `document.hidden` polling pause, last-good JSON cache for torn writes, `(mtime_ns, size)` caching, allowlisted `file`/`url` actions, and non-overlapping header/toolbar layout.
