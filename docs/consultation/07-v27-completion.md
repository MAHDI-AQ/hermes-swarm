# v27.0.0 — Completion Report

**Subject:** `hermes-swarm` v27.0.0 "engine perfection" — five-wave delivery against
[`docs/consultation/v27.md`](v27.md).
**Release artifact:** annotated tag `v27.0.0`, object `08c9372b6972e7335b9dcf72afcb717d0ccdbb9d`,
peeled commit `5aad76d8494d0cd96eb57eee0ef50c8fe1e9065e` on branch `v27-engine-perfection`.
**Evidence cutoff for this report:** `03e994f` (post-tag documentation commit).
**Repository:** <https://github.com/MAHDI-AQ/hermes-swarm> (`origin`).
**Prepared:** 2026-12-14.

---

## 0. How to read this report

Three labels are used throughout, and they are not interchangeable:

| Label | Meaning |
|---|---|
| **verified in this review** | I re-ran or re-read the source myself during preparation: `git`, `gh run view`, the receipt JSON, `plugin.yaml`, the runtime constants. |
| **recorded** | A number or behaviour that exists only in `docs/v27/IMPLEMENTATION-LOG.md` with the command that produced it. I did not re-execute the 22-minute suite to re-derive it. |
| **asserted** | A claim made by a document, a tag message or a commit message that I could not reproduce, or reproduced and found different. Where a claim is wrong, it is called out in §6 rather than quietly repeated. |

This report also deliberately separates two things that are easy to conflate:

- **Tagged** — a git tag exists and points at a specific commit that CI measured. That is true here.
- **Complete** — every item in the governing plan is implemented with no deferral. That is *not* true
  here, by the release's own accounting. v27.0.0 is a tagged release with a named, small deferral set
  (§6), not a zero-deferral release.

Nothing in this report is a substitute for the implementation log. The log is the primary record; this
document is a review of it, including where it disagrees with the artifact.

---

## 1. Executive summary

**Verdict: the release artifact is real, reproducible and honestly bounded. The engine is materially
stronger than v26. It is not "perfect", and the project does not claim it is.**

Six findings, in order of what a reviewer should care about:

1. **The verification story holds up under independent read-back.** The tag object, its peeled commit,
   the CI run IDs and their per-OS counts, the SwarmBench receipt's 15/15 verdict, the sanitisation
   claim and the plugin surface counts (`9` tools / `18` hooks / `6` commands / `2` skills) all
   reproduce. I re-read the raw GitHub job logs rather than trusting the prose, including the desktop
   counts that the tag message got wrong.

2. **The verification layer is the substantive change.** v27's centre of gravity is that `verified`
   now means "an independent judge executed the candidate tree, not a stale `project_root`". Wave 2
   installs a detached inspection worktree per judge (`VER-01`), a combined-tree oracle gate before
   `project_root` moves (`VER-02`), structured retry briefs (`VER-08`), a strict review quorum that
   cannot converge past an unresolved veto (`TOPO-05`), and profile verification modes that genuinely
   require two distinct judges for `dual_*`/`cross_*` (`VER-07`). Two of those are proven end-to-end in
   SwarmBench row 11, which is the strongest single piece of evidence in the release.

3. **Defects were fixed at the level where they can recur.** `hive_submit` no longer swallows a
   worktree commit failure (`PROJ-08`): a simulated git failure returns typed `worktree_commit_failed`
   with a `next=` hint, and row 14 asserts the step stays un-done and the edit survives. Version/help
   probes no longer count as verification evidence (`VER-03`). Same-repo dual tabs take an atomic
   workspace lock (`LIFE2-02`), and a fork now branches from the historical 40-hex commit instead of
   `HEAD` (`SILENT-06`) — both proven by row 13.

4. **Four items are deferred on purpose, and they are the four that touch the turn loop.** `FRIC-03`
   (loop-entropy false positive on legitimate reruns), `FRIC-04` (`_on_pre_verify` vs `hive_submit`
   double bounce), `FRIC-05` (opt-in classifier false negatives), `FRIC-07` (coalesce multi-worker
   wakes) plus the live caller that would let `MOD-05` reshape a step mid-turn. The classifier for
   `MOD-05` exists and is tested; nothing calls it from a child-turn exception path. This is a
   coherent, defensible decision — these are behaviour changes in the hot loop, not additive surface —
   but it means the "agent experience" wave is not 100% of its own scope.

5. **Two statements in the release artifact are factually wrong, and one of them is a hard invariant.**
   (a) The tag message says "97 surface checks"; the desktop job prints **138**. This is corrected in
   `03e994f` and in `docs/v27/README.md`, and the tag object was deliberately left unedited — a
   reasonable choice, documented, but it means the artifact and the docs disagree permanently.
   (b) The tag message and the v27 README's *hard invariant* table both say persistence moved
   **`9 → 10`**. It did not: `SCHEMA_VERSION` is `9`, and `store_schema.py` is byte-identical to
   `v26.0.0`. No migration was needed (v27 stored its new state in `runtime_kv`, `steps.status` and
   existing JSON columns), so the code is right and the document is wrong. This is not a runtime
   defect; it is a truth defect in the governing document and in the tag, and it should not be
   inherited by v28.

6. **"No CI run of its own" appears three times and is disclosed each time.** Wave 2C, Wave 4's
   landing commit `5762499`, and Wave 5A's tree have no run at their own SHA. Every subsequent run
   includes those trees, and the log says so instead of implying per-commit coverage. This is honest
   but it is a real coverage shape to fix in v28 (§9, Q7).

| Question | Answer |
|---|---|
| Is there a released artifact? | Yes — annotated tag `v27.0.0`, pushed and read back on `origin`. **No GitHub Release object and no marketplace listing.** |
| Does the tagged tree pass its own gates? | Yes — CI `49189565557`, six jobs, all `success` (verified). |
| Is SwarmBench green? | Yes — 15/15 `PASS`, `316/316` checks, `production_gaps_open: 0` (verified from the receipt). |
| Is every planned item implemented? | No — 4 friction items + 1 live caller deferred, plus smaller residuals in §6. |
| Is the receipt free of personal data? | Yes — redaction sidecar on every record; a scan of all 17 archived JSON files found zero host paths, zero usernames, zero credential-shaped tokens (verified). |
| Is v27 "perfect"? | No, and the release notes do not say so. It is tagged and reproducible, with a named deferral set. |

---

## 2. Release artifact and commit chain

### 2.1 The tag

```bash
$ git cat-file -t v27.0.0
tag
$ git rev-parse v27.0.0
08c9372b6972e7335b9dcf72afcb717d0ccdbb9d
$ git rev-parse 'v27.0.0^{commit}'
5aad76d8494d0cd96eb57eee0ef50c8fe1e9065e
$ git ls-remote --tags origin 'refs/tags/v27.0.0*'
08c9372b6972e7335b9dcf72afcb717d0ccdbb9d    refs/tags/v27.0.0
5aad76d8494d0cd96eb57eee0ef50c8fe1e9065e    refs/tags/v27.0.0^{}
```

All four lines verified in this review. The object is annotated (it carries a tagger and a message),
the peeled commit is the release commit, and the remote holds the same object — so the tag was not
recreated locally after the fact.

`git describe --tags --always --dirty` on the tagged tree prints `v27.0.0` with no `-dirty` suffix,
which is what makes the receipt's `git_describe` meaningful rather than decorative.

### 2.2 Commit chain

The chain from branch cut to documentation head, with the diffstat each commit actually carries
(verified with `git show --shortstat`):

| Commit | Date | Subject | Files | +/− |
|---|---|---|---:|---|
| `2f502a2` | 12-13 | feat(v27): wave 1 — test foundation | 19 | +1,026 / −211 |
| `4bdf1fe` | 12-13 | feat(v27): wave 2a/2b — judge ground truth, anti-gaming | 14 | +3,237 / −73 |
| `02a22c3` | 12-13 | feat(v27): wave 2c — blinding, review quorum, pack oracles | — | — |
| `17166c6` | 12-13 | feat(v27): wave 3.1–3.3 — wake inbox, cold-chat diet, tool universality | — | — |
| `049236d` | 12-13 | feat(v27): wave 3.4 — topologies, project shapes, workflows, resilience | 25 | +6,601 / −203 |
| `c38fd4c` | 12-13 | docs(v27): record 3.4 CI run and the honest deferrals | — | — |
| `5762499` | 12-14 | feat(v27): wave 4 — lifecycle, CLI parity and cockpit | 57 | +11,230 / −611 |
| `07026e2` | 12-14 | feat(v27): wave 5a — bench rows 11–15, receipts, retention test | 29 | +5,285 / −66 |
| `85610c6` | 12-14 | fix(v27): wave 5a — redact host paths, regenerate | — | — |
| `7e8f0ec` | 12-14 | test(v27): receipt roll-up skips a `-k` selection that ran nothing | — | — |
| `b5b3f69` | 12-14 | release(v27): prepare `27.0.0` — lockstep, docs, CI gates | 24 | +387 / −102 |
| **`5aad76d`** | 12-14 | fix(v27): durable wake on lost roster CAS + LaneDetail pill self-trim | 5 | **+404 / −12** |
| `ec91377` | 12-14 | release(v27): tag `v27.0.0` and archive the tagged-run receipt | 20 | +2,396 / −97 |
| `03e994f` | 12-14 | docs(v27): correct desktop counts to 138 SSR + 135 Chromium | 2 | +17 / −4 |

