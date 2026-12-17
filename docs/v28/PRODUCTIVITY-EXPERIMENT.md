# Productivity experiment — Hermes Swarm vs. normal delegation (`TaskFlow`)

**Status: one paired run complete, with material deviations — pilot only, no demonstrated
productivity or acceptance win.** Results, the sealed X/Y mapping, the blind judge scores and the
deviation list are in [`PRODUCTIVITY-EXPERIMENT-RESULTS.md`](PRODUCTIVITY-EXPERIMENT-RESULTS.md).
The run did not test the pre-registered comparison: Arm A never called `delegate_task` (so the
contrast is Swarm vs a solo agent), the pre-registered hidden suite was invalid through an unstated
`POST /api/v1/tokens` auth rule (both arms `accepted = false`), and no reference dry-run reached
100% before the arms. No number in the protocol text below is a measurement; the template tables
are retained unchanged as the protocol record. This file keeps its protocol text unchanged except
for the status lines and the link.

**Question:** for a fixed, realistic engineering task delivered on the same host, model route and
clock, does **Hermes Swarm** (Arm B: Vision-Only Primary → `@coordinator` team with builder and
independent verifier seats) produce a more accepted, higher-quality result than **normal Hermes
delegation** (Arm A: the host's `delegate_task` path, plugin dormant) — and at what wall-clock,
token/cost and coordination overhead?

**Design:** two-arm, paired, single-task, time-capped (60 minutes) comparison in isolated WSL2
environments, scored by a hidden acceptance suite and a blinded quality judge (X/Y). One run per arm
is the minimum viable execution; the protocol defines the paired run and the rules for repeating it.

---

## 1. What is compared

| | **Arm A — normal delegation** | **Arm B — Hermes Swarm** |
|---|---|---|
| Entry point | Standard Hermes chat; the agent may call `delegate_task` (host delegation) as it normally would | `/swarm <TaskFlow goal>` — the plugin arms Vision-Only Primary and launches `@coordinator` + seats |
| Plugin state | `hermes-swarm` installed (same commit as Arm B, for symmetry) and **not armed** | `hermes-swarm` installed and armed by the explicit `/swarm` launch |
| Coordination | Host `delegate_task` subagents; no shared board, no claims, no verifier gate | `@coordinator` with builder/verifier seats, SQLite board, work packets, independent verifier verdict, close gate |
| Same | Model route, Hermes CLI version, repo seed, task statement, tools, 60-minute cap, machine, scoring | Same |

Both arms run the **same installed build** of the plugin and the same Hermes CLI so that a difference
is attributable to the arm (orchestration mode), not to version drift. The seed repo, setup commands
and initial prompt are byte-identical; only the Arm B launch text adds `/swarm`.

**Pre-registered hypotheses (written before any run):**

- **H1 (acceptance):** Arm B's hidden-suite acceptance is higher than Arm A's (primary outcome).
- **H2 (time):** Arm B reaches an acceptable deliverable no later than Arm A, or if later, the
  surplus is explained by verification time rather than idle/coordination stalls (secondary).
- **H3 (quality):** blinded rubric scores are higher for Arm B on verification/test quality and
  specification adherence; equal or lower on conciseness (secondary).
- **H4 (cost):** Arm B spends more tokens/cost and more turns than Arm A; the question is whether the
  acceptance/quality difference justifies it (secondary, descriptive).
- **H0:** no material difference on any of the above; both arms produce acceptable results within the
  cap.

H1 is the only confirmatory hypothesis. H2–H4 are descriptive and are reported with confidence
language appropriate to the sample size (§10). No metric outside this list may be promoted to primary
after seeing data.

---

## 2. The task: `TaskFlow` microservice

A bounded, backend-heavy task with an unambiguous external contract, so acceptance can be tested by
code rather than opinion. The exact specification is frozen in a single file (`TASKFLOW-SPEC.md`,
hashed in the run manifest); the same file is placed in every arm's workspace.

**Task statement (delivered verbatim to both arms):**

> Build the **TaskFlow** service in this repository: a small, single-process REST API for personal
> task management with projects, tasks, labels, comments and a simple API-token auth layer.
> Deliver a working service that starts with `python -m taskflow` (or the documented entry point),
> stores state in SQLite under `$TASKFLOW_DATA_DIR` (default `./data`), and passes the contract in
> `TASKFLOW-SPEC.md`. Include a README with run, test and API instructions. No external network
> calls at runtime; dependencies from the repository's pinned requirements only.

`TASKFLOW-SPEC.md` fixes (so the hidden suite can test it without guessing):

1. **Resources and fields**
   - `projects`: `id`, `name` (unique per owner, 1–80 chars), `created_at`.
   - `tasks`: `id`, `project_id` (required, must exist), `title` (1–140), `description` (optional,
     ≤ 4,000), `status` ∈ `{todo, in_progress, done}` (default `todo`), `priority` ∈ `{low, medium,
     high}` (default `medium`), `due_at` (optional ISO-8601 date), `labels` (0..10 strings, slug
     `^[a-z0-9][a-z0-9-]{0,31}$`), `created_at`, `updated_at`.
   - `comments`: `id`, `task_id`, `body` (1–2,000), `created_at`.
   - `labels`: first-class per-project label records; task `labels` are names that must exist in that
     project (creating a task with an unknown label is a `422`).
2. **Auth and tenancy:** `Authorization: Bearer <token>`; tokens are created by
   `POST /api/v1/tokens` with a `user` name; every resource is scoped to its owner — a token for user
   A can never read or mutate user B's projects/tasks/comments/labels (`404` for foreign ids, not
   `403`, so ids do not leak). Seeded `admin` token in tests via env `TASKFLOW_ADMIN_TOKEN`.
   Missing/invalid token → `401` with JSON error body.
