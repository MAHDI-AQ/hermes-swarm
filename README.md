# Hermes Swarm (`hermes-swarm`)

A Hermes Agent plugin for session-bound multi-agent work. It keeps the chat session as a
**Vision-Only Primary**, hands execution to a `@coordinator`, and runs specialist teammates in
parallel with independent verification, file claims, and a local coordination database. An optional
Hermes Desktop cockpit shows the same session as a live board, member grid, artifact viewer, and
graph.

The plugin is **100% plugin-only**: it does not edit or require changes to `hermes-agent` core, and
it has no runtime dependency on `antigravity-hermes-bridge`.

> **Status:** `24.0.0` is the current release. The `v25-production-readiness` branch contains
> unreleased work; the version remains `24.0.0` until the v25 release gate passes. Windows is the
> only platform verified in the current tree. See [docs/SUPPORT-MATRIX.md](docs/SUPPORT-MATRIX.md)
> for the exact tested and unverified rows.

---

## What it does

1. **Vision-Only Primary** — once a swarm scope is open, the host session is hook-enforced
   read-only for implementation work. It owns the goal, product calls, and final acceptance.
2. **`@coordinator`** — plans the task DAG, spawns and reassigns specialists in parallel waves,
   tracks blockers, and closes work only after independent QA.
3. **Specialists** — 25 role profiles (builders, architects, researchers, writers, and independent
   judges) plus the Primary session, spawned through the `hive_spawn` tool.
4. **Local coordination** — SQLite stores scopes, steps, messages, claims, verdicts, artifacts, and
   an audit chain under `$HERMES_HOME/plugin-data/swarm-bus/`.
5. **Optional cockpit** — a Hermes Desktop plugin (`packages/desktop/plugin.js`) adds live status,
   board, members, files, and graph views. The plugin tools and hooks work without it.

It is not a hosted service, a replacement for Hermes Agent, or a general workflow engine.

## Try it in 60 seconds

Install the plugin (from the repository root — Python with `PyYAML` is the only prerequisite):

```bash
python scripts/install.py
```

Open a **new** chat and type a goal after `/swarm`:

```text
/swarm add a settings page with tests
```

A knowledge-work goal works the same way:

```text
/swarm turn my meeting notes into a one-page brief
```

That is the whole contract. The agent stays your interface; a team of agents plans and builds
behind it. `/swarm status` says where it is, `/swarm pause` gives you your own tools back,
`/swarm resume` carries on, and `/swarm stop` ends it. You can close the chat while it works — the
Swarm panel flags anything that needs you.

New here? [docs/QUICKSTART.md](docs/QUICKSTART.md) is the five-minute walkthrough, including what
success looks like and what to do when something goes wrong.

## Prerequisites

| Requirement | Notes |
|---|---|
| **Hermes Agent** | `>=0.21.4` per `packages/plugin/plugin.yaml`. Resolved against an installed Hermes Agent `1.0.0` on Windows; live in-chat registration is not verified in this tree. |
| **Python** | CPython with `PyYAML`. Verified with Python `3.11` (full test suite) and `3.14.9` (installer and helper scripts); other versions are unverified. |
| **Hermes Desktop** | Optional. Needed only for the cockpit UI. The plugin works from the Hermes CLI/gateway without it. |
| **Git** | Recommended. Worktree isolation uses Git when available; otherwise the plugin falls back to shared file claims. |
| **Node.js** | Development only, for building or testing the desktop half. Not needed to install or run the plugin. |

The installer and the runtime plugin never install packages on their own. Install `PyYAML` in the
Python environment you use to run `scripts/install.py`.

## Cold start (Windows, macOS, Linux)

These commands assume the repository is cloned at `hermes-swarm` and that Hermes Agent is already
installed. Run them from the repository root.

```bash
git clone https://github.com/MAHDI-AQ/hermes-swarm.git
cd hermes-swarm
```

**Windows (PowerShell or cmd):**

