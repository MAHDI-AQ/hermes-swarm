# Support Matrix

This matrix records what was actually executed against this tree, not what is intended to work. The
verification pass for this document was **2026-12-11** on branch `v25-production-readiness` at commit
`a73f05a`, with the release version frozen at `24.0.0`. `24.0.0` is **not published**: GitHub
Releases for this repository is empty and the newest tag is `v21.0.0`, so there is nothing to
download for it yet — install from a checkout.

Evidence is the local Windows run plus CI run **48796165255** at `a73f05a`; the run was still in
progress when this row was written. A local full-suite run at that commit was `807 passed, 4 skipped`
(`811 collected`) on Windows 11 with Python 3.11.17. The working tree also contained uncommitted v25
fixes while earlier passes were written, so a local run can differ from the committed SHA; the suite
counts below are the local `a73f05a` counts until CI completes.

## Status definitions

| Status | Meaning |
|---|---|
| **Tested** | A command was run on the exact tree and host below, and the recorded result passed. |
| **Best effort** | The code path exists and no blocker is known, but it was not run in this tree. Treat it as unverified. |
| **Unverified** | No run and no evidence. Do not treat it as supported. |
| **Unsupported** | A declared requirement excludes it, or a known behavior prevents it. |

## Verification host

| Component | Value |
|---|---|
| OS | Windows 11 x64, version `10.0.26200.8653` |
| Python (pytest suite) | CPython `3.11` (Hermes Agent venv) |
| Python (installer/helper scripts) | CPython `3.14.9` |
| PyYAML | `6.0.3` |
| pytest | `9.1.1` |
| Node.js | `v26.4.0` |
| Git | `2.56.1.windows.1` |
| uv | `0.12.17` |
| Hermes Agent | `v1.0.0 (2026.9.24)`, stable, local build `2e0157dd9307` |
| Hermes Swarm | `24.0.0` (source tree; no published release or tag) |

## Support tiers

| Tier | Combinations |
|---|---|
| **Supported** | Windows 11 x64 with Hermes Agent `1.0.0`, `PyYAML`, and a Python environment that can run the host. The suite ran on Python `3.11` in CI (`windows-latest`) and locally; installer and helper scripts ran on `3.14.9`. This is the only combination exercised in this tree. |
| **Best effort** | Windows 10; macOS (Apple silicon or Intel); Linux x86_64 with glibc; Python `3.12`–`3.13`; Hermes Agent versions `>=0.21.4` but below `1.0.0`; WSL2. These are plausible but unverified here. |
| **Unsupported** | Hermes Agent `<0.21.4` (the manifest requires `>=0.21.4`); a Python environment without `PyYAML`; releases below `24.0.0`. |

No minimum Python version is declared in `plugin.yaml`. Python `3.11` (test suite) and `3.14.9`
(installer/helper scripts) are the only versions verified; do not infer support for other
interpreters from the absence of a declaration.

## Operating systems

| OS | Status | Evidence / notes |
|---|---|---|
| Windows 11 x64 (`10.0.26200.8653`) | **Tested** | Local `a73f05a` on Python 3.11: `807 passed, 4 skipped` (`811 collected`); desktop build, SSR surface, Chromium verification, install + `--verify` all passed. CI run 48796165255 is the current-sha confirmation. |
| Windows 10 | **Unverified** | Same installer code path is intended to work; no run in this tree. |
| macOS (Apple silicon) | **Best effort / Unverified** | CI `macos-latest` on `a73f05a` is pending. The prior run exposed three POSIX process-tree defects; the portable `ps` tree walk and own-group kill guard are the fixes under test. |
| macOS (Intel) | **Best effort / Unverified** | No run. |
| Linux x86_64 (glibc) | **Best effort / Unverified** | CI `ubuntu-latest` on `a73f05a` is pending. The prior run exposed the same POSIX process-tree defects now fixed. |
| Linux arm64 | **Unverified** | No run. |
| WSL2 | **Unverified** | No run. The Windows installer path is not a substitute for a native Linux run. |
| Containers / CI containers | **Partially verified** | GitHub-hosted `ubuntu-latest`, `macos-latest`, and `windows-latest` runners execute the workflow; only the Windows job's suite step has completed (see above). |