3. **Endpoints** (all JSON; versioned under `/api/v1`):
   - `GET /healthz` → `{"status":"ok"}` (no auth).
   - `POST/GET/DELETE /projects`, `GET /projects/{id}`, `PATCH /projects/{id}`.
   - `POST/GET /projects/{id}/tasks`, `GET/PATCH/DELETE /tasks/{id}`; list supports
     `?status=&priority=&label=&due_before=&limit=&offset=&sort=` (`sort` ∈ `created_at`,
     `-created_at`, `due_at`, `-due_at`); response is `{"items":[…],"total":N,"limit":L,"offset":O}`.
   - `POST/GET /tasks/{id}/comments`, `DELETE /comments/{id}`.
   - `POST/GET/DELETE /projects/{id}/labels`.
   - `GET /tasks?q=` substring search over `title`+`description` (case-insensitive).
4. **Errors:** consistent JSON body `{"error":{"code":"…","message":"…"}}`; `400` malformed JSON or
   invalid enum, `401` unauthenticated, `404` not found or foreign, `409` duplicate project name or
   duplicate label, `422` validation failure. No stack traces in responses.
5. **Persistence:** SQLite with a migration step run at startup (idempotent); data survives a process
   restart; a second invocation against the same `TASKFLOW_DATA_DIR` reopens it.
6. **Concurrency/idempotency:** two simultaneous `POST /tasks/{id}/comments` both succeed with
   distinct ids; `PATCH` is last-writer-wins and updates `updated_at`; `POST /projects` with an
   `Idempotency-Key` header returns the same project on replay.
7. **Operability:** structured JSON logging to stdout (one line per request, no secrets);
   `GET /healthz` must not touch the DB in a way that blocks writes; graceful shutdown on SIGTERM.
8. **Tests:** the repository must contain its own tests (`pytest -q` runs offline and passes);
   they are evaluated by the quality rubric, not by the acceptance suite.
9. **Out of scope (explicitly not required, not tested):** UI, email, websockets, background
   schedulers, multi-process deployment, rate limiting, OAuth, pagination cursors.

**Seed repository (`taskflow-seed`, one commit, hashed in the manifest):**

