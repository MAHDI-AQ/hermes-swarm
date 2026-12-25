# Privacy Policy

## Summary

`hermes-swarm` (`1.0.0`) is strictly **local-first**. It sends zero analytics, zero crash reports, zero usage telemetry, and zero third-party tracking requests. The only outbound network requests associated with a swarm run are the model-provider and tool calls that Hermes Agent itself executes on your behalf using your configured provider credentials.

Swarm coordination records may contain your task goals, file paths, worker summaries, and verification output. Treat the plugin's local storage directory as private project data.

## What Is Stored Locally

| Location | Contents | Retention |
|---|---|---|
| `$HERMES_HOME/plugin-data/hermes-swarm/` | SQLite coordination database (`swarm.db`) holding run metadata, work packets, worker status, route/model telemetry, and circuit-breaker state | Automatically pruned by `max_stored_runs` (default `25`) |
| `<workspace>/.swarm/artifacts/<run_id>/<worker_id>.md` | Detailed worker evidence reports spilled out of parent coordinator context | Automatically pruned alongside runs beyond `max_stored_runs` |
| `<workspace>/.swarm/worktrees/<run_id>/` | Temporary Git worktrees created during Git Worktree Mode runs | Pruned on `swarm_integrate` or `/swarm-stop` |
| `<workspace>/.swarm/workspaces/<run_id>/` | Temporary scoped copies created during Non-Git `isolated_copy` runs | Pruned on `swarm_integrate` or `/swarm-stop` |
| `$HERMES_HOME/config.yaml` | Plugin enablement flag and optional `plugins.config.hermes-swarm` settings | Managed by `hermes plugins install` / `remove` |

## Host Data Read via `hermes_sdk`

`hermes-swarm` interacts with Hermes Agent strictly through public `hermes_sdk` read APIs:
- Reads `delegation.max_concurrent_children` and active delegation backend metadata (`services.backends.list("delegation")`) to size concurrency and detect `advanced-delegation`.
- Observes subagent lifecycle hooks and model token/cost usage events for runs started in the active session.
- Never reads Hermes credential stores, environment secret files, or private user memory files directly.

## What Leaves Your Machine

**Nothing from this plugin.**
- The Desktop Cockpit communicates only with your local Hermes Gateway REST API (`/api/plugins/hermes-swarm/state`, `/runs`, `/control`) through `@hermes/plugin-sdk` `ctx.rest()`.
- Model prompts, file snippets, and tool results are transmitted only to the AI provider endpoints you explicitly configured in Hermes Agent.

## Removing Plugin Data

1. **Uninstall the plugin via Hermes CLI:**

   ```bash
   hermes plugins remove hermes-swarm
   ```

   This cleanly removes both GitHub installs and local checkouts installed via `hermes plugins install "file://$PWD" --enable`.

2. **Delete stored coordination state:**

   Using your operating system file manager or shell, remove the `plugin-data/hermes-swarm` folder inside your configured `HERMES_HOME` directory (by default `.hermes/plugin-data/hermes-swarm` on Linux/macOS, or `%LOCALAPPDATA%\hermes\plugin-data\hermes-swarm` on Windows).

3. **Delete workspace artifacts (optional):**

   Inside any project folder where you ran `/swarm`, remove the `.swarm` subfolder (and prune any leftover Git worktrees with `git worktree prune`).

## Policy Updates

This policy describes `hermes-swarm` release `1.0.0`. Any future change introducing outbound telemetry or external storage must update this document in the same pull request.
