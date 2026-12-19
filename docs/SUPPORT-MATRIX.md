# Support Matrix

**Current tree: `0.30.0` released** — annotated tag `v0.30.0` (tag object
`88b90acedf09028d7fa4aa578cbdfc98e2e37182`) peeled to release commit R1
`a9cfbd28560eec240a40f3ab4dce369d8732c421`, R1 push CI run `50490364638` 8/8 green, published
non-draft GitHub Release (<https://github.com/MAHDI-AQ/hermes-swarm/releases/tag/v0.30.0>); R2
pins the catalog draft to R1. The speed-wave generalization matrix (`6604fb4`) reached hidden
parity and blind rubric B≥A on all four archetypes but missed wall/tool/token targets on all
four — see [docs/v30/GENERALIZATION-BENCHMARK-RESULTS.md](v30/GENERALIZATION-BENCHMARK-RESULTS.md).
Local clean-tree suite on the staging tree: 2282 passed / 36 failed / 21 skipped / 2 errors vs
baseline `dbef1cd` 2240 / 42 / 21 / 2. The `0.29.0` support record below is the previous
release baseline.

This matrix records what was actually executed against this tree, not what is intended to work. The
prior tree is the released `0.29.0` — annotated tag `v0.29.0` (tag object
`8cb55d67ddf2c8658a0857dfc2d1c1994d9af701`) peeled to release commit R1
`6cb41cf2f1356a521be162d6aea03ab3675157d8` on `v28-master` (merge of `release/0.29.0` `17d2173`
into `v28-master`), R1 push CI run `50415780589` 8/8 green, with a published non-draft GitHub
Release (<https://github.com/MAHDI-AQ/hermes-swarm/releases/tag/v0.29.0>); R2 pins the catalog
draft to R1. The
previous tagged release is [`v0.28.0`](https://github.com/MAHDI-AQ/hermes-swarm/tree/v0.28.0) at
release commit R1 `405e468cd3509f5258143f0c9029425f37a91de8` (GitHub Release published); no
marketplace listing exists yet. Waves `29.0`–`29.5` are landed with their own pushed green CI
runs, all five benchmark instruments are frozen and validated (protocol Appendix A), and
**Wave 29.6's generalization benchmark is WAIVED (not passed)** — attempts produced no valid
paired Arm A / Arm B evidence, no judge was engaged and H1–H4 are not confirmed. The marketplace
checklist is **35/36 PASS** (row 33 open). Install from a released tag (for example
`git checkout v0.29.0`) or from a checkout. Version carriers in this tree read `0.29.0`;
`SCHEMA_VERSION` stays `12`, `LINEAGE_SCHEMA_VERSION` stays `2`, and Board API stays `"v": 3`.

Evidence for the released `0.29.0`: pushed CI runs `50202550332` (Wave 29.0 at
`bb3eacb`), `50217501502` (Wave 29.1 at `c02192f`), `50241494262` (Wave 29.2 at `6369f9c`),
`50269433147` (Wave 29.3 at `68b8cb3`), `50275786784` (Wave 29.4 at `49f9c48`) and
`50286930485` (Wave 29.5 at `3bd1258`), each 8/8 jobs green; the wave tests and commands in
`docs/v29/IMPLEMENTATION-LOG.md`; the instrument validation records in
`docs/v29/GENERALIZATION-BENCHMARK-PROTOCOL.md` Appendix A; and the benchmark attempt record
(`INCONCLUSIVE / NOT PASSED`, no valid pair) in `docs/v29/GENERALIZATION-BENCHMARK-RESULTS.md`.
The R1 push CI run (`50415780589`, 8/8 green), annotated tag object, release URL and R2 receipt are recorded in
`docs/v29/COMPLETION-REPORT.md` §11.

Evidence for the latest tagged `0.28.0` release: SwarmBench v28 `46/46` PASS (tagged receipt
`docs/v28/receipts/swarmbench-v0.28.0-405e468.json`), the recorded wave tests and desktop checks in
`docs/v28/IMPLEMENTATION-LOG.md`, the live-lab PASS report on `ee0167b` (one of four planned labs),
and pushed CI runs `49234907483` (Wave 28.0), `49422655154` (Wave 28.4), `49936261340` (Waves
28.18/28.19), `49960243374` (Waves 28.20/28.21) and **`50055656162`** at R1 `405e468` (8/8 jobs
green; `2256` tests collected; Ubuntu 3.11/3.13/3.14 `2223 passed, 33 skipped`, macOS `2224 passed,
32 skipped`, Windows `2231 passed, 25 skipped`). Only the wave groups listed have their own pushed
runs; the other waves were locally verified and are measured transitively at R1. The plan's
twelve-item sign-off checklist stays unticked, the marketplace checklist is 34/36 PASS at that
tag, and one of four planned live labs ran.

Evidence for the tagged `27.0.0` release is CI run **49189565557** at `5aad76d` (green on Windows,
macOS, Linux, desktop browser, host-doctor and docs; every matrix job also builds the desktop bundle,
runs the SSR surface checks and installs into a throwaway `HERMES_HOME` with `--verify`). That run
collected `1697` tests and recorded `1676 passed, 21 skipped` on Windows, `1669 passed, 28 skipped` on
macOS and `1668 passed, 29 skipped` on Linux, plus `138` SSR surface checks and `135` headless-Chromium
checks; SwarmBench is `15/15` green on the same tree. The pre-tag run **49172018320** at `07026e2`
(`1674 collected`, Windows `1653 passed, 21 skipped`) stays as the Wave 5A tree's own evidence.

Evidence for the `26.0.0` release is CI run **49063519352** on `v25.1-invisible-plumbing`, the
last run before the `v26.0.0` tag, which recorded `1330 passed, 21 skipped` on Windows, `1325 passed,
26 skipped` on macOS and `1324 passed, 27 skipped` on Linux.

Evidence for the `v25.0.0` tag is CI run **48961535052** at `d13d2d5` (green on the same five jobs).
That run recorded `1093 passed, 19 skipped` on Windows, `1088 passed, 24 skipped` on macOS and
`1087 passed, 25 skipped` on Linux. The local/CI difference is expected platform skips.

**Tag vs older evidence:** the `26.0.0` numbers come from the last CI run before the `v26.0.0` tag and
the `25.0.0` numbers belong to the annotated `v25.0.0` tag at `d13d2d5`. The earlier run `48940243523`
at `66c2e70` was green on the
same five jobs (Windows `1055 passed, 13 skipped`; macOS `1050 passed, 18 skipped`; Linux `1049
passed, 19 skipped`) and its local Windows pass was `1057 passed, 11 skipped` (`1068 collected`); runs
`48878797674` at `a51475f` and `48882721600` at `25d931e` also predate it. Cite each number with its SHA.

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
| Hermes Swarm | `0.30.0` released — annotated tag `v0.30.0` (tag object `88b90acedf09028d7fa4aa578cbdfc98e2e37182`) on release commit R1 `a9cfbd28560eec240a40f3ab4dce369d8732c421`, CI run `50490364638` 8/8 green, GitHub Release published non-draft; Stage 3 matrix complete honest (hidden parity/+1, blind rubric B≥A, speed/tool/token targets missed 1.53x–6.32x wall), catalog draft pinned to R1 at R2. Previous release: `0.29.0` tag object `8cb55d67ddf2c8658a0857dfc2d1c1994d9af701` on R1 `6cb41cf2f1356a521be162d6aea03ab3675157d8` (Wave 29.6 benchmark WAIVED), GitHub Release published non-draft; `0.28.0` at `405e468`; `0.27.1`/`v0.27.0` on `master`; `v0.26.0`/`v0.25.0` at `d13d2d5` |

## Support tiers

| Tier | Combinations |
|---|---|
| **Supported** | Windows 11 x64 with Hermes Agent `1.0.0`, `PyYAML`, and a Python environment that can run the host; macOS and Linux x86_64 with the same Python/dependency set; WSL2 with its own `$HERMES_HOME`. The suite ran on Python `3.11` in CI on all three OSes; installer and helper scripts ran on `3.14.9`; the WSL2 live lab ran install, `--verify`, `doctor` and one model-backed swarm. macOS is supported with one known limitation: TCC-protected paths (`~/Documents`, `~/Library/...`, the TCC store) are **best effort**, because a hosted runner pre-grants Full Disk Access ([v25/os02-tcc-exception.md](v25/os02-tcc-exception.md)). |
| **Best effort** | Windows 10; macOS Intel; Linux arm64; Python `3.12`–`3.13`; Hermes Agent versions `>=0.21.4` but below `1.0.0`. These are plausible but unverified here. |
| **Unsupported** | Hermes Agent `<0.21.4` (the manifest requires `>=0.21.4`); a Python environment without `PyYAML`; releases below `25.0.0`. |

No minimum Python version is declared in `plugin.yaml`. Python `3.11` (test suite) and `3.14.9`
(installer/helper scripts) are the only versions verified; do not infer support for other
interpreters from the absence of a declaration.

## Operating systems

| OS | Status | Evidence / notes |
|---|---|---|
| Windows 11 x64 (`10.0.26200.8653`) | **Tested** | CI `windows-latest` at `d13d2d5` (run 48961535052): `1093 passed, 19 skipped`; desktop build, SSR and install + `--verify` passed in the same job. The local Windows pass (`1057 passed, 11 skipped`, `1068 collected`, desktop build/SSR/Chromium, install + `--verify`) was on the older `66c2e70` tree. |
| Windows 10 | **Unverified** | Same installer code path is intended to work; no run in this tree. |
| macOS (Apple silicon) | **Tested (CI); TCC best effort** | CI `macos-latest` at `d13d2d5` (run 48961535052): `1088 passed, 24 skipped`; desktop build/SSR and install passed. TCC-protected paths are a known limitation: the image pre-grants Full Disk Access, so the darwin-only TCC oracle skips with a per-candidate classification; OS-02 is a signed P1 exception until a non-FDA Mac run ([v25/os02-tcc-exception.md](v25/os02-tcc-exception.md)). |
| macOS (Intel) | **Best effort / Unverified** | No run. |
| Linux x86_64 (glibc) | **Tested (CI)** | CI `ubuntu-latest` at `d13d2d5` (run 48961535052): `1087 passed, 25 skipped`; desktop build/SSR and install passed. |
| Linux arm64 | **Unverified** | No run. |
| WSL2 | **Tested (live lab)** | Isolated `hermes-lab` distro with its own `$HERMES_HOME`: install, `--verify` (153 files), `doctor` (9 tools/18 hooks), a model-backed `/swarm` run that produced an 18,229-byte Snake game, and headless Chromium QA at 18/19. One scenario only; see [v25/live-lab-report.md](v25/live-lab-report.md) for the four P1 usability defects it found. |
| Containers / CI containers | **Verified** | GitHub-hosted `ubuntu-latest`, `macos-latest`, and `windows-latest` runners all completed the suite at `d13d2d5`. |

## Python versions

| Python | Status | Notes |
|---|---|---|
| `3.11` | **Tested (test suite)** | CI at `d13d2d5` (run 48961535052): Windows `1093 passed, 19 skipped`; macOS `1088 passed, 24 skipped`; Linux `1087 passed, 25 skipped`. The last local Windows pass was `1057 passed, 11 skipped` (`1068 collected`) at `66c2e70`. |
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
| Hermes Agent `1.0.0` (Windows) | **Tested (install-time)** | Host reports `v1.0.0 (2026.9.24)`; `hermes plugins doctor <path> --ci` exits `0` against the repository and against an installed copy in a throwaway `HERMES_HOME`, registering 9 tools and 20 hooks. |
| Hermes Agent `>=0.21.4`, `<1.0.0` | **Unverified** | Manifest declares `requires_hermes: ">=0.21.4"`; no older host was run. |
| Hermes Agent `<0.21.4` | **Unsupported** | Excluded by the manifest requirement. |
| Hermes CLI / gateway | **Tested at process level only** | The host process runs; live Board API/SSE/WS E2E was not run in this pass. |
| Hermes Desktop app | **Unverified** | The SSR surface contract passes, but a real Desktop mount was not exercised. |
| Hermes Desktop versions other than the verification host | **Unverified** | No minimum Desktop version is declared in `.hermes-package.json`. |
| `antigravity-hermes-bridge` installed alongside | **Tested for namespace only** | `check_tool_namespaces.py` reports 9 `hive_*` + 7 `swarm_*`, 0 collisions. Runtime coexistence was not exercised. |

## Components

Suite counts are a snapshot of one recorded run, cited next to the CI run id. This file is the primary place that quotes them; `docs/MARKETPLACE-CHECKLIST.md` restates the same evidence, and the CI `docs` job fails if `README.md` or `CONTRIBUTING.md` starts quoting a count again.

| Component | Status | Evidence |
|---|---|---|
| Python plugin test suite | **Tested (CI)** | Tagged tree CI run `50055656162` at `405e468` (`v0.28.0`): Windows `2231 passed, 25 skipped` (`2256 collected`), macOS `2224 passed, 32 skipped`, Ubuntu 3.11/3.13/3.14 `2223 passed, 33 skipped`. The `0.29.0` waves are measured by their own pushed runs (`50202550332`, `50217501502`, `50241494262`, `50269433147`, `50275786784`, `50286930485`) and the R1 release commit by its own green 8/8 run (recorded in `docs/v29/COMPLETION-REPORT.md` §11). Previous: tagged `v27.0.0` CI run 49189565557 at `5aad76d`: Windows `1676 passed, 21 skipped` (`1697 collected`), macOS `1669 passed, 28 skipped`, Linux `1668 passed, 29 skipped`. |
| Python plugin test suite on macOS / Linux | **Tested (CI)** | Tagged tree CI run `50055656162` at `405e468` (`v0.28.0`): `2224 passed, 32 skipped` on macOS, `2223 passed, 33 skipped` on each of Ubuntu 3.11/3.13/3.14. Previous: tagged `v27.0.0` run 49189565557 at `5aad76d`: `1669 passed, 28 skipped` on macOS, `1668 passed, 29 skipped` on Linux. |
| Desktop SSR surface | **Tested** | `node packages/desktop/tests/surface.test.mjs` → `ALL CHECKS PASSED` (`139` checks on this `0.29.0` release tree) locally (Node 26.4.0); CI at the v0.28.0 release commit measured `138` checks (Node 20). |
| Desktop SSR on Node 20 (CI target) | **Tested (CI)** | Passed on all three OSes at R1 (run `50055656162`); earlier at `d13d2d5` (run 48961535052). |
| Desktop bundle build | **Tested** | `node packages/desktop/build.mjs` → `v0.29.0`, `32` modules, `node --check OK`, `PLUGIN_VERSION_FALLBACK = '0.29.0'` (rebuilt for the `0.29.0` lockstep; the `0.28.0` lockstep also built 32 modules). |
| Desktop headless Chromium suite | **Tested** | `node packages/desktop/tests/browser_verify.mjs` → `ALL BROWSER VERIFICATION CHECKS PASSED` (`135` checks at R1, CI run `50055656162`), including the capacity/profile strip and windowed member grid. Now a CI gate (`desktop-browser` job, ubuntu-latest) as well as a local run. A real Hermes Desktop app mount remains unverified. |
| Live gateway E2E (`live_gateway_e2e.py`) | **Unverified** | Not run. |
| Installer dry-run | **Tested** | `python scripts/install.py --dry-run` → exit `0`, plan printed, no files changed. |
| Installer real install (throwaway home) | **Tested (CI)** | CI installs into a temporary `HERMES_HOME` on all three OSes at `d13d2d5`. |
| Installer `--verify` | **Tested (CI, throwaway home)** | Exits `0` immediately after that install. On a long-lived host it can still fail with SHA-256 drift when the installed copy predates the checkout; that is expected drift, not a clean-install result. |
| Uninstaller | **Tested** | Refuses while a gateway/desktop pid owns the home (`4 / LIVE_PROCESS`) or a file is held (`3 / IN_USE`) and changes nothing in either case; on success it detaches the halves into a quarantine, deletes them, and only then disables config. Proven by `test_v25_ops_recovery.py` and `test_v25_install_matrix.py`. |
| Rollback + two-version drill | **Tested** | `scripts/rollback.py --drill --to <24.0.0> --candidate <24.1.0 copy>` runs install → upgrade → rollback → verify → bus round-trip and exits `0` (`test_rollback_drill_two_versions`). A live pid gives `4`, an unreadable database gives `5` with the install untouched. |
| Support bundle | **Tested** | `scripts/support_bundle.py` writes a zip of versions, counters, doctor output, and a redacted log tail; a planted API key, bearer token, `sk-` key, email, and home path do not appear in any member (`test_support_bundle_redacts_secrets_and_paths`). |
| Namespace gate | **Tested (and a CI gate)** | 9 + 7 tools, `0` collisions; `scripts/check_tool_namespaces.py` now runs in the CI matrix job on all three OSes. |
| Audit gate self-test | **Tested** | `python scripts/audit_score.py --selftest` → `PASS` (`good=0, bad=1, empty=2, accepted=0, expired=1, p0_exception=1, p0_row=1`): the gate proves it can pass, fail, refuse an empty audit, accept a live P1, refuse an expired one and refuse a P0. |
| Full 101-question audit | **Complete; gate passes with 1 signed P1 exception** | 101/101 answered across 13 domains against `3857258`. The release gate (`scripts/audit_score.py` over the 13 `final-*.json` packages plus `docs/v25/exceptions.yaml`) reports `records=101 passed=99 unresolved=2 blockers=0 accepted_exceptions=1`, exit `0`. The one open P1 is **OS-02** (`UNVERIFIED`, macOS TCC-protected paths), covered by a signed exception (owner `repository owner`, expires `2027-03-12`); `ARCH-08` is the one non-blocking P2 FAIL. INS-03/INS-06/INS-08 are PASS in `final-ins.json`. The exception is not a PASS: read `docs/v25/audit-ledger.md`, `docs/v25/release-gate.md` and `docs/v25/os02-tcc-exception.md`. |

## Feature scenarios

| Scenario | Status | Notes |
|---|---|---|
| Single-step chat stays dormant | **Unit-tested / live unverified** | Covered by the Python suite; no live session measurement in this pass. |
| `/swarm <goal>` opens a scope | **Verified (live lab)** | Isolated WSL2 run opened a scope and planned/spawned a team; see `docs/v25/live-lab-report.md`. |
| Software task with parallel workers, QA, and merge | **Verified (one live scenario)** | One self-contained Snake game: coder + documenter + verifier, coder worktree, merge commit, QA 18/19. Not a general software-task proof. |
| Knowledge-work task (research → notes → review) | **Unverified** | Listed as V25.5; not executed. |
| Crash/restart recovery at four points | **Unverified** | Not executed. |
| 50 members in one root / 200 total | **Unverified** | Not executed. |
| Upgrade 24 → 25 with an open scope | **Unverified** | Not executed. |
| Windows locked-file upgrade | **Verified** | `test_v25_install_matrix.py` holds a real open handle and asserts exit 3 (`PARTIAL_LOCKED`) with siblings preserved; part of the suite at `d13d2d5`. |
| macOS/Linux install | **Verified (CI)** | Installer, desktop build/SSR and suite all passed on both hosted runners at `d13d2d5`. |
| CI matrix (Windows/macOS/Linux) | **Verified** | All eight jobs green on the tagged `0.28.0` tree (run **50055656162** at `405e468`), each landed v29 wave run (`50202550332`, `50217501502`, `50241494262`, `50269433147`, `50275786784`, `50286930485`), and the R1 `v0.29.0` release commit run (`50415780589`, 8/8 green). Earlier all six green on the tagged `27.0.0` tree (run **49189565557** at `5aad76d`) and all five green on run **48961535052** at `d13d2d5`. |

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
