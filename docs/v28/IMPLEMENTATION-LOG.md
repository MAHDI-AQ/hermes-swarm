# v28 implementation log

The only place where v28 work is recorded. A row is filled from a command that ran in this tree, or it
stays empty. **No row may claim a status this file cannot support with a command, a commit and a CI run
id.**

## The sequential rule

**No wave starts until the previous wave's landing commit has its own pushed green CI run.** The order is
fixed — `Wave 28.0` → `Wave 28.23`, one wave per landing commit, never two waves in one unverified commit.
A wave's row is complete only when all five cells are filled: the wave commit SHA, the CI run that
measured **that exact SHA**, the tests that ran, and a status that matches them. A tree that is green
locally but unpushed is `in progress`, never `done`.

Plan and invariants: [`README.md`](README.md) · [`V28-MASTER-PLAN.md`](V28-MASTER-PLAN.md) ·
[`docs/ROADMAP.md`](../ROADMAP.md).

## Wave status

`Status` is one of `not started` (no work in this tree), `in progress`, `blocked` (the same cell names the
blocker and the next action), `done`. `Commit`, `CI run` and `Tests` are `—` until a wave produces them;
files that appear in the working tree without an evidence row do not change a status.

| Wave | Scope | Status | Commit | CI run | Tests | Notes |
|---|---|---|---|---|---|---|
| **28.0** | `v27.0.0` residual closure: live `MOD-05` `child_turn` caller, `FRIC-03/04/05/07`, `TOOL-06` dev-server daemon reaping on leased ports, `OBS-09` metric write sites, local Python 3.11–3.14 zero-deselect `pytest -n auto`, and CI truth gates | done | `d46ab78` (landing) + `ef773d4`, `37bc57c`, `c163f11`, `63c94f7` (CI-driven fixes) | [run 49234907483](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49234907483) at `63c94f7`, 8/8 jobs success — the wave's landing commit is the first of its five commits | `python -m pytest packages/plugin/tests -q` → `1713 passed, 17 skipped in 562.51s` (Windows, Python 3.14.9, no `--deselect`, no `--basetemp`); CI at `63c94f7`: ubuntu 3.11 `1701 passed, 29 skipped`, 3.13 `1701 passed, 29 skipped`, 3.14 `1701 passed, 29 skipped`, macos 3.11 `1702 passed, 28 skipped`, windows 3.11 `1709 passed, 21 skipped` | First wave; started from the `v27.0.0` tag at `5aad76d` plus the post-tag documentation commits (`d1bdff5`). No local `-n auto`/3.11–3.13 claim: this host has no `xdist` and no 3.11–3.13 environment with the plugin's dependencies, which is why those legs are the CI matrix's job and why the matrix is now blocking on them. |
| **28.1** | Official Hermes Plugin SDK foundation: manifest v2, `hermes_yaml`, `open_persistence_reader`, `ctx.register_session_env`, `resolve_agent_cwd`, `conversation_id` bindings, zero core/`Popen` monkeypatching, Catalog Rules 6/8/9/11/12 | not started | — | — | — | — |
| **28.2** | Lean companion ecosystem bridges: `rarf/hermes-quota-plugin` quota cache and paused-timer automatic wake, `NousResearch/advanced-delegation` route/profile reuse, `ctx.llm` micro-calls, worktree-clamped `agent.acp_client`, `15%` `@verifier` budget reserve | not started | — | — | — | — |
| **28.3** | `.swarm/` project architecture, 3-layer config cascade (`Global → Project → Run`) with mtime hot-reload, folderless "Topic Spaces", Ghost Mode leaving zero files in `project_root` | not started | — | — | — | — |
| **28.4** | 3-tier file-backed cognitive brain and lease fold-up: single-writer `NORTH_STAR.md` / `PLAN.json`+`FOCUS.md` / `workstreams/<ws>/` / `leases/<step>/`, stateless helpers, zero dead lease directories after `scope_close` | not started | — | — | — | — |
| **28.5** | Long-horizon focus and anti-drift: recency-window goal recitation, shift-handover rituals (`HANDOVER.md` + `ledger.json`), zero-progress spin detection, `0 = unlimited` on every threshold, zero command-count blocks on productive SSH work | not started | — | — | — | — |
| **28.6** | Dual human interaction modes (`pyramid` default, `room` opt-in), Primary concierge, `/swarm help`/`suggest`/`init`/`dry-run` via `ctx.ask_choice` | not started | — | — | — | — |
| **28.7** | Board 2.0: inter-agent `@mention` bus, zero-wake `cc:`, mid-turn `⚠️ discovery_alert` steer, collapsed side huddles, zero-token reactions, 100% `BoardCard` UI preserved | not started | — | — | — | — |
| **28.8** | Orchestration 2.0: coupling-aware scaling, first-class workstreams, contracts, Open Bounty racing, shared Turn-0 context pack, `@chore` pit crew, partial harvest | not started | — | — | — | — |
| **28.9** | The 12 canonical industry orchestration topologies over one graph runtime, `CriticalSteps` and `parallel_speedup_factor` telemetry | not started | — | — | — | — |
| **28.10** | Dynamic role casting over 5 safe skeletons, universal `.swarm/workflows/*.yaml` runner extending `v27` `TOPO-10`, commit-before-read `blind_round` and protected minority dissent | not started | — | — | — | — |
| **28.11** | Universal 4-posture verification, co-evolving rubrics, `anti_slop` + `/swarm learn-voice`, `forensics`, `prose_math`, pure-stdlib `.xlsx`/`.docx`/`.pptx` file auditor | not started | — | — | — | — |
| **28.12** | Software engineering core, Direct-SSH remote devbox mode (`(ssh_host, remote_relpath)` claims, `ControlMaster` opts, remote `evidence_cmd`), and CI/DevOps enforcers (Red-first TDD, IaC-to-Outbox, port-leased Compose teardown) | not started | — | — | — | — |
| **28.13** | Compiled `.swarm/wiki/` institutional memory, `taste.md`, metacognitive self-healing (contradiction alerts, extract cache, mid-flight recruitment, orthogonal pivot, silent apprentice) | not started | — | — | — | — |
| **28.14** | Memory security: `ASI06` origin trust tiers blocking untrusted-external data from durable memory, `.swarmpack` / `.swarm/tools/*` quarantine (`ASI04`), pre-flight cost shield | not started | — | — | — | — |
| **28.15** | Anti-entropy and anti-literalism: typo canonicalizer, utterance-horizon guard, keyed-slot compaction, close-time repo litter janitor, reversible `/swarm hygiene` doctor | not started | — | — | — | — |
| **28.16** | "The Steward Guild": 6 specialized `@warden`-governed RSI roles off the critical path, `<= 3%` budget, 3-run canary auto-revert | not started | — | — | — | — |
| **28.17** | `SkillsBench` skill engineering: `L3` executable standard, surgical top-2 routing, `/swarm crystallize`, paired ablation evaluator `/swarm eval` | not started | — | — | — | — |
| **28.18** | Agent experience `AX v2`: 6 seat packet composers, compaction-proof active seat capsule, 1-turn compound `hive_submit`, tools `v2`, `ctx.register_skill` skills `v2`, middleware/hooks `v2`, log distillation | not started | — | — | — | — |
| **28.19** | DeepSeek / `RadixAttention` cross-agent 3-strata prefix-tree KV-cache optimization, `cross_agent_prefix_share_pct` and `prefill_tokens_saved` telemetry | not started | — | — | — | — |
| **28.20** | Zero-fatigue review UX: anti-gold-plating gate, 🔴/🟡/🟢 attention-zone receipt, interactive diff workbench, visual outbox staging tray, `/swarm undo --external` | not started | — | — | — | — |
| **28.21** | Native single-user surfaces: standalone `GET /ui`, gateway buttons, 8-hook `Hermes Kanban`, `/blueprint` watchtowers, sandbox bursting, cross-profile repo locks, `en`/`ar` RTL locales, keyboard `a11y` | not started | — | — | — | — |
| **28.22** | Hermes Marketplace validation and packaging compliance: `verify_doc_truth.py`, `check_tool_namespaces.py --theirs`, `hermes plugins doctor --ci`, `hermes plugins validate --install-deps`, catalog entry | not started | — | — | — | — |
| **28.23** | Starter `.swarmpack` gallery (12 editable packs), `SwarmBench v28` (46 E2E scenarios), multi-domain live lab, annotated `v28.0.0` tag and catalog admission | not started | — | — | — | Final wave; needs the 12-item sign-off checklist in the plan to be fully `[x]`. |