Two structural observations a consultant should make explicitly:

- **The tag sits on a five-file fix commit, not on the release-prep commit.** `b5b3f69` is the
  "release prep" (lockstep, docs, CI gates); `5aad76d` is a small behavioural fix (durable wake after
  a lost roster CAS; a LaneDetail activity-pill self-trim) that landed *after* prep and *before* the
  tag. That is fine — the tag measured the tree it points at — but it means the prep commit's own CI
  result (`49172018320`, 5/5) is not the tagged tree's result. The tagged run (`49189565557`) is, and
  it is six jobs because prep added the `desktop-browser` job.
- **`ec91377` is post-tag content.** The tag-and-receipt commit is a *descendant* of the tag, so the
  tagged tree does not contain its own receipt. The receipt's `tag_commit` names `5aad76d`, which is
  correct, but a reviewer cloning at the tag will not find it — they must read `ec91377` or later.
  This is disclosed in the log's 5A residual caveat ("a receipt cannot contain its own commit") and is
  worth knowing before someone reports the receipt as "missing at tag".

---

## 3. v27 scope and the five-wave map

### 3.1 Discovery base (verified)

`docs/v27-discovery/summary-scorecard.json`, frozen at `dfa85db` on the `v26.0.0` tag:

| Classification | Count |
|---|---:|
| `FRICTION` | 44 |
| `HALF_WIRED` | 30 |
| `SILENT_BUG` | 19 |
| `MISSING` | 7 |
| **Actionable subtotal** | **100** |
| `SOLID` (must not regress) | 20 |
| **Total entries** | **120** |

The 20 `SOLID` IDs are enumerated in the scorecard and reproduced in
[`docs/v27/README.md`](../v27/README.md); the plan's directive was that all 20 keep both their
behaviour and their existing test. That is an assertion of the wave process, not something I
re-derived case by case — see §11.

### 3.2 Wave map

| Wave | Theme | Findings in scope | Landing commits | CI at its own SHA? | Status |
|---|---|---|---|---|---|
| **1** | Test-suite acceleration, determinism | `SIMP-09`, `FRIC-08`, report 4 `G4` | `2f502a2` | Yes — `49091393606`, 5/5 | `done` |
| **2** | Ground-truth verification, anti-gaming | `VER-01`–`VER-10`, `CTX-08`, `CTX-09`, `PROJ-06`, `PROJ-08`, `MOD-10`, `TOPO-05`, `SILENT-03` | `4bdf1fe` (2A/2B), `02a22c3` (2C) | 2A/2B yes (`49100718766`, 5/5); **2C no** | `done` (2C local-only) |
| **3** | Agent experience: tools, topology, context, models, friction | `TOOL-01`–`TOOL-10`, `TOPO-02/03/06/07/08/10`, `PROJ-02/05/07/09/10`, `MOD-02/04/05/06/09`, `CTX-01`–`CTX-07`, `CTX-10`, `FRIC-01`–`FRIC-10`, `SILENT-03` | `17166c6` (3.1–3.3), `049236d` (3.4) | Yes for 3.1–3.4 — `49137394440`, 5/5 | `done` (4 friction items deferred) |
| **4** | Lifecycle, silent bugs, CLI parity, Cockpit | `SILENT-01`–`SILENT-09`, `LIFE2-02/03/05/07/08/09/10`, `UX-01`–`UX-10`, `OBS-02`–`OBS-10`, `SIMP-03`, `SIMP-07` | `5762499` | **No** — first covered by `49172018320` @ `07026e2` | `done` (local-only) |
| **5** | SwarmBench 10→15, CI parity, release | bench rows 11–15; `.github/workflows/ci.yml`; release docs | `07026e2`, `85610c6`, `b5b3f69`; tag `5aad76d` | Yes — `49172018320` (5/5), then `49189565557` (6/6) at the tag | `done` |

The order was enforced: each wave's exit condition is recorded before the next wave's row gains
evidence. The one place the ordering is soft is Wave 4's local-only status, which is disclosed in the
row itself rather than papered over.

---

## 4. What shipped, wave by wave

### 4.1 Wave 1 — test foundation (`SIMP-09`, `FRIC-08`, `G4`)

**Problem:** the suite was too slow to be a per-wave gate (~22 minutes), and worktree fixtures spawned
4–6 `git` subprocesses per test, so agents timed out instead of running it.

**What changed:**

| Module | Behaviour |
|---|---|
| `packages/plugin/tests/conftest.py` | Audited and reset every module global that leaked across tests: `_RUNTIME_CONFIG`, `_KNOWN_COLD_SESSIONS`, `_SUSPENDED_SCOPES`, `_ACTIVE_LANES`, the `subprocess.Popen` monkeypatch, `_POOL` SQLite handles, `EVENT_HUB` subscribers, `HERMES_HOME`/`HERMES_SWARM_DB_PATH`. |
| `packages/plugin/tests/_gitkit.py` | New worker-scoped golden git repository: `git init` + user config + base commit once, cloned per test by filesystem copy. |
| `packages/plugin/_runner/worktrees_git.py` | `git submodule status` / `submodule update` skipped when `.gitmodules` is absent — saves 1.2–1.9 s per worktree spawn on Windows. |

**Pinned by:** `test_v27_wave1_test_foundation.py` (13 tests) incl.
`test_golden_template_spawns_zero_git_processes_per_copy` and both submodule no-op tests. Order
independence is additionally proven by running the suite under `pytest -n 4`.

**Honest gap:** no pre-Wave-1 full-suite timing exists on this branch (it was cut from a docs-only
commit), so **no speed-up delta is claimed**. Only the *after* numbers exist: `1343 passed, 21 skipped
in 459.00s` on Windows CI at `2f502a2`, and `1407 passed, 17 skipped in 165.15s` under `-n 4` on the
Wave 2 tree. A consultant should read that as "fast enough to gate on", not "10× faster".

### 4.2 Wave 2 — ground-truth verification and anti-gaming

This is the wave that changes what the word `verified` means.

| Finding | Module(s) | Behaviour change |
|---|---|---|
| **`VER-01`** (P0) | `_runner/worktrees_handback.py` (`bind_judge_workspace`, `provision_judge_worktree`), `_runner/spawn.py`, `_tools/spawn.py`, `_hooks/pre_tool.py` | One shared binding helper for cold spawn, warm wake and judge dispatch. A `can_judge` member is launched in a **detached read-only worktree at the candidate SHA**, hydrated for tests, with read-path virtualization so `read_file("/project/…")` resolves inside it while write guards stay read-only. |
| **`VER-02`** (P1) | `_runner/worktrees_handback.py` (`verify_integrate_tree`, `_record_integration_evidence`) | With ≥2 contributing writer branches, the scope's oracle runs **inside the `integrate` worktree before** `project_root` moves. Failure records `integration_test_failed`, reopens `closing → open`, and does not touch the project root. Evidence is bound to `meta.verified_tree_sha`. |
| **`VER-06`**, **`CTX-09`** (P1) | `_runner/work_packet.py` (`resolve_review_tree`, `bounded_unified_diff`, `test_integrity_findings`, `_strip_commit_prose`) | Judge packets carry base SHA, candidate SHA, a budget-scaled unified diff, and a `[TEST INTEGRITY WARNING]` banner when a writer deleted assertions or added `skip`/`xfail`/`.only`. |
| **`VER-03`** (P1) | `_bus/verification.py` (`is_non_evidence_cmd`, `is_verification_runner_cmd`), `_hooks/post_tool.py` | `--version`/`-v`/`--help`/`--collect-only`/`--dry-run`/trivial `-c "print(…)"` are no longer evidence; `gate_eval` demands a real runner or a passing oracle artifact. |
| **`PROJ-08`** (P1) | `_tools/submit.py` (`_land_worktree_commit`, `_commit_remediation`), `_runner/worktrees_git.py` (`MAX_SINGLE_FILE_COMMIT_BYTES`, `_strip_oversized_notebook_outputs`) | The `except Exception: logger.warning` swallow is gone: a commit failure returns `_fail(error_code="worktree_commit_failed", next=…)`. Binary/dataset files > 25 MiB are refused; oversized notebook base64 output is stripped. |
| **`MOD-10`** | `_tools/submit.py` (`_validate_contract_requirements`) | `verdict_data` / `structured_output` container keys are kept when flattened, so `required_fields: ["verdict_data"]` validates. |
| **`CTX-08`** | `_runner/work_packet.py` (`_blinded_builder_scope`, `_compact_packet_facts`), `_tools/messaging.py` (`_blinded_judge_maker_sessions`) | A blinded packet withholds the maker's rationale/decision facts, maker `info` commentary and commit bodies, while keeping contract, acceptance criteria, diff and checks. |
| **`TOPO-05`** | `_bus/reviews.py` (`review_vote`, `scope_review_gate`), `_bus/verification.py` (`review_blockers`) | A review cannot converge on `{approve:1, of:2}` while another assigned reviewer holds `request_changes`; `scope_close` refuses while any review is `open`/`changes_requested`/`escalated` (unless `force=True`, which lands `verified=False`). |
| **`VER-07`** | `_bus/profiles.py` (`is_dual_judge_mode`, `verification_contract`), `_bus/verification.py` (`step_verification_requirement`) | `dual_*`/`cross_*` profiles and high-risk steps genuinely require two **distinct** independent PASSes; any independent FAIL vetoes the attempt. |
| **`VER-08`**, **`VER-09`** | `_bus/verification.py` (`format_retry_directives`, `needs_info_*`), `_runner/work_packet.py` | A FAIL's `failed_checks`/`falsifier` become a numbered brief leading the next packet. A judge `needs_info` becomes an artifact, reaches the builder as a priority steer, and the builder's next `done` returns it to that judge. |
| **`PROJ-06`**, **`VER-10`**, **`VER-05`**, **`SILENT-03`** | `domain_packs.py` (`oracle_specs`), `_oracles/builtins.py` (`run_pack_checks`), `_oracles/visual.py` (new), `_policies/config.py` | Non-software packs declare executable oracles (citation count, reference format + local resolution, table/numeric consistency, required sections). `require_visual_qa` has a real reader and a headless renderer (Playwright, else Chrome/Chromium/Edge) that fails on uncaught page errors and fills `base_url`/`prev_url`/`after_url`. |

