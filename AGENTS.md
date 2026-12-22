# hermes-swarm-native — agent instructions

A Hermes-native, 100% plugin-only swarm packaged at the **repo root** as an official Hermes Marketplace unified package: `@coordinator` orchestrates `hive_*` teammates (`hive_spawn`), the coordination store is SQLite (`bus.py` + `board_state.py`), the gateway API runs via `dashboard/plugin_api.py`, and the desktop cockpit is bundled from `desktop-src/src/*` -> `desktop-src/build.mjs` -> `desktop/plugin.js` (zero `src/`, `tests/`, `.hermes-package.json`, or root `package.json`). **Never** import, modify, or depend on `antigravity-hermes-bridge` or modify `hermes-agent` core.

## Team-lead orchestration rule

**The parent is the team lead, not a dispatcher-only router.** It researches, plans, coordinates, reviews, integrates, and may edit small things or run commands/tests directly when that is faster. Parallelize independent work across subagents with disjoint file/worktree territories; never assign the same shared file to two workers at once. Do not delegate everything blindly — delegate large or parallelizable work, do the coordination and small high-leverage work yourself. Every wave still needs its own verified commit and pushed CI evidence before it is called done.

## Commands

```bash
pytest tests -q --tb=short                                 # Python bus, tool, hook, Board API, and packaging tests
python scripts/bump_version.py --check                     # Single-source version lockstep + AST hardcoded-literal gate
node desktop-src/build.mjs                                 # Bundle desktop-src/src/*.js -> desktop/plugin.js
node desktop-src/tests/surface.test.mjs                    # Desktop SSR contract checks
node desktop-src/tests/browser_verify.mjs                  # Headless Chromium Desktop verification
python scripts/verify_doc_truth.py                         # Schema versions, tag claims, and ARCHITECTURE §2 inventory
hermes plugins validate . --install-deps                   # Official Marketplace admission gate
hermes plugins doctor . --ci                               # Official host plugin health check
python scripts/dev-link.py --link | --verify | --unlink    # Contributor symlink/junction dev workflow
```

## Worktrees & cleanup (standing rule)

- **Never create worktrees beside the repo** (no siblings in `C:/Users/<user>/Projects/**`). Put every
  parallel worktree under `C:/Users/<user>/AppData/Local/hermes/worktrees/<repo>/<wave>` — outside the
  user's Projects tree, which must stay free of sprint leftovers.
- **Remove worktrees as part of landing, not later.** For each wave, immediately after its branch is
  merged and its tests/CI evidence is captured: `git worktree remove --force <path>`,
  `git branch -d wave/<id>`, then confirm `git worktree list` shows only the primary checkout and
  `git branch` shows no leftover wave branches. Never report a wave done with worktrees still on disk.

## Layout

| path | what |
|---|---|
| `plugin.yaml` | Canonical unified plugin manifest (SINGLE source of truth for version), tools, hooks, middleware, locales, and `config_schema` |
| `pyproject.toml` | Zero-dependency packaging declaration (`dependencies = []`, `requires-python >=3.11`, no `[build-system]`) |
| `bus.py` | SQLite store (`swarm_bus.db`): scopes, members, steps, messages, notes, claims, verdicts, artifacts |
| `board_state.py` | Board API v3 state builder (`API_VERSION = 3`): workstreams, `runtime_liveness`/orphans, `needs_you`, `claim_history`, `verdicts` |
| `tools.py` | The 9 `hive_*` tool handlers; every handler returns a JSON string |
| `__init__.py` | Lifecycle hooks (`subagent_start/stop`, `pre_llm_call`, `post_compaction`, etc.) & `/swarm*` commands |
| `dashboard/plugin_api.py` | FastAPI gateway router `/api/plugins/hermes-swarm/`: `/state`, event-driven SSE `/events`, WS `/ws`, `/flamegraph`, `/say`, `/fork` |
| `desktop/plugin.js` | Built ESM Desktop bundle ONLY (no `src/`, `tests/`, `build.mjs`, or `.hermes-package.json`) |
| `desktop-src/` | Modular ES source (`src/*.js`), `build.mjs` (reads root `plugin.yaml`), and `tests/*.mjs` |
| `skills/` | Bundled `swarm` and `swarm-cooperation` skills registered read-only via `ctx.register_skill()` |
| `tests/` | Python test suite (hermetic unit, integration, SwarmBench, packaging compliance) |
| `scripts/bump_version.py` | Single-source version bumper & lockstep/AST-literal CI gate (`--patch`/`--minor`/`--set`/`--sync`/`--check`) |
| `scripts/dev-link.py` | Minimal contributor symlink/Windows-junction helper (`--link`/`--unlink`/`--verify`); end users use `hermes plugins install` |