## Python versions

| Python | Status | Notes |
|---|---|---|
| `3.11` | **Tested (test suite)** | Local Windows 11 at `a73f05a`: `807 passed, 4 skipped` (`811 collected`); CI `macos-latest`/`ubuntu-latest` pending. |
| `3.14.9` | **Tested (scripts)** | `install.py --dry-run`, `check_tool_namespaces.py`, and `audit_score.py --selftest` ran under this interpreter. |
| `3.13.x` | **Unverified** | No run. `uv run` resolved to `3.13.15` when invoked, but the suite was not executed there. |
| `3.12.x` | **Unverified** | No run. |
| `3.10.x` | **Unverified** | No run. |
| `< 3.10` | **Unverified / not recommended** | No run; no declared minimum. |

`PyYAML` is required. The runtime plugin imports `yaml` lazily for custom domain packs and config
reads; `install.py` imports it unconditionally.

## Hermes host

| Host / surface | Status | Notes |
|---|---|---|
| Hermes Agent `1.0.0` (Windows) | **Tested (install-time)** | Host reports `v1.0.0 (2026.9.24)`; `hermes plugins doctor <path> --ci` exits `0` against the repository and against an installed copy in a throwaway `HERMES_HOME`, registering 9 tools and 18 hooks. |
| Hermes Agent `>=0.21.4`, `<1.0.0` | **Unverified** | Manifest declares `requires_hermes: ">=0.21.4"`; no older host was run. |
| Hermes Agent `<0.21.4` | **Unsupported** | Excluded by the manifest requirement. |
| Hermes CLI / gateway | **Tested at process level only** | The host process runs; live Board API/SSE/WS E2E was not run in this pass. |
| Hermes Desktop app | **Unverified** | The SSR surface contract passes, but a real Desktop mount was not exercised. |
| Hermes Desktop versions other than the verification host | **Unverified** | No minimum Desktop version is declared in `.hermes-package.json`. |
| `antigravity-hermes-bridge` installed alongside | **Tested for namespace only** | `check_tool_namespaces.py` reports 9 `hive_*` + 7 `swarm_*`, 0 collisions. Runtime coexistence was not exercised. |

## Components

Suite counts are a snapshot of one recorded run, cited next to the CI run id. This file is the only
place in the repository that quotes them; the CI `docs` job fails if `README.md` or `CONTRIBUTING.md`
starts quoting a count again.