**Pinned by:** 111 tests across `test_v27_wave2a_judge_ground_truth.py` (11),
`test_v27_wave2b_ground_truth.py` (51), `test_v27_wave2c_blinding_quorum.py` (14),
`test_v27_wave2c_domain_visual_oracles.py` (22), plus 13 in the Wave 1 file — and end-to-end by
SwarmBench row 11.

**Documented caveats (deliberate, pinned, not holes):**

- A veto arriving after a review converged is refused ("resolve first for next round") rather than
  silently flipping a settled review.
- `needs_info` is stored as `type='note'` with `meta.kind='needs_info'`, because `ARTIFACT_TYPES` is a
  schema contract a plugin does not extend mid-major. Board views filtering by artifact `type` see a
  note, not its own category.
- `step_qa_gate` still lets a non-self PASS stand in for exit-0 command evidence (`evidence_ok or
  verdict_ok`), and in dual/cross profiles the gate is verdict-only. Defensible — the judges' PASS is
  the evidence — but it means "no command output" is not, by itself, a blocker once the required
  independent judges have signed.

### 4.3 Wave 3 — agent experience

| Finding | Module(s) | Behaviour change |
|---|---|---|
| **`CTX-05`** (P0) | `_runner/wake_steer.py` (`render_wake_inbox`, `_is_priority_directive`) | Every `steer`/`need_decision`/`contract`/`verdict` and every direct owner order is rendered in full and in order; `info` fills the remaining 20-message budget; an explicit `(+N older info posts omitted)` line is appended; `last_wake_seq` advances only over rendered ids and stops below any directive it could not render. **This is the single most user-visible fix in v27** — a human steer can no longer be buried by board chatter. |
| **`CTX-03`** | `_hooks/pre_llm.py` (`_compaction_worker_rearm_lines`) | After compaction, a worker is re-armed with step id/status/attempt, role, worktree vs workspace root, allowed paths, acceptance/evidence commands and packet constraints — placed before plan and claims so a long plan cannot truncate it. |
| **`CTX-01`**, **`CTX-10`**, **`FRIC-01`** | `schemas.py`, `__init__.py` (`EAGER_HIVE_TOOL_NAMES`, `_cold_boot_has_bus_state`) | Schema prose trimmed while keeping every tool/action/property; only `hive_scope` is eager when the host supports deferral; boot reconciliation skipped when no partition DBs exist. |
| **`TOOL-01`**, **`TOOL-08`** | `_policies/profiles.py`, `_policies/capability.py` (`resolve_child_toolsets`, `inherited_mcp_toolsets`) | Every role profile carries `skills`; a parent's live `mcp-*` servers follow the child by default; only an explicit `toolsets=[…]` narrows them. |
| **`TOOL-02`**, **`TOOL-03`**, **`TOOL-04`** | `_policies/capability.py` (`tool_verb_verdict`, `is_workspace_write_entry`, `workspace_write_targets`), `_hooks/pre_tool.py`, `_hooks/post_tool.py`, `_guard/storage_paths.py` | Token-segmented read verbs classify `mcp__jira__jql_search` as a read; a mutating segment outranks a read segment; `readOnlyHint` outranks both. One write predicate is consulted by guard, pre-hook and post-hook, so an MCP file writer is claim-checked, virtualized and invalidates evidence like a host edit. Structured verifiers (browser run, asserting `execute_code`, read-only MCP runner) record `git_tree_sha`-bound evidence without a shell. |
| **`TOOL-07`** | `_runner/proc_tree.py` | The `if len(_ACTIVE_LANES) == 1` guess is **deleted**. Attribution requires positive evidence: thread lease, lane `ContextVar`, or `HERMES_SWARM_LANE_ID`. Cron jobs and other plugins can no longer be blamed on a lane. |
| **`TOOL-09`** | `_runner/cancel_steer.py` | A cancelled runner thread still wedged past `HUNG_THREAD_DETACH_S` is detached, its leaf slot and roster row released, and reported in `abandoned_threads`. |
| **`TOOL-10`** | `_runner/host_adapter.py` (new) | The host surface is declared once behind five seams (`ChildRunner`, `SessionPersistence`, `ToolRegistry`, `DaemonExecutor`, `EventSink`) with a signature guard, so a host rename degrades one capability instead of raising inside a cancel path. |
| **`TOPO-03`**, **`TOPO-02`** | `_runner/work_packet.py`, `_bus/steps.py` | A fan-in step gets a budget-capped digest of what its prerequisites produced; race candidates are compared blinded and the winner maps to its branch. |
| **`TOPO-06`**, **`TOPO-07`** | `_bus/scope_ops.py`, `_bus/steps.py`, `_hooks/*` | A child scope merges onto the **parent** `integrate` branch, never `project_root`. Step/scope pause is persisted in SQLite and honoured by runner, close gate, claim path and watchdog — replacing the RAM-only `_SUSPENDED_SCOPES`. |
| **`TOPO-10`**, **`TOPO-08`** | `_bus/*` workflow catalogue, `_runner/outer_loop.py` | Six built-in templates (`tdd`, `bugfix-fast`, `security-audit`, `map-reduce`, `race-best-of-3`, `research-brief`) plus `.swarm/workflows/<name>.yaml`; a template recorded at `open` is what a later launch without `workflow=` plans, so the two entry points cannot disagree about DAG shape. `P3` chains builder submit → verifier on the builder's tree → verified close in three turns. |
| **`PROJ-02`**, **`PROJ-07`**, **`PROJ-09`**, **`PROJ-10`** | `_runner/spawn.py`, `_runner/worktrees*.py`, `_guard/paths.py`, `_runner/shadow_git.py` | Unborn `HEAD` gets a shared baseline commit + shadow repo; pre-dirty tracked edits ride along under a `human:external` baseline; nested sub-repos are resolved per lane; hydration junctions `node_modules`/`vendor`/`target`/`.gradle` and copies `.worktreeinclude` test env read-only. |
| **`MOD-02`**, **`MOD-04`**, **`MOD-06`**, **`MOD-09`** | `_tools/common.py`, `_watchdog/discovery.py`, `_runner/hermes_bridge.py` | Malformed args raise typed errors instead of silent `{}`/`0`; a `thinking` phase gets the 300 s heartbeat; token/turn ceilings resolve and clamp; stale thinking blocks are stripped only on a provider switch and a warm child is rebuilt on model change. |
| **`CTX-04`**, **`CTX-06`**, **`CTX-07`**, **`FRIC-02`**, **`FRIC-08`**, **`FRIC-09`** | `_runner/work_packet.py`, `_bus/playbooks.py`, `_runner/outer_loop.py`, `_watchdog/sweep.py` | One batching rule and one QA taxonomy; `facts_fts`-ranked memory; the Reflexion loop closes (`promote_eligible_rules` on verified close, `record_rule_outcome` on verdicts); recoverable failures name the exact next call; the next pending lane's worktree is pre-warmed; a `waiting` step whose assignee is gone is revived. |

**Deferred from this wave (see §6):** `FRIC-03`, `FRIC-04`, `FRIC-05`, `FRIC-07`, and the live
`MOD-05` caller. The log's rationale is that these are turn-loop behaviour changes, not additive
surface, and shipping them half-wired would be worse than not shipping them.

### 4.4 Wave 4 — lifecycle, CLI parity, cockpit

