# Marketplace Readiness Checklist

Candidate: `hermes-swarm` `0.29.0` — the released v29 (annotated tag `v0.29.0` on release
commit R1 on `v28-master`, the merge of `release/0.29.0` `17d2173`; published non-draft GitHub
Release), with Waves `29.0`–`29.5` landed and **Wave 29.6's benchmark WAIVED (not passed)** — no
valid paired evidence, no judge, H1–H4 not confirmed (`docs/v29/GENERALIZATION-BENCHMARK-RESULTS.md`).
Rows 1–36 were first verified at the v25 gate (`v25.0.0` at `d13d2d5`, CI run `48961535052`);
Wave 28.22 and Wave 29.5 re-verified the rows they own for Hermes Marketplace admission and
refreshed their evidence. The marketplace listing itself is not published yet (no catalog
submission PR), so row 33 stays `UNVERIFIED`; the catalog entry
`docs/v29/plugin-catalog-entry.yaml` carries version `0.29.0`, its Rule 13 disclosure and (at
R2) the R1 full 40-hex commit SHA pin.

Legend:

- **PASS** — a file exists or a command was run in this tree and produced the stated result.
- **UNVERIFIED** — not run, not present, or currently failing. Treat it as a release blocker until
  it is replaced with evidence.

No item is marked PASS because the code "looks right"; each PASS names the artifact or command that
supports it.

## Checklist