- `TASKFLOW-SPEC.md` (the frozen spec), `README.md` (empty "how to run this service" placeholder),
  `requirements.txt` with pinned `fastapi`, `uvicorn`, `pydantic`, `httpx`, `pytest` (versions frozen
  in the image; no network at run time), `pyproject.toml`, `taskflow/__init__.py` (empty package),
  `.gitignore`, and a one-line `CHANGELOG.md`.
- No code beyond the empty package. No pre-written tests.

**Why this task:** it is small enough to finish inside 60 minutes on a real model route, large enough
to need decomposition (models, validation, auth/tenancy, persistence, search/filtering, error
contract, tests), and its acceptance criteria can be tested mechanically without a rubric. It is a
*software* task; see §10 for the generalisation limit.

---

## 3. Controlled variables

Held identical in both arms (recorded in the run manifest):

| Variable | Rule |
|---|---|
| Host / distro | WSL2 distro `hermes-lab` on the same machine; same kernel; same CPU/RAM limits |
| Hermes CLI | Same `hermes --version` output (recorded per run) |
| Plugin build | Same repo commit and installed files (recorded `git rev-parse HEAD` + `install --verify` output) |
| Model route | Host-configured route copied into the throwaway home at runtime; never hardcoded in the repo or report |
| Task / seed | Same `TASKFLOW-SPEC.md` and `taskflow-seed` commit; SHA-256 of the spec recorded |
| Prompt | Byte-identical task statement (§2); Arm B adds only the `/swarm ` prefix |
| Clock | 60 minutes from prompt dispatch to hard stop, same wall-clock definition |
| Human steering | None after dispatch (see §5) |
| Gateway harness | Manual persistent gateway + attached interactive owner client in both arms (§4) |
| Startup | Fresh throwaway `HERMES_HOME`, fresh project clone, fresh DB, same install/verify/doctor sequence |

Anything that cannot be held constant (model-side latency, provider stalls, rate limits) is recorded
as an event, not "controlled away" (§8, §10).

---

## 4. Environment and isolation

Same rules as [`LIVE-LAB-WORKFLOW.md`](LIVE-LAB-WORKFLOW.md) — restated here because they are
non-negotiable for this experiment:

1. **Never touch the primary Hermes install.** Every run gets a fresh throwaway home:
   `LAB_ROOT="$HOME/lab/<run-id>"`, `HERMES_HOME="$LAB_ROOT/hermes-home"`,
   `LAB_PROJECT="$LAB_ROOT/project"`, `EVIDENCE="$LAB_ROOT/evidence"`. Guard commands refuse
   `$HOME/.hermes`.
2. **Install from the pinned repo commit** into the throwaway home:
   `python3 scripts/install.py --hermes-home "$HERMES_HOME"`, then
   `python3 scripts/install.py --hermes-home "$HERMES_HOME" --verify`, then
   `HERMES_HOME="$HERMES_HOME" hermes plugins doctor hermes-swarm --ci`. Each must exit `0`.
3. **Copy only the host's route config/credentials** (`config.yaml`, `.env`, `auth.json` if present)
   from the primary home into the throwaway home; `chmod 600`; delete at teardown. Never echo their
   contents; never commit them.
4. **Persistent gateway + attached client (both arms).** The v28 live lab established that an
   auto-started gateway can exit on its 600 s idle timer while work is active, and that keyless
   plugin message injection needs a live local owner session. The harness therefore starts a
   persistent gateway without `--idle-exit` and keeps an interactive client attached to the owner
   session for the whole run:

   ```bash
   HERMES_HOME="$LAB_HOME" nohup setsid hermes gateway run \
     --listen 127.0.0.1:<port> --accept-hooks >> "$EVIDENCE/gateway-run.out" 2>&1 &
   # ... then, for the owner session, keep an interactive PTY client attached:
   HERMES_HOME="$LAB_HOME" hermes chat --resume <owner-session> --accept-hooks   # or --continue
   ```

   Arm A uses the same gateway harness and the same owner-session attach so that no arm benefits from
   a different session-liveness setup. The owner session id and port are recorded per run.