| Finding | Behaviour change |
|---|---|
| **`SILENT-01`** | A malformed `config.yaml` is a typed `parse_error` with line/column (never a silent `{}`); an absent file is `ok`. Bounded `record_internal_warning` counters ride `/state` and the support bundle. |
| **`SILENT-06`** (P1) | Artifacts/events store a real 40-hex `git_commit_sha` alongside the 16-hex tree fingerprint. `fork_scope_from_seq` records it as `git_base_sha` and **every** `provision_worker_worktree` call site resolves through `worktree_base_sha`, so a fork branches from the historical commit, not `HEAD`. |
| **`LIFE2-02`** (P1) | `workspace_locks` lives inside `session_lineage.db` with `state`/`owner_pid`/`boot_epoch_id`/`acquired_ts`, so a second tab on the same repo always hits the `attach`/`queue`/`isolated_branch` guard even if the best-effort catalog sync fails. |
| **`SILENT-04`** (P1) | The outer loop closes a converged round, honours cost/epoch caps, always stores `morning_digest`, and advances through the same `epoch_close` → breakers → `epoch_start` primitives the CLI uses. The round fence resolves same-tick ties by step creation order against a `runtime_kv` marker — a clock epsilon was tried and rejected because it let a duplicate `subagent_stop` + `hive_submit` advance a third epoch. |
| **`SILENT-02/05/07/08/09`** | Worktree rows written through one helper (bus-relative, reconciled to `missing`); a paused pod is never nudged or woken; `scope.*`/`escalation.*`/`board.post` survive queue pressure and a real loss emits `resync`; `roster.tip_session_id` keeps its `step:<id>` claim holders; the pool has a global LRU cap and a cross-thread shutdown close. |
| **`LIFE2-05/07/03/08/09/10`** | An unresolvable host `state.db` **keeps** the partition (age alone is not proof the parent chat is gone) and prunes only blobs — a deliberate behaviour inversion from the old unsafe rule, with the old test rewritten rather than deleted. A vanished `project_root` pauses once as `paused_workspace_missing` and self-clears. `/swarm resume` and `reopen` rebase clean warm worktrees (dirty ones reported and left intact). Merged `refs/heads/swarm/*` branches are GC'd inside the retention window. |
| **`UX-03`** (P1), **`UX-05`**, **`UX-06`** | `/swarm-goal <new goal>` re-aims in place (anchor rewritten, finished work kept, unstarted steps skipped, one pinned `[Course Correction]` steer) and only opens a campaign with `--rounds`/`--campaign`. `/swarm reply|approve|reject|fork|retire|nudge|pin|pod` all resolve from the terminal; a plain chat reply clears a single `needs_you`. **No "answer it in the Desktop panel" dead ends remain** — pinned by `test_no_desktop_dead_ends_remain_in_command_copy`. |
| **`UX-01/02/07/08/09/10`** | "Rounds" replace "epoch" in user copy, phases become badges; launch prints progressive phase lines; the close summary names paths, checks, cost and next steps; notifications root at the owner session and are keyed on `(root_swarm_id, transition, seq)`; `dir="rtl"` is applied dynamically with code/diff islands pinned `direction:ltr`; settings is a real component with Save/Reset. |
| **`OBS-05`**, **`SIMP-03`** | `status.waiting_reason` is a structured enum (`capacity_queued`, `rate_limit_cooldown_Xs`, `awaiting_verdict_on_step`, `awaiting_human_decision`, `pod_paused`, `provider_paused`, `workspace_missing`) rendered prominently whenever `members_active == 0`. |
| **`OBS-02/03/04/06/07/09/10`**, **`SIMP-07`** | Monotonic `rev`/`board_head_seq` ordering in `mergeStatePatch`; responsive breakpoints at `<480px`/`<720px`; hunk windowing and binary/rename cards in `FilesTab`; partial token estimates flushed on cancel; `/flamegraph` learns `any`/`quorum`/`on_fail` edges and retry spans; `scope_metrics_json` recorded per scope; every tab and canvas wrapped in an `ErrorBoundary` with a Reload card; `build.mjs` wraps each of 29 ES modules in an IIFE so helper names cannot collide. |

**Integration notes worth a reviewer's attention** (all recorded, all behaviour-relevant):

- `worktree_register`/`worktree_mark_cleaned`/`worktree_list` were drifting between `scope_ops` and
  `campaigns_audit`; the three now have one owner, keep the positional `wt_path`, and are marked
  `PUBLIC_COMPAT_API`. This was a real latent `TypeError` on the documented public call.
- `LIFE2-05` changed behaviour on purpose (keep the partition, prune only blobs) and the test that
  pinned the old unsafe rule was rewritten, with the reason in the log. That is the correct way to
  change a pinned behaviour, and it is called out rather than buried.
- A local harness landmine is documented, not fixed: `test_v25_ops_recovery.candidate_tree` copies
  `REPO_ROOT`, which recurses when pytest's temp base lands inside the checkout. Every full-suite
  number was produced with `--basetemp` outside the checkout. The durable fix (ignore `pytest-of-*` in
  that test) is deferred as a harness item — it does not affect CI, but it does affect a local
  contributor who runs the default command.

### 4.5 Wave 5 — bench, CI parity, release

**Bench rows 11–15** (each ~26–41 assertions, all green in the tagged receipt):

| Row | Proves | Checks |
|---|---|---:|
| 11 | `VER-01` + `VER-02`: the same pytest invocation exits 0 in the detached inspection worktree and non-zero on untouched `project_root`; a semantic conflict between two individually-green lanes fails the combined-tree oracle, `project_root` HEAD is byte-identical afterwards, `integration_evidence.ok == false` is bound to the tested tree SHA, scope reopens, refinery reconciles, close verifies. | 41 |
| 12 | `CTX-05` + `CTX-08`: one `steer` survives **thirty** `info` posts (rendered, watermark honest, `(+11 older info posts omitted)`), and the next turn obeys it; a `@critic` brief carries `Blinded review:` but not the maker's decision fact or `info` post; `hive_inbox` reports `hidden_maker_posts`. | 28 |
| 13 | `SILENT-06` + `LIFE2-02` + `SILENT-04`: fork base is v1's 40-hex SHA while `project_root` is at v2 and the fork's worktree holds v1 bytes; a second tab gets the typed collision choice, `queue` refuses `repo_busy`, two threads produce exactly one holder; two-round campaign advances Round 1 → 2 with a digest and stops at the cap. | 31 |
| 14 | `TOOL-01` + `TOOL-06` + `PROJ-08`: child keeps `skills` + both parent `mcp-*` servers with `inherited_mcp` reported; `SWARM_PORT`/`SWARM_PORT_EXTRA` bind on loopback and appear in the packet; a simulated commit failure returns `worktree_commit_failed` + `next=`, step un-done, edit intact, resubmit succeeds. | 26 |
| 15 | `UX-03` + `UX-05` + `UX-06`: `/swarm-goal` re-aims, `/swarm approve #id` resolves Tier-3 with an operator receipt, `/swarm reply` clears `needs_you` — with no `ctx.rest`/`ctx.socket` and no desktop module imported. | 27 |

**Receipt privacy (`redact.py`, new).** The first committed receipt carried absolute local paths in
five encodings — a privacy leak in a file that lives in git forever, and a receipt no other host could
reproduce. Redaction is **shape-based, not environment-based** (an env-rooted sanitiser would have
relabelled the repo as `<tmp>` when the sandbox redirects temp into the checkout), applied at three
serialisation points (`record.build_record`, `record.write_record`, `runner.write_receipt`), with a
sidecar `swarmbench.redaction = {version, home, temp, user}` on every record. Pinned by 21 tests in
`test_receipt_redaction.py` plus `test_records_carry_no_host_paths_or_usernames`.

**CI parity.** `v27-*` added to push triggers; a `Tool namespace gate` step on all three matrix OSes;
a new `desktop-browser` job that installs the repository's own dev-only Playwright/React harness,
runs `browser_verify.mjs` and uploads screenshots; `host-doctor` fixed to set `HERMES_HOME`, resolve
the binary explicitly, keep stderr and exit `1` when the version cannot be read.

---

## 5. Verification evidence

### 5.1 CI runs

Every run below was read back with `gh run view <id> --json jobs` during this review and its per-job
conclusions matched the count.

| Run | SHA | Jobs | Result |
|---|---|---:|---|
| [`49091393606`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49091393606) | `2f502a2` | 5 | 5/5 success — Wave 1 |
| [`49100718766`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49100718766) | `4bdf1fe` | 5 | 5/5 success — Wave 2A/2B |
| [`49137394440`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49137394440) | `049236d` | 5 | 5/5 success — Wave 3 |
| [`49172018320`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49172018320) | `07026e2` | 5 | 5/5 success — Wave 5A tree |
| [`49189565557`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49189565557) | **`5aad76d`** | **6** | **6/6 success — the tagged tree** |
| [`49192119733`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49192119733) | `ec91377` | 6 | 6/6 success — tag + receipt commit |

### 5.2 The tagged run, job by job

Read from the run's own step logs (`gh run view 49189565557 --log`), not from the prose:

