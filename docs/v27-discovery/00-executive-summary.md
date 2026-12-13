# v27 discovery — executive summary

**Audience:** external Principal Architect. **Status:** discovery complete; no fixes applied.
**Basis:** read-only audit of `hermes-swarm-native` at `dfa85db` (branch `v25.1-invisible-plumbing`, tag `v26.0.0`),
120/120 questions from [`QUESTION-BANK.md`](QUESTION-BANK.md) answered across 12 domains.
**Evidence:** every row in [`summary-scorecard.json`](summary-scorecard.json) carries classification, severity,
one-sentence finding, `file:line` and a measured metric or probe. Full reasoning is in reports
[01](01-universal-harness-topologies-and-tools.md), [02](02-context-prompts-verification-and-friction.md) and
[03](03-silent-bugs-lifecycle-observability-and-simplification.md).

## Bottom line

Of 120 questions: **20 SOLID · 44 FRICTION · 30 HALF_WIRED · 19 SILENT_BUG · 7 MISSING**;
severity **2 P0 · 17 P1 · 73 P2 · 28 P3**.

The product is not crash-class fragile — it is **plumbing that records intent and never acts on it**. 30 rows are
`HALF_WIRED`: the schema, writer and often the test exist, but the reader, caller or UI hook does not, which is why the
unit suite can be green while a feature is inert. The two P0s, the verification cluster and the two false-green submit
paths (`PROJ-08`, `MOD-10`) are the findings that can make the product assert something untrue; they should be
sequenced before any new capability.

## 1. P0 — fix before v27 planning

**`VER-01` · `SILENT_BUG` · P0 — the verifier judges the wrong directory.**
Worktrees are provisioned only for writers (`_tools/spawn.py:1033`); a read-only `@verifier` gets no worktree and
therefore no `cwd` (`_runner/spawn.py:532`), so its shell and `read_file` run in the inherited parent `project_root`
while the coder's edits wait on the integrate branch until close. Step-level verification is structurally verification
of the pre-change tree. Measured: verifier `launch_spec` has no `cwd` key (0 of 1); the coder's has its worktree plus
`SWARM_WORKSPACE_ROOT`; the verifier packet carries only relative review paths.

**`CTX-05` · `SILENT_BUG` · P0 — steers are silently dropped.**
The wake renders only the newest 20 unread messages (`_runner/wake_steer.py:596`) but advances the watermark past
every unread id and marks every unread steer delivered (`:644`). A steer older than the newest 20 posts is neither
shown to the model nor re-delivered. Measured: 27 unread (1 steer + 26 info posts) → 20 rendered,
`steer_in_wake_slice=False`; 36,356 chars (~9,089 tokens) injected in one turn.

## 2. P1 — the next tier (17)

### Verification — the loop can PASS work it never exercised
- **`VER-02` · `MISSING` · P1** — No agent and no gate ever runs the test suite on the combined tree: each coder's submit merges its branch into the integrate branch, and integrate_scope_worktrees later merges that branch into project_root, with zero test or gate evaluation anywhere between the two merges. *(<code>worktrees_handback.py:512</code>)*
- **`VER-03` · `SILENT_BUG` · P1** — With evidence_cmd empty, gate_eval accepts any recorded exit=0 evidence whose tree hash matches the delta tree, and the only filter is a ~40-verb read-only denylist - so python --version, node -v, pytest --collect-only and python -c "print(1)" all satisfy the gate. *(<code>post_tool.py:30</code>)*
- **`VER-06` · `MISSING` · P1** — compile_work_packet never emits git_base_sha, base_sha or any base..head diff hint to a verifier, even though steps.git_base_sha is stored and accepted at step creation, so deleted or weakened tests have no base to diff against from the packet. *(<code>steps.py:54</code>)*
- **`CTX-09` · `MISSING` · P1** — No diff is ever handed to @verifier: the packet emits only a relative 'Review scope (read-only)' path list, and the only unified-diff generator in the tree (shadow_git.diff, 60,000-char cap) has zero callers, so a 400-line change must be re-read file by file. *(<code>work_packet.py:790</code>)*

### Steering and prompt truth
- **`CTX-03` · `FRICTION` · P1** — After compaction a lane is re-armed with a digest of swarm state, goal, plan, task names and claims only, so worktree_path, allowed_paths, acceptance and step_id disappear from the prompt while the warm-wake path never re-emits the packet that carried them. *(<code>pre_llm.py:774</code>)*
- **`CTX-04` · `FRICTION` · P1** — The coordinator packet tells the model to start a wave in ONE hive_spawn(workers=[...]) call and, on the very next line, to run one hive_spawn per tool call and avoid batching - the same self-contradiction appears twice - while two competing QA taxonomies are stated as policy in the same packet. *(<code>work_packet.py:687</code>)*
- **`CTX-07` · `HALF_WIRED` · P1** — The Reflexion loop cannot close: rules are only ever inserted as 'quarantined', promote_eligible_rules() has zero production callers, record_rule_outcome() is likewise never called, and injection is additionally gated behind playbooks_opt_in (default false), so no learned rule can reach a packet. *(<code>playbooks.py:193</code>)*
- **`CTX-08` · `HALF_WIRED` · P1** — Blinding strips the objective prose, the context_pack notes and the workspace tree, but 'Active hive_memory facts' and the whole message board stay unfiltered, so a blinded breaker/critic/security judge still reads the author's recorded rationale. *(<code>work_packet.py:813</code>)*