## Isolated live testing

Run live Hermes/plugin experiments in an isolated Hermes profile or a throwaway VM/container with its own
`HERMES_HOME`. Never mutate or restart the primary Hermes install to test plugin code: install with
`HERMES_HOME="$HERMES_HOME" hermes plugins install . --enable` (or contributor
`python scripts/dev-link.py --link --hermes-home "$HERMES_HOME"`), verify with
`hermes plugins doctor hermes-swarm --ci`, and prove live behaviour
there. Prefer tests that make no LLM calls; use the host's configured model route rather than hardcoding one.
Record the evidence, tear down the test profile/VM, and leave no credentials or state behind. A green unit
suite is not a live-swarm proof, and a live-swarm proof is not a reason to leave the isolated environment
running.

### Real-model WSL live-lab workflow (release gate for v28.0.0)

A real-model live lab is a **release gate for v28.0.0**; unit tests, SwarmBench, and CI are not a
substitute. Follow the full runbook and report template in
[`docs/v28/LIVE-LAB-WORKFLOW.md`](docs/v28/LIVE-LAB-WORKFLOW.md):

1. Use only the dedicated WSL2 distro `hermes-lab` with a fresh throwaway `HERMES_HOME` per run
   (`$HOME/lab/<run-id>/hermes-home`); never the primary Hermes install, `~/.hermes`, or its profile.
2. Install from the repo checkout with `HERMES_HOME="$HERMES_HOME" hermes plugins install . --enable`
   (or `python scripts/dev-link.py --link --hermes-home "$HERMES_HOME"` + `--verify`),
   and run `HERMES_HOME="$HERMES_HOME" hermes plugins doctor hermes-swarm --ci`
   (exit `0`).
3. Use the host's configured model route (the current lab route is DeepSeek 4.1 Flash) by copying
   only the route config/credentials from the primary home into the throwaway home at runtime, then
   `chmod 600`; never hardcode provider/model IDs, base URLs, credentials, personal data, or model
   capability values in the plugin repo.
4. Run a real project task end to end in a throwaway git repo and capture plugin/gateway logs,
   bus/board state, `hive_scope` `status` and `history`, agent transcripts, and a sanitized report
   (no personal paths, usernames, emails, or keys) at `docs/v28/live-lab-report.md`.
5. Tear down: stop lab processes, delete the throwaway home (it holds copied credentials), project,
   scratch, and any lab-only secrets, and confirm the primary Hermes install was untouched.

## CRITICAL: Versioning and release naming

**hermes-swarm uses pre-1.0 semver `0.<minor>.<patch>` permanently.** It never uses a major version `>= 1` and never uses legacy `27.0.0` / `28.0.0`-style numbers.

