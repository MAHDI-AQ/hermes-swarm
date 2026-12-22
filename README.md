# Hermes Swarm (`hermes-swarm`)

A Hermes Agent plugin for session-bound multi-agent work. It keeps the chat session as a
**Vision-Only Primary**, hands execution to a `@coordinator`, and runs specialist teammates in
parallel with independent verification, file claims, and a local coordination database. An optional
Hermes Desktop cockpit shows the same session as a live board, member grid, artifact viewer, and
graph.

The plugin is **100% plugin-only**: it does not edit or require changes to `hermes-agent` core, and
it is a standalone plugin with no bridge runtime dependency.

> **Status:** `0.36.0` **in development** — unified Marketplace root package on `main` (handles
> both software engineering and knowledge work: research, drafting, analysis, reviews, and document
> pipelines). Previous released tag: `v0.30.0` (release commit
> `a9cfbd28560eec240a40f3ab4dce369d8732c421`, GitHub Release:
> <https://github.com/MAHDI-AQ/hermes-swarm/releases/tag/v0.30.0>); earlier releases include
> `v0.29.0` (`6cb41cf`), `v0.28.0` (`405e468`), `v0.27.1`, `v0.26.0`, and `v0.25.0` (`d13d2d5`).
> See [docs/ROADMAP.md](docs/ROADMAP.md), [docs/SUPPORT-MATRIX.md](docs/SUPPORT-MATRIX.md),
> [docs/v27/README.md](docs/v27/README.md), [docs/v28/README.md](docs/v28/README.md), and
> [CHANGELOG.md](CHANGELOG.md) for authoritative release history and measured status.
> The v0.36.0 catalog draft is maintained at
> [docs/v36/plugin-catalog-entry.yaml](docs/v36/plugin-catalog-entry.yaml) (pre-release SHA; pin
> the final `v0.36.0` tag commit at release cut).

---

## What it does

1. **Vision-Only Primary** — once a swarm scope is open, the host session is hook-enforced
   read-only for implementation work. It owns the goal, product calls, and final acceptance.
2. **`@coordinator`** — plans the task DAG, spawns and reassigns specialists in parallel waves,
   tracks blockers, and closes work only after independent QA.
3. **Specialists** — role profiles (builders, architects, researchers, writers, independent
   judges, and the six Steward Guild roles) plus the Primary session, spawned through the `hive_spawn` tool.
4. **Local coordination** — SQLite stores scopes, steps, messages, claims, verdicts, artifacts, and
   an audit chain under `$HERMES_HOME/plugin-data/hermes-swarm/state/` (preserving read
   compatibility with legacy `$HERMES_HOME/plugin-data/swarm-bus/`). Topic Spaces live under
   `$HERMES_HOME/swarm-spaces/`.
5. **Optional cockpit** — a Hermes Desktop plugin (`desktop/plugin.js`) adds live status,
   board, members, files, and graph views. The plugin tools and hooks work without it.

It is not a hosted service, a replacement for Hermes Agent, or a general workflow engine.

## Try it in 60 seconds

Install the unified plugin with Hermes CLI:

```bash
hermes plugins install MAHDI-AQ/hermes-swarm --enable
```

Contributors developing locally can link their checkout with `python scripts/dev-link.py --link`.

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
| **Hermes Agent** | `>=0.21.4` per `plugin.yaml`. Verified against Hermes Agent `v1.0.8` on Windows. |
| **Python** | CPython with `PyYAML`. Verified with Python `3.11` (full test suite) and `3.14.9` (installer and helper scripts); other versions are unverified. |
| **Hermes Desktop** | Optional. Needed only for the cockpit UI. The plugin works from the Hermes CLI/gateway without it. |
| **Git** | Recommended. Worktree isolation uses Git when available; otherwise the plugin falls back to shared file claims. |
| **Node.js** | Development only, for building or testing the desktop half. Not needed to install or run the plugin. |

The runtime plugin has zero PyPI dependencies (`pyproject.toml` declares `dependencies = []`).
PyYAML is provided by Hermes Agent (install it only in a standalone venv used to run the test
suite).

## Cold start (Windows, macOS, Linux)

Install the unified Marketplace package directly with the Hermes CLI:

```bash
hermes plugins install MAHDI-AQ/hermes-swarm --enable
```

For contributors running from a local clone:

```bash
git clone https://github.com/MAHDI-AQ/hermes-swarm.git
cd hermes-swarm
python scripts/dev-link.py --link     # link repo root into $HERMES_HOME/plugins/hermes-swarm
python scripts/dev-link.py --verify   # verify link target, required files, and version lockstep
```

`$HERMES_HOME` is `%LOCALAPPDATA%\hermes` on Windows when that directory exists; otherwise
`~/.hermes`. Set the `HERMES_HOME` environment variable to target an alternate profile.

Then:

1. **Open a new chat.** Plugin tools and hooks load at session start; an already-running session
   does not see the new plugin.
2. **Reload Hermes Desktop** if you want the cockpit. Desktop plugins are mounted at app start.
3. Type `/swarm <goal>` — for example `/swarm add a settings page with tests` or
   `/swarm turn my meeting notes into a one-page brief`. `/swarm status`, `/swarm pause`,
   `/swarm resume`, and `/swarm stop` cover the rest; `/swarm help` lists them.

## Install, verify, uninstall

```bash
# End users (official Marketplace unified package)
hermes plugins install MAHDI-AQ/hermes-swarm --enable
hermes plugins update hermes-swarm
hermes plugins remove hermes-swarm

# Contributors (symlink / Windows junction for live Desktop reload)
python scripts/dev-link.py --link     # link repo root into $HERMES_HOME/plugins/hermes-swarm
python scripts/dev-link.py --verify   # verify link target, required files, and version lockstep
python scripts/dev-link.py --unlink   # remove link (never deletes repo or plugin-data)
python scripts/rollback.py --to <tag> # return to a previous release (see docs/ROLLBACK.md)
python scripts/support_bundle.py      # redacted diagnostics zip (see docs/SUPPORT-BUNDLE.md)
```

`dev-link.py --verify` checks:

- `$HERMES_HOME/plugins/hermes-swarm` points directly to the repository checkout;
- `plugin.yaml`, `desktop/plugin.js`, and `dashboard/plugin_api.py` exist;
- `desktop/plugin.js`'s injected `PLUGIN_VERSION_FALLBACK` matches `plugin.yaml`;
- no stale duplicate sibling manifest directories (`*.old-*`, `*.staging-*`) exist.

`hermes plugins remove hermes-swarm` (and contributor `python scripts/dev-link.py --unlink`)
remove the plugin registration without deleting `$HERMES_HOME/plugin-data/hermes-swarm/state/`,
legacy `$HERMES_HOME/plugin-data/swarm-bus/`, `$HERMES_HOME/swarm-spaces/`, or any files in your
project. See [PRIVACY.md](PRIVACY.md) for what is stored and how to delete it.

[`docs/ROLLBACK.md`](docs/ROLLBACK.md) covers returning to a previous release, the database
compatibility probe, and the two-version drill.

## Development and verification

Full setup, test commands, and PR expectations are in [CONTRIBUTING.md](CONTRIBUTING.md). The short
version:

```bash
pytest tests -q --tb=short
python scripts/bump_version.py --check
node desktop-src/build.mjs
node desktop-src/tests/surface.test.mjs
node desktop-src/tests/browser_verify.mjs   # needs npm install in desktop-src/tests
python scripts/check_tool_namespaces.py --ours plugin.yaml
python scripts/audit_score.py --selftest
```

The v25 audit kit (101 questions, runbook, schema, and score gate) lives in
[docs/v25/](docs/v25/README.md). `scripts/audit_score.py` exits `1` on an open P0/P1 or a coverage
gap and `2` when it measured nothing. All 101 questions are answered against the frozen candidate;
the gate over the 13 final packages plus the signed-exception register scores 99 of 101 questions
PASS with `unresolved=2`, `blockers=0` and `accepted_exceptions=1`, exit `0`. The one open P1 is
OS-02 (macOS TCC-protected paths), covered by a signed exception that expires `2027-03-12`;
`ARCH-08` (P2) is the one non-blocking FAIL. The
per-SHA evidence in
[docs/v25/audit-ledger.md](docs/v25/audit-ledger.md) is the authoritative status. That gate is what
the `v25.0.0` tag was cut on; it is not a claim that OS-02 is measured — read the exception before
quoting it.

## Screenshots

No screenshots are included. The repository tracks no image assets, and this README does not
pretend otherwise.

## Known limitations

- **`0.36.0` is in development on `main`.** Previous release tags are `v0.30.0` (release commit
  `a9cfbd2`, GitHub Release published), `v0.29.0` (Wave 29.6 benchmark waived), and `v0.28.0`.
  See [CHANGELOG.md](CHANGELOG.md), [docs/v27/README.md](docs/v27/README.md),
  [docs/v28/README.md](docs/v28/README.md), and [docs/SUPPORT-MATRIX.md](docs/SUPPORT-MATRIX.md)
  for full release history and verified checks. The marketplace catalog submission is not yet made
  (see [docs/MARKETPLACE-CHECKLIST.md](docs/MARKETPLACE-CHECKLIST.md));
  [docs/v36/plugin-catalog-entry.yaml](docs/v36/plugin-catalog-entry.yaml) is the current draft.
- **Reserved config keys.** `auto_model_routing` and `sandbox_backend` are preserved manifest keys
  that are not yet active at runtime.
- **Platform coverage is verified for the suite, not every scenario.** CI `windows-latest`,
  `macos-latest` and `ubuntu-latest` all pass the suite at `d13d2d5` (run `48961535052`); Windows 10, macOS Intel,
  Linux arm64 remain unverified. macOS is **supported**, but TCC-protected paths (`~/Documents`,
  `~/Library/...`, the TCC store) are **best effort / known limitation**: the hosted runner
  pre-grants Full Disk Access, so a real TCC refusal is only closable on a Mac
  ([docs/v25/os02-tcc-exception.md](docs/v25/os02-tcc-exception.md)). WSL2 is now covered by the isolated live-lab run
  ([docs/v25/live-lab-report.md](docs/v25/live-lab-report.md)): a real model-backed swarm built and
  verified a self-contained Snake game, and that run also found four P1 and five P2 usability
  defects that are listed in the report and are not release blockers for the tested path.
- **CI coverage is green on all three OSes for the tagged v27 tree** (run `49189565557` at `5aad76d`;
  the `v26.0.0` tag evidence is run `49063519352` at
  `v25.1-invisible-plumbing`). `.github/workflows/ci.yml` runs a Windows/macOS/Linux matrix on
  Python 3.11, plus a `host-doctor` job that installs the real Hermes CLI, runs
  `hermes plugins doctor --ci`, and proves a broken manifest is rejected, a `desktop-browser` job
  that mounts the real bundle in headless Chromium, and a `docs` job for lockstep, counts and links.
  The matrix also runs `scripts/check_tool_namespaces.py`. Read the
  run ids in [docs/SUPPORT-MATRIX.md](docs/SUPPORT-MATRIX.md) rather than a summary.
- **Private vulnerability reporting is off.** GitHub's private advisory form was disabled on this
  repository when it was checked on 2026-12-11, so [SECURITY.md](SECURITY.md)'s fallback applies:
  open a minimal issue asking for a private channel and put no details in it until one exists.
- **The v25 audit is complete, with one signed exception.** All 101 questions are answered
  against candidate `3857258`. After the fixes on this branch 99 of 101 questions PASS and the release gate
  exits `0`, with `blockers=0` and `accepted_exceptions=1`: OS-02 (P1, `UNVERIFIED`) is covered by a
  signed exception (owner `repository owner`, expires `2027-03-12`) and returns to a blocker the day
  after it lapses, while `ARCH-08` (P2) is the one non-blocking FAIL. The
  authoritative status is [docs/v25/audit-ledger.md](docs/v25/audit-ledger.md),
  [docs/v25/release-gate.md](docs/v25/release-gate.md) and
  [docs/v25/os02-tcc-exception.md](docs/v25/os02-tcc-exception.md), not this summary.
- **Live multi-agent scenarios are partially verified.** Deterministic P3/P5/P7 profile E2E covers
  seats, claims, escalation, verification, close, and capacity queueing without model calls. The
  isolated WSL2 lab additionally ran one model-backed `/swarm` software scenario (a self-contained
  Snake game, QA 18/19); see [docs/v25/live-lab-report.md](docs/v25/live-lab-report.md). For v28,
  `docs/v28/live-lab-report.md` records a **PASS** real-model run on the `ee0167b` tree: the
  persistent-gateway + attached-client harness completed the mini web game `/swarm` task (seat bound
  to scope with zero `no_scope` errors, builder and verifier steps done, verifier independent `PASS`,
  coordinator resumed after seat progress, scope closed `verified=true`, deliverable hash-matched).
  Knowledge tasks, crash/restart, 50-member scale and 24→25 upgrade remain unexecuted.
- **Desktop cockpit mounting is unverified in this tree.** The SSR contract, headless Chromium
  browser verification, and capacity/profile checks pass; a real Hermes Desktop mount was not
  exercised during the documentation pass.
- **Zero runtime PyPI dependencies.** `pyproject.toml` declares `dependencies = []`; PyYAML is host-provided.
- **Uninstall is not a data wipe.** Swarm state and blobs survive under
  `$HERMES_HOME/plugin-data/hermes-swarm/state/` (and legacy `swarm-bus/`) plus
  `$HERMES_HOME/swarm-spaces/` until you delete them.
- **Worktree isolation needs Git.** Without a Git repository, parallel writers fall back to shared
  claims rather than isolated worktrees.

## Privacy and telemetry

The plugin has no analytics, crash reporting, external telemetry, or phone-home behavior. All swarm
state is local. It reads the host's `state.db` read-only via `sdk_compat.StateReader` for token/cost
and transcript views, and it sends no data anywhere itself. Model-provider traffic is generated by
Hermes Agent and is outside this plugin's control. Full details, retention, and deletion steps are in
[PRIVACY.md](PRIVACY.md).

## Support and security

- [docs/QUICKSTART.md](docs/QUICKSTART.md) — the five-minute path from install to a first result.
- [docs/ROLLBACK.md](docs/ROLLBACK.md) — upgrade/rollback runbook, exit codes, database probe, drill.
- [docs/SUPPORT-BUNDLE.md](docs/SUPPORT-BUNDLE.md) — the redacted diagnostics bundle and its limits.
- [docs/SUPPORT-MATRIX.md](docs/SUPPORT-MATRIX.md) — tested, best-effort, and unverified
  OS/Python/Hermes combinations.
- [docs/MARKETPLACE-CHECKLIST.md](docs/MARKETPLACE-CHECKLIST.md) — evidence-backed readiness status;
  the checklist is the source of truth for its current PASS/UNVERIFIED totals.
- [SECURITY.md](SECURITY.md) — supported versions, private reporting, and scope.
- [CONTRIBUTING.md](CONTRIBUTING.md) — development setup and PR expectations.
- [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) — participation rules and how to report conduct issues.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — module map, storage, hooks, tools, and Board API.
- [docs/ROADMAP.md](docs/ROADMAP.md) — release roadmap and active work.
- [docs/v29/README.md](docs/v29/README.md) — v29 wave ledger, benchmark protocol index and evidence.
- [docs/v28/README.md](docs/v28/README.md) — v28 wave ledger and evidence index.
- [CHANGELOG.md](CHANGELOG.md) — versioned release notes.
- [docs/v25/plan.md](docs/v25/plan.md) — the v25 production-readiness plan and current gaps.

## Layout

```text
plugin.yaml          Canonical unified plugin manifest (SINGLE source of truth for version)
pyproject.toml       Zero-dependency packaging declaration (dependencies = [], no build-system)
__init__.py, *.py    Python plugin runtime: SQLite bus, hive_* tools, hooks, policies, skills
dashboard/           FastAPI gateway router (/api/plugins/hermes-swarm/)
desktop/plugin.js    Built ESM Hermes Desktop bundle ONLY (no src/, tests/, or marker files)
desktop-src/         Modular Desktop ES source (src/*.js), build.mjs, and tests/*.mjs
skills/              Bundled swarm & swarm-cooperation skills (registered via ctx.register_skill)
tests/               Python test suite
scripts/             bump_version.py, dev-link.py, rollback.py, support_bundle.py, audit/gate helpers
docs/                Architecture, Board API, audit kit, support matrix, marketplace checklist
LICENSE              MIT
CHANGELOG.md         Versioned release notes
```

## Versions

`plugin.yaml` at the repository root is canonical (`0.36.0`). Run `python scripts/bump_version.py`
(`--minor`, `--patch`, `--set 0.X.Y`, `--sync`, or `--check`) to keep `pyproject.toml`,
`skills/*/SKILL.md`, and generated `desktop/plugin.js` in lockstep with zero hardcoded Python
version literals.

## License

MIT — see [LICENSE](LICENSE).