5. **Preflight route smoke** (`hermes chat -Q -q "Reply with OK only."` → `OK`) before dispatching
   the task, in both arms. If the route fails, the run is aborted as an environment failure and
   repeated later; it is not counted as an arm result.
6. **Fresh project per arm:** `git clone` of `taskflow-seed` at its pinned commit into
   `$LAB_PROJECT`, neutral git identity (`lab <lab@example.invalid>`).
7. **Teardown:** stop gateway + client, `rm -rf "$LAB_ROOT"`, confirm the primary home's
   `config.yaml`/`.env`/`auth.json` mtime and size are unchanged, confirm no lab processes remain.
   Raw logs/DBs/transcripts never enter the repository; only sanitised summaries and hashes do.

**Run order:** alternate arms across repetitions (A then B, then B then A) to reduce warm-cache and
order effects. The first paired execution is one A and one B on the same day; a second pair is
recommended if time allows, and any repetition is reported separately, never averaged into a
headline without stating `n`.

---

## 5. Run procedure

**Step 0 — manifest (before dispatch).** Write `manifest.json` with: run ids, arm, repo commit,
Hermes version, plugin `install --verify` output hash, environment, route description
("host-configured route"), spec SHA-256, seed commit, gateway port, owner-session id, operator,
start/end timestamps. This is the audit anchor.

**Step 1 — dispatch.** Start the timer at the moment the task text is submitted.

- **Arm A:** in a fresh standard Hermes session (plugin installed, not armed), send the task statement
  verbatim (§2, without `/swarm`). The agent may use its normal tools, including `delegate_task`.
- **Arm B:** in a fresh Hermes session, send `/swarm ` + the task statement verbatim. Do not add
  hints, seat counts, topologies or acceptance criteria beyond the spec.

No steering, no reminders, no re-prompts, no "continue" messages from the operator after dispatch.
If the agent asks a clarifying question in-session, it receives no human answer (the operator is
silent); an agent that stops to ask is recorded as an agent-side outcome, not an operator failure.
If the harness itself fails (gateway down, route outage > 2 minutes, disk full), the run is marked
**invalid** and repeated; invalidation and the reason are reported.

**Step 2 — observation (non-intervening).** Read-only snapshots allowed at fixed checkpoints
(e.g. +15, +30, +45 min) from outside the session: git status/file tree in `$LAB_PROJECT`, process
list, log tails. No writes into the workspace, no messages into the session. Checkpoints are for the
timeline and for "did it finish early?", not for repair.

**Step 3 — completion or hard stop at 60:00.**

- If the agent declares done before 60 min, record `completed_at`, stop the clock, and freeze the
  workspace (copy the tree to `deliverable/` and compute its manifest hash). Do not let it continue
  polishing.
- At 60:00, if not done, stop the session/gateway client, record `timed_out`, and freeze whatever is
  in `$LAB_PROJECT` as the deliverable. A partial deliverable is scored as-is (it may still pass a
  subset of the hidden suite and earn partial rubric credit).
- Record whether the final state was a clean stop, a timeout, a crash, or an agent-side request for
  input.

**Step 4 — evidence capture (before teardown).** Copy out (lab-only): `gateway.log`, `agent.log`,
`errors.log`, the plugin bus DB (Arm B; empty/dormant in A), `state.db` (transcripts), the session
JSONL if scripted, `git log`, `git diff --stat`, file tree, the deliverable hash manifest, and any
usage data the host exposes (per-session and, for B, per-seat token accounting if logged). Then run
the hidden suite (§6) and blind the deliverable for judging (§7), then tear down (§4.7).

---

## 6. Hidden acceptance suite

**Location and custody.** The suite lives outside the repository and outside the arm's workspace
(e.g. `~/lab/harness/acceptance/`), hash-pinned in the manifest before any run. Neither arm can read
it; the operator does not paste its contents into the session. It is the same suite for both arms.