| # | Item | Status | Evidence |
|---:|---|---|---|
| 1 | License is present and consistent | **PASS** | `LICENSE` is MIT (`Copyright (c) 2026 Hermes Swarm Contributors`); `packages/plugin/plugin.yaml:5` declares `license: MIT`. |
| 2 | README cold-start path exists | **PASS** | `README.md` documents prerequisites, Windows/macOS/Linux commands, install, verify, uninstall, limitations, privacy, and support links. `python scripts/install.py --dry-run` exited `0` on this host. |
| 3 | Clean-profile cold install | **PASS** | `python scripts/install.py --hermes-home <fresh> --lifecycle --require-hermes-cli` exited `0` in a throwaway home on this host: cold install → `--verify` (285 files) → `hermes plugins enable hermes-swarm --no-allow-tool-override` → `hermes plugins config hermes-swarm` → `hermes plugins idle-tasks hermes-swarm` → update (re-install + `--verify`) → `hermes plugins remove hermes-swarm` → `--uninstall`, with `plugin-data/hermes-swarm/` intact afterwards. CI runs the same `--lifecycle` step on the 3-OS test matrix and with `--require-hermes-cli` in the host-doctor job. |
| 4 | Installer dry-run | **PASS** | `python scripts/install.py --dry-run` printed the plugin, desktop, and both skill targets; config was already enabled; exit `0`. |
| 5 | Installer `--verify` after install | **PASS** | `test_v25_install_matrix.py` installs into a temp `--hermes-home`, then `--verify` exits `0` with matching SHA-256 manifest; the live user home remains older than this branch (expected drift). |
| 6 | Uninstaller | **PASS** | `test_v25_install_matrix.py` uninstalls from a temp home (including read-only files) and re-runs idempotently; it does not delete `$HERMES_HOME/plugin-data/swarm-bus/`. |
| 7 | Python test suite | **PASS** | CI run `48961535052` at `d13d2d5`: Windows `1093 passed, 19 skipped`; macOS `1088 passed, 24 skipped`; Linux `1087 passed, 25 skipped`. Local Windows on the previous `66c2e70` tree: `1057 passed, 11 skipped` (`1068 collected`). |
| 8 | Test suite warnings | **PASS (third-party + one OS-02 probe notice)** | At `d13d2d5` the suite reports one third-party `StarletteDeprecationWarning` (`fastapi.testclient`/`httpx`) on Windows and Linux, plus on macOS only the darwin OS-02 probe's `UserWarning` that no TCC candidate refused the process. No project warning. |
| 9 | Desktop SSR contract | **PASS** | `node packages/desktop/tests/surface.test.mjs` → `ALL CHECKS PASSED` (121 checks, exit `0`). |
| 10 | Desktop bundle build | **PASS** | `node packages/desktop/build.mjs` → `v25.0.0`, 23 modules, 23,748 L, 1,017,171 characters (`1,025,775` bytes on disk), `node --check OK` (exit `0`). |
| 11 | Desktop headless Chromium suite | **PASS** | `node packages/desktop/tests/browser_verify.mjs` → `ALL BROWSER VERIFICATION CHECKS PASSED` (123 checks), including capacity/profile strip and windowed member grid. A real Desktop app mount remains unverified. |
| 12 | Tool namespace disjointness | **PASS** | `python scripts/check_tool_namespaces.py --ours packages/plugin/plugin.yaml` → 9 `hive_*` + 7 `swarm_*`, `0` collisions. |
| 13 | Audit gate self-test | **PASS** | `python scripts/audit_score.py --selftest` → `PASS` (`good=0`, `bad=1`, `empty=2`, `accepted=0`, `expired=1`, `p0_exception=1`, `p0_row=1`). |
| 14 | Full 101-question audit | **PASS (complete; 1 signed P1 exception)** | `101/101` answered across 13 domains at `3857258`. The gate over the 13 `final-*.json` packages plus `docs/v25/exceptions.yaml` is `records=101 passed=99 unresolved=2 blockers=0 accepted_exceptions=1`, exit `0`: OS-02 (P1, `UNVERIFIED`) is covered by a signed exception (owner `repository owner`, expires `2027-03-12`); `ARCH-08` is the one non-blocking P2 FAIL. INS-03/INS-06/INS-08 are PASS in `final-ins.json`. Completion is PASS; OS-02 is not measured. |
| 15 | CI matrix (Windows/macOS/Linux) | **PASS** | CI run `48961535052` at `d13d2d5` (the tagged commit): all five jobs green — Windows, macOS, Linux, host-doctor, docs. |
| 16 | Security policy | **PASS** | `SECURITY.md` states supported versions, private reporting, scope, exclusions, and handling. |
| 17 | Private advisory channel reachable | **PASS (disabled, documented)** | `GET /repos/MAHDI-AQ/hermes-swarm/private-vulnerability-reporting` returns `{"enabled":false}`; `SECURITY.md` and `README.md` document the fallback public-issue channel. |
| 18 | Privacy and telemetry disclosure | **PASS** | `PRIVACY.md` documents local stores, read-only `state.db` use, no plugin-originated network calls, retention, and deletion. Paths match `packages/plugin/path_utils.py` and `docs/architecture/02-storage-bus-dag-claims.md`. |
| 19 | Support matrix | **PASS** | Document exists: `docs/SUPPORT-MATRIX.md` separates Tested, Best effort, Unverified, and Unsupported, with explicit `UNVERIFIED` OS/Python/Hermes/feature rows. |
| 20 | Contribution guide | **PASS** | `CONTRIBUTING.md` documents the `uv` setup, test/build/install commands, architecture links, and PR rules including the no-core-edit invariant. |
| 21 | Version lockstep in the repository | **PASS** | `plugin.yaml`, `packages/plugin/pyproject.toml`, `packages/desktop/.hermes-package.json`, both `SKILL.md` files, `packages/desktop/plugin.js` and the Python manifest-version fallbacks all report `0.29.0`; `test_v28_01a_sdk_foundation.py`, `test_v28_22_marketplace_compliance.py` and `test_versions.py` enforce the lockstep. |
| 22 | Changelog | **PASS** | `CHANGELOG.md` has the released `0.29.0` entry dated 2026-12-19 covering Waves 29.0–29.5, the released `v0.29.0` artifact and **Wave 29.6 benchmark WAIVED (not passed)** with no benchmark claim; the v28 release entry follows it. |
| 23 | Secret scan (credentials) | **PASS** | `git grep` for AWS/GitHub/OpenAI/Slack/Google/private-key shapes found no live credential. The matches are obvious fake fixtures: `sk-sec...1234` in `test_v20_mission_control_ade.py:119`, and `AKIAIO...MPLE`, `ghp_AB...2345`, `xoxb-1...ghij` in the concurrent `test_v25_security_redteam.py`. |
| 24 | PII / personal-path scan | **PASS** | Docs, packaging and installed files contain no personal home path (fixtures use `C:/Users/user/...`). The only remaining `C:\Users\<name>` strings are guard-test inputs in `test_v24_guard_hardening.py` / `test_v25_api_residuals.py` that assert redaction and measurement-path classification; they do not ship. |
| 25 | Docs links resolve | **PASS** | A relative-link scan over `README.md`, `CONTRIBUTING.md`, `SECURITY.md`, `PRIVACY.md`, `docs/SUPPORT-MATRIX.md`, and this checklist reported no missing targets. |
| 26 | Screenshots are honest | **PASS** | No PNG/JPG/WebP/MP4 assets are tracked (`git ls-files` count = 0); `README.md` explicitly says no screenshots are included. |
| 27 | Issue/PR templates and code of conduct | **PASS** | `.github/ISSUE_TEMPLATE/{bug_report,feature_request,config}.yml`, `.github/PULL_REQUEST_TEMPLATE.md`, and `CODE_OF_CONDUCT.md` are present; YAML parses and links resolve. |
| 28 | Support-bundle recipe (no secrets) | **PASS** | `scripts/support_bundle.py` builds a redacted zip (versions, bus counters, doctor, log tail); `docs/SUPPORT-BUNDLE.md` documents the command, contents, and omissions. `test_v25_ops_recovery.py::test_support_bundle_redacts_secrets_and_paths` plants a key/token/email/home path and asserts none survive. |
| 29 | Dependency and supply-chain policy | **PASS** | `packages/plugin/pyproject.toml` declares `dependencies = []`, `requires-python = ">=3.11"`, no `[build-system]` and no optional/dependency groups; `hermes plugins validate packages/plugin --install-deps` prints `Validation passed.` and exits `0` on this host; the plugin runtime needs nothing beyond the standard library and the host Hermes runtime (PyYAML/FastAPI/Starlette/Uvicorn are host-provided; only the repo installer script and test suite import PyYAML). No vendored packages; desktop `plugin.js` is zero-dependency. |
| 30 | Architecture dossiers regenerated for v25 | **PASS** | `docs/architecture/01`–`06` each carry a `v0.29` refresh section (Wave 29.5, 2026-12-18) with the current module map, LOC and verified `file:line` pointers measured against the `v0.29` tree (base `0965588`); schema claims were reconciled to `store_schema.py` (`SCHEMA_VERSION = 12`, `LINEAGE_SCHEMA_VERSION = 2`, `25` tables) and `verify_doc_truth.py` now checks them as live documents. |
| 31 | No core files or bridge coupling | **PASS** | `git ls-files` has `0` files under `hermes-agent/` and `0` tracked `antigravity*` files; no static `import`/`from` of `antigravity*` exists under `packages/`. Host internals are accessed through the host API, not modified. |
| 32 | Version frozen at `0.29.0` and released | **PASS** | All version-bearing files report `0.29.0`. Annotated tag `v0.29.0` (object `8cb55d67…`) peels to release commit R1 `6cb41cf2f1356a521be162d6aea03ab3675157d8` on `v28-master` (merge of `release/0.29.0` `17d2173`), with green 8/8 CI run `50415780589` and published non-draft GitHub Release <https://github.com/MAHDI-AQ/hermes-swarm/releases/tag/v0.29.0>; R2 pins the catalog draft to R1. Previous release: `v0.28.0` at R1 `405e468`. |
| 33 | Marketplace listing | **UNVERIFIED** | The catalog entry `docs/v29/plugin-catalog-entry.yaml` carries version `0.29.0`, the Rule 13 disclosure and the R1 40-hex SHA pin `6cb41cf2f1356a521be162d6aea03ab3675157d8` (R2), but no catalog submission PR or marketplace listing exists yet. |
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

