# Contributing to Hermes Swarm

This repository is a **100% plugin-only** Hermes project. Contributions must not edit or monkeypatch
`hermes-agent` core, and must not add a runtime dependency on `antigravity-hermes-bridge`. The plugin
is loaded by the host; it does not vendor or modify the host.

## Before you start

- Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the runtime model and the module map.
- Use [docs/architecture/00-v24-decomposition-map.md](docs/architecture/00-v24-decomposition-map.md)
  to find the module that owns a facade or a split package.
- Read [AGENTS.md](AGENTS.md) for the repository invariants that apply to every change.
- For release or production-readiness work, read [docs/v25/plan.md](docs/v25/plan.md).

## Development setup

Requirements: Python with the dependency set below, and Node.js for the desktop half. `PyYAML`
alone is enough to run the plugin, but the test suite also imports `fastapi`, `starlette` (through
`httpx`), `ruamel.yaml`, and `jsonschema` at collection time — a venv with only `pyyaml pytest`
stops with eight `ModuleNotFoundError`s before a single test executes. Verified on this host: Python
`3.11` for the pytest suite, Python `3.14.9` for installer and helper scripts, Node.js `26.4.0`, and
`uv 0.12.17`. Other versions are unverified (see
[docs/SUPPORT-MATRIX.md](docs/SUPPORT-MATRIX.md)).

```bash
git clone https://github.com/MAHDI-AQ/hermes-swarm.git
cd hermes-swarm

uv venv --python 3.11
# Same set CI installs (.github/workflows/ci.yml, "Install Python test dependencies").
uv pip install pytest pyyaml fastapi httpx ruamel.yaml jsonschema
```

Using `--python 3.11` matches the interpreter used for the verified test suite. `uv venv` without
the flag may select a different interpreter, which would be an unverified combination.

Activate the environment if your shell does not pick it up automatically:

```bash
# macOS / Linux
. .venv/bin/activate

# Windows (PowerShell)
.venv\Scripts\Activate.ps1
```

No build step is needed for Python changes. The runtime plugin is imported from `packages/plugin/`
and installed by `scripts/install.py`.

## Commands

| Purpose | Command |
|---|---|
| Python test suite | `pytest packages/plugin/tests -q --tb=short` |
| Bundle desktop source | `node packages/desktop/build.mjs` |
| Desktop SSR contract | `node packages/desktop/tests/surface.test.mjs` |
| Desktop headless Chromium checks | `cd packages/desktop/tests && npm install && node browser_verify.mjs` |
| Tool namespace gate | `python scripts/check_tool_namespaces.py --ours packages/plugin/plugin.yaml` |
| Audit gate self-test | `python scripts/audit_score.py --selftest` |
| Install preview | `python scripts/install.py --dry-run` |
| Install and verify | `python scripts/install.py && python scripts/install.py --verify` |
| Uninstall | `python scripts/uninstall.py` |

`pytest packages/plugin/tests -q --tb=short` runs the whole suite. The last recorded collected,
passed, and skipped numbers live in [docs/SUPPORT-MATRIX.md](docs/SUPPORT-MATRIX.md) — that file is
the only place this repository quotes a count, and the CI `docs` job fails if this file or `README.md`
starts quoting one again. The tree is moving; re-run the suite after pulling instead of trusting an
older number.

The desktop browser harness needs its dev dependencies (`npm install` in `packages/desktop/tests`);
the SSR surface test uses a local stub and does not need them.

CI is defined in `.github/workflows/ci.yml` and has three jobs: the Windows/macOS/Linux matrix on
Python 3.11, a `host-doctor` job that installs the real Hermes CLI and runs
`hermes plugins doctor --ci` plus a deliberately broken manifest that must be rejected, and a `docs`
job that checks version lockstep, the documented test count, and relative links. Run ids and
retained artifacts are on the Actions tab; [docs/SUPPORT-MATRIX.md](docs/SUPPORT-MATRIX.md) names
the runs its rows came from. A green local Windows run is not a cross-platform receipt.

