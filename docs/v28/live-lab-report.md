# Live lab report — 20261217T101227Z

- **Status: PASS on the `ee0167b` tree** — this run satisfies the real-model live-lab gate for the
  `0.28.0` release line; it is the only one of the four planned live labs that ran. The tagged
  release commit R1 (`405e468`) is five commits later and includes runtime/desktop changes this run
  did not exercise (explicit-only opt-in arming `c4acfe0`, narrow-header CSS `91fb7f3`).
- Date (UTC): 2026-12-17T10:12:27Z → 2026-12-17T10:45:03Z
- Distro / OS: `hermes-lab`, WSL2 (Ubuntu 24.04.5 LTS, kernel `6.18.33.2-microsoft-standard-WSL2`)
- Repo commit: `ee0167b` on `v28-master` (lab run tree; report branch `wave/28.23-live-lab2`).
  Tagged release commit R1 is `405e468`; the delta `ee0167b..R1` contains the version-string
  lockstep plus the opt-in arming change and narrow-header CSS, so the PASS tree is not
  behaviour-identical to the tagged tree. SwarmBench row 16 re-measures the explicit-only policy at
  the tag (`40/40` checks, zero gaps), but no real-model run covers the R1 delta.
- Plugin version: `27.0.0` at the lab run (`ee0167b`; manifest/verify output below) — the `0.28.0`
  lockstep commit changes only version strings, while R1 as a whole also changes runtime/desktop
  behaviour as noted above; installed from repo via `scripts/install.py`
- Hermes CLI: `Hermes Agent v1.0.1 (2026.9.24) · stable · local 1432f26bd6df`
- Model route: host-configured route (current lab route: DeepSeek 4.1 Flash); no credentials,
  provider/model IDs, or capability values recorded here
- Throwaway home: `$HERMES_HOME` (`<hermes-lab-home>/lab/20261217T101227Z/hermes-home`); primary home
  untouched: yes

## Gateway lifecycle mechanism (exact, as run)

The auto-started unmanaged gateway is not used for the run. The route smoke (`hermes chat -Q -q …`)
started a detached `gateway run --quiet --idle-exit` (PID observed, argv recorded); it was stopped
with `hermes gateway stop` (`✓ Stopped gateway for this profile`) before the task.

A **persistent gateway** was then started manually from the throwaway home, without `--idle-exit`
(manual `hermes gateway run` never arms the idle-exit watcher):

```bash
HERMES_HOME="$LAB_HOME" nohup setsid hermes gateway run \
  --listen 127.0.0.1:19119 --accept-hooks >> "$EVIDENCE/gateway-run.out" 2>&1 &
```

- Observed argv: `gateway run --listen 127.0.0.1:19119 --accept-hooks` — **no** `--idle-exit`.
- Listener confirmed on `127.0.0.1:19119`; `hermes gateway status` reported
  `✓ Gateway is running (PID 1188) (Running manually, not as a system service)`.
- Uptime measured at final inspection: **1878 s (≈31.3 min)** continuous through the whole task,
  with no idle exit (the task ran ~26.5 min from launch to scope close; evidence capture extended it).
- **Attached owner client:** because keyless plugin injection targets a *live local session* of the
  gateway, an interactive client was kept connected to the owner session for the rest of the run
  (`hermes chat --resume <owner-session> --accept-hooks` under a PTY driver; the session lease in
  `runtime/active_sessions.json` showed the client process as `live_session_id`). This is the
  documented second half of the mechanism: persistent gateway **plus** a client that stays attached,
  so coordinator resumption can be delivered.
- `/swarm <goal>` was launched first with the scripted one-shot client
  (`hermes chat -q "/swarm …" --format stream-json -Q`), which queued the swarm and exited; the
  coordinator, builder seat and all later work ran under the persistent gateway/session host. When
  that one-shot client had exited, the first coordinator-resumption attempt was refused by the host
  because the owner local session had no live client (see Finding 1); after attaching the interactive
  client to the same owner session, resumption admissions succeeded.

## Install and doctor

