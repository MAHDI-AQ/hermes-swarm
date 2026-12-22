# Marketplace Readiness Checklist

Candidate: `hermes-swarm` `0.36.0` (in development — unified Marketplace root package on `main`).
Previous releases: `v0.30.0` (published GitHub Release), `v0.29.0` (Wave 29.6 benchmark waived),
and `v0.28.0`. Rows 1–36 were first verified at the v25 gate (`v25.0.0` at `d13d2d5`, CI run
`48961535052`); Wave 28.22, Wave 29.5, and the unified root migration refreshed packaging/layout
paths. The marketplace listing itself is not published yet (no catalog submission PR), so row 33
stays `UNVERIFIED`; the catalog entry draft `docs/v36/plugin-catalog-entry.yaml` carries version
`0.36.0`, its Rule 13 disclosure, and a placeholder pre-release SHA to pin at the final `v0.36.0`
tag cut.

Legend:

- **PASS** — a file exists or a command was run in this tree and produced the stated result.
- **UNVERIFIED** — not run, not present, or currently failing. Treat it as a release blocker until
  it is replaced with evidence.

No item is marked PASS because the code "looks right"; each PASS names the artifact or command that
supports it.

## Checklist

| # | Item | Status | Evidence |
|---:|---|---|---|
| 1 | License is present and consistent | **PASS** | `LICENSE` is MIT (`Copyright (c) 2026 Hermes Swarm Contributors`); root `plugin.yaml` declares `license: MIT`. |
| 2 | README cold-start path exists | **PASS** | `README.md` documents prerequisites, unified `hermes plugins install MAHDI-AQ/hermes-swarm --enable`, contributor `scripts/dev-link.py`, uninstall, limitations, privacy, and support links. |
| 3 | Clean-profile cold install | **PASS** | Unified root package installs cleanly via `hermes plugins install . --enable` (and contributor `python scripts/dev-link.py --link --verify --unlink` in `tests/test_v28_22_marketplace_compliance.py`), keeping `plugin-data/hermes-swarm/` intact across unlink/remove. CI runs the lifecycle + host-doctor gates. |
| 4 | Install lifecycle verification | **PASS** | Unified install/link verification (`scripts/dev-link.py --verify`) checks symlink/junction target, required files (`plugin.yaml`, `desktop/plugin.js`, `dashboard/plugin_api.py`), and version lockstep. |
| 5 | Contributor dev-link verification | **PASS** | `test_v28_22_marketplace_compliance.py::test_dev_link_lifecycle_preserves_plugin_data_and_repo` links into a temp `--hermes-home`, verifies, and unlinks cleanly while preserving `plugin-data/hermes-swarm/`. |
| 6 | Uninstall / unlink preserves user data | **PASS** | `hermes plugins remove hermes-swarm` and `scripts/dev-link.py --unlink` never delete `$HERMES_HOME/plugin-data/hermes-swarm/state/`, legacy `swarm-bus/`, or `$HERMES_HOME/swarm-spaces/`. |
| 7 | Python test suite | **PASS** | CI run `48961535052` at `d13d2d5`: Windows `1093 passed, 19 skipped`; macOS `1088 passed, 24 skipped`; Linux `1087 passed, 25 skipped`. Local Windows on the previous `66c2e70` tree: `1057 passed, 11 skipped` (`1068 collected`). |
| 8 | Test suite warnings | **PASS (third-party + one OS-02 probe notice)** | At `d13d2d5` the suite reports one third-party `StarletteDeprecationWarning` (`fastapi.testclient`/`httpx`) on Windows and Linux, plus on macOS only the darwin OS-02 probe's `UserWarning` that no TCC candidate refused the process. No project warning. |
| 9 | Desktop SSR contract | **PASS** | `node desktop-src/tests/surface.test.mjs` → `ALL CHECKS PASSED` (unified root layout). |
| 10 | Desktop bundle build | **PASS** | `node desktop-src/build.mjs` → reads canonical `version` from root `plugin.yaml`, emits `desktop/plugin.js` (`33` modules in `desktop-src/src/`), `node --check OK`. |
| 11 | Desktop headless Chromium suite | **PASS** | `node desktop-src/tests/browser_verify.mjs` → `ALL BROWSER VERIFICATION CHECKS PASSED`. A real Desktop app mount remains unverified in CI. |
| 12 | Tool namespace disjointness | **PASS** | `python scripts/check_tool_namespaces.py --ours plugin.yaml` → 9 `hive_*` + 7 `swarm_*`, `0` collisions. |
| 13 | Audit gate self-test | **PASS** | `python scripts/audit_score.py --selftest` → `PASS` (`good=0`, `bad=1`, `empty=2`, `accepted=0`, `expired=1`, `p0_exception=1`, `p0_row=1`). |
| 14 | Full 101-question audit | **PASS (complete; 1 signed P1 exception)** | `101/101` answered across 13 domains at `3857258`. The gate over the 13 `final-*.json` packages plus `docs/v25/exceptions.yaml` is `records=101 passed=99 unresolved=2 blockers=0 accepted_exceptions=1`, exit `0`: OS-02 (P1, `UNVERIFIED`) is covered by a signed exception (owner `repository owner`, expires `2027-03-12`); `ARCH-08` is the one non-blocking P2 FAIL. INS-03/INS-06/INS-08 are PASS in `final-ins.json`. Completion is PASS; OS-02 is not measured. |
| 15 | CI matrix (Windows/macOS/Linux) | **PASS** | CI run `48961535052` at `d13d2d5` (the tagged commit): all five jobs green — Windows, macOS, Linux, host-doctor, docs. |
| 16 | Security policy | **PASS** | `SECURITY.md` states supported versions, private reporting, scope, exclusions, and handling. |
| 17 | Private advisory channel reachable | **PASS (disabled, documented)** | `GET /repos/MAHDI-AQ/hermes-swarm/private-vulnerability-reporting` returns `{"enabled":false}`; `SECURITY.md` and `README.md` document the fallback public-issue channel. |
| 18 | Privacy and telemetry disclosure | **PASS** | `PRIVACY.md` documents local stores (`plugin-data/hermes-swarm/state/`, legacy `swarm-bus/`, `swarm-spaces/`), read-only `state.db` access via `sdk_compat.StateReader`, no plugin-originated network calls, retention, and deletion. |
| 19 | Support matrix | **PASS** | Document exists: `docs/SUPPORT-MATRIX.md` separates Tested, Best effort, Unverified, and Unsupported, with explicit `UNVERIFIED` OS/Python/Hermes/feature rows. |
| 20 | Contribution guide | **PASS** | `CONTRIBUTING.md` documents the `uv` setup, test/build/install commands, architecture links, and PR rules including the no-core-edit invariant. |
| 21 | Version lockstep in the repository | **PASS** | Root `plugin.yaml`, `pyproject.toml`, both `skills/*/SKILL.md` files, `desktop/plugin.js` (`PLUGIN_VERSION_FALLBACK`), `README.md`, and `docs/SUPPORT-MATRIX.md` all report `0.36.0`; `python scripts/bump_version.py --check` enforces lockstep and bans hardcoded Python semver literals. |
| 22 | Changelog | **PASS** | `CHANGELOG.md` has the released `0.29.0` entry dated 2026-12-19 covering Waves 29.0–29.5, the released `v0.29.0` artifact and **Wave 29.6 benchmark WAIVED (not passed)** with no benchmark claim; the v28 release entry follows it. |
| 23 | Secret scan (credentials) | **PASS** | `git grep` for AWS/GitHub/OpenAI/Slack/Google/private-key shapes found no live credential. The matches are obvious fake fixtures: `sk-sec...1234` in `test_v20_mission_control_ade.py:119`, and `AKIAIO...MPLE`, `ghp_AB...2345`, `xoxb-1...ghij` in the concurrent `test_v25_security_redteam.py`. |
| 24 | PII / personal-path scan | **PASS** | Docs, packaging and installed files contain no personal home path (fixtures use `C:/Users/user/...`). The only remaining `C:\Users\<name>` strings are guard-test inputs in `test_v24_guard_hardening.py` / `test_v25_api_residuals.py` that assert redaction and measurement-path classification; they do not ship. |
| 25 | Docs links resolve | **PASS** | A relative-link scan over `README.md`, `CONTRIBUTING.md`, `SECURITY.md`, `PRIVACY.md`, `docs/SUPPORT-MATRIX.md`, and this checklist reported no missing targets. |
| 26 | Screenshots are honest | **PASS** | No PNG/JPG/WebP/MP4 assets are tracked (`git ls-files` count = 0); `README.md` explicitly says no screenshots are included. |
| 27 | Issue/PR templates and code of conduct | **PASS** | `.github/ISSUE_TEMPLATE/{bug_report,feature_request,config}.yml`, `.github/PULL_REQUEST_TEMPLATE.md`, and `CODE_OF_CONDUCT.md` are present; YAML parses and links resolve. |
| 28 | Support-bundle recipe (no secrets) | **PASS** | `scripts/support_bundle.py` builds a redacted zip (versions, bus counters, doctor, log tail); `docs/SUPPORT-BUNDLE.md` documents the command, contents, and omissions. `test_v25_ops_recovery.py::test_support_bundle_redacts_secrets_and_paths` plants a key/token/email/home path and asserts none survive. |
| 29 | Dependency and supply-chain policy | **PASS** | Root `pyproject.toml` declares `dependencies = []`, `requires-python = ">=3.11"`, no `[build-system]` and no optional/dependency groups; `hermes plugins validate . --install-deps` validates the unified package root; the plugin runtime needs nothing beyond the standard library and the host Hermes runtime. No vendored packages; `desktop/plugin.js` is zero-dependency. |
| 30 | Architecture dossiers regenerated for v25 | **PASS** | `docs/architecture/01`–`06` each carry a `v0.29` refresh section (Wave 29.5, 2026-12-18) with the current module map, LOC and verified `file:line` pointers measured against the `v0.29` tree (base `0965588`); schema claims were reconciled to `store_schema.py` (`SCHEMA_VERSION = 12`, `LINEAGE_SCHEMA_VERSION = 2`, `25` tables) and `verify_doc_truth.py` now checks them as live documents. |
| 31 | No core files or bridge coupling | **PASS** | `git ls-files` has `0` files under `hermes-agent/` and `0` tracked bridge files; no static import of external bridge packages exists at the repo root. Host internals are accessed through the host API, not modified. |
| 32 | Release line & version governance | **PASS** | Canonical version is `0.36.0` in development (`plugin.yaml` single source of truth; pre-1.0 semver `0.<minor>.<patch>`). Previous released tags: `v0.30.0` (release commit `a9cfbd2`, published GitHub Release), `v0.29.0` (R1 `6cb41cf`, Wave 29.6 waived), and `v0.28.0` (R1 `405e468`). |
| 33 | Marketplace listing | **UNVERIFIED** | The catalog entry draft `docs/v36/plugin-catalog-entry.yaml` carries version `0.36.0`, the Rule 13 disclosure, and a pre-release placeholder SHA (to be pinned to the final `v0.36.0` tag commit at release cut); no catalog submission PR or marketplace listing exists yet. |
| 34 | V25.3 platform/install matrix | **PASS (CI + live lab)** | Windows real-handle lock/upgrade/uninstall passes; CI installs, verifies and runs the suite on macOS/Linux; the isolated WSL2 lab installs, verifies and runs a model-backed swarm. A non-admin clean-profile run is still unverified. |
| 35 | V25.4 security red team | **PASS** | `test_v25_security_redteam.py` covers SEC-01..08 with negative controls; fixed Tier-3 PowerShell/execute_code bypasses, metadata SSRF, and dashboard error redaction. Residual: `Origin: null` is accepted for Desktop compatibility (defense-in-depth, documented). |
| 36 | V25.5 scenario E2E | **PASS (one live software scenario)** | Isolated WSL2 `/swarm` run built and verified a self-contained Snake game: 18,229-byte `index.html`, real coder/documenter/verifier team, QA 18/19, Chromium loop/score/pause/restart/game-over checks. Knowledge task, crash/restart, 50-member scale and 24→25 upgrade remain unverified; four P1 usability defects are recorded in `docs/v25/live-lab-report.md`. |

