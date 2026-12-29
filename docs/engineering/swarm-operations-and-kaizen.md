# Swarm Operations, Diagnostics & Kaizen Playbook

Read this playbook BEFORE running multi-agent `/swarm` campaigns, drafting worker briefs, orchestrating verification chains, diagnosing stalls/races, or preparing public releases and CI pushes.

Related playbooks: [AGENTS.md](../../AGENTS.md) | [host-contract-and-verification.md](./host-contract-and-verification.md) | [security-and-concurrency-invariants.md](./security-and-concurrency-invariants.md) | [github-git-and-local-ci-ops.md](./github-git-and-local-ci-ops.md)

## 1. Dual-Plane Coordination & Worker Brief Contract

### Dual-Plane Separation & Board Invariants
- **Strict plane split:** Separate Read-Only Research/Architect/Review from Execution via an ACID board (SQLite WAL `BEGIN IMMEDIATE`) and single-writer append-only mailboxes.
- **Zero self-approval:** Execution claims one `READY` card, implements the spec, and submits evidence (`IN_PROGRESS -> REVIEW`). An independent verifier audits and transitions to `DONE` (Band-0 SLA `< 15 min`). Verifier reports; author fixes — verifiers never edit author files.
- **Single-mutator & single-writer laws:** Hold an exclusive lock (`flock`) around live-runtime mutations; enforce one writer per canonical file; serialize generated-doc regeneration during the merge train (never hand-merge generated files across parallel branches).
- **Sealed immutable receipts:** No task without a gate, no `DOING` without an owner, no `DONE` without a sealed receipt (commit SHA, structured metrics, gate tier, artifact hashes, summary). Corrections append a new adjudication receipt bound to the preimage; never mutate sealed receipts.
- **Anti-Flood frontier & Anti-Recency ROI:** Cap `READY <= 12` (overflow stays in `BACKLOG`). Flag cards stale `> 2` waves or untouched `> 72h`. Admission requires live `file:line`, non-empty `files_owned`, valid DAG `depends_on` (zero priority inversions), and independent double-verification (`eng_verifier != red_team_verifier`). Rank deterministically without chat-recency bias:
  `score = 0.45 * proven_impact + 0.25 * cross_target_leverage + 0.20 * low_risk_simplicity + 0.10 * downstream_unblock`.
- **Board addressing discipline:** `@name` is a wakeup doorbell, never a CC. Tag only the peer who acts next; tag `@coordinator` only on final delivery, blockers, or when no next peer exists. **Never write literal wildcard broadcast mentions on swarm boards** (not even inside warnings or examples).

### Mandatory Worker Brief Contract
- **Disjoint ownership:** Verify pairwise `intersection(files_owned) == empty` before spawning; declare explicit `files_forbidden` and `shared_hot_file_lease`.
- **Budgets:** `max_diff_lines: 400` soft (`> 600` LOC requires split commits or explicit waiver); `max_tool_calls: 120` hard checkpoint/rotate trigger (below `150` ceiling).
- **Cross-file contract ping:** Specify shared golden fixtures for cross-language schemas, all validation gate refs, ownership/teardown/lock/timeout budgets, and `flag=0` fallback behavior.
- **Anti-tautology & completion line:** Require real loaders, oracle-pass + sabotage-fail across 100% of declared targets, subprocess env-secret/stdout-flood/timeout-reap tests, a red-before-green regression guard, and the mandatory closing line:
  `UNVERIFIED / UNTESTED SURFACE: <exact list or "none">`.
- **Outcome taxonomy:** Emit strictly `VERIFIED | PARTIAL | UNVERIFIED | BLOCKED` (never upgrade `PARTIAL` to `VERIFIED`). Escalate to the user only on irreversible boundaries or repeated failures (`attempt >= 3`).

## 2. Always-On `@chief-architect-advisor` Protocol

For multi-file `/swarm` campaigns:

1. **Turn-1 Spawn:** Spawn a persistent `@chief-architect-advisor` on the highest-reasoning tier with strict **read-only** rights (zero edit, build, shell, or execution mutations) so it stays zoomed-out and noise-free.
2. **Turn-1 Bootstrap Read:** Before replying, the advisor reads `AGENTS.md`, `CONTRIBUTING.md`, architecture docs, active handoff/lessons, domain skills, active plan, and scoreboards.
3. **Verbatim 4-Block Anti-Sycophancy Format (`<= 250` words, zero cheerleading/filler):**
   - `[TUNNEL-VISION / UNBANKED-WIN CATCH]`
   - `[FIRST-PRINCIPLES PHYSICS CHECK]`
   - `[ANTI-LAZINESS & PARALLELISM WHIP]`
   - `[EXACT NEXT 1–3 MOVES]`