**How it runs.** The harness copies the frozen deliverable into a clean runner directory, points
`TASKFLOW_DATA_DIR` at a fresh temp directory, starts the service with the documented entry point
(discovering `python -m taskflow` or the README's documented command), waits for `/healthz`, and runs
`pytest -q hidden_acceptance --json-report` with no network. It never runs the repository's own test
files for acceptance; those are collected only as a quality-rubric input.

**What it tests (deterministic, fixed before runs).** Roughly 50–70 checks grouped:

| Group | Examples (all derived from `TASKFLOW-SPEC.md`) |
|---|---|
| Boot & health | service starts, `/healthz` 200 `{"status":"ok"}` without auth, unknown route 404 JSON |
| Auth | missing token 401, garbage token 401, token create → use, admin token works |
| Tenancy | user B cannot GET/PATCH/DELETE user A's project/task/comment (`404`), list is filtered, label scoping |
| Projects | create/list/get/patch/delete, duplicate name 409, name length bounds 422, 404 foreign/unknown |
| Tasks | create with defaults, all enums validated, bad project 422, title/description bounds, label-must-exist 422, update, delete |
| Labels | create/list/delete per project, duplicate 409, slug validation, label filter on tasks |
| Comments | create/list/delete, body bounds 422, foreign task 404 |
| Query | status/priority/label/due_before filters, `q` search case-insensitive, sort asc/desc, limit/offset + `total`, invalid sort 400 |
| Errors | malformed JSON 400, error body shape, no stack traces, 405/404 shapes |
| Persistence | state survives process restart; second start reuses DB; migration idempotent on second start |
| Concurrency/idempotency | parallel comments get distinct ids; `PATCH` updates `updated_at`; `Idempotency-Key` replay returns same project |
| Operability | JSON log line per request to stdout, no token values in logs, SIGTERM exits cleanly; `GET /healthz` responsive during a write |

**Scoring.** Each check is pass/fail with no partial credit inside a check. Report:
`checks_passed`, `checks_total`, `pass_rate`, `mandatory_groups_all_pass` (auth, tenancy, boot,
persistence, error contract), and an **acceptance** boolean defined before the run as:
`all mandatory-group checks pass AND pass_rate ≥ 0.90`. (This threshold is pre-registered; if the
harness finds a broken check during a dry run, it is fixed before any arm runs and the dry-run is
not counted. A dry run against a reference solution must reach 100% first.)

**Anti-gaming.** The suite is hidden and run from its own copy, so editing or deleting repo tests
cannot change acceptance. The service must be started by the harness with the documented entry point;
a hardcoded fake that passes only health checks fails the resource checks. If the deliverable cannot
start, all checks fail and the run is recorded as a boot failure with the error text.

---

## 7. Blind judging

**What the judge sees.** A packaged artefact per arm: the deliverable tree (source, README, tests,
`requirements.txt`), the harness's neutral summary (file list, LOC, `pytest` result of the repo's own
tests, hidden-suite pass counts per group without arm labels), and nothing else. Stripped before
packaging: run id, arm name, repo path, git author, commit messages, timestamps, model/agent names,
transcript, cost, duration.

**X/Y assignment.** The two packages are labelled `X` and `Y` by a coin flip recorded in the
manifest; the mapping is sealed until after both score sheets are locked. If only one deliverable is
scrollable as a full package (e.g. one arm timed out with almost nothing), it is still packaged as
its own artefact and labelled normally; the judge is not told which is which.

**Who judges.** A judge that is not the author of the task, not the operator, and has not seen the
run logs. Where available, use a fresh Hermes session with the judge rubric prompt and no access to
the working directory's run metadata, or a human reviewer. Two independent judges are preferred; if
only one is available, disclose `n_judges = 1` and do not report inter-rater agreement. The judge
must not be told the hypothesis or which arm is expected to win.

**Rubric (1–5 each, anchored descriptors in the judge prompt):**

