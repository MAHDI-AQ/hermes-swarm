# Hermes Swarm (`hermes-swarm`)

A Hermes Agent plugin for session-bound multi-agent work. It keeps the chat session as a
**Vision-Only Primary**, hands execution to a `@coordinator`, and runs specialist teammates in
parallel with independent verification, file claims, and a local coordination database. An optional
Hermes Desktop cockpit shows the same session as a live board, member grid, artifact viewer, and
graph.

The plugin is **100% plugin-only**: it does not edit or require changes to `hermes-agent` core, and
it is a standalone plugin with no bridge runtime dependency.

> **Status:** `0.30.0` **released** — annotated tag `v0.30.0` (tag object
> `88b90acedf09028d7fa4aa578cbdfc98e2e37182`) on release commit R1
> `a9cfbd28560eec240a40f3ab4dce369d8732c421`, CI run `50490364638` 8/8 green, GitHub Release
> published non-draft (<https://github.com/MAHDI-AQ/hermes-swarm/releases/tag/v0.30.0>); R2
> pins the catalog draft to R1. The speed-wave release ships the synchronous in-tool baton
> (`hive_scope(launch, wait=True)` with bounded resumable wait slices), deterministic
> pre-computed judge bundles, RAM-first lean craft and a parallel benchmark harness. The Stage 3
> generalization matrix on `6604fb4` is complete and honest: hidden acceptance parity (`92/92`,
> `89/90` vs `88/90`, `59/59`, `91/91`) and blind rubric B ≥ A on all four archetypes
> (`+0.40`, `0.00`, `+0.35`, `+0.30`), but wall-clock/tool/token speed targets were missed on all
> four (`1.53x–6.32x` wall) — see
> [docs/v30/GENERALIZATION-BENCHMARK-RESULTS.md](docs/v30/GENERALIZATION-BENCHMARK-RESULTS.md),
> [docs/consultation/12-v30-full-report.md](docs/consultation/12-v30-full-report.md) and
> [docs/v30/IMPLEMENTATION-LOG.md](docs/v30/IMPLEMENTATION-LOG.md) for the authoritative status.
> The previous release is `v0.29.0` (tag object `8cb55d67ddf2c8658a0857dfc2d1c1994d9af701`,
> release commit `6cb41cf2f1356a521be162d6aea03ab3675157d8`, waves 29.0–29.6 recorded against
> it). No release horizon is `in development` for the v28 line (landed) and the next work is
> tracked in [docs/ROADMAP.md](docs/ROADMAP.md).
> The previous released tag is `v0.27.1` on `master` (the global-memory guard patch over `v0.27.0`);
> before that, `v0.26.0` on `v25.1-invisible-plumbing`, and the annotated tag **`v0.25.0` at
> `d13d2d5`** on `v25-production-readiness`, whose gate passes with one signed P1 exception (OS-02,
> macOS TCC-protected paths) recorded in [docs/v25/exceptions.yaml](docs/v25/exceptions.yaml).
> See [docs/SUPPORT-MATRIX.md](docs/SUPPORT-MATRIX.md) for the exact tested and unverified rows.
>
> **v28 waves 28.0–28.23 are landed on `v28-master`.** `Wave 28.0` (`v27.0.0` residual closure) is
> `done` with CI run `49234907483`; `Waves 28.4`, `28.18`, `28.19`, `28.20` and `28.21` are `done`
> with pushed green CI runs (`49422655154`, `49936261340`, `49960243374`); the remaining waves were
> locally verified in progress until the release commit's pushed green CI run measured them.
> `Wave 28.23B` ships the 46-row SwarmBench (`46/46` PASS) and live-fix1/live-fix2 (`3c918e7`,
> `57eceb6`) fixed the reported live-lab defects; the rerun is recorded PASS in the live-lab report.
>
> **How v27 got here.** Five waves, all recorded in
> [docs/v27/IMPLEMENTATION-LOG.md](docs/v27/IMPLEMENTATION-LOG.md) — that file is the authoritative
> status: every landed claim names the command that produced it, and nothing is checked off on intent.
> Wave 1 rebuilds the test foundation (golden-repo template, ordered suite, no submodule probe when
> `.gitmodules` is absent); Wave 2 makes verification ground truth (judges inspect and execute the real
> candidate or integrated tree, blinded review with strict quorum/veto, executable domain oracles);
> Wave 3 is the agent-experience wave (wake inbox, cold-chat diet, tool/harness universality,
> topologies, project shapes, packet and model resilience); Wave 4 is lifecycle and Cockpit parity
> (silent-bug elimination, autonomous campaign rounds, CLI/SSH parity for every Desktop action, RTL and
> settings); Wave 5 expands SwarmBench to fifteen rows, hardens receipt privacy, and adds the CI gates
> that this branch now runs.

---

## What it does

1. **Vision-Only Primary** — once a swarm scope is open, the host session is hook-enforced
   read-only for implementation work. It owns the goal, product calls, and final acceptance.
2. **`@coordinator`** — plans the task DAG, spawns and reassigns specialists in parallel waves,
   tracks blockers, and closes work only after independent QA.
3. **Specialists** — role profiles (builders, architects, researchers, writers, independent
   judges, and the six Steward Guild roles) plus the Primary session, spawned through the `hive_spawn` tool.
4. **Local coordination** — SQLite stores scopes, steps, messages, claims, verdicts, artifacts, and
   an audit chain under `$HERMES_HOME/plugin-data/swarm-bus/`.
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

The installer and the runtime plugin never install packages on their own. Install `PyYAML` in the
Python environment you use to run `scripts/install.py`.

## Cold start (Windows, macOS, Linux)

These commands assume the repository is cloned at `hermes-swarm` and that Hermes Agent is already
installed. Run them from the repository root.

```bash
git clone https://github.com/MAHDI-AQ/hermes-swarm.git
cd hermes-swarm
git checkout v0.29.0            # latest released tag (v29); v0.28.0 is the previous release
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

`uninstall.py` removes the installed plugin, desktop half, and bundled skills, and disables the
plugin in `config.yaml`. It does **not** delete `$HERMES_HOME/plugin-data/swarm-bus/` or any files in
your project. See [PRIVACY.md](PRIVACY.md) for what is stored and how to delete it.

Uninstall refuses to run while a process owns the install, and it never disables the plugin
while files are still present:

| exit | meaning | what to do |
|---:|---|---|
| `0` | removed and disabled | open a new chat so the tools unload |
| `2` | PyYAML missing | `python -m pip install pyyaml`, then re-run |
| `3` | a file is held | close the process holding it and re-run the same command |
| `4` | a live gateway/desktop pid owns this home | stop it and re-run |

Exits `2`, `3`, and `4` change nothing: the installed tree and `config.yaml` are untouched, and
the same command finishes an interrupted removal (`--force` overrides the refusal at your own risk).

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

- **`0.29.0` is released (`v0.29.0`); the Wave 29.6 generalization benchmark is WAIVED (not
  passed).** Waves `29.0`–`29.5` landed with pushed green CI runs and `v0.29.0` is tagged on
  release commit R1 on `v28-master` with a published non-draft GitHub Release. The benchmark
  attempted the pre-registered four-archetype paired runs with five frozen/validated
  instruments, but produced **no valid complete Arm A / Arm B pair**: early runs hit prompt
  contamination and parallel-lab/port failures, corrected reruns were incomplete/invalid and
  were stopped with labs removed, and harness/validator bugs are documented
  (`docs/v29/GENERALIZATION-BENCHMARK-RESULTS.md`). No judge was engaged, H1–H4 are not
  confirmed, and this release makes **no benchmark-result claim**. The marketplace catalog
  submission is not yet made (row 33 open, **35/36 PASS**); `docs/v29/plugin-catalog-entry.yaml`
  carries version `0.29.0`, the Rule 13 disclosure and (at R2) the R1 40-hex SHA pin. The
  previous release is `v0.28.0` (R1 `405e468`; GitHub Release published), whose SwarmBench v28 is
  `46/46` PASS and whose real-model WSL live lab is **PASS**
  (`docs/v28/live-lab-report.md`). The previous released tag before v0.28.0 is
  `v0.27.1` (and `v0.27.0` before it); install from a released tag or a checkout. The v27 tag
  message's "Additive persistence 9 → 10" line was stale for the tagged v27.0.0 tree: the schema
  stayed at v9 with no v27 migration; Wave 28.7 later bumped the current schema to v10, Wave 28.8 to
  v11, and Waves 28.10/28.16 to v12 (`SCHEMA_VERSION` = `12`). See the erratum in
  [docs/v27/README.md](docs/v27/README.md).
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

`plugin.yaml` at the repository root is canonical (`0.35.2`). Run `python scripts/bump_version.py`
(`--minor`, `--patch`, `--set 0.X.Y`, `--sync`, or `--check`) to keep `pyproject.toml`,
`skills/*/SKILL.md`, and generated `desktop/plugin.js` in lockstep with zero hardcoded Python
version literals.

## License

MIT — see [LICENSE](LICENSE).