Open issues with the templates in `.github/ISSUE_TEMPLATE/` (bug reports require the version, OS,
exact command, and evidence) and send pull requests through
[.github/PULL_REQUEST_TEMPLATE.md](.github/PULL_REQUEST_TEMPLATE.md). Security reports do **not**
belong in a public issue: use the private advisory channel in [SECURITY.md](SECURITY.md).
Participation is covered by [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

`install.py` writes to `$HERMES_HOME` and edits `config.yaml`. Use `--dry-run` first. On Windows,
close Hermes Desktop and the gateway before a real install or uninstall; a locked file produces exit
`3` by design, with existing sibling files left intact.

## What to change

- **Python runtime** — `packages/plugin/` (`bus.py`, `board_state.py`, `tools.py`, `__init__.py`,
  `dashboard/`, `_bus/`, `_tools/`, `_hooks/`, `_guard/`, `_runner/`, `_board/`, `_hub/`,
  `_policies/`, `_watchdog/`).
- **Tools and schemas** — add or change handlers in `_tools/`, schemas in `schemas.py`, and the
  manifest in `packages/plugin/plugin.yaml` together.
- **Hooks and commands** — `__init__.py`, `_hooks/`, `_policies/`, `commands.py`.
- **Desktop cockpit** — `packages/desktop/src/*.js`, then rebuild `packages/desktop/plugin.js` with
  `node packages/desktop/build.mjs`.
- **Installer** — `scripts/install.py`; `scripts/uninstall.py` is a thin wrapper over
  `install.py --uninstall`.
- **Skills** — `packages/plugin/skills/`; the installer copies them to `$HERMES_HOME/skills/`.
- **Docs** — `README.md`, `docs/`, and the policy files at the repository root.

## PR expectations

1. **No core edits, no bridge coupling.** A change that requires editing `hermes-agent` does not
   meet the plugin-only invariant. Do not import `antigravity-hermes-bridge` or reuse its `swarm_*`
   tool namespace.
2. **Add a regression test.** Every behavior fix or new behavior needs a test in
   `packages/plugin/tests/` (or the desktop harness for UI behavior). A PR without a test needs a
   stated reason in the description.
3. **Keep the version frozen.** `packages/plugin/plugin.yaml` remains `24.0.0` until the v25 release
   gate. Do not bump versions or rewrite the changelog for an unreleased branch.
4. **Keep generated artifacts in sync.** If you change `packages/desktop/src/`, rebuild
   `plugin.js`. If you change a schema, tool name, or hook list, update `plugin.yaml`.
5. **Do not weaken verification.** Do not delete, skip, or loosen assertions to make a change pass.
   Oracle-protected tests and spec paths are intentionally hard to modify.
6. **No secrets or personal paths.** Do not commit credentials, tokens, private keys, absolute
   user-home paths, or machine-specific screenshots. Fixtures must use synthetic paths such as
   `C:\Users\example`; no developer path remains in the tree.
7. **Small, scoped commits.** Keep refactors and behavior changes separate. A split or facade move
   should be one reviewable change with its own test evidence.
8. **Tell the truth in docs.** Mark anything you did not execute as `UNVERIFIED`. Do not add
   screenshots, benchmarks, user counts, or support promises that are not backed by an artifact in
   this repository.
9. **Report what you ran.** In the PR description, list the exact commands and results, including
   any check you could not run and why.

## Review checklist

Reviewers should be able to answer yes to all of these:

- The change stays inside `packages/`, `scripts/`, `docs/`, `.github/`, or root policy/docs files.
- No `hermes-agent` core file or `antigravity-hermes-bridge` file is modified or imported.
- The relevant tests pass locally; new behavior has a new test.
- `plugin.yaml`, tool schemas, and handlers agree.
- `plugin.js` matches `packages/desktop/src/` after a rebuild.
- Version strings remain in lockstep at `24.0.0`.
- The PR description separates verified results from unverified claims.

## Plugin reload behavior

A plugin loads once per Hermes session. Python/plugin code changes require a new chat session.
Configuration changes require a gateway restart. Desktop changes require rebuilding `plugin.js`,
reinstalling, and reloading the Hermes Desktop app.

## License

By contributing, you agree that your contribution is licensed under the repository's MIT License.