```bat
py -3 -m venv .venv
.venv\Scripts\python -m pip install pyyaml
.venv\Scripts\python scripts\install.py --dry-run
.venv\Scripts\python scripts\install.py
.venv\Scripts\python scripts\install.py --verify
```

**macOS / Linux:**

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install pyyaml
python scripts/install.py --dry-run
python scripts/install.py
python scripts/install.py --verify
```

The installer:

- copies the runtime plugin to `$HERMES_HOME/plugins/hermes-swarm`;
- copies the desktop half to `$HERMES_HOME/desktop-plugins/hermes-swarm`;
- copies the bundled `swarm` and `swarm-cooperation` skills to `$HERMES_HOME/skills/`;
- adds `hermes-swarm` to `plugins.enabled` in `$HERMES_HOME/config.yaml` and sets
  `plugins.entries.hermes-swarm.allow_gateway_injection: true`;
- writes a `.install-manifest.json` with SHA-256 hashes and exits `3` if a file is locked on
  Windows, leaving existing sibling files intact.

`$HERMES_HOME` is `%LOCALAPPDATA%\hermes` on Windows when that directory exists; if it does not,
the installer prefers an existing `~/.hermes` and otherwise falls back to `%LOCALAPPDATA%\hermes`.
On other platforms it is `~/.hermes`. Use `--hermes-home <dir>` or the `HERMES_HOME` environment
variable to override it.

Then:

1. **Open a new chat.** Plugin tools and hooks load at session start; an already-running session
   does not see the new plugin.
2. **Reload Hermes Desktop** if you want the cockpit. Desktop plugins are mounted at app start.
3. Type `/swarm <goal>` — for example `/swarm add a settings page with tests`. `/swarm status`,
   `/swarm pause`, `/swarm resume`, and `/swarm stop` cover the rest; `/swarm help` lists them.

If `--verify` reports SHA-256 drift immediately after an install, the installed tree and the
checked-out tree differ. Re-run the install, then verify again. Editing the repository after an
install also produces drift until the next install.

## Install, verify, uninstall

```bash
python scripts/install.py --dry-run   # show the plan; modify nothing
python scripts/install.py             # install and enable
python scripts/install.py --verify    # SHA-256 parity, manifests, config, versions, namespaces, imports
python scripts/uninstall.py           # remove both halves and bundled skills; disable in config.yaml
```

`--verify` checks:

- required files exist in the installed plugin, desktop package, and skills;
- installed file hashes match the repository;
- `plugin.yaml`, `.hermes-package.json`, and both `SKILL.md` versions are in lockstep;
- `hermes-swarm` is enabled and gateway injection is allowed in `config.yaml`;
- the `hive_*` tool namespace does not collide with the bridge's `swarm_*` tools;
- the installed `board_state.py` imports and exposes `API_VERSION`.

`uninstall.py` removes the installed plugin, desktop half, and bundled skills, and disables the
plugin in `config.yaml`. It does **not** delete `$HERMES_HOME/plugin-data/swarm-bus/` or any files in
your project. See [PRIVACY.md](PRIVACY.md) for what is stored and how to delete it.

On Windows, close Hermes Desktop and the gateway before installing or uninstalling. If a file is
locked, the script exits `3` and leaves existing siblings intact; close the process and re-run.

## Development and verification

Full setup, test commands, and PR expectations are in [CONTRIBUTING.md](CONTRIBUTING.md). The short
version:

```bash
pytest packages/plugin/tests -q --tb=short
node packages/desktop/build.mjs
node packages/desktop/tests/surface.test.mjs
node packages/desktop/tests/browser_verify.mjs   # needs npm install in packages/desktop/tests
python scripts/check_tool_namespaces.py --ours packages/plugin/plugin.yaml
python scripts/audit_score.py --selftest
```

The v25 audit kit (101 questions, runbook, schema, and score gate) lives in
[docs/v25/](docs/v25/README.md). `scripts/audit_score.py` exits `1` on an open P0/P1 or a coverage
gap and `2` when it measured nothing. The audit is **in progress** against a frozen candidate: the
per-SHA evidence lives in [docs/v25/audit-ledger.md](docs/v25/audit-ledger.md), and open P0/P1
findings are still being fixed and re-verified. A passing run is not yet a release claim.

## Screenshots

No screenshots are included. The repository tracks no image assets, and this README does not
pretend otherwise.

## Known limitations

- **v25 is unreleased.** The branch contains v25 work behind a version freeze at `24.0.0`.
- **Platform coverage is narrow.** Windows 11 was used for the checks recorded in the support
  matrix. macOS and Linux installs have not been executed in this tree.
- **CI has not run.** `.github/workflows/ci.yml` defines a Windows/macOS/Linux matrix on Python
  `3.11`, but no CI run result is recorded in this tree. Treat cross-platform claims as unverified
  until it runs.
- **The v25 audit is incomplete, not unstarted.** Nine of the 13 domains are answered against a
  frozen candidate; UI, OS, MKT, and OPS are still open, and some blockers (for example the GIT-02
  alias/script escape and the unmatched-route 405 envelope) are still being fixed. Current per-domain
  counts, blockers, and the exact candidate SHA are in
  [docs/v25/audit-ledger.md](docs/v25/audit-ledger.md); that ledger, not this summary, is the
  authoritative status.
- **Live multi-agent scenarios are pending.** The v25 plan lists real software and knowledge-work
  runs, crash recovery, scale, and upgrade scenarios as not yet executed on the release candidate.
- **Desktop cockpit mounting is unverified in this tree.** The SSR surface contract passes; a real
  Hermes Desktop mount was not exercised during the documentation pass.
- **The installer needs PyYAML.** Python's standard library is not enough for `install.py`.
- **Uninstall is not a data wipe.** Swarm state and blobs survive under
  `$HERMES_HOME/plugin-data/swarm-bus/` until you delete them.
- **Worktree isolation needs Git.** Without a Git repository, parallel writers fall back to shared
  claims rather than isolated worktrees.

## Privacy and telemetry

The plugin has no analytics, crash reporting, external telemetry, or phone-home behavior. All swarm
state is local. It reads the host's `state.db` read-only for token/cost and transcript views, and it
sends no data anywhere itself. Model-provider traffic is generated by Hermes Agent and is outside
this plugin's control. Full details, retention, and deletion steps are in [PRIVACY.md](PRIVACY.md).

## Support and security

- [docs/QUICKSTART.md](docs/QUICKSTART.md) — the five-minute path from install to a first result.
- [docs/SUPPORT-MATRIX.md](docs/SUPPORT-MATRIX.md) — tested, best-effort, and unverified
  OS/Python/Hermes combinations.
- [docs/MARKETPLACE-CHECKLIST.md](docs/MARKETPLACE-CHECKLIST.md) — evidence-backed readiness status;
  the checklist is the source of truth for its current PASS/UNVERIFIED totals.
- [SECURITY.md](SECURITY.md) — supported versions, private reporting, and scope.
- [CONTRIBUTING.md](CONTRIBUTING.md) — development setup and PR expectations.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — module map, storage, hooks, tools, and Board API.
- [docs/v25/plan.md](docs/v25/plan.md) — the v25 production-readiness plan and current gaps.

## Layout

```text
packages/plugin/     Python plugin: SQLite bus, hive_* tools, hooks, policies, dashboard API, skills
packages/desktop/    Hermes Desktop plugin: modular src/*.js -> build.mjs -> plugin.js
scripts/             install.py, uninstall.py, check_tool_namespaces.py, audit_score.py
docs/                architecture, Board API, v25 audit kit, support matrix, marketplace checklist
LICENSE              MIT
CHANGELOG.md         Versioned release notes
```

## Versions

`packages/plugin/plugin.yaml` is canonical (`24.0.0`). The desktop package manifest, bundled skill
frontmatter, and generated `plugin.js` must stay on the same version. `scripts/install.py --verify`
checks the manifest, desktop package, and skill versions; it does not rewrite them.

## License

MIT — see [LICENSE](LICENSE).
