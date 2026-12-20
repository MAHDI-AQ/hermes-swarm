# hermes-swarm-native — agent instructions

A Hermes-native, 100% plugin-only swarm packaged at the **repo root** as an official Hermes Marketplace unified package: `@coordinator` orchestrates `hive_*` teammates (`hive_spawn`), the coordination store is SQLite (`bus.py` + `board_state.py`), the gateway API runs via `dashboard/plugin_api.py`, and the desktop cockpit is bundled from `desktop-src/src/*` -> `desktop-src/build.mjs` -> `desktop/plugin.js` (zero `src/`, `tests/`, `.hermes-package.json`, or root `package.json`). **Never** import, modify, or depend on `antigravity-hermes-bridge` or modify `hermes-agent` core.

## Team-lead orchestration rule

**The parent is the team lead, not a dispatcher-only router.** It researches, plans, coordinates, reviews, integrates, and may edit small things or run commands/tests directly when that is faster. Parallelize independent work across subagents with disjoint file/worktree territories; never assign the same shared file to two workers at once. Do not delegate everything blindly — delegate large or parallelizable work, do the coordination and small high-leverage work yourself. Every wave still needs its own verified commit and pushed CI evidence before it is called done.

## Commands

```bash
pytest tests -q --tb=short                                 # Python bus, tool, hook, Board API, and packaging tests
python scripts/bump_version.py --check                     # Single-source version lockstep + AST hardcoded-literal gate
node desktop-src/build.mjs                                 # Bundle desktop-src/src/*.js -> desktop/plugin.js
node desktop-src/tests/surface.test.mjs                    # Desktop SSR contract checks
node desktop-src/tests/browser_verify.mjs                  # Headless Chromium Desktop verification
python scripts/verify_doc_truth.py                         # Schema versions, tag claims, and ARCHITECTURE §2 inventory
hermes plugins validate . --install-deps                   # Official Marketplace admission gate
hermes plugins doctor . --ci                               # Official host plugin health check
python scripts/dev-link.py --link | --verify | --unlink    # Contributor symlink/junction dev workflow
```

## Worktrees & cleanup (standing rule)

- **Never create worktrees beside the repo** (no siblings in `C:/Users/<user>/Projects/**`). Put every
  parallel worktree under `C:/Users/<user>/AppData/Local/hermes/worktrees/<repo>/<wave>` — outside the
  user's Projects tree, which must stay free of sprint leftovers.
- **Remove worktrees as part of landing, not later.** For each wave, immediately after its branch is
  merged and its tests/CI evidence is captured: `git worktree remove --force <path>`,
  `git branch -d wave/<id>`, then confirm `git worktree list` shows only the primary checkout and
  `git branch` shows no leftover wave branches. Never report a wave done with worktrees still on disk.

## Layout

| path | what |
|---|---|
| `plugin.yaml` | Canonical unified plugin manifest (SINGLE source of truth for version), tools, hooks, middleware, locales, and `config_schema` |
| `pyproject.toml` | Zero-dependency packaging declaration (`dependencies = []`, `requires-python >=3.11`, no `[build-system]`) |
| `bus.py` | SQLite store (`swarm_bus.db`): scopes, members, steps, messages, notes, claims, verdicts, artifacts |
| `board_state.py` | Board API v3 state builder (`API_VERSION = 3`): workstreams, `runtime_liveness`/orphans, `needs_you`, `claim_history`, `verdicts` |
| `tools.py` | The 9 `hive_*` tool handlers; every handler returns a JSON string |
| `__init__.py` | Lifecycle hooks (`subagent_start/stop`, `pre_llm_call`, `post_compaction`, etc.) & `/swarm*` commands |
| `dashboard/plugin_api.py` | FastAPI gateway router `/api/plugins/hermes-swarm/`: `/state`, event-driven SSE `/events`, WS `/ws`, `/flamegraph`, `/say`, `/fork` |
| `desktop/plugin.js` | Built ESM Desktop bundle ONLY (no `src/`, `tests/`, `build.mjs`, or `.hermes-package.json`) |
| `desktop-src/` | Modular ES source (`src/*.js`), `build.mjs` (reads root `plugin.yaml`), and `tests/*.mjs` |
| `skills/` | Bundled `swarm` and `swarm-cooperation` skills registered read-only via `ctx.register_skill()` |
| `tests/` | Python test suite (hermetic unit, integration, SwarmBench, packaging compliance) |
| `scripts/bump_version.py` | Single-source version bumper & lockstep/AST-literal CI gate (`--patch`/`--minor`/`--set`/`--sync`/`--check`) |
| `scripts/dev-link.py` | Minimal contributor symlink/Windows-junction helper (`--link`/`--unlink`/`--verify`); end users use `hermes plugins install` |