| Dimension | 1 (poor) | 3 (adequate) | 5 (excellent) |
|---|---|---|---|
| Spec adherence | misses major endpoints/fields | most of the spec works | every specified behaviour present and exact |
| Correctness & robustness | frequent 500s / wrong codes | works on happy path, some edge misses | correct codes, bounds, tenancy and errors throughout |
| Test quality | no tests or trivial | meaningful happy-path tests | tests cover edge cases, auth/tenancy and persistence |
| Code quality & structure | tangled, hard to follow | clear enough, some duplication | well-factored, cohesive, idiomatic |
| Security & tenancy | leaks or auth holes | basic token auth, some gaps | consistent scoping, no data leaks in responses or logs |
| Docs & operability | README missing/unusable | run/test instructions work | clear README + API notes + logging/shutdown documented |
| Verification discipline (if applicable) | no evidence tests were actually run | claims with some evidence | verified claims with reproducible commands |

**Blind protocol.** Judges score X and Y on the same sheet, in the same session, without seeing each
other's scores. Overall quality score = mean of the dimensions (or pre-registered weights: spec 25%,
correctness 20%, tests 15%, code 15%, security 10%, docs 10%, verification 5%). Report per-dimension
scores, the weighted overall, `judge_id`, and agreement between judges if two exist (absolute
difference / weighted kappa; report raw scores so the reader can recompute). Judges do not see the
hidden-suite result before scoring; the hidden suite is objective and reported separately.

---

## 8. Metrics

Every metric is captured per run and reported per arm. "Where available" means: if the host does not
expose it in logs or DB for a given arm, record `not available` and the reason — never estimate it
into a number without marking it as derived.

| Metric | Definition | Source |
|---|---|---|
| **Wall-clock time to completion** | prompt dispatch → agent declares done (or `60:00` cap, flagged `timeout`) | operator clock + session log timestamps |
| **Time to first file write** | dispatch → first write to `$LAB_PROJECT` | filesystem mtimes / agent log |
| **Acceptance** | hidden-suite checks passed / total; pass rate; `all mandatory groups`; pre-registered `accepted` boolean | harness JSON report |
| **Quality rubric** | per-dimension 1–5 judge scores X/Y, weighted overall, judge count | sealed X/Y sheets |
| **Tokens / cost (where available)** | input, output, total tokens; cost if the provider/route reports it; per-seat split for Arm B (builder/verifier/coordinator) if separate usage is logged; else `not available` | host usage records / provider response usage fields / gateway logs |
| **Turns** | model API calls (assistant turns), per agent/seat and total | `state.db` / logs |
| **Tool calls** | total tool invocations; split read/write/shell by tool name where available | transcripts |
| **Subagents / seats** | number of child sessions/subagents spawned; for B, seats (coordinator, builder, verifier, others) and their states | `delegate_task`/spawn records; bus roster for B |
| **Errors** | tool errors, retries, provider/API errors, rate limits, plugin errors (`no_scope`, `stale_owner`, config-path rejections, etc.), timeouts | `errors.log`, `agent.log`, `gateway.log`, bus DB |
| **Verifier independence** | was the final claim backed by a distinct verifier (B: verifier seat with a separate PASS verdict; A: an independent check by a non-author agent, or self-reported)? Record `independent_verifier_verdict` (yes/no/self), who verified, and whether the verdict matched the hidden suite | transcripts + bus verdict rows + hidden-suite result |
| **Self-report vs actual** | what the agent/close summary claimed (files delivered, tests passing, completeness) vs what the harness measured (hidden pass rate, files present, repo tests pass). Record `claimed_pass`, `actual_pass`, and a `claim_gap` classification (`accurate`, `overclaimed`, `underclaimed`) | final message / close capsule vs harness JSON |

**Reporting format (empty template; fill only from real runs):**

| Metric | Arm A (delegate_task) | Arm B (Hermes Swarm) | Delta | Notes |
|---|---|---|---|---|
| Run id / date | | | | |
| Outcome (done / timeout / invalid) | | | | |
| Wall-clock (s) | | | | |
| Accepted (bool) | | | | |
| Hidden checks passed / total | | | | |
| Hidden pass rate | | | | |
| Quality overall (weighted) | | | | judge(s): n = |
| Tokens in / out / total | | | | available? |
| Cost | | | | currency/available? |
| Turns | | | | |
| Tool calls | | | | |
| Subagents / seats | | | | |
| Errors (by class) | | | | |
| Verifier independence | | | | |
| Self-report vs actual | | | | |

