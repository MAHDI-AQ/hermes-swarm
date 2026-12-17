# Live lab report — 20261217T053425Z

- Date (UTC): 2026-12-17T05:34:25Z → 2026-12-17T05:54:39Z
- Distro / OS: `hermes-lab`, WSL2 (Ubuntu 24.04.5 LTS, kernel `6.18.33.2-microsoft-standard-WSL2`)
- Repo commit: `4f90dda` on `v28-master` (report branch `wave/28.23-live-lab`)
- Plugin version: `27.0.0` (manifest/verify output) — installed from repo via `scripts/install.py`
- Hermes CLI: `Hermes Agent v1.0.1 (2026.9.24) · stable · local 1432f26bd6df`
- Model route: host-configured route (current lab route: DeepSeek 4.1 Flash); no credentials,
  provider/model IDs, or capability values recorded here
- Throwaway home: `$HERMES_HOME` (`/home/<distro-user>/lab/<run-id>/hermes-home`); primary home
  untouched: yes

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
- Session mode: scripted (`hermes chat -q … --format stream-json -Q`); the command returned
  immediately after queueing the swarm (2 JSONL lines, 812 bytes) and the swarm then ran in the
  auto-started local gateway process
- Outcome: partial — deliverable produced by the builder seat, but the swarm never completed
  (no step transitions, no verifier pass, scope left `open`)
- Duration: 2026-12-17T05:35:50Z (coordinator first turn) → 2026-12-17T05:51:09Z (gateway exited
  mid-run); evidence captured until 05:54:39Z. Total ~18 min.

## What worked

- Closed-profile install: `install.py` + `--verify` + `doctor --ci` all exit `0` in the throwaway
  home (9 tools, 29 hooks, 298 files, 2 skills) with no mutation of the primary install.
- Host-route reuse: isolated home answered the route smoke prompt without editing any repo file.
- `/swarm` launch: command queued the swarm (`hermes-swarm: swarm launch queued`), preflight sized
  the team `P3 (3 seats) · 1 lane(s)`, and the coordinator opened scope `sw-e523bfcb03` with two
  steps (`builder-1` coder, `verifier-1` verifier) and posted two steer messages (acceptance bar).
- Coordinator tooling: deferred-tool discovery and `hive_scope` calls worked in the live session,
  and mission files (COMPASS.md / CHECKLIST.json) were written under the isolated home and readable
  by the spawned seat.
- Builder seat produced `<lab-root>/project/index.html` (37,605 bytes, sha256
  `e6ab3ceb4e644ec6bcfd0d75e1cb3b719293cbc04988d3d7054e52bebca850d7`): single file, `<canvas>`,
  no external `http(s)` references, keyboard (`keydown`, `KeyP`, `KeyR`) and touch handlers present.
- Builder ran its own headless-Chromium smoke test and reported `title: Neon Snake`, state
  `ready` with a 3-segment snake and a tick interval (160 ms); its last logged action was a
  `vision_analyze` review of a screenshot.

## Findings

| # | Severity | Finding | Evidence (sanitized) |
|---|---|---|---|
| 1 | P1 | Subagent seat is never bound to the swarm scope: the roster row kept a placeholder `child_session` while the real subagent session had a different id, so the seat's `hive_*` calls failed with `no_scope`. | roster `child_session: "spawning:sw-e523bfcb03:1:16744f49"`; tool result `{"ok": false, "error": "no active scope for this session", "error_code": "no_scope"}` |
| 2 | P1 | Scope/step state was never updated after dispatch: both steps stayed `pending` for the whole run, no `done`/claimed/verdict activity, no messages after the initial 3, and `/swarm status` in a following session reported "No swarm is running in this chat yet." | `steps: [('builder-1','pending',1), ('verifier-1','pending',1)]`; `hive_scope`: `state: "open"`, `counts: {"pending": 2, "active": 0, "done": 0}`; `/swarm history --all`: `open · no tasks` |
| 3 | P1 | Coordinator's oneshot turn ended while its spawned seat was still running; nothing resumed it when the seat later made progress or needed a hand-off, so the swarm was effectively abandoned after two injections. | coordinator final text `builder-1 stalled in a waiting state before writing anything. I re-dispatched it … Waiting for its completion report`; turn ended `finish_reason=stop` at 08:36:56 while builder ran until gateway exit at 08:51:09; message injections logged only at 08:35:50 and 08:36:41 |
| 4 | P1 | The auto-started unmanaged gateway exited on its idle timeout while the swarm was still active, killing the builder seat mid-verify (last logged tool call was `vision_analyze`). | `Auto-started gateway: exits after 600s with no clients, adapters, cron/kanban work or admissions`; `Gateway stopped (total teardown 0.16s)` at 08:51:09 |
| 5 | P2 | Scripted `--format stream-json -Q` capture is not a verbatim event stream for `/swarm`: it returns after queueing (2 lines: `system/init` + `result` with "swarm launch queued") and contains none of the coordinator/builder turns or tool calls, so the runbook's scripted transcript misses the actual run. | `session.jsonl` = 812 bytes / 2 lines; full transcripts only in `state.db` and gateway/agent logs |
| 6 | P2 | Seat LLM calls showed multi-minute stalls: a stream drop (`ReadError … Broken pipe`) retried, then the next call took 582.2 s to return a very large response; a later call stalled ~4 min before completing. Work only progressed after those stalls resolved. | `stream_diag: Stream drop on attempt 1/3 — retrying`; `API call #2 … latency=582.2s`; builder first turn ended after 4 tool calls with no final assistant message |
| 7 | P2 | Every tool call in the live session logged repeated plugin config-path rejections (30+ lines per run), flooding `errors.log`. | `WARNING hermes_cli.plugins: Rejected config path 'plugins.hermes-swarm.config' from plugin hermes-swarm` |
| 8 | P3 | Plugin loads with missing optional dependencies and logs it on boot; `/swarm history --all` shows "no tasks" even though two queued steps exist in the scope. | `requires plugin 'quota' which is not enabled/installed; loading anyway`; `history --all`: `open · no tasks` |
| 9 | P3 | One transient `RateLimitError: Error code: 429` hit the coordinator on the first turn and was retried successfully after 5 s; a separate `429` was also recorded in the error log. | `API call failed (attempt 1/3) error_type=RateLimitError`; `Retrying API call in 5.0s` |

