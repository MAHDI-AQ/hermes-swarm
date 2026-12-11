# Live lab report — isolated WSL2 swarm run

Date: 2026-12-11. Environment: WSL2 Ubuntu, dedicated `hermes-lab` distro with its own
`$HERMES_HOME` (`/home/hermes/.hermes`), Hermes Agent `1.0.1`, plugin installed from this branch.
No primary Hermes profile or storage was touched.

## Experiment

1. Installed the branch with `python3 scripts/install.py --hermes-home ~/.hermes`.
2. Verified with `python3 scripts/install.py --hermes-home ~/.hermes --verify` (153 files) and
   `hermes plugins doctor hermes-swarm --ci` (9 tools, 18 hooks).
3. Started a fresh session in a throwaway git repo and ran:

   ```
   /swarm build a complete mini web game in a single self-contained index.html:
   a neon Snake game on canvas, arrow keys and WASD, score, increasing speed,
   pause with P, restart with R, game-over overlay, mobile touch buttons,
   no external libraries or network.
   ```

4. Watched `/swarm status`, the board DAG, the gateway/agent logs, and the resulting files.

## What worked

- Install, `--verify`, `doctor`, and live tool registration all passed in the isolated home.
- The swarm opened a scope, planned the work, spawned a coder/documenter/verifier team, and kept
  the coordinator alive across the run.
- The coder eventually wrote a single-file game, submitted it, and the work landed on `master`
  through the merge path (`swarm(coder): submit step #2`).
- The game is genuinely self-contained: 18,229-byte `index.html`, inline CSS/JS, no external
  references, no network calls.
- Headless Chromium loaded it and the loop advanced (`window.__rafTicks` 151 → 415). Keyboard input
  turned the snake, eating food raised the score and lowered `speedMs` (140 → 136 → 132), pause and
  restart worked, the game-over overlay appeared on wall collision, and the best score persisted.
- The verifier produced `qa/report.txt` with 18/19 checks passing, plus desktop/mobile/game-over
  screenshots.

## Problems found

| # | Severity | Finding | Evidence |
|---|---|---|---|
| 1 | P1 | A worktree-isolated coder is told the project-root path (`/tmp/swarm-game5/index.html`) and repeatedly tries to write it; the guard blocks it. The worker eventually wrote inside its worktree, but only after repeated failures. | `Worker is worktree-isolated: path '/tmp/swarm-game5/index.html' is outside assigned worktree …`; later `swarm(coder): submit step #2`. |
| 2 | P1 | `hive_submit(outcome='done')` refuses until a passing verification run is recorded. For a single-file browser game there is no default check, so the coder looped through searches and retries before finding one. | `hive_submit returned error: Run verification checks (tests/checks) after your latest edits…` repeated 3×. |
| 3 | P1 | The project-root escape latch fires on any unclaimed file change in the project root, including a user's own screenshot or helper script, and then blocks all lane mutations with no obvious recovery command. | `hermes-swarm project_root_escape: /tmp/swarm-game5 changed outside lane claims (paths=['cdp-shot.png','game.js','screenshot.png'])`; subsequent writes blocked. |
| 4 | P1 | A browser process started by a lane survived `/swarm stop` (Chrome with the lane's profile was still running minutes later). | Orphan `chrome --headless … --user-data-dir=…/scratch/…/pyx/chrome-profile` after stop. |
| 5 | P2 | The verifier's mobile tap check is timing-sensitive and produced a false FAIL: tapping “up” while moving right can advance one cell right before the turn, so the head moves from `(11,12)` to `(12,11)`, which the test treats as a wrong turn. | `FAIL mobile: tapping D-pad up steers the snake — tap #up head {'x': 11, 'y': 12}->{'x': 12, 'y': 11}`; 18/19 passed. |
| 6 | P2 | A read-only verifier cannot write its report under the project root; `hive_post(grant_paths=…)` is rejected for read-only roles. The verifier must use scratch/artifacts, but the task did not make that explicit. | `Cannot grant writable paths to read-only role 'verifier'`; `Role 'verifier' cannot run write_file`. |
| 7 | P2 | Browser tooling is environment-sensitive: `Page.enable` was not found in one CDP harness, and Playwright was absent from the host venv, so the verifier fell back to a custom CDP script. | `HARNESS ERROR: Error: 'Page.enable' wasn't found`; `No module named playwright`. |
| 8 | P2 | A one-file game goal expanded to 3–6 tasks as the verifier raised issues; the status line kept growing while the deliverable stayed one file. | `/swarm status` 1 → 3 → 5 → 6 tasks. |
| 9 | P2 | An escalation resolution attempt failed internally while the swarm was running. | `internal error: escalation #7 cannot be resolved by '…'`. |

## Recommendations

1. **Map project-root paths to the worktree for direct file tools**, or make the first error include
   the exact worktree path and require the worker to retry there. The current prompt fix
   (`490a4cf`) is a start; the live run still needed several retries.
2. **Give every step a default verification command** (for a static page: load it, assert the loop
   advanced, assert no external references). A coder should not have to invent a check before it can
   submit.
3. **Make the escape latch recoverable**: a named `hive_scope`/`hive_task` action that acknowledges
   the unclaimed paths, or scope the latch to files the lane claimed rather than every root change.
4. **Kill lane-owned browser/process trees on stop**, not only the agent sessions.
5. **Make QA tap/turn assertions tick-aware**: compare the head after a known number of steps, or
   assert the direction/queue rather than an exact cell after an asynchronous tap.
6. **State the verifier's write location in the task packet**: scratch + `hive_artifact`, never the
   project root.
7. **Cap planning for single-artifact goals**: one build step, one verification step, one optional
   fix step; do not let a one-file goal grow to six tasks.

## Artifacts

- Game: `/tmp/swarm-game5/index.html` (18,229 bytes), commit `4d07200` on the lab repo.
- QA: `/tmp/swarm-game5/qa/report.txt` (18/19), `shot-initial.png`, `shot-playing.png`,
  `shot-mobile.png`, `shot-gameover.png`.
- Local copy of the game: `swarm-snake.html` in the Hermes scratch directory.