## How a row is filled

- **Commit** — the wave's landing commit SHA on `v28-master`. A wave split into segments records the
  segment SHAs in the same cell and the wave rows in *Wave evidence* below.
- **CI run** — the run id / URL, the jobs that ran and their conclusion, for the SHA in the previous
  cell. `local only` when the commit was never pushed, which keeps the status at `in progress`.
- **Tests** — the exact command and its result line (`N passed, M skipped`, or
  `node packages/desktop/tests/surface.test.mjs` → `ALL CHECKS PASSED`). A claimed test with no command in
  the cell is not evidence.
- **Status** — `done` only when the wave's exit conditions in the plan each have a line in *Wave
  evidence* below **and** the landing commit's own run is green.

## Wave evidence

### Wave 28.0 — `v27.0.0` residual closure, harness and CI truth gates

One landing commit on `v28-master`. The wave lives in two halves of one file —
`packages/plugin/tests/test_v28_00_v27_residuals.py`: **Part B** (the first twelve cases) makes the suite
and the gates tell the truth about themselves (`HARN-01/02`, `CI-01`, `DOC-01`), **Part A** wires the
deferred v27 turn-loop, daemon and metric items (`MOD-05`, `FRIC-03/04/05/07`, `TOOL-06`, `OBS-09`).