| Component | Status | Evidence |
|---|---|---|
| Python plugin test suite | **Tested (local Windows + CI pending)** | Local `a73f05a`: `807 passed, 4 skipped` (`811 collected`). CI run 48796165255 is the current-sha confirmation. |
| Python plugin test suite on macOS / Linux | **Best effort / Unverified** | The prior CI run exposed three POSIX process-tree defects; the fixes are on `a73f05a` and the new run is pending. |
| Desktop SSR surface | **Tested** | `node packages/desktop/tests/surface.test.mjs` → `ALL CHECKS PASSED` (121 checks) locally (Node 26.4.0) and in CI (Node 20). |
| Desktop SSR on Node 20 (CI target) | **Tested (CI)** | Passed on all three OSes in the prior run; the `a73f05a` run is pending. |
| Desktop bundle build | **Tested** | `node packages/desktop/build.mjs` → `v24.0.0`, 23 modules, 23,748 lines, 1,017,161 bytes, `node --check OK`. |
| Desktop headless Chromium suite | **Tested** | `node packages/desktop/tests/browser_verify.mjs` → `ALL BROWSER VERIFICATION CHECKS PASSED` (123 checks), including the capacity/profile strip and windowed member grid. A real Hermes Desktop app mount remains unverified. |
| Live gateway E2E (`live_gateway_e2e.py`) | **Unverified** | Not run. |
| Installer dry-run | **Tested** | `python scripts/install.py --dry-run` → exit `0`, plan printed, no files changed. |
| Installer real install (throwaway home) | **Tested (CI)** | CI installs into a temporary `HERMES_HOME` on all three OSes in the prior run; the `a73f05a` run is pending. |
| Installer `--verify` | **Tested (CI, throwaway home)** | Exits `0` immediately after that install. On a long-lived host it can still fail with SHA-256 drift when the installed copy predates the checkout; that is expected drift, not a clean-install result. |
| Uninstaller | **Tested** | Refuses while a gateway/desktop pid owns the home (`4 / LIVE_PROCESS`) or a file is held (`3 / IN_USE`) and changes nothing in either case; on success it detaches the halves into a quarantine, deletes them, and only then disables config. Proven by `test_v25_ops_recovery.py` and `test_v25_install_matrix.py`. |
| Rollback + two-version drill | **Tested** | `scripts/rollback.py --drill --to <24.0.0> --candidate <24.1.0 copy>` runs install → upgrade → rollback → verify → bus round-trip and exits `0` (`test_rollback_drill_two_versions`). A live pid gives `4`, an unreadable database gives `5` with the install untouched. |
| Support bundle | **Tested** | `scripts/support_bundle.py` writes a zip of versions, counters, doctor output, and a redacted log tail; a planted API key, bearer token, `sk-` key, email, and home path do not appear in any member (`test_support_bundle_redacts_secrets_and_paths`). |
| Namespace gate | **Tested** | 9 + 7 tools, `0` collisions. |
| Audit gate self-test | **Tested** | `python scripts/audit_score.py --selftest` → `PASS` (good=0, bad=1, empty=2). |
| Full 101-question audit | **Complete; blockers tracked** | 101/101 answered across 13 domains against `3857258`; the ledger records 76 PASS/16 open P0/P1 at that SHA and the fixes landed on this branch. Read `docs/v25/audit-ledger.md` for the authoritative per-domain status. |

## Feature scenarios

| Scenario | Status | Notes |
|---|---|---|
| Single-step chat stays dormant | **Unit-tested / live unverified** | Covered by the Python suite; no live session measurement in this pass. |
| `/swarm <goal>` opens a scope | **Unit-tested / live unverified** | No live multi-agent run. |
| Software task with parallel workers, QA, and merge | **Unverified** | Listed as V25.5; not executed. |
| Knowledge-work task (research → notes → review) | **Unverified** | Listed as V25.5; not executed. |
| Crash/restart recovery at four points | **Unverified** | Not executed. |
| 50 members in one root / 200 total | **Unverified** | Not executed. |
| Upgrade 24 → 25 with an open scope | **Unverified** | Not executed. |
| Windows locked-file upgrade | **Unverified** | Plan says only simulated; no real held handle test in this pass. |
| macOS/Linux install | **Verified installer; suite pending** | The installer and doctor paths run on hosted runners; the `a73f05a`/`de3d54f` suite is pending after the POSIX process-tree fixes. |
| CI matrix (Windows/macOS/Linux) | **Partially verified** | Current run `48801770676` at `de3d54f` is pending. The prior run exposed POSIX process-tree defects; the fixes are in this candidate. The last all-green run predates the audit fixes. |

## How to reproduce the tested rows

```bash
# Same dependency set CI and CONTRIBUTING use.
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
python -m pip install pytest pyyaml fastapi httpx ruamel.yaml jsonschema

pytest packages/plugin/tests -q --tb=short
node packages/desktop/tests/surface.test.mjs
python scripts/check_tool_namespaces.py --ours packages/plugin/plugin.yaml
python scripts/audit_score.py --selftest
python scripts/install.py --dry-run
```

`install.py --verify` is only meaningful immediately after installing the same tree it will compare.
Run `install.py`, then `install.py --verify`, on the target host before citing a verify result.

## Reporting a matrix row

When adding a row, include the OS build, Python version, Hermes version, plugin commit, the exact
command, and the result. If you did not run it, write `Unverified`; do not promote a row because the
code looks portable.