| Job | Evidence printed | Verified |
|---|---|---|
| `ubuntu-latest · python 3.11` | `1668 passed, 29 skipped` in 210.20 s | ✅ |
| `macos-latest · python 3.11` | `1669 passed, 28 skipped` in 363.06 s | ✅ |
| `windows-latest · python 3.11` | `1676 passed, 21 skipped` in 584.25 s | ✅ |
| (collection) | `1697 tests collected` | ✅ |
| Desktop SSR (all three OSes) | `138` lines beginning `ok`, of which `12` name `LaneDetail` | ✅ counted |
| `desktop browser` | `135` lines beginning `ok`, then `ALL BROWSER VERIFICATION CHECKS PASSED` | ✅ counted |
| Install + verify (in-job) | `verify: OK (version=27.0.0, files=165, skills=['swarm', 'swarm-cooperation'])` | ✅ |
| `host doctor` | `manifest: hermes-swarm 27.0.0 (standalone)` / `OK: runtime discovery, manifest parsing, import, and registration passed` / `registrations: 9 tool(s), 18 hook(s)` | ✅ |
| `docs consistency` | `canonical version: 27.0.0 (desktop: 27.0.0)` / `docs consistency: OK` | ✅ |
| Tool namespace gate (each OS) | `SKIP bridge not installed; verified 9 hive_* tools are namespaced` | ✅ — and see §6.4 |

The `1697` collected vs the three OS pass counts reconcile: `1668 + 29 = 1697`, `1669 + 28 = 1697`,
`1676 + 21 = 1697`. The skip delta is platform-specific and expected (Windows skips fewer
platform-specific cases). This arithmetic consistency is the strongest single signal that the counts
are real rather than transcribed.

### 5.3 SwarmBench receipt audit

`docs/v27/receipts/swarmbench-v27.0.0-5aad76d.json`, read in this review:

| Field | Value |
|---|---|
| `tag` | `v27.0.0` |
| `tag_commit` | `5aad76d8494d0cd96eb57eee0ef50c8fe1e9065e` |
| `commit` | same SHA |
| `git_describe` | `v27.0.0` (no `-dirty`) |
| `generated_at` | `2026-12-14T01:24:23Z` |
| `host` | `{"platform": "win32", "python": "3.14.9"}` |
| `suite` | `scenarios_total: 15, passed: 15, failed: 0, all_passed: true, production_gaps_open: 0` |
| `rows` | 15, every `status: PASS` |
| checks | `316 / 316` passed (18, 18, 14, 19, 15, 10, 21, 15, 19, 14, 41, 28, 31, 26, 27) |
| `production_gaps` | `[]` on **every** row |
| `plan_rows_covered` | 1–15 |
| `records` | 15 embedded |

The `tag_commit` being non-empty and equal to `commit` is the specific thing that distinguishes this
receipt from the pre-tag one (`…-wave5-07026e2.json`, `tag_commit: ""`). Both are kept: the pre-tag
receipt is the proof of the tree that was measured before the tag, the tagged receipt is the proof of
the tagged tree. `test_archived_receipt_matches_the_committed_records` had to learn that there are now
two, and it was rewritten to require that **exactly one** receipt claims the sidecar tree — so a stale
*live* receipt still fails.

### 5.4 Desktop

| Gate | Where it runs | Result |
|---|---|---|
| Bundle build | matrix (3 OSes) + `desktop-browser` | `v27.0.0` from 29 modules, `node --check OK` (recorded) |
| SSR surface contract | matrix (3 OSes) | `138` `ok` checks, `12` of them `LaneDetail` (verified) |
| Headless Chromium | `desktop-browser`, ubuntu only | `135` `ok` checks, `ALL BROWSER VERIFICATION CHECKS PASSED` (verified) |
| Wave 4C desktop unit checks | locally + suite | 45 checks (recorded) |

The Chromium count moved from `123` at the 5B run to `135` at the tagged run, consistent with the
`5aad76d` LaneDetail addition. That movement is benign but worth noting: a "checks" number in this
project is a moving target, which is exactly why the receipt — not prose — is the record.

### 5.5 Install and host doctor

Both run inside CI, in a throwaway `HERMES_HOME`, with no host mutation:

```
files: would copy …/packages/plugin -> …/plugin-home/plugins/hermes-swarm
config: would enable hermes-swarm in …/plugin-home/config.yaml
verify: OK (version=27.0.0, files=165, skills=['swarm', 'swarm-cooperation'])
Plugin Doctor: …/plugin-home/plugins/hermes-swarm
  manifest: hermes-swarm 27.0.0 (standalone)
  registrations: 9 tool(s), 18 hook(s)
```

The doctor job also runs a **negative fixture**: it copies the plugin, injects an unknown hook into
`plugin.yaml`, and fails CI if the doctor *accepts* it. That is the difference between a gate that
proves something and a gate that proves the command exits 0.

### 5.6 Docs consistency

The `docs` job enforces four things and passes: desktop version equals manifest version; both bundled
skill frontmatters match; `README.md` and `docs/SUPPORT-MATRIX.md` mention the canonical version;
`SUPPORT-MATRIX` records a collected-test count; `README.md`/`CONTRIBUTING.md` quote **no** test count
(so numbers cannot drift into two places); and every relative link in those three files resolves.

That gate is good, and it is also *narrow*. It cannot detect a document asserting a schema version the
code does not have, nor a document saying the tag does not exist when it does. Both of those are live
right now — §6.5.

### 5.7 What CI does **not** cover

| Gap | Consequence |
|---|---|
| Wave 2C commit `02a22c3` | Covered only by later runs that include it, and by the local suite recorded in the log. |
| Wave 4 landing commit `5762499` | Same — first covered transitively by `49172018320`. Local-only evidence: `57 passed in 9.5s` ×5 repeats, and `5 failed, 1642 passed` vs `6 failed, 1584 passed` on a `c38fd4c` worktree = **zero new failures**. |
| Wave 5A tree `07026e2` | Covered by `49172018320`; the 5A log entry itself says "no CI run covers this commit yet". |
| Cross-plugin namespace collision | **Skipped on every runner** — the bridge is not installed in the throwaway `HERMES_HOME`. |
| macOS/Windows Chromium layout | `desktop-browser` is ubuntu-only; the cross-OS gate is the SSR contract, not the layout engine. |
| Python 3.14 on a runner | CI uses 3.11. Three local-only failure families are 3.14 artefacts (`threading.Timer._is_stopped` removal, order-dependent gate/security modules, two `?viewer=` SSE hangs). Disclosed, not reproduced in CI — which is also why they cannot be closed by CI. |

---

## 6. Deviations, deferrals and open items

This is the section that decides whether the release is trustworthy. Every item below is named in the
project's own record; the value added here is severity and disposition.

### 6.1 Deferred by design (turn-loop behaviour)

| ID | What it is | Why deferred | Disposition |
|---|---|---|---|
| **`FRIC-03`** | Loop-entropy guard false-positives on legitimate reruns (e.g. run tests, edit, run again) | Resetting the failure streak on an intervening edit changes the guard's semantics; needs its own test matrix | **v28 wave** — it is a heuristic, not a surface |
| **`FRIC-04`** | `hive_submit` and `_on_pre_verify` use different turn-nudge keys, so one action can bounce twice | Shared key changes both call sites at once | **v28 wave** (small, independent) |
| **`FRIC-05`** | `_OPT_IN_LAUNCH_RE` false negatives (must widen while excluding `swarm-*` package names) | A too-wide regex silently arms swarm mode in unrelated chats | **v28 wave** (needs a negative corpus) |
| **`FRIC-07`** | Multi-worker wakes to `@coordinator` are not coalesced over a 1.5 s window | Coalescing changes wake ordering, which the watermark rule now depends on | **v28 wave** — sequence it *after* `CTX-05` has soaked |
| **`MOD-05` live caller** | `ContextWindowExceeded` is classified (`burns_attempt=False`) and tested, but **no child-turn exception path calls it**, so overflow cannot actually reshape a step mid-turn | The call site lives in the child-turn loop; wiring it without the reshape path shipping too would be half-wired | **v28 wave, highest priority of this set** — the classifier is currently dead-ish weight |

The pattern is consistent: all five change the hot loop, and all five were kept out rather than
half-landed. That is the right instinct. The cost is that Wave 3's own exit condition ("never hits
contradictory prompts, runs a `P3` task in a fast 3-turn loop") is met for the `P3` path and for
priority-wake, but the *friction* sub-scope is 6/10 rather than 10/10.

### 6.2 Half-implemented capability

| Item | State | Evidence |
|---|---|---|
| **Dev-server daemon reaping (`TOOL-06`, second half)** | Port **leases** are implemented, idempotent, threaded into `child_env` (`SWARM_PORT`, `SWARM_PORT_EXTRA`, `SWARM_DEV_URL`) and released via `release_scope_port_leases(scope_id)`. There is **no deterministic dev-server process reaping** at step/scope completion — no kill/terminate path keyed on `SWARM_DEV_URL` exists. | `lane_port_lease` / `release_scope_port_leases` in `_tools/common.py`; no reap path found by scan. The plan asked for both halves. |

Severity is low-moderate: the port is released, so the *next* lane is not blocked; a stray dev server
can keep running until the host reaps it. This is a resource-hygiene gap, not a correctness gap — but
the plan promised it and the release notes imply it.

### 6.3 Coverage-shape items