- [x] `MOD-05` — a `ContextWindowExceeded` turn is parked for compaction or a step split and never burns
      `step.attempt`; the live caller is `_runner/child_turn._submit_persistent_child_turn` →
      `context_overflow_recovery` → `_pause_for_context_overflow` (`test_mod05_*`, 3 cases).
- [x] `FRIC-04` — `hive_submit`'s evidence rejection and `_on_pre_verify` share one **turn-scoped**
      one-shot arm: the arm records the turn marker that was live when it was set and is dropped when the
      turn changes, so it suppresses only a duplicate nag in the same turn. The per-turn LRU key carries
      the same marker, so two turns that share a step attempt are no longer conflated
      (`test_fric04_arm_never_outlives_the_turn_that_armed_it`;
      `test_v23_production_hardening.py::test_v23_c4_reg_pre_verify_sqlite_only_and_retry_persistence`).
- [x] `FRIC-03` — a landed workspace write resets the loop-entropy failure streak for its own sessions
      only (`test_fric03_workspace_write_resets_the_loop_entropy_streak`).
- [x] `FRIC-05` — the 30-phrase natural opt-in corpus arms on launch phrasings and never on hyphenated
      package ids (`test_fric05_*`, 2 cases).
- [x] `FRIC-07` — 1.5s cross-sender coordinator wake coalescing that keeps `CTX-05`; priority directives
      are never swallowed (`test_fric07_*`, 3 cases).
- [x] `TOOL-06` — the dev server holding a lane's leased ports is reaped **before** the lease is released,
      at retire and at scope close. Reaping is now a pure function of the leased ports: a listener on a
      leased port or a `SWARM_PORT`/`SWARM_PORT_EXTRA`/`SWARM_DEV_URL` claim. Lane identity
      (`HERMES_SWARM_LANE_ID` / `SWARM_LANE_ID`) is deliberately *not* evidence on its own — every child
      carries it, so matching on it turned a retire sweep into "kill this lane's test runner" and made
      process attribution depend on whether a reap had run (the full-suite-only
      `test_v25_os_process_registry.py::test_two_concurrent_lanes_never_share_process_attribution`
      failure). Four cases, including
      `test_tool06_lane_identity_alone_is_never_evidence_for_a_kill`.
- [x] `OBS-09` — live write sites for `time_to_first_edit_ms` (once per step), `wasted_turn_ratio`
      (`(gate_blocks + submit_rejections) / max(1, turns)`), and `evidence_substituted_by_verdict` (a PASS
      bought with an independent verdict and no exit=0 evidence, idempotent per `(step, attempt)`). The
      last key was added to `_bus/scope_ops.SCOPE_METRIC_KEYS`, so the Board/HUD metric row carries it
      (`test_obs09_*`, 3 cases).
