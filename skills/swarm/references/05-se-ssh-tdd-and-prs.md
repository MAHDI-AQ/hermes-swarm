# Software Engineering: TDD, Direct-SSH Devboxes & PR Flow

## Local repository work
1. The builder claims paths and works in its worktree (`$SWARM_WORKTREE`); structured file paths naming the project root are virtualized into the lane worktree automatically.
2. Red-first TDD: add or confirm a failing test/oracle first, capture the failing exit code on the base tree, then implement. Builders may not weaken oracle-protected tests.
3. Verification runs in a non-author judge lane or verifier step. Evidence must be a real command result bound to the current tree.
4. Submit via `hive_submit` (auto-commits and enqueues your worktree branch — no manual `git commit` ceremony required). The coordinator integrates and verifies the combined tree.

## Direct-SSH devbox mode
- When the code, GPU or compiler lives on a remote host, set `remote_ssh: {host, workdir, control_persist}` in project config. Claims are keyed by `(ssh_host, remote_relpath)`.
- Run commands as `ssh $SWARM_SSH_OPTS <host> 'cd <workdir> && <cmd>'`; the shared control socket removes repeated handshake cost.
- Evidence commands, benchmarks and diff capture all run over SSH; no local checkout is required.

## PR/CI flow
- Read CI logs, root-cause the first failing step, fix locally, and re-run the exact failing command. `/swarm watch-pr` tracks checks.
- Keep changes scoped to the workstream contract; do not reformat unrelated files.

Anti-patterns: editing project-root copies while your lane is in a worktree; running tests only against a stale tree; pushing before the combined-tree verification passes.