| Item | Detail |
|---|---|
| **Namespace bridge half skipped** | On every CI runner the gate prints `SKIP bridge not installed; verified 9 hive_* tools are namespaced`. The cross-plugin half — the actual `hive_*` vs `swarm_*` disjointness that is the entire point of the gate — is verified only on a host with the bridge installed (I ran it here: `OK disjoint — 9 + 7 tools, 0 collisions`). The invariant "our 9 tools never collide with the bridge's 7" is therefore **not machine-verified in CI**. |
| **Browser Linux-only** | `desktop-browser` runs ubuntu-latest only. Justification in the log: Chromium's layout engine is what is tested, and the SSR contract already runs on three OSes. Defensible; still a platform asymmetry. |
| **Per-commit CI** | Three trees have no run at their own SHA (§5.7). A merge-queue or "every commit" policy would close this; the current policy is "the wave's landing commit plus the tree that later includes it". |
| **`ARCHITECTURE.md` §2 inventory** | Frozen at `cf2d47e` (v25.0.0, `SCHEMA_VERSION = 8`) and explicitly *not* re-measured for v26/v27. Module LOC in that section is historical, not current. It says so, in bold — good — but any reader who skims will mis-read line counts. |

### 6.4 Metrics without write sites

`OBS-09` records `gate_blocks`, `submit_rejections`, `steers_delivered`, `worktree_conflicts` at their
call sites. `time_to_first_edit_ms` and `wasted_turn_ratio` are **exposed and derived but have no write
site** — the log says so ("exposed/derived but have no write site yet"). They will read as derived
values, not measured ones. Anyone building a dashboard on them should know that before quoting them.

### 6.5 Claims that do not survive read-back

These are the items a consultant should put in front of the maintainer first, because they are about
whether the record can be trusted — not about whether the code works.

| # | Claim | Where it appears | Measured reality | Severity |
|---|---|---|---|---|
| **D1** | "Additive persistence **9 → 10**" | annotated tag message `08c9372`; **hard invariant row** in [`docs/v27/README.md`](../v27/README.md) (`SCHEMA_VERSION` moves `9 → 10`); repeated at README §"Not in v27" | `SCHEMA_VERSION = 9`; `LINEAGE_SCHEMA_VERSION = 2`; `store_schema.py` is **byte-identical** to `v26.0.0` (`git diff --stat v26.0.0..HEAD -- store_schema.py` → empty). v27 stored new state in existing surfaces (`runtime_kv` for `scope_metrics`, existing `steps.status`/`spec_json` for pause), so **no migration was needed**. | **High** — a hard invariant is false as written, and it is baked into an immutable tag |
| **D2** | "desktop browser **97** surface checks" | annotated tag message | **138** `ok` lines (`12` same `LaneDetail`), plus **135** Chromium checks the message omits | **Medium** — corrected in `03e994f` and in `docs/v27/README.md`; the tag was deliberately not rewritten |
| **D3** | "the annotated `v27.0.0` tag does not exist yet" / "release candidate … the tag is the one remaining step" | [`docs/ROADMAP.md`](../ROADMAP.md) v27 row and near-term section; [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md) header; [`CHANGELOG.md`](../../CHANGELOG.md) `27.0.0` entry ("no tag and no GitHub Release exist for `27.0.0` yet") | The tag exists, is pushed, and reads back as `08c9372` → `5aad76d` | **Medium** — three live documents now contradict the artifact |
| **D4** | "every actionable finding of the 120-row … scorecard" implemented | annotated tag message | 100 actionable, 5 of them (`FRIC-03/04/05/07`, live `MOD-05`) are deferred | **Low–Medium** — "every" overstates; the log is accurate, the tag message is marketing |

D1 and D3 share a root cause: the release documents were swept at `b5b3f69`, and the tag plus the
post-tag corrections happened after. The `docs` job cannot catch either, because it only compares
version strings and links. That is the gate to fix (§9, Q1).

**D1 deserves one more sentence, because it cuts both ways.** The *code* is arguably more correct than
the plan: bumping `SCHEMA_VERSION` for a release that adds no table and no column would force a no-op
migration and create a version number that means nothing. The mistake is not "they skipped a
migration" — it is that the invariant text and the tag were written from the plan instead of from the
tree. The fix belongs in documentation and in a gate, not in `store_schema.py`.

---

## 7. Security and privacy notes

### 7.1 Receipt sanitisation — verified, not asserted

Every record in every archived receipt carries:

```json
"swarmbench": {"redaction": {"version": 1, "home": "<home>", "temp": "<tmp>", "user": "<user>"}}
```

I scanned **all 17 archived JSON files** (`461,852` characters total: 15 sidecars + 2 receipts) for
`C:\Users`, `C:/Users`, `/home/`, `/Users/`, `AppData`, `pytest-of-<user>`, the host username, `ghp_`,
`sk-`, and private-key headers. **Result: zero hits.** The only redaction variant present across the 15
embedded records is identical, so no record slipped through un-sanitised.

What is deliberately *kept*: run ids (`pytest-7`, `scenario-11`), worktree SHAs, hashes, scope ids,
whole commands, `generated_at`, and `host.python`. These say *when* and *with what*, not *who* or
*where*. That is the right trade — a receipt that strips everything cannot be used to diff two runs.

What it does **not** do, by design: relabel a temp root outside every known shape (`D:\scratch` keeps
its drive prefix; only the username is scrubbed). A contributor on such a host would leak the drive
letter, not their name.

### 7.2 Governance invariants

| Invariant | Status |
|---|---|
| Independent read-only verdicts; no self-approval | Enforced; `dual_*`/`cross_*` profiles now require two **distinct** judges (`VER-07`), and a reviewer's `request_changes` blocks convergence (`TOPO-05`). |
| Human-only `needs_you` | Unchanged; `needs_info` (judge→builder) is a separate channel and does not create a human escalation. |
| Append-only open-scope messages | Unchanged. |
| Read-only `?mode=ro` GET routes | Unchanged; `board_state.API_VERSION = 3` at runtime, and the gateway projects it. |
| Fail-safe handlers | Every `hive_*` returns a JSON string; the new `worktree_commit_failed` path returns `{"ok": false, "error": ...}` with `next=`, which is the fail-safe contract, not a new exception path. |
| Hooks are no-ops without a swarm | Unchanged. |

### 7.3 Plugin-only invariants — verified at the surface

| Check | Result |
|---|---|
| `hermes-agent` core edits | None (no core files in the tree; install is a copy into `$HERMES_HOME`) |
| `antigravity-hermes-bridge` coupling | None; the bridge appears only as the *counter-party* of the namespace gate |
| Public tools | `9` — `hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review`, `hive_submit` (from `plugin.yaml`, verified) |
| Hooks | `18` (verified) |
| Commands | `6` (verified) |
| Bundled skills | `2` — `swarm`, `swarm-cooperation` (verified) |
| Board API | `"v": 3`, additive keys only (`API_VERSION = 3` at runtime) |
| Persistence | `SCHEMA_VERSION = 9`, `LINEAGE_SCHEMA_VERSION = 2` — **unchanged from v26**, contradicting D1 |

No tenth tool, no hook removal, no schema migration, no new module boundary. The wave-level
discipline held on the surface even where the persistence prose did not.

### 7.4 What is *not* a security review

This release has **no third-party security audit** and claims none. The security
*scanners* (`security_scan_*`) and the `hermes-security` plugin skills exist in the wider toolchain but
no v27 evidence row records running them against this tree. The receipt scan above is a privacy check
on committed artifacts, not a vulnerability assessment. A consultant should not read §7 as "audited".

---

## 8. What changed in documentation and architecture

### 8.1 The LOC cap is retracted — and the reasoning is the interesting part

The v24-era standing constraint "no module over 1,100 lines" is **retracted**, replaced in
[`docs/ROADMAP.md`](../ROADMAP.md) "Standing constraints" by:

> **Cohesive domain ownership, not line-count ceilings.** A module is organized by the domain it owns,
> and its length is an outcome, never a target. Do not split a working module to hit a line budget, and
> do not inline unrelated logic to shrink one. **Extract a shared helper only when two copies of the
> same rule have diverged and cause behavioral difference** — never merely to make a file shorter. **The
> v24 `<=1,100` L ceiling is retracted in v27:** no audit, gate, review or roadmap check may flag module
> length, and no wave may be planned around a LOC quota.

[`docs/ARCHITECTURE.md`](../ARCHITECTURE.md) carries a matching **v27 retraction** note under its
inventory: the `<=1,100` L ceiling "was a v24 rule and is **retracted** as of v27 … module length is no
longer a constraint, gate, or review criterion anywhere in this repository."

**Why this matters beyond style:** the prior rule produced *real* regressions. The v24 split added
~10k lines of `_ref.py` indirections, metaclass facades and import shims, and immediately caused
flat-import bugs (`ARCH-01`) — the exact failure mode the retraction cites. v27 is the first release
whose diff is allowed to be *long where the domain is long*: `5762499` alone is +11,230 lines across 57
files, and no part of that was justified by a line budget. A consultant should treat the retraction as
an architectural decision with a testable consequence: the next audit should check that **no shared
helper was extracted to reduce a count**, and that domain modules stayed whole.

One residual: the retraction is a rule, and rules need an oracle. There is currently **no gate** that
fails when a review flag or a doc reintroduces a LOC threshold. The docs job does not look for it.