4. **4 Mandatory Consultation Gates:**
   - **Gate A — Pre-Run / Plan:** Validate architecture spine, ownership splits, and highest-ROI sequence.
   - **Gate B — Post-Run / Regression:** Consult before disabling a lever, accepting a workaround, or locking a candidate.
   - **Gate C — 8-Min Anti-Stall / Anti-Sole-Hero:** Trigger whenever `>= 8 min` elapse with `0` critical-path completions or the coordinator starts serializing work manually.
   - **Gate D — Pre-Promotion / Pre-Closeout Pre-Mortem:** Audit blindspots before tagging, pushing, or closing the campaign.
5. **5-Min Perpetual Whip & Roster Hygiene:**
   - Keep a `300s` non-cancelling whip timer during active campaigns.
   - Reuse persistent specialists via `@mentions` (zero `-2..-4` clones); kill retired wave workers immediately (`<= 6` parallel subagents/wave, `<= 8` live roster).
   - Evict/investigate stale locks (`> 2` cycles) and silent workers (`2` missed heartbeats); if `>= 2` lanes die, shrink to critical path.
6. **1-Turn Deep-Consultant Packet & 3-Gear Quota Governor:**
   - Have a lightweight briefer assemble a `<= 3 KB` self-contained brief so the deepest reasoning tier replies in **1 turn** (`0` file-crawl loops).
   - Scale parallelism and daily deep consults by remaining quota: `100->60%` (`<= 6` parallel / `<= 6` consults), `60->30%` (`<= 4` / `<= 2`), `< 30%` (`<= 2–3` / `0`). Enforce explicit model-tier policy with zero silent downgrades.

## 3. Independent Verification Chain (Zero Self-Approval)

- **Gate 1.5 — Eval-Integrity Auditor:** Scorer negative controls, live wire-param echo, `N=5` canary transcripts, and fail-closed parity first (see [host-contract-and-verification.md](./host-contract-and-verification.md)).
- **Gate 2.5 — Adversarial Red-Team (Diff-Only):** Audits `git diff --stat` + `<= 150`-line hunks on a 6-point mechanical checklist: (a) boundary/tail shapes & disjoint `files_owned`; (b) `flag=0` byte-identity; (c) `flag=1` dispatch reachability & zero threshold dodging; (d) silent fallbacks, leaks, or resource violations; (e) public-boundary scan (`0` hits); (f) config/schema sync & publication integrity. Peer-routes defects directly to implementer without waking `@coordinator`.
- **Gate 3.5 — Context-Stripped Fact-Checker:** Audits ONLY raw primary artifacts (JSON receipts, diffs, transcripts — ignores summaries). **Forced-dissent rubric:** bare `LGTM`/`PASS` is invalid; must list **3 concrete ways** the claim could be fake, misconfigured, or label-swapped and falsify each against exact `file:json_path`, recomputing tables/deltas programmatically.
- **Gate 4 — Independent Verifier:** Treats producer reports as hypotheses and artifacts as truth. Zero-skip check count + negative control (`0` executed or skipped checks = `FAILURE`); requires BOTH static call-site wiring AND runtime dispatch evidence through the exact user-facing path. Emits `VERIFIED | PARTIAL | UNVERIFIED | BLOCKED`.

## 4. Anti-Compaction & Memory Hygiene

- **Zero chat-only plans:** Context compacts and resets. Persist canonical task/receipt/mailbox state on disk (SQLite WAL + append-only mailboxes) so fresh `0 MB` sessions resume cleanly.
- **Fixed 3-hop read order:** `handoff (<= 15 KB)` -> `master plan` -> `active sprint (<= 4 KB)`, paired with a synced coordinator scratchpad (`<= 5 KB`).
- **Transcript rotation:** Rotate coordinator sessions cleanly once transcript size reaches `>= 3.0 MB` (when 100% of state is persisted on disk).
- **Truth taxonomy (`truth_class`):** Classify durable docs explicitly (`current | plan | decision | evidence | research | reference | runbook | risk | historical | index | superseded`), keeping one canonical index per domain and archiving superseded history verbatim instead of deleting or bloating active indexes.
- **Zero root symlinks/junctions:** Prevent double-indexing across tooling.
- **Lessons discipline:** Append one evidence-pointed line to project lessons when discovering a new failure mode; do not mutate playbooks or skills mid-session.

## 5. Diagnostic Laws & Execution Safety