Wave 28.22 re-verified the marketplace-admission rows: rows 3 (clean-profile cold install, via
`scripts/install.py --lifecycle` locally and in the 3-OS CI matrix + host-doctor CLI run) and 29
(zero-dependency packaging, `hermes plugins validate --install-deps` exit `0`) are now PASS, and rows
21/22 were refreshed to the `0.28.0` tree (row 32 now PASS: `v0.28.0` is tagged and the release is
published). The
host's own gates pass on this tree:
`hermes plugins doctor packages/plugin --ci` → `OK: runtime discovery, manifest parsing, import, and
registration passed` (exit `0`) and `hermes plugins validate packages/plugin --install-deps` →
`Validation passed.` (exit `0`), with the manifest now declaring `provides_middleware: [tool_request]`
so the "declared middleware" check matches registrations.

Remaining UNVERIFIED row (not claimed as PASS): **33** (no catalog submission PR or marketplace listing
is published yet; the catalog entry `docs/v29/plugin-catalog-entry.yaml` carries `version: "0.29.0"`,
the Rule 13 disclosure and the R1 SHA pin at R2). Row 30 was closed by Wave 29.5. The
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
grep -n '^version' packages/plugin/plugin.yaml packages/plugin/skills/*/SKILL.md
grep -n '"version"' packages/desktop/.hermes-package.json

# Tests and gates
pytest packages/plugin/tests -q --tb=short
node packages/desktop/tests/surface.test.mjs
python scripts/check_tool_namespaces.py --ours packages/plugin/plugin.yaml
python scripts/audit_score.py --selftest

# Host admission gates (Wave 28.22)
hermes plugins doctor packages/plugin --ci
hermes plugins validate packages/plugin --install-deps
python scripts/install.py --hermes-home <fresh-dir> --lifecycle --require-hermes-cli

# Install behavior (dry-run only in this pass)
python scripts/install.py --dry-run
python scripts/install.py --verify   # run only after installing the same tree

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