### 8.2 Ownership rule — what it replaces

The old rule implicitly rewarded moving code into new files; the new rule rewards *one owner per
rule*. Wave 4 paid for the old rule directly: `worktree_register`/`worktree_mark_cleaned`/
`worktree_list` had drifted between `_bus/scope_ops.py` and `_bus/campaigns_audit.py`, which raised
`TypeError` on the **documented public call** and made the exported surface depend on submodule import
order. The fix — one owner, positional `wt_path`, `PUBLIC_COMPAT_API` markers, duplicates removed — is
precisely the "extract only when copies have diverged" clause applied retroactively.

### 8.3 Other documentation changes

| Document | Change |
|---|---|
| `CHANGELOG.md` | New `27.0.0` entry covering all five waves, the lockstep, SwarmBench 15/15, receipts; `25.1`/`25.2`/`26.0.0` history untouched. States `SCHEMA_VERSION` **stays 9** (contradicting D1). |
| `docs/SUPPORT-MATRIX.md` | The rc as the current tree with the new run's counts and CI rows; holds the only permitted copy of a collected-test count. |
| `docs/SWARMBENCH.md` | Fifteen rows with release status; receipt privacy section; per-row "sharp assertion" table. |
| `docs/ARCHITECTURE.md` | Current tree `27.0.0`; `SCHEMA_VERSION = 9`; §2 marked as the frozen `cf2d47e` measurement; v27 retraction note. |
| `README.md`, `SECURITY.md`, `PRIVACY.md`, `CONTRIBUTING.md`, `AGENTS.md`, `.github/PULL_REQUEST_TEMPLATE.md` | Stop claiming `26.0.0`; no test counts in `README.md`/`CONTRIBUTING.md` (the docs job fails if one appears). |
| `.gitignore` | `swarmbench-run-*/` — closes the 5A caveat that a manual runner in a sandboxed checkout drops scratch into the repo. |
| Tracked scratch `notes.md` | Removed in `2e697a4`; absent from `git ls-files`. |

---

## 9. Consultant scrutiny list

Twelve questions worth asking before v28 planning, ordered by how much damage a wrong answer does.
Each carries a recommendation.

### Q1 — Which document is the source of truth for the persistence contract?

**The problem:** `docs/v27/README.md` (hard invariant) and the tag message say `9 → 10`;
`CHANGELOG.md`, `ARCHITECTURE.md`, the implementation log and the code all say `9`. Four documents
agree against two, and the two that disagree are the ones a new contributor reads first and the one
that is immutable.

**Ask:** was a schema change planned and dropped, or was the invariant written before the design was
settled?

**Recommend:** treat the code as truth, correct the README invariant row and the "Not in v27" bullet to
"unchanged at 9 — no migration required, and that is the correct outcome for an additive-only
release", and add a docs gate assertion: *the schema version a document claims must equal
`store_schema.SCHEMA_VERSION`*. Do not bump `SCHEMA_VERSION` to satisfy prose.

### Q2 — Does "tagged" mean "supported"?

**The problem:** there is no GitHub Release object, no changelog-with-release-notes, and no
marketplace listing. The tag is the artifact, by explicit policy.

**Ask:** is that policy deliberate for all future minors, or a v27 shortcut?

**Recommend:** if deliberate, say it once in `README.md` and stop re-explaining it per release. If not,
v28 needs a release checklist that produces a GitHub Release from `CHANGELOG.md` — otherwise users have
no notification channel and the tag is only discoverable by `git fetch --tags`.

### Q3 — Should the deferred friction items be v27.0.1 or a v28 wave?

**Ask:** are any of `FRIC-03/04/05/07` + live `MOD-05` *defects* (wrong behaviour today) rather than
*missing behaviour*?

**Recommend — split it:**

| Item | Vehicle | Why |
|---|---|---|
| **Live `MOD-05` caller** | **v27.0.1** | The classifier is shipped, tested and *not called*. That is a half-wired path in a release, which is the exact anti-pattern the plan's directive 2 forbids. It is also small and additive (one call site in the child-turn exception path). Shipping a tested classifier nobody invokes is worse than not shipping it. |
| `FRIC-04` (double-bounce key) | **v27.0.1** if reproducible in the bench | It is a 2-line shared-key bug with an observable user cost (a duplicate nudge); low blast radius, high annoyance |
| `FRIC-03`, `FRIC-05`, `FRIC-07` | **v28 wave** | Each changes a heuristic's semantics and needs a corpus / ordering soak. Bundling them into a patch release would put turn-loop behaviour change behind a patch number. |

**The principle to give the maintainer:** a patch release may fix a *wrong* behaviour; it may not
change a *policy* behaviour. `MOD-05` is wrong (dead classifier); `FRIC-03` is policy (how strict is
the entropy guard).

### Q4 — Where is the dev-server daemon reaping?

**Ask:** `TOOL-06` asked for per-lane port leases **and** deterministic daemon reaping on
step/scope completion. Leases exist and are released; the reap does not exist.

**Recommend:** decide explicitly. Either implement reaping (on step completion and scope close, kill
the process group whose env carries the lease) or amend the plan text to "leases only, host owns
process lifecycle" and say so in `CHANGELOG.md`. Silently carrying a half of `TOOL-06` is how "100%
of actionable findings" becomes untrue.

### Q5 — Why is the cross-plugin namespace check skipped exactly where it matters?

**Ask:** the gate's whole value is proving `hive_*` and `swarm_*` are disjoint. In CI it prints
`SKIP bridge not installed` three times and passes.

**Recommend:** install a **fixture bridge manifest** in the CI job (a 10-line `plugin.yaml` naming the
seven `swarm_*` tools) and pass it via `--theirs`. That converts a skip into a real assertion at zero
dependency cost. This is the cheapest high-value gate fix in this report.

### Q6 — Is a docs gate that only checks version strings enough?

**Ask:** D2, D3 and D1 all shipped green through the `docs` job.

**Recommend:** three assertions, all cheap:
1. no doc may claim a `SCHEMA_VERSION` other than the code's;
2. no doc may say a tag "does not exist" if `git tag -l <v>` lists it (or the reverse);
3. `docs/v27/README.md`'s invariant table is parsed and each `SCHEMA_VERSION`/tool-count claim is
   compared to `plugin.yaml` / `store_schema.py`.

### Q7 — Should every merged commit have its own CI run?

**Ask:** three trees (2C, Wave 4 landing, 5A) have no run at their own SHA.

**Recommend:** a merge queue (or `pull_request` + `merge_group` on the release branch) so the wave's
landing commit is measured. The current "the tree that includes it is green" argument is true but
fragile: it makes bisecting a regression across waves impossible.

### Q8 — Is the `step_qa_gate` evidence bypass acceptable?

**Ask:** `evidence_ok or verdict_ok` lets a non-self PASS substitute for exit-0 command evidence, and
dual/cross profiles are verdict-only.

**Recommend:** keep it, but make it *visible*: emit a `evidence_substituted_by_verdict` counter in
`scope_metrics_json`. Silent substitution is the kind of thing that reads as a hole in an audit two
years later.

### Q9 — What happened to the metrics with no write site?

**Ask:** `time_to_first_edit_ms` and `wasted_turn_ratio` are derived-but-not-recorded.

**Recommend:** either wire the two write sites in v28 or remove them from the payload. A dashboard
field that looks measured but is derived is a trap for whoever reads it next.

### Q10 — Is the Python 3.14 local-only failure family a v28 item?

**Ask:** three local failure families exist only on 3.14 and CI runs 3.11. One is a genuine API
removal (`threading.Timer._is_stopped`) inside a test that did not need the assertion.

**Recommend:** fix the `assert … or True` line (it is a dead assertion) and add a 3.13/3.14 job to the
matrix — non-blocking at first. A suite that only passes on the interpreter CI uses will eventually
hide a real 3.14 incompatibility in the *plugin*, not just the tests.

### Q11 — Should `ARCHITECTURE.md` §2 be re-measured?

**Ask:** the module inventory is frozen at `cf2d47e` and explicitly not re-measured for v26/v27, while
the release added ~11k lines in one wave.

**Recommend:** re-measure once for v28 and mark the table with its measurement SHA. The current note is
honest but it makes the document useless for anyone estimating module weight — which is the main reason
to read it.

### Q12 — What is the definition of "done" for a wave?

**Ask:** Wave 2's exit condition lists `VER-10` among others and is `done`; Wave 3's exit condition
implies a friction-free loop and is `done` with 4 of 10 `FRIC` items deferred. Both are defensible, but
"done" is doing two jobs at once: "the wave's additive surface shipped" and "the wave's scope is
exhausted".

**Recommend:** split the status vocabulary — `done` (all in-scope items landed or explicitly deferred
with an owner) vs `complete` (nothing deferred). v27.0.0 is `done`, not `complete`. That single
distinction would have prevented D4 ("every actionable finding").

---

## 10. Reproduction commands

Everything below runs from the repository root. None of it needs a provider key, a network model, or a
subagent.