### Root-Cause Debugging Protocol
- **Two-attempt reset rule:** Never retry the same failing action a 3rd time. Stop and record *proven*, *refuted*, and *unknown*; inspect the closest direct authority (live logs, effective config, boundary interface); revise the root-cause model before attempt 3.
- **Exact red-capable loop first:** Build the cheapest truthful seam reproducing the exact user symptom (never substitute a nearby unit test). Read full stack/cause chains; search by concrete artifact (`file`, `function`, symbol), not symptom prose.
- **Reversal condition:** State the boundary condition that would reverse any config/trade-off recommendation in the same sentence.
- **Five Diagnostic Laws:**
  1. *Identical-boundary:* Constant timeout/failure threshold = configured limit, not load/flake — search config for that value.
  2. *Suppressed-class:* Histogram log classes across working vs broken eras before dismissing any class as noise.
  3. *Server-green / client-stall:* After first green E2E server proof, instrument the client/wire boundary immediately instead of re-editing server code.
  4. *Byte-shape:* On "equivalent" rewrite regressions, diff raw bytes (length shifts break implicit-length consumers).
  5. *Pooled-resource exhaustion:* Compare held-resource age vs idle/max lifetimes; audit symmetric acquire/release (`finally { close() }`, not only `commit`/`rollback`); simultaneous timeouts across callers = shared limit starvation.
- **Fix discipline:** Change one variable at a time; fix the earliest responsible owner (not a scratch/deployed copy); remove temporary probes before closeout.

### Execution Safety, Bounded Reads & Hang Prevention
- **Inner < outer explicit timeouts:** Every command carries an inner timeout that fires `15–60s` before the outer tool timeout. Budgets: inspect `10–20s / 30s`, syntax/AST `15–30s / 45s`, focused tests `60–120s / 150–180s`, builds `300–600s / +60s`.
- **Zero interactive stdin:** Enforce `BatchMode=yes`, no `-it`, `GIT_TERMINAL_PROMPT=0`, `PIP_NO_INPUT=1`, `--non-interactive`, `--no-pager`. Prefer LF payload scripts (syntax-checked) over complex inline quoting/heredocs.
- **Bounded reads:** Locate via `rg -n` or `git diff --stat`, read `<= 150`-line slices, redirect full logs to files (`<= 40` lines stdout), never paginate `> 300`-line dumps.
- **Active liveness & stall watchdog:** Poll PID/health every `5–10s`, abort on `30s` with zero progress (`STALL_TIMEOUT`). Never blind-sleep or abandon jobs; terminate only identity-checked process trees (never `killpg` the harness).
- **Test runner hygiene:** Run `--collect-only -q` first, use `-q -x`, per-test timeout, `faulthandler_timeout`, and `PYTHONUNBUFFERED=1`.
- **Windows PowerShell 5.1 discipline:** Never chain with `&&` or `||` (use `;` and check `$LASTEXITCODE`/`$?`); pass explicit `-TimeoutSec`/`--max-time` and `git --no-pager`; wait for process exit + brief settle pause + single check instead of polling fragile APIs mid-teardown.

## 6. 3-Tier Gate Matrix, Anti-Vibe & Meta-Kaizen

### 3-Tier "When to Run What" Gate Matrix
| Tier | Trigger | Required Checks |
|---|---|---|
| **Tier 1 (Inner Edit Loop)** | Every focused code edit | Fast contract/physics, exact math, boundary shapes, targeted red-before-green unit oracle. Zero essays or multi-agent audit chains. |
| **Tier 2 (Stacked Wave / Non-Bit-Identical)** | Multi-file wave or behavioral change | Focused E2E latency/throughput + distribution/schema parity + fast behavioral/tool-calling gate (`<= 18 min`, verifying `enable_thinking={True,False}` and `max_tokens` headroom). Keep only if speed AND quality pass. |
| **Tier 3 (Release / Promotion Gate)** | Winning release candidate | Reproducible config-driven boot (strict env diff), full 8 repo gates + adversarial security + `M=36` concurrency stress + clean-export sandbox + independent fresh-context verifier sign-off. |

### Cake-First Boundaries & Anti-Vibe Rules
- Protect real hard boundaries (correctness, safety/security, resource/context ceilings, fault survival); ignore harmless frosting during inner loops.
- **Same-or-Smarter + Faster:** Scalar/benchmark speed alone never ships without behavioral and tool-calling parity.
- **Opt-In Safety:** New behavior defaults to `0`/off and stays byte-identical to baseline until proven on real workloads.
- **Task-Proportional Process:** Obvious repair = smallest owner fix + focused oracle; bounded slice = compact contract + vertical slice; architectural change = 6-point spine; incident = contain + preserve evidence first; prose review = read & quote lines (no invented scripts/ratchets).
- **Own the whole state:** Patch canonical source owners (never scratch copies). When purging a value, audit all 4 lifetimes (deployed config, repo copy, frozen artifacts/worktrees, operator memory).
- **Explicit Human-Only Boundaries (`[H1..H5]`):** Act autonomously on technical fixes, tests, and ops; pause only for irreversible production contract swaps, capacity/context reductions, deleting active rollbacks/assets, disruptive host restarts, or third-party/upstream repo submissions.