- `install.py --dry-run`: pass (exit `0`)
- `install.py`: pass (exit `0`)
- `install.py --verify`: pass — `verify: OK (version=27.0.0, files=298, skills=['swarm', 'swarm-cooperation'])`
- `hermes plugins doctor hermes-swarm --ci`: pass (exit `0`) — `OK: runtime discovery, manifest
  parsing, import, and registration passed`; `registrations: 9 tool(s), 29 hook(s)`
- Route smoke (`hermes chat -Q -q "Reply with OK only."`): pass — replied `OK`

## Task

- Goal: `/swarm build a complete mini web game in a single self-contained index.html: a neon Snake
  game on canvas, arrow keys and WASD, score, increasing speed, pause with P, restart with R, game-over
  overlay, mobile touch buttons, no external libraries or network.`
- Project: throwaway git repo at `<lab-root>/project`
- Session mode: scripted launch (`--format stream-json -Q`, 2 JSONL lines as before) + persistent
  interactive client attached to the owner session (PTY) for the remainder of the run
- Outcome: **success** — swarm verified and closed
- Duration: 2026-12-17T10:15:21Z (launch) → 2026-12-17T10:41:59Z (scope closed); evidence captured
  until 10:45:03Z. Coordinator/builder/verifier wall time ≈26.6 min.

### Run timeline (UTC, from bus DB / gateway log / agent log)

| Time | Event |
|---|---|
| 10:15:21 | `/swarm` launch queued (`P3 (3 seats) · 1 lane(s) · 2 task(s) queued`, first turn dispatched) |
| 10:15:22 | Coordinator turn 1 (injected): `hive_scope` launch, scope `sw-6c51d4fec3` opened, steps `builder-1` (coder) + `verifier-1` (verifier), builder seat spawned (`20261217_131626_ae3c83`) |
| 10:16:02 | Watchdog nudge admitted; coordinator turn 2 steered the builder seat |
| 10:16:26 | Builder seat first turn starts (real child session bound in roster) |
| ~10:17–10:35 | Builder writes `index.html` (23,596 bytes), adds `tests/snake.e2e.mjs` + `package.json`, runs headless-Chromium checks, records 11 artifacts, calls `hive_submit`; step #1 `builder-1` → `done` at 10:35:30 |
| 10:35:30 | Coordinator-resumption injection attempt **refused** — no live local session (scripted client had exited). One gap until the interactive client attached |
| 10:37:33 | Interactive client attached to owner session (`hermes chat --resume …`, PTY) |
| 10:38:35 | Coordinator resumption **admitted**; coordinator turn 3 (15.0 s) spawns verifier seat `20261217_133835_c7d69c` as step #3 `verify-builder-1` (attempt 2) |
| 10:41:34 | Verifier persistent-resume route notice (`need_decision`, see Finding 2) and one `stale_owner` submit retry |
| 10:41:42 | Verifier submits verdict: **PASS** (`kind=verdict`, `verdict_of_step=1`); step #3 `verify-builder-1` → `done` |
| 10:41:50 | Coordinator resumption admitted; final coordinator turn returns the deliverable |
| 10:41:59 | Scope closed by owner (`state=closed`, `close_capsule.verified=true`) |
| 10:42:03 | Gateway sends final response (1,005 chars, `index.html` path) |
| 10:44:20 | Evidence capture complete; 10:45:03 final inspection; teardown follows |

## What worked

- **Closed-profile install & doctor** in a fresh throwaway home: `install.py` + `--verify` + `doctor
  --ci` exit `0` (9 tools, 29 hooks, 298 files, 2 skills); no writes to the primary install.
- **Persistent gateway survived the full run**: manual `hermes gateway run` (no `--idle-exit`) up
  1878 s; `gateway.log` shows no idle drain or stop mid-run; the swarm completed inside it.