## Evidence inventory (lab-only; not committed)

- `evidence/doctor.txt`, `evidence/verify.txt`, `evidence/install.txt`,
  `evidence/install-dryrun.txt`, `evidence/repo-commit.txt`, `evidence/hermes-version.txt`
- `evidence/route-smoke.txt`
- `evidence/gateway.log`, `evidence/agent.log`, `evidence/errors.log`
- `evidence/swarm-bus/swarm.db` (sha256 `b05b4d881bc5533e245c44e044452a6e67051092b9a820d9c37c3ad554c51c93`)
- `evidence/state.db` (sha256 `f77acf32c0dfdf2ed808c52919fc3b917840efe2daa9e62d4f7a461fb81b646e`)
- `evidence/transcript-summary.txt`, `evidence/session.jsonl`
- `evidence/hive-scope-first.json`, `evidence/hive-scope-last.json`,
  `evidence/hive-scope-status.txt`, `evidence/hive-scope-history.txt`
- `evidence/index.html.sha256`
- `evidence/support-bundle.zip` (redacted; sha256
  `cafc39deabe1dd5e68ef7adbdc99f9fa4b2588f91b8b2777b6bb0718c065c2b8`)

All raw evidence lived under the throwaway `<lab-root>` and was deleted at teardown; it was never
copied into the repository.

## What was not proven

- Verifier lane, claims/verdict flow, completion/close of a swarm scope, and coordinator resumption
  after a seat finishes — none ran.
- Board API `/state`, `/transcript` route, or SSE/WS liveness (no gateway API port was exposed on
  the unmanaged gateway; `gateway_state.json` has no port field).
- Desktop cockpit / plugin.js UI in the live profile.
- Multi-lane parallel builds, budgets, and approval flow.
- Any successful end-to-end completion via `hermes chat -q` oneshot mode.

## Cleanup

- Lab processes stopped: yes — the unmanaged gateway exited at 08:51:09; post-run checks found no
  lab or `hermes_cli.main` processes.
- Throwaway home, project, scratch, and copied credentials deleted: yes — `<lab-root>` and
  `$HOME/lab` removed in `hermes-lab`.
- Primary Hermes install untouched and still running: yes — primary `config.yaml` mtime/size
  unchanged; lab wrote only under its throwaway home.
- Raw logs/DBs/transcripts removed from the machine or kept only outside the repo: yes — all lab
  evidence deleted with the throwaway root; only this sanitized report is committed.

## Release-gate decision

- Real-model live lab for `v28.0.0`: FAIL
- Gate rationale: the live lab ran on the release-candidate commit with the host-configured route
  and produced the requested artifact, but the swarm itself never completed — seat-to-scope binding
  failed (`no_scope`), steps stayed `pending`, the verifier never ran, the coordinator stopped while
  its seat was working, and the auto-started gateway exited mid-run. Unit/SwarmBench/CI results are
  not a substitute; this live-lab failure blocks the release until the orchestration/binding and
  gateway-lifecycle defects are fixed and a clean live run passes.