```bash
# --- artifact identity -------------------------------------------------------
git cat-file -t v27.0.0                                   # tag
git rev-parse v27.0.0                                     # 08c9372…
git rev-parse 'v27.0.0^{commit}'                           # 5aad76d…
git ls-remote --tags origin 'refs/tags/v27.0.0*'          # same pair on origin
git describe --tags --always --dirty                       # v27.0.0

# --- surface counts ----------------------------------------------------------
python -c "import yaml;p=yaml.safe_load(open('packages/plugin/plugin.yaml',encoding='utf-8'));print(p['version'],len(p['provides_tools']),len(p['provides_hooks']),len(p['provides_commands']))"
python -c "import sys;sys.path.insert(0,'packages/plugin');import board_state as b;print('API_VERSION',b.API_VERSION)"
grep -n "^SCHEMA_VERSION\|^LINEAGE_SCHEMA_VERSION" packages/plugin/store_schema.py
git diff --stat v26.0.0..HEAD -- packages/plugin/store_schema.py   # empty: no migration

# --- the tagged tree's CI (needs gh auth) ------------------------------------
gh run view 49189565557 --json headSha,conclusion,jobs
gh run view 49189565557 --log | grep -E "passed, .* skipped|tests collected"
gh run view 49189565557 --log | grep "Desktop SSR surface checks" | grep -cE "Z ok"
gh run view 49189565557 --log | grep "Headless Chromium verification" | grep -cE "Z ok"
gh run view 49189565557 --log | grep -E "registrations:|canonical version"

# --- SwarmBench receipt ------------------------------------------------------
python - <<'PY'
import json
d=json.load(open('docs/v27/receipts/swarmbench-v27.0.0-5aad76d.json',encoding='utf-8'))
print(d['tag'], d['tag_commit'], d['git_describe'], d['generated_at'])
print(d['suite'])
print(len(d['rows']), sum(r['checks_passed'] for r in d['rows']), sum(r['checks_total'] for r in d['rows']))
print({r['scenario']: r['production_gaps'] for r in d['rows'] if r['production_gaps']})
PY

# --- privacy scan of the committed archive -----------------------------------
python - <<'PY'
import glob
bad = ['C:\\Users','C:/Users','/home/','/Users/','AppData','pytest-of-','ghp_','sk-','BEGIN PRIVATE']
hits = {}
for f in glob.glob('docs/v27/receipts/*.json'):
    t = open(f, encoding='utf-8', errors='replace').read()
    for b in bad:
        if b in t:
            hits[f] = hits.get(f, 0) + t.count(b)
print(hits or 'no hits')
PY

# --- the suite (recorded; ~9 min on Windows CI, ~3.5 min Linux) --------------
python -m pytest packages/plugin/tests -q --tb=short
python -m pytest packages/plugin/tests/swarmbench -q

# --- desktop ----------------------------------------------------------------
node packages/desktop/build.mjs
node packages/desktop/tests/surface.test.mjs
node packages/desktop/tests/browser_verify.mjs

# --- plugin gates -----------------------------------------------------------
python scripts/check_tool_namespaces.py --ours packages/plugin/plugin.yaml
python scripts/install.py --hermes-home <throwaway> --dry-run
```

---

## 11. Evidence gaps in *this* report

Stated plainly so the review has its own limitations on the record:

1. **I did not re-run the 1,697-test suite or the fifteen bench scenarios.** Every pass count,
   duration and bench verdict in §5 is *recorded* evidence that I checked for internal consistency
   (`passed + skipped = 1697` on all three OSes; `316/316` row sum) and cross-checked against the
   receipt's structured fields — not a fresh execution.
2. **I did not verify the 20 `SOLID` surfaces case by case.** I confirmed the scorecard lists exactly
   those 20 IDs and that the plan names them; I did not confirm that each still has its original test
   passing and unchanged behaviour. That is a per-ID audit nobody has done in one place.
3. **I did not audit the desktop bundle.** The 138/12/135 counts are counts of `ok` lines in CI logs.
   I did not read `plugin.js` or run the Chromium harness locally.
4. **I did not verify the waves' claims against the plan line by line.** §4 is built from the
   implementation log's evidence rows and my own spot-checks of the named modules and functions. A
   finding marked `[x]` in the log that I did not independently exercise is reported as *recorded*.
5. **The deferrals I report are the ones the project names.** I did not attempt to find road-map items
   that were silently dropped; that would require an exhaustive diff of the plan against the log, which
   I did not perform.
6. **The username scan used the host's own name.** The archive is clean of that name and of
   path/credential shapes; I cannot prove it is clean of *any* personal data (e.g. an unusual string in
   a scenario name) without a human reading all 461 KB.

None of these gaps changes the release verdict: the artifact is tagged, the tagged tree is CI-green on
six jobs, the bench receipt is internally consistent and sanitised, and the deferral set is named. They
do mean this document should be read as a **review of the record plus targeted verification**, not as a
second independent audit.

---

## 12. Bottom line

v27.0.0 is a **real release with a real, named ceiling**. The verification layer — judges on the
candidate tree, a combined-tree oracle before the project root moves, strict review quorum, honest
commit failure — is the most consequential change in the release and it is proven end-to-end, not just
unit-tested. The plugin surface held at `9` tools / `18` hooks / `6` commands / `2` skills with no core
edits and no bridge coupling. The receipts are sanitised and reproducible.

The ceiling is equally clear: five turn-loop items are deferred (one of them, the `MOD-05` caller, is a
shipped-but-uncalled classifier), one half of `TOOL-06` was not built, the cross-plugin namespace gate
is skipped on every runner, and two documents — including the tag itself and a hard invariant row —
assert a persistence bump that never happened. **"Tagged" is true. "Zero deferrals" is not, and the
project does not claim it.**

The recommendation for v28 is therefore small and specific rather than sweeping: fix the `MOD-05`
call site and (if reproducible) `FRIC-04` in a **v27.0.1**; carry `FRIC-03/05/07`, daemon reaping, the
namespace fixture, per-commit CI and the §2 re-measurement into **v28 waves**; and add the three cheap
docs assertions from Q6 so that a release document can never again disagree with the tree it describes.

---

## Erratum — post-publication, 2026-12-14

§6.5's `D1` and `D3` were accurate when this report was written (evidence cutoff `03e994f`, release
documents swept at `b5b3f69`). The governing documents have since been corrected in a docs-only
commit; the release artifact was not touched. Because the persistence sentence is the claim most
likely to be quoted second-hand, the measured facts are restated here:

- `SCHEMA_VERSION = 9` and `LINEAGE_SCHEMA_VERSION = 2` in `packages/plugin/store_schema.py` — both
  **unchanged from `v26.0.0`**. There is **no v27 migration**: `git diff --stat v26.0.0..HEAD --
  packages/plugin/store_schema.py` is empty.
- v27 stored its new state in existing surfaces — `runtime_kv` (`scope_metrics_json`, the campaign
  round fence), existing `steps.status`/`spec_json` (pause) and existing JSON columns — which is why
  no schema bump was needed. The **code was right; the prose was wrong.**
- The annotated tag object `08c9372` still carries the sentence *"Additive persistence 9 → 10"*. It is
  immutable and deliberately **not** rewritten, so its message is **not authoritative** for the
  persistence contract. The tag still peels to `5aad76d`, so `git rev-parse 'v27.0.0^{commit}'` always
  answers `5aad76d` while `git describe` counts the docs-only commits that follow it.

Corrected documents in that docs-only commit (no code, no test, no tag change):

| Document | Correction |
|---|---|
| [`docs/v27/README.md`](../v27/README.md) | Hard-invariant row now states `SCHEMA_VERSION` stays `9` with no migration, and names the real oracle; the "Not in v27" bullet is corrected; an erratum note records that the tag message is not authoritative. |
| [`docs/ROADMAP.md`](../ROADMAP.md) | v27 row and near-term section now say **tagged `v27.0.0` at `5aad76d`**, name the post-tag commits `ec91377`/`03e994f`/`b1bd28b`, and record no GitHub Release and no marketplace listing. |
| [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md) | Header now says the tag exists (`08c9372` → `5aad76d`), with `SCHEMA_VERSION = 9` unchanged and stated. |
| [`CHANGELOG.md`](../../CHANGELOG.md) | The `27.0.0` entry now says released as the annotated tag, records the six-job tagged run `49189565557`, and drops "no tag and no GitHub Release yet". |
| `README.md`, `SECURITY.md`, [`docs/SUPPORT-MATRIX.md`](../SUPPORT-MATRIX.md), [`docs/SWARMBENCH.md`](../SWARMBENCH.md) | Same tag-status correction; the tagged run's counts and the tagged receipt replace the "release candidate / no tag yet" wording. |

What this erratum does **not** change: the release artifact (`08c9372` → `5aad76d`), the deferral set
in §6.1, the missing `TOOL-06` reaping half in §6.2, the coverage-shape gaps in §6.3, or any number in
§5. `D2` (the `97` vs `138` desktop count) was already corrected in `03e994f`; `D4` (the tag message's
"every actionable finding") stands. The §9 Q1/Q6 recommendation is unchanged and still unbuilt: no
gate currently fails when a document claims a `SCHEMA_VERSION` the code does not have, or asserts that
a tag is absent while `git tag -l` lists it.