- [x] `HARN-01`/`HARN-02`/`CI-01`/`DOC-01` — `candidate_tree` never copies pytest's own temp roots, so a
      run without `--basetemp` cannot recurse into itself; no test reaches into the removed
      `threading.Timer._is_stopped`; `scripts/check_tool_namespaces.py` performs a real `9 + 7, 0
      collisions` check against a static bridge fixture and still fails on a collision;
      `scripts/verify_doc_truth.py` is true on this tree and is proven to fail on a stale
      `SCHEMA_VERSION` claim, a tag that exists claimed missing, a stale `§2` inventory and a stamp that
      is not a commit.
- [x] Full suite, no `--deselect`, no `--basetemp`:
      `python -m pytest packages/plugin/tests -q` → **`1713 passed, 17 skipped in 562.51s`**
      (Windows, Python 3.14.9, pytest 9.2.0).
- [x] Desktop contract: `node packages/desktop/build.mjs` → bundle byte-identical;
      `node packages/desktop/tests/surface.test.mjs` → `ALL CHECKS PASSED`.
- [x] CI truth gates in `.github/workflows/ci.yml` — `v28-*` branch trigger, Python `3.13`/`3.14` legs
      beside `3.11`, the namespace gate run with `--theirs` plus greps that fail on `SKIP` or a changed
      count, a `Doc truth` step running `scripts/verify_doc_truth.py`, and `fetch-depth: 0` on the two
      checkouts that run it (the stamp is an ancestor commit).
- [x] **CI caught one real gate defect on the first pushed run** (`49218382833`, six test jobs plus the
      docs job, all failing the same assertion): `docs/ARCHITECTURE.md: inventory is stamped 5e83f07,
      which is not a commit in this repository`. The stamp is the commit the inventory was measured at,
      so it is by definition the *parent* of the commit that carries it, and CI's default
      `fetch-depth: 1` cannot resolve an ancestor. The gate now reports that case as
      `outside this shallow checkout; cannot verify it here` and keeps failing a fabricated stamp in a
      complete repository (`test_doc_truth_cannot_call_a_shallow_ancestor_stamp_fabricated`, which
      builds a real `--depth 1 --no-local` clone), and both jobs that run the gate check out with full
      history.
- [x] **The new Python 3.14 CI leg found a timing assertion, not a code defect** (`49221541466`):
      `test_persistent_teammates_v71.py::test_scenario_a_persistent_lifecycle_find_or_spawn_and_concurrent_reserve`
      asserted `wake_count == 1` after a reuse-wake. A wake that loses the roster CAS is durably
      queued (`pending_wake = 1`, `wake_count` unchanged), so the old assertion measured which side of
      a race the machine landed on — it passed on 3.11 and 3.13 of the same commit and failed on 3.14.
      The case now asserts the contract ("claimed for exactly one wake": `wake_count + pending_wake ==
      1`), which still fails on a silent drop.
- [x] **The Windows leg then found a lying flag, not a timing flake** (`49224673537`):
      `test_cancel_stuck_thread_is_detached_and_releases_slot` failed on
      `record["roster_released"] is True` while every assertion about the roster row itself passed.
      `_release_abandoned_roster` returned True only when *its* `roster_park` call succeeded, so a
      transient `database is locked` (or a row the cancel path had already parked) reported "not
      released" for a row that was released. The flag is now the outcome — a row that is neither
      `active` nor `spawning` is released — and the case re-releases an already-parked row to pin it.
- [x] **The macOS leg exposed the other half of the same race** (`49227651015`): the same case then
      failed on `member.state != 'active'`, because abandonment is asynchronous (the record is
      published, then the row is parked on the detach path) and the test's connection could hold a WAL
      read snapshot from its earlier reads. The case now waits (5s) for both facts on a re-read
      snapshot, so a genuinely unreleased row still fails while the ordering of two writers does not.
- [x] CI run [`49234907483`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49234907483) at
      `63c94f7` — 8/8 jobs success: `ubuntu 3.11` `1701 passed, 29 skipped`, `ubuntu 3.13` `1701 passed,
      29 skipped`, `ubuntu 3.14` `1701 passed, 29 skipped`, `macos 3.11` `1702 passed, 28 skipped`,
      `windows 3.11` `1709 passed, 21 skipped`, plus `host doctor`, `desktop browser` and `docs
      consistency`. The three runs before it (`49218382833`, `49221541466`, `49227651037`) each found one
      real defect, listed above; no local-only `-n auto` or 3.11–3.13 run is claimed (this host has no
      `xdist` and no 3.11–3.13 environment with the plugin's dependencies installed).