### Kaizen Retrospective Critic & Standing Meta-Kaizen Triggers
- **Kaizen Critic (read-only, digest-first — zero raw transcript pagination):** Trigger at closeout (`> 1h` or `>= 2` rounds) or anomalies (`> 150` sprint tool calls, `> 40` turns or `> 20` file reads on a worker, `>= 2` retries, stall `> 2 min`, `> 15 min` idle wall time, or user correction). Output cap: `<= 3` proposals, `<= 2` lines each, citing numeric telemetry.
- **Standing Meta-Kaizen Audit:** Trigger after every stacked wave or `>= 2` consecutive partial rollbacks to prune sprawl, clear stale queues, check tunnel-vision vs user wall-time ROI, and fact-check claims against live code.

## 7. Zero-Public-Red-CI & Clean-Export Pre-Push Discipline

For the full reusable Git, GitHub, remote SSH Docker offload, and receipt contract, see [github-git-and-local-ci-ops.md](./github-git-and-local-ci-ops.md).

- **"100 local failures > 1 red public CI run":** Run `python scripts/local_ci.py --matrix full` before ANY push, PR, or tag. It exports a clean `git archive HEAD` (no `.git` inside the sandbox) and executes:
  1. Windows native checks (`bump_version.py --check`, `verify_doc_truth.py`, `check_tree_hygiene.py`, `check_workflows.py`, Python `3.11` AST check, `build.mjs` + SHA-256 `desktop/plugin.js` parity, `surface.test.mjs`, `pytest`, `hermes plugins validate --require-sdk`, `hermes plugins doctor --ci`)
  2. Remote SSH Docker Linux `3.11`/`3.12`/`3.13` checks using generic `HERMES_CI_SSH_HOST` or `$HOME/.config/local-ci/config.json` (protects RAM-contentioned workstations; never store private host aliases in git or receipts, and never run global Docker prune commands)
  3. SHA-bound receipt emission at `<git-common-dir>/local-ci-receipts/<SHA>.json` (`push_eligible: true` ONLY on a clean tree with Windows and Docker Linux passing; `--no-docker` and `--allow-dirty` always emit `push_eligible: false`)
- **Automated hygiene & pre-push gates:** Keep `.gitattributes` enforcing LF across text files, run `python scripts/check_tree_hygiene.py` (works both with `.git` and in `.git`-free archives for CRLF/mixed EOL, case collisions, stray `100755` exec bits, forbidden artifacts, Py3.11 AST, and cross-OS test hazards), run `python scripts/check_workflows.py` (permissions, timeouts, concurrency, deprecated commands, context-injection checks, Node-24-compatible action majors, gate parity), gate every push with `python scripts/pre_push_gate.py --ref HEAD --remote origin` (verifies receipt, freshness, Tag-After-Green-CI ancestry on `origin/main`, and noreply author/committer identity without modifying external privacy-guard hooks), and run read-only `python scripts/github_ops_audit.py --repo MAHDI-AQ/hermes-swarm` to inspect branch protection, branch count, tag-to-Release parity, and recent CI health.
- **Public repo & worktree hygiene:** Maintain `1` permanent branch (`main`), `<= 5` active branches, auto-delete on merge, curated SemVer tags strictly on merged `main` (pushed only after green CI), prefix-checked PR titles (`[Area] ...`), minimal `< 5 min` green CI workflows, and zero internal agent/tooling directories committed. Keep `.worktrees/` in global gitignore, prune retired trees (`<= 8` local), and never prune trees tied to `IN_PROGRESS`/`REVIEW`.
- **Publication & PR discipline:** Same-commit/same-sample provenance, zero metric substitution, zero hidden regressions, visually inspect any rendered PNGs, strip internal wave/sprint codes and jargon. Split PRs exceeding `15` files or `600` lines unless pre-approved; one area per PR; fill PR templates verbatim (`n/a — <reason>`, never bare `n/a`); separate compile vs runtime proof (mark Draft if unverified); never force-push after review starts; commit with noreply identity + `TZ=UTC`; never pass `--no-verify`.