## Isolated live testing

Run live Hermes/plugin experiments in an isolated Hermes profile or a throwaway VM/container with its own
`HERMES_HOME`. Never mutate or restart the primary Hermes install to test plugin code: install with
`python3 scripts/install.py`, verify with `hermes plugins doctor hermes-swarm --ci`, and prove live behaviour
there. Prefer tests that make no LLM calls; use the host's configured model route rather than hardcoding one.
Record the evidence, tear down the test profile/VM, and leave no credentials or state behind. A green unit
suite is not a live-swarm proof, and a live-swarm proof is not a reason to leave the isolated environment
running.

### Real-model WSL live-lab workflow (release gate for v28.0.0)

A real-model live lab is a **release gate for v28.0.0**; unit tests, SwarmBench, and CI are not a
substitute. Follow the full runbook and report template in
[`docs/v28/LIVE-LAB-WORKFLOW.md`](docs/v28/LIVE-LAB-WORKFLOW.md):

1. Use only the dedicated WSL2 distro `hermes-lab` with a fresh throwaway `HERMES_HOME` per run
   (`$HOME/lab/<run-id>/hermes-home`); never the primary Hermes install, `~/.hermes`, or its profile.
2. Install from the repo checkout with `python3 scripts/install.py --hermes-home "$HERMES_HOME"`,
   check `--verify`, and run `HERMES_HOME="$HERMES_HOME" hermes plugins doctor hermes-swarm --ci`
   (exit `0`).
3. Use the host's configured model route (the current lab route is DeepSeek 4.1 Flash) by copying
   only the route config/credentials from the primary home into the throwaway home at runtime, then
   `chmod 600`; never hardcode provider/model IDs, base URLs, credentials, personal data, or model
   capability values in the plugin repo.
4. Run a real project task end to end in a throwaway git repo and capture plugin/gateway logs,
   bus/board state, `hive_scope` `status` and `history`, agent transcripts, and a sanitized report
   (no personal paths, usernames, emails, or keys) at `docs/v28/live-lab-report.md`.
5. Tear down: stop lab processes, delete the throwaway home (it holds copied credentials), project,
   scratch, and any lab-only secrets, and confirm the primary Hermes install was untouched.

## CRITICAL: Versioning and release naming

**hermes-swarm uses pre-1.0 semver `0.<minor>.<patch>` permanently.** It never uses a major version `>= 1` and never uses legacy `27.0.0` / `28.0.0`-style numbers.

- **Single trunk `main`**: all work lands on `main`; release cuts are tags, not branches. Never create version-named trunk branches (`v28-master`, `v30-master`, …) or long-lived `release/x.y.z` branches.
- **Patch octet for fixes**: `0.28.0 -> 0.28.1` for fixes; do not bump the middle number on every change.
- **Release tags**: `v0.<minor>.<patch>` (for example `v0.28.0`).
- **Unified Marketplace package root**: `<repo-root>` IS the plugin package (`plugin.yaml`, `__init__.py`, `pyproject.toml`, `dashboard/`, `desktop/plugin.js`, `skills/`). Keep `desktop-src/` outside `desktop/`. **Never** commit `.hermes-package.json` (Electron generates it) or a root `package.json` (avoids `node_modules` prompts).
- **Single-source lockstep & cycle-start bump**: `plugin.yaml` is the ONLY canonical version source. Always bump immediately at the start of a new dev/fix cycle via `python scripts/bump_version.py --minor` (or `--patch` for fixes / `--set 0.X.Y`). Never hand-edit version strings across carriers and **never** hardcode semver literals in runtime `.py` files (fallbacks must use `"0.0.0-unknown"`).
- **Mandatory pre-install / pre-push DevOps gate** (all must exit `0`):
  `python scripts/bump_version.py --check`, `node desktop-src/build.mjs` + `git diff --exit-code -- desktop/plugin.js`, `python scripts/verify_doc_truth.py`, `hermes plugins validate . --install-deps`, `hermes plugins doctor . --ci`, `pytest tests -q --tb=short`, `node desktop-src/tests/surface.test.mjs`, and `node desktop-src/tests/browser_verify.mjs`.