### Silent failure and lifecycle continuity
- **`SILENT-01` · `SILENT_BUG` · P1** — 560 of 1,482 exception handlers swallow with no log and no counter, and a malformed config.yaml returns {} after already reporting pyyaml status ok, so every plugin override is dropped silently. *(<code>config.py:106-110</code>)*
- **`SILENT-04` · `HALF_WIRED` · P1** — Epochs only advance when the coordinator LLM calls hive_scope(action='campaign_next_epoch'); no runner, watchdog or loop driver ever calls it, so a campaign stops after epoch 1 unless nudged. *(<code>scope.py:1656-1672</code>)*
- **`SILENT-06` · `SILENT_BUG` · P1** — fork_scope_from_seq records the replay fingerprint as git_base_sha, but that value is a 16-hex sha256 of HEAD+status+diff (not a git object) and every worktree call site omits base_sha, so a fork always restarts from project HEAD. *(<code>scope_ops.py:435-440</code>)*
- **`LIFE2-02` · `HALF_WIRED` · P1** — The same-repo guard only treats a lock as live when the root id is in active_roots/swarm_catalog with state='open', and both catalog writes are wrapped in suppress(Exception), so a second tab can silently take a repo the first tab is using. *(<code>lineage.py:1310-1315</code>)*

### Harness and tool seam
- **`TOOL-01` · `HALF_WIRED` · P1** — A swarmed child inherits only role_profile.allowed_toolsets intersected with the parent, so the host skills toolset and every parent MCP toolset are dropped by default while hive_* schemas are re-promoted. *(<code>capability.py:383-431</code>)*
- **`PROJ-08` · `SILENT_BUG` · P1** — Nothing filters binary, large or notebook content at submit, git add/status share an uncaught 20 s timeout, and any commit failure or timeout is swallowed by the caller while the tool still returns ok. *(<code>worktrees_git.py:540-638,116-136</code>)*
- **`MOD-10` · `SILENT_BUG` · P1** — A step that declares required_fields containing verdict_data or structured_output can never be submitted, because validation flattens those containers into the merged dict so the required key itself never exists, while the refusal text recommends exactly those names. *(<code>submit.py:153-201,604,947-958</code>)*

### Human control
- **`UX-03` · `HALF_WIRED` · P1** — `/swarm-goal <new goal>` is not a course correction: it inserts a new campaign row at epoch 0 and nothing else - it never edits or reprioritises steps, never steers or wakes a running lane, never cancels conflicting completed work, and its ON CONFLICT clause cannot dedupe because every call mints a fresh campaign id. *(<code>commands.py:1535</code>)*
- **`UX-05` · `HALF_WIRED` · P1** — The Desktop needs_you card is a real four-button resolution surface wired to POST /say (which both resolves the escalation and wakes the lane), but the CLI only prints a one-line summary whose call to action is 'answer it in the Swarm panel (Desktop)' - a plain chat reply cannot resolve anything. *(<code>commands.py:349</code>)*

## 3. Domain table

| Domain | n | SOLID | FRICTION | HALF_WIRED | SILENT_BUG | MISSING | P0 | P1 | P2 | P3 | Read |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `TOOL` | 10 | 0 | 3 | 4 | 3 | 0 | 0 | 1 | 8 | 1 | No `SOLID`. Child build drops skills + every parent MCP toolset; write-tool set is an 11-name literal. |
| `TOPO` | 10 | 2 | 3 | 3 | 1 | 1 | 0 | 0 | 8 | 2 | Two loops proven (`TOPO-04`, `TOPO-09`); cyclic and fractal loops are friction; race, fan-out and custom topologies are half-wired; graph surgery is missing. |
| `PROJ` | 10 | 3 | 3 | 3 | 1 | 0 | 0 | 1 | 6 | 3 | Strong project handling (3 `SOLID`); submit path is a false green on binary/notebook/large files (`PROJ-08`). |
| `MOD` | 10 | 4 | 2 | 0 | 4 | 0 | 0 | 1 | 6 | 3 | Most `SOLID` rows (4). Routing and 32k survival work; contract validation (`MOD-10`) is unsatisfiable and a zero-price endpoint has no spend ceiling (`MOD-06`). |
| `CTX` | 10 | 1 | 4 | 3 | 1 | 1 | 1 | 5 | 2 | 2 | Highest severity density: 1 P0 + 5 P1. Prompt economics are dominated by the 9 tool schemas (~4.2-4.6k tokens/request). |
| `FRIC` | 10 | 1 | 6 | 2 | 1 | 0 | 0 | 0 | 8 | 2 | No P0/P1. Works, but 6 rows leak turns or latency; coordinator serialization and close ceremony are the recurring tax. |
| `VER` | 10 | 1 | 2 | 3 | 2 | 2 | 1 | 3 | 5 | 1 | Weakest area relative to stakes: verifier runs in `project_root`, combined-tree tests never run, evidence is gameable. |
| `UX` | 10 | 1 | 3 | 5 | 1 | 0 | 0 | 2 | 6 | 2 | Cockpit is ahead of the CLI: 5 half-wired rows, `/swarm-goal` is not a correction, CLI cannot resolve an escalation. |
| `SILENT` | 10 | 1 | 1 | 4 | 4 | 0 | 0 | 3 | 4 | 3 | 4 real silent bugs; 560/1,482 handlers swallow; a malformed `config.yaml` reports healthy and drops every override. |
| `LIFE2` | 10 | 3 | 4 | 3 | 0 | 0 | 0 | 1 | 6 | 3 | Mostly durable (3 `SOLID`); same-repo lock is advisory (`LIFE2-02`); move/migration and orphan cleanup are friction. |
| `OBS` | 10 | 2 | 4 | 0 | 1 | 3 | 0 | 0 | 7 | 3 | 3 `MISSING`: no "why is nothing moving" reason, no operational metrics, zero error boundaries in the cockpit. |
| `SIMP` | 10 | 1 | 9 | 0 | 0 | 0 | 0 | 0 | 7 | 3 | 9 `FRICTION`, 0 P0/P1: duplication is the tax. The reports size a 10-15k-line subtraction without feature loss. |
| **Total** | **120** | **20** | **44** | **30** | **19** | **7** | **2** | **17** | **73** | **28** | |