- **Seat-to-scope binding fixed**: roster records the real child session
  (`child_session=20261217_131626_ae3c83`, `subagent_id=sa-0-20a5ec43`, `state=active`,
  `owner_pid`=the hosting process). The builder seat successfully called `hive_inbox`,
  `hive_artifact` (11 artifacts), `hive_memory`, `hive_post` (messages 4–6) and `hive_submit`;
  `grep -c no_scope` = **0** in `agent.log` and `errors.log`.
- **Pending → done step transitions**: `builder-1` `pending` → `done` (ended 10:35:30Z);
  `verify-builder-1` `pending` → `done` (10:41:42Z); initial `verifier-1` row became `skipped`.
  Final counters from the board document: `steps=3, pending=0, active=0, members=2, verdicts=1,
  artifacts=22, messages=8`.
- **Verifier pass**: `messages` row 8 is `kind=verdict`, `verdict_of_step=1`, body starts
  `PASS: Tier-2 independent verification of builder-1 attempt 1 (step 1): PASS.`; `/swarm history
  --inspect sw-6c51d4fec3` renders `verified · 2/3 tasks`, `verdicts: - #1 PASS`, `steps done 2 ·
  skipped 1`.
- **Coordinator resumption**: gateway log records `Plugin message injection admitted` for the owner
  session at 10:15:22, 10:16:02, **10:38:35** and **10:41:50**; the last two produced coordinator
  turns after builder completion and after the verifier verdict, leading to verifier dispatch and
  final close.
- **Completion / close**: `/swarm status` in the attached session shows
  `Phase ✓ finished · 2 of 3 tasks done`, `Topology generator_critic (explicit) · critical_steps 2 ·
  total_steps 3`; the scope row is `state=closed`, `closed_by=<owner-session>`, `verified=true` in
  `close_capsule_json`, with a summary naming the deliverable, verifier PASS, and 63/63 E2E checks.
- **History/status counts fixed**: `/swarm history --all` shows `Past swarms · all repos — 1 shown`
  (`verified · 2/3 tasks`), previously "no tasks"; plugin config-path rejections
  (`Rejected config path`) = **0** in `errors.log` (previously 30+).