- **End-user vs contributor install**: End users run `hermes plugins install MAHDI-AQ/hermes-swarm --enable` / `update` / `remove`. Contributors run `python scripts/dev-link.py --link` / `--verify` / `--unlink` (Windows junction / POSIX symlink for instant Desktop reload on every `desktop/plugin.js` build).
- **Legacy tags** are mapped in [`docs/VERSION-MAP.md`](docs/VERSION-MAP.md); old tags (`v27.0.0`, `v28.0.0`, …) are aliases/replacements, not separate releases.

## Durable rules belong in AGENTS.md

Any convention meant to survive sessions must be written here, not just stated in chat. A rule that lives only in a conversation is not durable.

## Invariants

- **100% Plugin-Only**: Zero edits to `hermes-agent` core. A plugin loads once per session: code changes require a new chat, config changes require a gateway restart.
- **Canonical Version Lockstep**: `plugin.yaml` at the repo root is the single source of truth for the version; `pyproject.toml`, `skills/*/SKILL.md`, and `desktop/plugin.js` are synced exclusively via `python scripts/bump_version.py` and verified by `--check` (including an AST ban on hardcoded runtime semver literals). Never hardcode a version in runtime Python, docs, or tests.
- **Session & Scope Isolation**: Every row is addressed by `swarm_id` / `scope_id`; a session never leaks into another session's rows.
- **Fail-Safe Handlers & Sandbox**: Tool handlers never raise (return `{"ok": false, "error": "…"}`). Hooks never raise and are no-ops without a swarm. The desktop plugin runs in-process via `ctx.rest` and `ctx.socket('/ws')`, never importing app internals.
- **No Idle Polling / Append-Only Messages**: `/events` SSE and `/ws` wake via `EVENT_HUB` + `PRAGMA data_version` checks (zero 1s idle SQLite polling). Messages are append-only.

## Privacy & Cloud-Egress Guard (MANDATORY)

Applies to **all** repositories (public **and** private), commits, PRs, gists, issues, and CI logs.

1. **No personal identifiers in code, docs, tests, or logs:** Never commit real names, surnames, personal emails, phone numbers, cities/addresses, family names, private domains/URLs, or internal org/lab names. Always use synthetic placeholders (`<user>`, `user@example.com`, `example.com`).
2. **No workstation or network fingerprints:** Never commit OS user paths (`C:\Users\<name>`, `/home/<name>`, `/mnt/c/Users/...`), hostnames, LAN/Tailscale IPs, SSH aliases, or private ports. Use environment variables (`$HOME`, `$env:USERPROFILE`, `tmp_path`).
3. **No real AI/session dumps as fixtures:** Never commit serialized system prompts, assistant memories, chat transcripts, `.env` files, API payloads, or runtime databases as test fixtures, examples, or debug artifacts. Build minimal synthetic fixtures from scratch.
4. **No self-leaking denylists:** Never hardcode real names, emails, hostnames, IPs, or private project names inside tracked privacy scanners, test regexes, `AGENTS.md`, `GEMINI.md`, or CI YAML. Keep private patterns strictly outside git in `~/.config/privacy-guard/denylist.txt` (or an encrypted CI secret).
5. **Commit identity & timezone:** Always commit with the globally configured handle and GitHub noreply email (never override `user.name` or `user.email` with personal details in local `.git/config`), and use UTC timestamps (`TZ=UTC`) when committing.
6. **Never bypass the guard:** Do not use `--no-verify` to skip the global `~/.config/privacy-guard/hooks` checks. On any block or historical leak, stop, fix the flagged line/filename, and notify the user before pushing.