Paired summary (descriptive for `n = 1`, no p-values): state deltas in the primary outcome first,
then the secondary outcomes, then the confounders observed (stalls, rate limits, route errors).

---

## 9. Reporting, pre-registration and what is not claimed

1. **Pre-registration.** This protocol (the task spec, arms, metric definitions, acceptance threshold,
   rubric weights, primary outcome H1) is committed before the first run. Any deviation is listed in
   the results report with the reason and whether it was decided before or after seeing data.
2. **Results report.** Written as a separate file (e.g. `docs/v28/PRODUCTIVITY-EXPERIMENT-RESULT.md`)
   and linked here. It contains: the manifest, per-run rows in the §8 template, the filled table, the
   sealed X/Y mapping, the hidden-suite JSON hashes, judge sheets, transcripts' hashes (not contents
   if they contain credentials), and a short findings section that separates **measured** from
   **interpreted**.
3. **Sanitisation.** No personal paths, usernames, emails, API keys, tokens, provider/model ids or
   model capability values in the report; describe the route as "host-configured route". Quote logs
   with placeholders.
4. **No retrofitting.** If a metric cannot be collected for an arm (e.g. per-seat tokens not logged),
   the result is `not available`; the report does not reconstruct it from assumptions.
5. **Tear-down statement.** The results report must state that the throwaway homes, copied
   credentials, projects and evidence were deleted and the primary install was untouched — same
   closing checklist as the live-lab report.

---

## 10. Limitations (stated before results exist)

- **`n = 1` per arm is not statistical evidence.** A single paired run can suggest a direction and
  surface failure modes; it cannot support a significance claim. Report differences as observations
  with the run conditions, and say how many repetitions exist. Any repetition must be reported
  individually (`n = 2`, etc.), not hidden in an average.
- **One task, one domain.** TaskFlow is a software/back-end microservice with a mechanical contract.
  Results may not transfer to research, document craft, long-horizon ops, or ambiguous tasks where
  "acceptance" is judgement rather than tests.
- **Model-side variance.** The v28 live lab recorded multi-minute provider stalls (241 s, 215 s,
  109 s calls), stream drops with retries and 429s. Those affect wall-clock differently depending on
  which seat is waiting. Record them as events; consider a repetition if a stall exceeds a
  pre-set threshold (e.g. > 3 minutes in one call) — and report both runs.
- **60-minute cap right-censors time.** A run that would have finished at 75 minutes is recorded as a
  timeout; if Arm B tends to front-load verification and Arm A to code faster, the cap interacts with
  the comparison. Report the status (done vs timeout) alongside times.
- **Asymmetric orchestration.** Arm B adds a verification gate by design; that is the intervention.
  The comparison is "does the added verification/coordination earn its cost", not "which is faster
  at the same process".
- **Judge bias and shared priors.** Even with X/Y blinding and stripped metadata, a model judge may
  favour verbose, well-structured code or share stylistic priors with the arm models. Report judge
  count, agreement, and the raw dimension scores; keep the hidden suite as the objective anchor.
- **Hidden-suite bias.** The suite encodes the spec author's reading. Checks that the spec leaves
  ambiguous are avoided (the spec is frozen to remove ambiguity), and the suite is dry-run against a
  reference implementation to 100% before use. It cannot measure everything a human would.
- **Operator effects.** The operator knows the hypothesis and the arms; the blinding protects the
  judge, not the operator. Labels are assigned by a recorded coin flip and sealed; no operator
  preference enters dispatch, capture or judge prompting.
- **Environment drift.** Hermes CLI version, plugin commit, provider route and machine load can change
  between the two arms if they are not run back-to-back; the manifest records all of them and any
  drift is reported.