## Summary

| Status | Count |
|---|---:|
| PASS | 35 |
| UNVERIFIED | 1 |
| **Total** | **36** |

Wave 29.5 closed row 30: `docs/architecture/01–06` carry refreshed `v0.29` module maps and verified `file:line` pointers, and `scripts/verify_doc_truth.py` checks them live together with the wave-status / CHANGELOG-tagging assertions. Row 32 was closed at the `v0.29.0` release (tag on R1, green 8/8 CI, published non-draft GitHub Release). The checklist is **35/36 PASS**; the only open row is **33** (external upstream catalog PR merge / marketplace listing — no catalog submission PR exists yet; the catalog entry `docs/v29/plugin-catalog-entry.yaml` carries `version: "0.29.0"`, the Rule 13 disclosure and the R1 SHA pin at R2).

Wave 28.22 and the unified root migration verified the marketplace-admission rows: rows 3 (clean-profile
cold install via `hermes plugins install . --enable` and contributor `scripts/dev-link.py`) and 29
(zero-dependency root `pyproject.toml`, `hermes plugins validate . --install-deps`) are PASS. The
host's own gates target the unified root:
`hermes plugins doctor . --ci` and `hermes plugins validate . --install-deps`.

Remaining UNVERIFIED row (not claimed as PASS): **33** (no catalog submission PR or marketplace listing
is published yet; the catalog entry draft `docs/v36/plugin-catalog-entry.yaml` carries `version: "0.36.0"`,
the Rule 13 disclosure, and a placeholder SHA to pin at release cut). Row 30 was closed by Wave 29.5. The
v25-gate narrative below is retained as historical context for the earlier rows:

The repository was **release-ready on the v25 tested evidence, and `v25.0.0` is tagged at `d13d2d5`**:
documentation, license, namespace separation, version lockstep, full unit/SSR/Chromium checks,
install/uninstall/rollback, the 101-question audit, the 3-OS CI matrix, host-doctor, templates, and one
live model-backed software scenario pass. The release gate was **PASS** —
`records=101 passed=99 unresolved=2 blockers=0 accepted_exceptions=1`, exit `0` — with OS-02 (P1,
`UNVERIFIED`) carried by a signed exception until `2027-03-12` and `ARCH-08` (P2) the one
non-blocking FAIL. The manual non-FDA Mac checklist in [v25/os02-tcc-exception.md](v25/os02-tcc-exception.md)
is still owed; four P1 usability defects from that live lab are recorded in
[v25/live-lab-report.md](v25/live-lab-report.md) and are not claimed as fixed here.

## Evidence commands

```bash
# Repository and versions
git rev-parse --short HEAD
python scripts/bump_version.py --check
python scripts/verify_doc_truth.py

# Tests and gates
pytest tests -q --tb=short
node desktop-src/build.mjs
node desktop-src/tests/surface.test.mjs
python scripts/check_tool_namespaces.py --ours plugin.yaml
python scripts/audit_score.py --selftest

# Host admission gates
hermes plugins doctor . --ci
hermes plugins validate . --install-deps
python scripts/dev-link.py --verify

# Hygiene
git ls-files | wc -l
git grep -nI -E "C:\\\\Users\\\\|/home/[a-z]|/Users/[A-Za-z]"
git grep -nI -E "(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|BEGIN (RSA|OPENSSH|EC) PRIVATE KEY)"
ls -R .github 2>/dev/null || echo "no .github"
```

## Exit criteria for a PASS version of this checklist

1. A clean-profile install on Windows, macOS, and Linux, each followed by a green `--verify`.
2. CI runs the Python suite, desktop build, SSR, browser, namespace, and install checks on all three
   operating systems, with artifacts retained.
3. The full 101-question audit is frozen to a candidate SHA and has zero open P0/P1 and complete
   coverage.
4. V25.3, V25.4, and V25.5 receipts exist for the listed scenarios.
5. The PII path in `test_v24_guard_hardening.py` is removed or made relative, and the tree is clean
   under the path/secret scans.
6. The architecture dossiers are regenerated or explicitly re-scoped to this branch.
