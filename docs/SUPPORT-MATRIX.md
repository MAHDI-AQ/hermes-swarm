# Support Matrix

This matrix records what was actually executed against the current tree, not what is intended to
work. The verification pass for this document was **2026-12-11** on branch
`v25-production-readiness` at commit `1de7161`, with the release version frozen at `24.0.0`. The
final full test run was at `05:52 +03:00`; other commands were run earlier in the same pass.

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
| Hermes Swarm | `24.0.0` (source tree; installed copy predates the v25 branch) |

## Support tiers

| Tier | Combinations |
|---|---|
| **Supported** | Windows 11 x64 with Hermes Agent `1.0.0`, `PyYAML`, and a Python environment that can run the host. The test suite ran on Python `3.11`; installer and helper scripts ran on `3.14.9`. This is the only combination exercised in this tree. |
| **Best effort** | Windows 10; macOS (Apple silicon or Intel); Linux x86_64 with glibc; Python `3.12`–`3.13`; Hermes Agent versions `>=0.21.4` but below `1.0.0`; WSL2. These are plausible but unverified here. |
| **Unsupported** | Hermes Agent `<0.21.4` (the manifest requires `>=0.21.4`); a Python environment without `PyYAML`; releases below `24.0.0`. |

No minimum Python version is declared in `plugin.yaml`. Python `3.11` (test suite) and `3.14.9`
(installer/helper scripts) are the only versions verified; do not infer support for other
interpreters from the absence of a declaration.

## Operating systems

| OS | Status | Evidence / notes |
|---|---|---|
| Windows 11 x64 (`10.0.26200.8653`) | **Tested** | 364 pytest tests passed, 3 skipped, no warnings; SSR surface passed; namespace gate passed; install dry-run exited `0`. |
| Windows 10 | **Unverified** | Same installer code path is intended to work; no run in this tree. |
| macOS (Apple silicon) | **Best effort / Unverified** | Installer and plugin have no macOS-specific branch that blocks them; no run. |
| macOS (Intel) | **Best effort / Unverified** | No run. |
| Linux x86_64 (glibc) | **Best effort / Unverified** | Installer and plugin have no Linux-specific branch that blocks them; no run. |
| Linux arm64 | **Unverified** | No run. |
| WSL2 | **Unverified** | No run. The Windows installer path is not a substitute for a native Linux run. |
| Containers / CI containers | **Unverified** | No container recipe is present; the CI workflow has not run. |

## Python versions

| Python | Status | Notes |
|---|---|---|
| `3.11` | **Tested (test suite)** | Full Python suite: 364 passed, 3 skipped. |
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
| Hermes Agent `1.0.0` (Windows) | **Tested (install-time)** | Host reports `v1.0.0 (2026.9.24)`; installer dry-run resolves the host home and reports the config already enabled. |
| Hermes Agent `>=0.21.4`, `<1.0.0` | **Unverified** | Manifest declares `requires_hermes: ">=0.21.4"`; no older host was run. |
| Hermes Agent `<0.21.4` | **Unsupported** | Excluded by the manifest requirement. |
| Hermes CLI / gateway | **Tested at process level only** | The host process runs; live Board API/SSE/WS E2E was not run in this pass. |
| Hermes Desktop app | **Unverified** | The SSR surface contract passes, but a real Desktop mount was not exercised. |
| Hermes Desktop versions other than the verification host | **Unverified** | No minimum Desktop version is declared in `.hermes-package.json`. |
| `antigravity-hermes-bridge` installed alongside | **Tested for namespace only** | `check_tool_namespaces.py` reports 9 `hive_*` + 7 `swarm_*`, 0 collisions. Runtime coexistence was not exercised. |

## Components

| Component | Status | Evidence |
|---|---|---|
| Python plugin test suite | **Tested** | `pytest packages/plugin/tests -q --tb=short` → `364 passed, 3 skipped` in 133.62s (exit `0`, 367 collected, no warnings). |
| Desktop SSR surface | **Tested** | `node packages/desktop/tests/surface.test.mjs` → `ALL CHECKS PASSED`. |
| Desktop SSR on Node 20 (CI target) | **Unverified** | The CI workflow pins Node `20`; this pass ran Node `26.4.0`. |
| Desktop bundle build | **Unverified** | Not run during this pass; running it rewrites `packages/desktop/plugin.js`. |
| Desktop headless Chromium suite | **Unverified** | Requires `npm install` in `packages/desktop/tests` and Playwright browsers; not run. |
| Live gateway E2E (`live_gateway_e2e.py`) | **Unverified** | Not run. |
| Installer dry-run | **Tested** | `python scripts/install.py --dry-run` → exit `0`, plan printed, no files changed. |
| Installer real install (current tree) | **Unverified** | No install was performed during the documentation pass. |
| Installer `--verify` | **Unverified (currently fails on this host)** | Exits `1` with `53` SHA-256 mismatches and missing `_watchdog/` files because the installed copy predates the v25 branch. This is expected drift, not a clean-install result. |
| Uninstaller | **Unverified** | Not run; it removes installed halves and disables config, not swarm data. |
| Namespace gate | **Tested** | 9 + 7 tools, `0` collisions. |
| Audit gate self-test | **Tested** | `python scripts/audit_score.py --selftest` → `PASS` (good=0, bad=1, empty=2). |
| Full 101-question audit | **Unverified** | Ledger records `0/101` answered and no frozen candidate SHA. |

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
| macOS/Linux install | **Unverified** | No runner. |
| CI matrix (Windows/macOS/Linux) | **Unverified** | `.github/workflows/ci.yml` exists with `ubuntu-latest`, `macos-latest`, and `windows-latest` on Python `3.11`; no run result is recorded in this tree. |

## How to reproduce the tested rows

```bash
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