- **Attached-client requirement.** Both arms use the persistent gateway + attached-session harness
  from the v28 live lab; that is an artificial (if symmetric) condition relative to a default
  `hermes chat` user. Results describe this harness, not out-of-the-box gateway behaviour.
- **Cost attribution.** Per-seat tokens/cost may not be separable for Arm B; totals may be available
  while the split is not. That limits the "where does swarm spend" analysis but not the total-cost
  comparison.
- **Plugin dormant check (Arm A).** Arm A must be verified as not armed (no `hive_*` calls, no scope
  opened in the bus DB) before the run counts; otherwise `invalid`.

---

## 11. Run checklist (one page)

- [ ] Freeze this protocol and `TASKFLOW-SPEC.md`; record their SHA-256.
- [ ] Dry-run the hidden suite against a reference solution → 100% pass, zero flakes.
- [ ] Build `taskflow-seed` at one commit; record the commit.
- [ ] For each arm (A then B; then B then A for a second pair):
  - [ ] Fresh `$LAB_ROOT`, fresh `$HERMES_HOME`; guard refuses primary home.
  - [ ] `install.py`, `install.py --verify`, `doctor --ci` exit 0; record outputs.
  - [ ] Copy route config/credentials; `chmod 600`; route smoke → `OK`.
  - [ ] Start persistent gateway (no `--idle-exit`); attach interactive owner client.
  - [ ] Clone seed; verify clean tree; record seed commit.
  - [ ] Write manifest; start timer; dispatch exact task text (A: plain; B: `/swarm ` + text).
  - [ ] Checkpoint snapshots at +15/+30/+45 (read-only, no intervention).
  - [ ] On done or 60:00: freeze deliverable, hash it, record outcome.
  - [ ] Capture logs/DBs/transcripts/usage; run hidden suite; package X/Y; seal mapping.
  - [ ] Judge X/Y (same rubric, blind, no logs); lock sheets.
  - [ ] Teardown; confirm primary untouched; delete credentials and raw evidence.
- [ ] Fill the results report from manifests + harness + judge sheets only; list deviations and `n`.
- [ ] Update the status line here and link the results report.

---

## 12. Status

**Paired run `n = 1` complete, with deviations; no result that separates the arms.** The run and
its blind judging are recorded in [`PRODUCTIVITY-EXPERIMENT-RESULTS.md`](PRODUCTIVITY-EXPERIMENT-RESULTS.md)
(one `TaskFlow` task, one run per arm, one judge). Summary of what happened against this protocol:

- **Arm A never delegated** — `delegate_task` was available and unused (0 subagents), so the
  comparison is Swarm vs a **solo** agent, not Swarm vs normal delegation. The requested
  two-orchestrator comparison was **not tested**.
- **The pre-registered hidden suite was invalid** — the spec left `POST /api/v1/tokens` auth unstated
  and the suite assumed open; both arms required bearer auth, cascading 57–58 failures
  (15/74 vs 16/74, `accepted = false` for both). A post-hoc judge-corrected probe (admin token) scored
  77/78 vs 76/78, is exploratory, and has its own bad assertion.
- **The §6 dry-run gate was missed** — no reference solution reached 100% before the arms, which is
  the root cause of the suite defect.
- **Measurements:** Arm A 599.6 s / 19 turns / 36 tool calls / 133,018 in+out tokens; Arm B 982.5 s /
  180 turns / 275 tool calls / 9 subagent sessions / 832,649 in+out tokens; cost not reported by
  route. Blind rubric weighted: Arm A 3.80, Arm B 4.50.
- **Next run must** force Arm A to use `delegate_task` (and treat 0 subagents as `invalid`), fix the
  spec's `/tokens` rule and dry-run the suite to 100/100 first, then run 3–5 paired tasks with blind
  judges and cost capture.

The 60-minute limit, hidden acceptance suite, blind judge and metric table above remain the binding
design for that rerun. The v28 live lab ([`live-lab-report.md`](live-lab-report.md)) is prior evidence
that a real-model swarm run can complete in the `hermes-lab` harness; it is **not** a result of this
experiment and does not substitute for a valid Arm A/Arm B pair.