- **Deliverable**: `<lab-root>/project/index.html` — 23,596 bytes, sha256
  `d99aa81ab00177b5b01fc337b3a6a860fa782e123e644d217d8320996e0c6814` (matches swarm artifact #7);
  single file, `external_refs=0` (no `http(s)` URLs); plus `tests/snake.e2e.mjs` and `package.json`
  in commit `ceb2c71` on top of `b9d332d`; verifier re-ran the suite and reported 63/63 pass.
- **Board API v3 document**: built read-only from the session DB with the plugin's `state_payload`
  (`v=3`, 147,195 bytes, `generated_at=2026-12-17T13:44:21+03:00`), capturing steps, members,
  verdicts, liveness, and the closed-scope view.

## Findings

| # | Severity | Finding | Evidence (sanitized) |
|---|---|---|---|
| 1 | P2 | **Coordinator resumption requires a live attached local session.** With only the scripted `chat -q` client (which exits immediately after queueing), the first resumption injection at 10:35:30 was refused by the host because the owner local session was no longer live. Attaching an interactive client to the same owner session made later resumptions succeed (admitted 10:38:35 and 10:41:50). A persistent gateway alone is not enough for keyless injection; the runbook/client must keep the owner session attached. | `WARNING gateway.run: Plugin message injection refused: plugin=hermes-swarm session=… is not a live local session of the plugin's profile home <lab-home>`; later `Plugin message injection admitted: … session=agent:main:local:dm:local-…` |
| 2 | P2 | **Verifier persistent-resume route mismatch.** A verifier retry logged a persistent-runner worker failure and posted a `need_decision` notice: the existing subagent conversation could not continue because its route re-resolved to an empty provider/different endpoint; the lane recovered by running as a new verification step (`verify-builder-1`, attempt 2) and produced the verdict. The same window shows one `hive_submit` error `stale_owner` ("this step was reclaimed … another teammate owns it now") before the successful submit. | `Teammate '@verify-builder-1-a1' wake/run failed: Subagent 'sa-0-74161b45' ran on provider 'custom', and its route now resolves to provider '' or a different endpoint (the parent switched since), so its conversation cannot continue on the same backend.`; `hive_submit returned error: {"ok": false, "error": "this step was reclaimed and is no longer assigned to you; another teammate owns it now", "error_code": "stale_owner"}` |
| 3 | P2 | **Provider stalls and stream drops** slowed the run: builder API call #3 returned after 241.4 s following a `Stream drop on attempt 1/3 — retrying` (`ReadError … Broken pipe`), call #5 took 215.4 s, call #6 took 109.0 s; `vision_analyze` timed out after 121.26 s twice. The run still completed; these are route-side latencies, not plugin stalls. | `Stream drop on attempt 1/3 — retrying … error_type=ReadError error=[Errno 32] Broken pipe`; `API call #3 … latency=241.4s`; `tool vision_analyze failed (121.26s): … Request timed out.` |
| 4 | P2 | **Resume had no retry within the gap:** after the 10:35:30 refusal (Finding 1), no plugin retry was observed until the attached client/session wake at 10:38:35, so the run sat idle for ~3 min between builder `done` and coordinator resumption. | builder step ended 10:35:30Z; client attached 10:37:33Z; verifier seat started 10:38:35Z |
| 5 | P3 | Optional plugin dependencies are still missing at boot and logged as warnings on every process start (`quota`, `advanced-delegation`), along with ignored manifest fields (`provides_commands`, `provides_middleware`, `provides_skills`). | `requires plugin 'quota' which is not enabled/installed; loading anyway` |
| 6 | P3 | `/swarm status` displayed `no teammates yet` mid-run while the roster had a live bound builder seat; it showed `1 of 2 tasks done` at that time and `finished · 2 of 3 tasks done` after close. Display-only inconsistency. | mid-run status: `● running · 1 of 2 tasks done · no teammates yet` |
| 7 | P3 | Local-platform delivery fallback warning when the coordinator returned the HTML deliverable (`extract_local_files found 1 file(s)` then `send_document fallback: native file send unavailable`); the path was still delivered in the response text. | `WARNING gateway.platforms.base: [Local] send_document fallback: native file send unavailable for <lab-root>/project/index.html` |
| 8 | P3 | Step timing fields are incomplete: `started_ts` is `NULL` for all three steps in the final DB rows while `ended_ts` is populated; step #1's `ended_ts` was rewritten when the verification step closed (10:35:30 → 10:38:27). | final `steps` rows: `started_ts: None`, `ended_ts` set |
| 9 | P3 | Scripted `--format stream-json -Q` still emits only 2 JSONL lines (`system/init`, `result` with the queued message) and contains none of the coordinator/seat turns; transcripts are only in `state.db` / logs. Unchanged from the previous run. | `session.jsonl` = 813 bytes / 2 lines |
| 10 | P3 | Step set was consolidated after dispatch: the initially queued `verifier-1` lane became `skipped`, and the coordinator created `verify-builder-1` (attempt 2) which ran the verifier; final counters report `2 of 3 tasks done` (skipped is not counted as done). | steps: `builder-1 done`, `verifier-1 skipped`, `verify-builder-1 done` |
| 11 | P3 | Coordinator made one malformed deferred-tool call (`hive_task` missing `action`) and recovered on retry; no user impact. | `Tool tool_call returned error: {"error": "tool_call to 'hive_task' is missing required argument(s): action. …"}` |

## Evidence inventory (lab-only; not committed)

- `evidence/doctor.txt`, `evidence/verify.txt`, `evidence/install.txt`,
  `evidence/install-dryrun.txt`, `evidence/repo-commit.txt` (`ee0167b0127dce25dfeaadbbd4eb90c9a57d743f`),
  `evidence/hermes-version.txt`, `evidence/route-smoke.txt`
- `evidence/gateway-run.out`, `evidence/gateway.log`, `evidence/agent.log`, `evidence/errors.log`,
  `evidence/gateway_state.json`, `evidence/gateway-stop-autostart.txt`
- `evidence/swarm-bus/swarm.db` (session DB copy; row counts and final contents recorded above)
- `evidence/state.db` (agent transcripts, 2,088,960 bytes)
- `evidence/session.jsonl` (scripted launch: 813 bytes / 2 lines)
- `evidence/hive-scope-status.txt`, `evidence/hive-scope-history.txt`,
  `evidence/hive-scope-history-inspect.txt` (rendered `/swarm` outputs from the attached session)
- `evidence/board-state.json` (Board API v3 document built read-only via the plugin's
  `state_payload`; 147,195 bytes, `v=3`)
- `evidence/index.html.sha256` (`d99aa81ab00177b5b01fc337b3a6a860fa782e123e644d217d8320996e0c6814`),
  `evidence/project-files.txt`, `evidence/project-git-log.txt`
- `evidence/support-bundle.zip` (redacted; sha256
  `dab18135861a4d21067e520ed61724f1705de60857c1eec5237ff6a8b43586ee`)

All raw evidence lived under the throwaway `<lab-root>` and was deleted at teardown; it was never
copied into the repository.

## What was not proven

- Gateway HTTP `/api/plugins/hermes-swarm/state` (and `/transcript`, SSE/WS liveness) was not
  exercised over HTTP: the listener returned `401 Unauthorized` without the per-start dashboard
  session token, which is minted internally and not exposed for a throwaway service. The board
  document was instead produced with the plugin's own read-only `state_payload` builder.
- Desktop cockpit / `plugin.js` UI and board SSE/WS streaming in the live profile.
- Multi-lane parallel builds, worktrees/claims contention, budgets, approval flow, workstreams.
- The host auto-started (`--idle-exit`) gateway path itself — intentionally avoided; the persistent
  manual gateway mechanism was used instead and is documented above.
- Long-idle behaviour beyond ~31 minutes (the gateway was not armed for idle exit; the run was
  shorter than the 600 s idle window after the last client activity only while the client stayed
  attached).
- Scripted one-shot end-to-end completion: coordinator resumption requires the attached session.

## Cleanup

- Lab processes stopped: yes — PTY client and its chat child killed; persistent gateway stopped with
  `hermes gateway stop`; post-teardown process scan found no `hermes_cli.main`, `hermes chat`, or
  `pty_client` processes.
- Throwaway home, project, scratch, and copied credentials deleted: yes — `<hermes-lab-home>/lab`
  removed (`lab dir exists: no`); copied route config/credentials existed only in the deleted home.
- Primary Hermes install untouched and still running: yes — primary
  `config.yaml`/`.env`/`auth.json` mtimes and sizes unchanged (2026-12-11 timestamps); lab commands
  ran with `HERMES_HOME` pointing at the throwaway home.
- Raw logs/DBs/transcripts removed from the machine or kept only outside the repo: yes — all lab
  evidence deleted with the throwaway root; only this sanitized report is committed.

## Release-gate decision

- Real-model live lab for `v28.0.0`: **PASS** on `ee0167b` (using the documented persistent-gateway
  + attached-client harness). This is one of four planned live labs; the tagged commit R1
  (`405e468`) adds the explicit-only opt-in (`c4acfe0`) and narrow-header CSS (`91fb7f3`) after the
  PASS run, covered deterministically by SwarmBench row 16 and release CI run `50055656162`, not by
  a real-model run.
- Gate rationale: the same mini web game `/swarm` task completed end to end on a real model route:
  scope opened, seat bound to scope with zero `no_scope` errors, builder step transitioned
  `pending→done`, verifier returned an independent `PASS` verdict, coordinator was resumed after seat
  progress twice (10:38:35 and 10:41:50 admissions), and the scope closed with `verified=true` and a
  finished `/swarm status`; the deliverable `index.html` is present and hash-matches its artifact.
  Unit/SwarmBench/CI results remain necessary but are not a substitute; this run satisfies the
  live-lab gate on this commit. Residual P2 findings (attached-session requirement for keyless
  resumption, verifier resume route re-resolution, provider stalls) are recorded above for follow-up
  and do not invalidate the completed run.