- **Single trunk `main`**: all work lands on `main`; release cuts are tags, not branches. Never create version-named trunk branches (`v28-master`, `v30-master`, …) or long-lived `release/x.y.z` branches.
- **Patch octet for fixes**: `0.28.0 -> 0.28.1` for fixes; do not bump the middle number on every change.
- **Release tags**: `v0.<minor>.<patch>` (for example `v0.28.0`).
- **Unified Marketplace package root**: `<repo-root>` IS the plugin package (`plugin.yaml`, `__init__.py`, `pyproject.toml`, `dashboard/`, `desktop/plugin.js`, `skills/`). Keep `desktop-src/` outside `desktop/`. **Never** commit `.hermes-package.json` (Electron generates it) or a root `package.json` (avoids `node_modules` prompts).
- **Single-source lockstep & cycle-start bump**: `plugin.yaml` is the ONLY canonical version source. Always bump immediately at the start of a new dev/fix cycle via `python scripts/bump_version.py --minor` (or `--patch` for fixes / `--set 0.X.Y`). Never hand-edit version strings across carriers and **never** hardcode semver literals in runtime `.py` files (fallbacks must use `"0.0.0-unknown"`).
- **Mandatory pre-install / pre-push DevOps gate** (all must exit `0`):
  `python scripts/bump_version.py --check`, `node desktop-src/build.mjs` + `git diff --exit-code -- desktop/plugin.js`, `python scripts/verify_doc_truth.py`, `hermes plugins validate . --install-deps`, `hermes plugins doctor . --ci`, `pytest tests -q --tb=short`, `node desktop-src/tests/surface.test.mjs`, and `node desktop-src/tests/browser_verify.mjs`.
- **End-user vs contributor install**: End users run `hermes plugins install MAHDI-AQ/hermes-swarm --enable` / `update` / `remove`. Contributors run `python scripts/dev-link.py --link` / `--verify` / `--unlink` (Windows junction / POSIX symlink for instant Desktop reload on every `desktop/plugin.js` build).
- **Legacy tags** are mapped in [`docs/VERSION-MAP.md`](docs/VERSION-MAP.md); old tags (`v27.0.0`, `v28.0.0`, …) are aliases/replacements, not separate releases.

## Durable rules belong in AGENTS.md

Any convention meant to survive sessions must be written here, not just stated in chat. A rule that lives only in a conversation is not durable.

## Engineering Lessons & Meta-RSI Loop

Full catalog, root-cause analyses, and CI gates live in [`docs/ENGINEERING-LESSONS.md`](docs/ENGINEERING-LESSONS.md) (`EL-01`–`EL-28`). Every mistake or audit finding runs through our Recursive Self-Improvement loop: **Observe (exact `file:line`) → Classify (`EL-XX`) → Generalize (systemic rule) → Codify (here if durable) → Gate (automated test/static check) → Re-Audit**.

Before modifying or shipping code, enforce these durable rules:

1. **Greenfield vs. vanished watchdogs (`EL-01`):** Never pause/alert on absence of a path never observed on disk (`root_ever_seen_ts > 0`); respect grace periods, ensure watchdog-owned pauses auto-recover on restore, and never climb from a greenfield subfolder into a parent git repo.
2. **Role capability = prompt SSOT (`EL-02`):** Never instruct a seat to do what `pre_tool` or the handler blocks. Judges are read-only on `project_root`, may write probes/reports inside their own `scratch_dir` (unless disabled by policy), and may submit `outcome="blocked"`. Never silently downgrade caller arguments (`paths=` on judges, `steps=` with `needs_coordinator=True`, or judges batched with writers lacking `depends_on`).
3. **Terminal state hygiene (`EL-03`):** `stop`/`cancel` ≠ `close`. User cancel sets `state="cancelled"`, `user_stopped=True`, `closed_by="user_stop"`, never runs merge/integration, never folds `verified=True`, fences `_LAUNCHING` + timers/retries, releases claims even when `keys` is empty, never reopens `closing`/`cancelled` scopes, suppresses `Approve & land` CTAs, and renders neutral `⊘ Cancelled` (never green `✓`).
4. **Live host contract verification (`EL-04`):** Declare only actively used capabilities in `plugin.yaml`, signature-check every `ctx.*` call and hook handler against the installed host SDK/API (handle `deleted_ids`), never swallow `TypeError`/denials silently or fake `*_posted=True`, and never auto-open the Sidecar on blank chats.
5. **Empty state vs. auth error (`EL-05`):** On read routes, `not ref` returns `200 no_room`; reserve `403 forbidden` strictly for unauthorized explicit foreign `swarm=` / `/ws`. Clients must handle both `isNoRoomState(data)` and `isNoRoomError(error)` cleanly.
6. **Completion vs. planning metrics (`EL-06`):** Gate badges (`zero_error`, `architect`, `deep_researcher`) on *completed* work (`done_tasks >= 1`, never planned `steps.length` or `cancelled`), gate overhead ratios on `domain_tool_calls > 0`, and never show *"frozen"* when `counts.active > 0`.
7. **Bounded UI & CSS discipline (`EL-07`):** Bound every list/zone/canvas lane with priority sort, viewport cap, overflow count, and `"Show more"` pagination for 100-agent / 20-WS scale (never silently drop items). Every emitted `.hsw-*` class must have a rule in `desktop-src/src/12-styles.js` (enforced by a static gate) and stay crisp at `22rem` (`352px`).
8. **Cross-seat KV-cache & echo discipline (`EL-08`):** Keep Stratum-0 byte-identical across all seats (`include_schemas=False` when host sends native `tools=[]`), compact `hive_submit`/`hive_scope(launch)` echoes (`<= 1.5 KB` target), pin shared contracts once in Stratum 1, and avoid redundant `COMPASS.md`/`CHECKLIST.json` re-reads.
9. **Windows-first process, shell & path safety (`EL-09`):** Guard every `os.kill(pid, 0)` behind `if os.name == "nt":`, set `OpenProcess.restype = ctypes.c_void_p`, pass `CREATE_NO_WINDOW` on Windows helpers, never pass POSIX `shlex.quote` into `cmd.exe`, reject WSL `System32\bash.exe`, reap child trees/hardcoded-port servers via Job Objects, stop PEB env-block reads at the even-aligned UTF-16LE double-null terminator (bounded cap, marker check first), escape SQLite URIs via `as_uri()`, and unlink deep junctions + clear readonly bits on worktree cleanup.
10. **Adversarial audit before live testing (`EL-10`):** Before live runs or release cuts, execute **Registry → Parallel Adversarial Interrogation (Chaos, Security, Windows/Scale, UI/UX, Prompt/Tokens, Host Contract) → Disjoint Fix & CI Gates → Re-Audit**.
11. **Bounded scale, concurrency & exact enums (`EL-11`, `EL-12`):** Never mutate live executor `_max_workers`, hold SQLite conns across semaphore waits, or slice shard lists (`[:64]`); validate args before creating scopes; enforce tenant `WHERE scope_id IN (...)` on every read; align token accounting across stores; match verdicts by exact canonical enum (never `"PASS" in s.upper()`); never turn `self_verdict: true` / `FAIL` green.
12. **Runtime state strictly under `plugin-data/` (`EL-13`):** Write ALL mutable runtime state, ledgers, outboxes, and scope artifacts strictly under `$HERMES_HOME/plugin-data/hermes-swarm/state/` via a shared resolver — never under `plugins/hermes-swarm/` or `Path(__file__).parent` (junctioned contributor repos and read-only installs must never be polluted).
13. **Static CSS coverage & matrix LOD scaling (`EL-14`):** Enforce a static `.hsw-*` CSS coverage gate in `surface.test.mjs`, use cached pixel-crisp `staticThumb` `data:image/svg+xml` `<img>` LOD for dense `size <= 32` matrix cells (zero WAAPI/IO handles, bounded total DOM nodes in `browser_verify.mjs`), and use logical alignment (`'start'`/`'end'`, never `'left'`/`'right'`).
14. **Windows Defender / AMSI-safe auditing & commands (`EL-15`):** Never pass exploit, fuzz, obfuscation, encoded-command, download-and-execute, or bypass payload strings directly inside a PowerShell `CommandLine` or inline `python -c` argument. Use `read_file`, safe static inspection, and clean pytest files instead.
15. **Theme parity, contrast & RTL symmetry (`EL-16`):** Style Dark and Light modes via semantic `--hsw-*`/`--ui-*` tokens (never hardcoded dark colors or `#0b0b0c` text on variable surfaces; gate with **alpha-composited** multi-tab Light WCAG 4.5:1 checks across all surfaces), trap Tab/`Shift+Tab`/Escape/return-focus on every `aria-modal` dialog with `isComposing` IME guards, use logical origins + `<bdi>` around paths/SHAs/`@handles`/`#seq` + mirrored AR arrows, and bind split-screen overlays to their pane's own session ID.
16. **Bounded caches & Win32 handle lifecycle (`EL-17`):** Every process-wide dict/cache/stream map needs a bounded LRU/TTL cap or wired terminal-state eviction (zero dead cleanup helpers, zero `.clear()` stampedes). On Windows declare `argtypes` + `restype` (`ctypes.c_void_p` for every `HANDLE`) on all Win32 APIs, lock Job creation, close/pop handles on `end_lane_run`, and set `leaf_sem_held=True` immediately on acquire.
17. **Encoding, path canonicalization & hostile-OS atomicity (`EL-18`):** Use `encoding="utf-8", errors="replace"` on all `subprocess(..., text=True)`/text I/O and `stdout.reconfigure` in CLI scripts; canonicalize claim/confinement paths (strip `\\?\`, MSYS `/c/...`, NFC, `/`, case); decode `file:` URIs via `url2pathname`; scrub `GIT_DIR`/`GIT_WORK_TREE`; never delete fresh `.git/index.lock`; filter secrets in shadow/unborn git; write blobs/edits atomically (`fsync` + `os.replace`); route all DDL/writes through `_run_immediate` and roll back dirty pooled SQLite conns instead of committing.
18. **Indirect prompt-injection & untrusted framing (`EL-19`):** Derive `project_root` strictly from DB room state (never caller payloads), confine Stratum-1/artifact reads (resolving symlinks + bounding budget), frame repo docs and peer memory/artifacts as untrusted data, fail closed at shell-lexer depth limits, sanitize YAML/steward keys against newlines, and enforce `allow_scratch_write=False` in every downstream routing helper.
19. **Mutation-verified test integrity (`EL-20`):** Ensure tests fail when the guarded invariant breaks — never swallow `AssertionError` or use bare `pytest.raises(Exception)`, assert lower *and* upper bounds on paginated UI renders, prefer DOM mounts over `inspect.getsource()`/regex checks, strip comments + scan template literals in CSS gates, keep scenario registries lazy-loaded, and tear down background threads/temp dirs outside `<REPO_ROOT>`.
20. **`0 = unlimited`, Sovereign Primary & zero `<REPO_ROOT>` debris (`EL-21`):** Never silently override `0 = unlimited` with hidden hardcoded caps, never collide per-response vs. whole-scope token config/env names, never lock Primary out of control/read-only tools on worker budget freezes (keep inactive-scope early unlock strictly owner-only so workers/judges stay enforced), record real `args_sha256` and exclude non-security blocks from `possible_prompt_injection`, never fall back to daemon `os.getcwd()` in preflight, and keep all `tempfile.gettempdir()` artifacts strictly outside `<REPO_ROOT>`.
21. **Zero silent death, per-step generation & telemetry parity (`EL-22`):** Only `paused_user` stays quiet — every system pause writes typed `pause_state`/`compute_scope_stop_summary()` and wakes Primary with backoff (never mute permanently on nudges, `primary_parked_async`, one escalation, or dead-zone coordinator states); fail closed in `gate_eval()` and propagate PowerShell `$LASTEXITCODE`. Stamp per-step `owner_epoch` in CAS (never global `_WAKE_TOKEN_SEQ`), ack wakes atomically, never wake `done`/`skipped`/`cancelled` builders on `info` chatter, keep `_PAIR_BOUNCES` enforced, and escalate deterministic verifier blockers instead of cloning. Key `_seat_budget_key` by `(scope_id, step_id, attempt, canon_sid)` (exempting read-only/own-scratch), use symmetric evidence parsing, report `clamped`/`clamped_from` on every clamp, emit `Workspace root:` on all seats incl. judges, and unify full token splits + `cost_status` (`"priced"|"unknown"`) across all writers/readers.
22. **MANDATORY Gateway + Desktop Restart on Every Plugin Change:** After EVERY change to the plugin (Python, `plugin.yaml`, skills, OR `desktop/plugin.js` — including 1-line hotfixes!), ALWAYS verify `scripts/dev-link.py --verify`, cleanly restart **BOTH** the Hermes Gateway (stopping ONLY the Hermes gateway process, never unrelated user Python processes) **AND** Hermes Desktop (`Hermes.exe`, launched fully detached via `Win32_Process.Create` on Windows so it survives shell exit), and verify BOTH processes alive in a separate shell after 5 seconds + clean startup logs before telling the user the change is ready. Never skip the restart or tell the user to manually reload.
23. **File-level parallelism, module decomposition & pocket sizing (`EL-23`):** Compute `disjoint_write_roots` at file/glob granularity (never collapse sibling files into one dir root), size `primary_direct` pockets from disjoint builders (counting only active seats, never `dormant`/`done`), pin a Wave-0 contract for parallel fanout, decompose multi-concern files (`> ~600–900 LOC`) across parallel seats, and hard-fail `can_judge` seats passed `paths=` or non-scratch write verbs.
24. **Proof-by-default deliverables & post-close wake guard (`EL-24`):** Separate `Deliverables & Proof` from `Internal Logs`, auto-promote target-appropriate proof artifacts (`visual_ui`/`api_cli`/`library_data`/`docs_design`) without waiting for users to ask for screenshots, surface a `Shipped Summary` card (`How to run` + proof + cost/time), mark spawn announcements `wake_exempt=1`, coalesce `seat_stop` over `turn_end` and silently drop post-close wakes (never overwrite Primary's final report), and gate graph `.is-sent`/`.is-pulse` borders on `isLive && !scopeClosed`.
25. **Structured validation, fact trust origin & single-SSOT live telemetry (`EL-25`):** Parse `{...}` JSON before `k=v` fallback with strict key-slug validation (never suppress `fact_put` errors), explicitly stamp non-human `trust_origin` on worker-authored facts (never default to `"human_direct"`), increment `LIVE_TELEMETRY.tool_calls` in `post_tool.py` (never mask via `tool_calls || calls`), unify Header/Footer/`completion-receipt.json` cost & token totals on one deduplicated SSOT (never query `audit_chain` for scope cost), divide `wasted_turn_ratio` by actual LLM calls (not `wake_count`), never silently slice `team_preview` (`[:5]`), ignore negative-sentinel `falsifier` prose on `PASS`, and echo `observed_commands` `(stale/rc/reason)`.
26. **Shadow RSI cadence, subfolder Brain anchoring & storage unification (`EL-26`):** Default `rsi_mode="shadow"` to extract close-time outcomes/lessons without mutating live prompts, deterministically seed `NORTH_STAR.md`/`ledger.json`/`proof_capsule` at launch/close, anchor greenfield `brain/`/`wiki/`/`close_hooks` to the resolved deliverable subfolder, and centralize non-legacy `plugin-data/hermes-swarm/state/` paths via `hermes_swarm_state_root()` (preserving legacy `swarm-bus/` reads).
27. **Product-truth audits, parallel specialist preservation & live step-count integrity (`EL-27`):** Never silently collapse Primary's multi-specialist `steps` (`>= 2` builders) into a solo `@maker` (infer prose paths, check overlap only between concurrent builders, declare `steps.items.properties` in `schemas.py`, normalize custom role slugs, auto-wire missing wave edges, and default `/swarm` to parallel specialists); count every executed tool call (read/write/patch/terminal, including wrapped multi-call batches) as a live step (`steps = max(steps, tool_calls, calls)`) across hooks, `state.db`, board, and Desktop UI (`memberStepsCount`); and include a First-Principles Product Critic + real-transcript replay gate (`Gate R7`) in audits so bad "working as designed" behavior cannot hide behind passing unit tests.
28. **Shift-Left SSOT, domain-neutral professionalism & structural convergence (`EL-28`):** Fix failure classes at the root (never downstream duct-tape): share ONE `primary_turn1_launch_instructions` SSOT across `/swarm` and composer-paste with `pin_sources`-first concise goals (`<=1 KB`) + step objectives (`<=2 KB`) alongside conservative JSON-calls recovery; enforce zero self-escalation and atomic retirement/step-transition + `bus.is_scope_manager` at the `_bus/` layer (never bypass via raw SQL in `_runner/` or blank `catalog.verified` / mark `cancelled` verified in `_bus/lineage.py`); keep all prompts, judges, and role normalization (`ROLE_ALIASES`) 100% domain-agnostic across software engineering AND knowledge work (never unconditionally inject screenshots or SWE jargon on non-code judges); and make review/fix convergence structural via non-blocking `verdict_data.advisories` on `PASS` + non-blocking pass `>= 2` convergence signals (honoring `0 = unlimited`).

When a new failure class occurs, append `EL-XX` to `docs/ENGINEERING-LESSONS.md`, add/tighten its durable rule above, and pair it with a failing-first test or static CI gate.

## Invariants

- **100% Plugin-Only**: Zero edits to `hermes-agent` core. A plugin loads once per session: code changes require a new chat, config changes require a gateway restart.
- **Canonical Version Lockstep**: `plugin.yaml` at the repo root is the single source of truth for the version; `pyproject.toml`, `skills/*/SKILL.md`, and `desktop/plugin.js` are synced exclusively via `python scripts/bump_version.py` and verified by `--check` (including an AST ban on hardcoded runtime semver literals). Never hardcode a version in runtime Python, docs, or tests.
- **Session & Scope Isolation**: Every row is addressed by `swarm_id` / `scope_id`; a session never leaks into another session's rows.
- **Fail-Safe Handlers & Sandbox**: Tool handlers never raise (return `{"ok": false, "error": "…"}`). Hooks never raise and are no-ops without a swarm. The desktop plugin runs in-process via `ctx.rest` and `ctx.socket('/ws')`, never importing app internals.
- **No Idle Polling / Append-Only Messages**: `/events` SSE and `/ws` wake via `EVENT_HUB` + `PRAGMA data_version` checks (zero 1s idle SQLite polling). Messages are append-only.

## Privacy & Cloud-Egress Guard (MANDATORY)

Applies to **all** repositories (public **and** private), commits, PRs, gists, issues, and CI logs.

1. **No personal identifiers in code, docs, tests, or logs:** Never commit real names, surnames, personal emails, phone numbers, cities/addresses, family names, private domains/URLs, or internal org/lab names. Always use synthetic placeholders (`<user>`, `user@example.com`, `example.com`).
2. **No workstation or network fingerprints:** Never commit OS user paths (`C:\Users\<name>`, `/home/<name>`, `/mnt/c/Users/...`), hostnames, LAN/Tailscale IPs, SSH aliases, or private ports. Use environment variables (`$HOME`, `$env:USERPROFILE`, `tmp_path`).
3. **No real AI/session dumps as fixtures:** Never commit serialized system prompts, assistant memories, chat transcripts, `.env` files, API payloads, or runtime databases as test fixtures, examples, or debug artifacts. Build minimal synthetic fixtures from scratch.
4. **No self-leaking denylists:** Never hardcode real names, emails, hostnames, IPs, or private project names inside tracked privacy scanners, test regexes, `AGENTS.md`, `GEMINI.md`, or CI YAML. Keep private patterns strictly outside git in `~/.config/privacy-guard/denylist.txt` (or an encrypted CI secret).
5. **Commit identity & timezone:** Always commit with the globally configured handle and GitHub noreply email (never override `user.name` or `user.email` with personal details in local `.git/config`), and use UTC timestamps (`TZ=UTC`) when committing.
6. **Never bypass the guard:** Do not use `--no-verify` to skip the global `~/.config/privacy-guard/hooks` checks. On any block or historical leak, stop, fix the flagged line/filename, and notify the user before pushing.