## 4. What is already solid (20 rows)

Repo and path handling: `PROJ-01` (no-git folder), `PROJ-03` (100k files), `PROJ-04` (unicode/spaces/RTL).
Concurrency and durability: `SILENT-10` (no unlocked module-global mutation), `OBS-08` (incremental audit chain),
`OBS-01` (bounded soak), `LIFE2-01`/`LIFE2-04`/`LIFE2-06` (cross-session read, prune, clock jump).
Model routing: `MOD-01` heterogeneous routing, `MOD-03` 32k survival, `MOD-07` family blindness, `MOD-08` rate-limit herd.
Topology and prompt: `TOPO-04` reactive facts, `TOPO-09` peer DMs, `CTX-02` KV-prefix stability.
Control and verification: `UX-04` undo, `VER-04` evidence invalidation, `FRIC-06` vision-only gating, `SIMP-06` hot-path queries.

These are the surfaces a v27 rewrite must not regress; each is backed by probe or census evidence, not assertion.

## 5. Method and limits

- **Read-only.** No file under `packages/`, `scripts/`, the desktop source or git was modified. Probes ran against
  scratch copies outside the tree (`%LOCALAPPDATA%\hermes\cache\scratch`, `%LOCALAPPDATA%\Temp\v27probe`).
- **One frozen revision.** All three reports froze `dfa85db` / tag `v26.0.0`. Verdicts were not re-audited in this
  synthesis; they are merged as reported.
- **Evidence integrity (recomputed here).** 331 unique refs (357 citations) across 120 entries; 328 repo-root refs
  checked for file existence and line bounds → **0 absent**; 9 whole-file ranges overshoot EOF by one line on 5 files
  (SIMP heatmap rows; endpoints only), and 1 relative path was normalized (`MOD-06`: `commands.py` →
  `packages/plugin/commands.py`); 3 refs cite a file or symbol without a line.
- **No live-model run.** Token sizes, packet contents and blinding leakage were measured by compiling packets against
  a scratch coordination store and stubbing registration — not by running a real swarm. Timings come from a throwaway
  Windows repo. Four rows are explicitly unmeasured (FRIC-01 wall-clock, CTX-02 host re-render, FRIC-08 absolute
  latency, CTX-04/05/08 live-model behaviour) and are named in `summary-scorecard.json`.
- **Green unit suite is not evidence** for these findings: the dominant defect class is exactly the one unit tests
  miss — a writer with no reader.

## 6. Merge integrity

120/120 required ids present; **0 duplicates, 0 missing, 0 extra**; every report heading's class/severity matches its
JSON row; declared count blocks were recomputed from entries and agree. The three source scorecards use different
entry shapes (01 `file_line`, 02 `file+line+refs`, 03 `evidence[]` only) and different title casing; merged without
altering any verdict. Defects are listed under `merge_defects` in [`summary-scorecard.json`](summary-scorecard.json):
cosmetic schema/title drift, one relative ref, three line-less refs, nine whole-file ranges one line past EOF, four
unmeasured rows — **no data loss and no conflicting verdict**.

## 7. Where to start

The reports converge on one order: **the two P0s first** (`VER-01`, `CTX-05`), then close the rest of the
verification loop (`VER-02`/`VER-06`/`VER-03`/`CTX-09`), then **write-only plumbing** (`SILENT-06` → `LIFE2-02` →
`SILENT-04` → `SILENT-01` config), then observability (`OBS-10`/`OBS-05`/`OBS-09`). Report 03 proposes `SIMP-09`
(test speed) as the enabler for the parser/spawn consolidation. This ordering is the reports' recommendation, not a
new verdict from this synthesis.
