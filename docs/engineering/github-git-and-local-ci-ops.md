# GitHub, Git, and Local CI Operations Standard

Reusable engineering playbook for keeping public repositories green on every push, isolating CI builds from RAM-contentioned workstations, and enforcing deterministic git and GitHub governance.

Related playbooks: [AGENTS.md](../../AGENTS.md) | [host-contract-and-verification.md](./host-contract-and-verification.md) | [swarm-operations-and-kaizen.md](./swarm-operations-and-kaizen.md)

## 1. Zero-Public-Red-CI Constitution

**"10,000 local failures > 1 public red CI run."**

Public CI runners exist to *confirm* a verified commit across OSes, never to debug typos, EOL mismatches, missing imports, or broken doc links.

Core laws:
1. **Verify the exact committed tree, never a dirty checkout:** Export `git archive HEAD` into a fresh sandbox so untracked local files, stale caches, and `.git`-only shortcuts cannot mask failures.
2. **Match CI parity locally before pushing:** Run Windows native checks plus containerized Linux checks across the supported Python matrix before any push to `main`.
3. **Fail closed on missing verification:** A commit with skipped required lanes, a dirty working tree, or a missing/stale receipt is never push-eligible.
4. **Tag-After-Green-CI:** Never push a release tag (`vX.Y.Z`) until its peeled target commit is already an ancestor of `origin/main` and all public CI matrix jobs are green.
5. **Privacy firewall across public vs private config:** Keep SSH aliases, usernames, IPs, private project names, and local OS paths strictly outside git (`$HOME/.config/local-ci/config.json`). Public tracked files use only generic identifiers (`HERMES_CI_SSH_HOST`, `<ssh-host>`, `$HOME`).

## 2. Architecture of `scripts/local_ci.py`

`scripts/local_ci.py` is the pure-stdlib Python 3.11 orchestrator that reproduces CI on clean exports without requiring third-party packages.

### Clean-Export Execution (`git archive HEAD`)
- Because `git archive HEAD` intentionally omits `.git`, no step inside the sandbox may rely on git history or `git diff`.
- Bundle parity (`desktop/plugin.js`) is verified by comparing the **SHA-256 digest before vs after** running `node desktop-src/build.mjs`.
- `scripts/check_tree_hygiene.py --root <dir>` and `scripts/check_workflows.py --root <dir>` run inside the `.git`-free sandbox; `check_tree_hygiene.py` also runs against the live repo root so git-index checks (blob EOLs, executable bits) execute.

### Dual-Backend Offload (Protecting AI Inference Workstations)
Many developer workstations run RAM-contentioned local AI inference services. Running local Docker builds or multi-version Linux CI matrices on that host competes directly for memory and disk I/O. Offload Linux Docker CI to a remote Linux host over SSH by default.

Private workstation config (strictly outside git at `$HOME/.config/local-ci/config.json`):

```json
{
  "ssh_host": "<ssh-host>",
  "remote_cache_dir": "~/.cache/local-ci",
  "remote_docker_cpus": 6,
  "remote_docker_memory": "4g",
  "forbid_local_docker": true
}
```

Resolution order for Docker backend:
1. Explicit `--ssh-host <alias>` (validated against `^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`; leading `-` rejected to prevent SSH option injection).
2. Explicit `--docker-local` (refused when `forbid_local_docker: true` unless overridden by `--force-local-docker`).
3. Environment variable `HERMES_CI_SSH_HOST`.
4. `ssh_host` field in `$HOME/.config/local-ci/config.json`.
5. Local Docker only if `forbid_local_docker` is not `true`; otherwise fail closed (exit `2`) with setup instructions.

### Coexistence Safety & Remote Docker Hygiene
- Use cached, namespaced images: `local-ci-hermes-py:3.11`, `local-ci-hermes-py:3.12`, `local-ci-hermes-py:3.13`.
- Always cap container resources and name containers explicitly: `--rm --cpus <cpus> --memory <mem> --name local-ci-run-<id>`.
- Pass deterministic runtime env vars: `HERMES_DESKTOP_NODE_MODULES=/opt/desktop-deps/node_modules`, `PYTHONUTF8=1`, `PYTHONIOENCODING=utf-8`, `PYTHONDONTWRITEBYTECODE=1`.
- Stage clean tars under `<remote_cache_dir>/runs/<run_id>/` using `ssh -o BatchMode=yes` and `shlex.quote` escaping, and remove ONLY that run directory inside a `finally` block (even on failure).
- **Never** run `docker system prune`, `docker container prune`, `docker volume prune`, or `docker image prune` on shared remote hosts.

### SHA-Bound Verification Receipts
Successful and attempted runs write a JSON receipt outside the working tree at `<git-common-dir>/local-ci-receipts/<head_sha>.json` (resolved via `git rev-parse --git-common-dir`, so linked worktrees share receipts cleanly).

Schema (version `1`):

```json
{
  "version": 1,
  "head_sha": "<40-hex>",
  "tree_sha": "<40-hex>",
  "tree_clean": true,
  "push_eligible": true,
  "created_utc": "<ISO-8601-Z>",
  "matrix_mode": "full",
  "docker_backend": "ssh",
  "windows_passed": true,
  "docker_linux_passed": true,
  "linux_python_versions": ["3.11", "3.12", "3.13"],
  "gates": {
    "windows_311": "pass",
    "linux_311": "pass",
    "linux_312": "pass",
    "linux_313": "pass"
  },
  "unemulated_ci_targets": ["macos-latest", "remote-host-doctor"]
}
```

Receipt privacy and integrity rules:
- **Never** record the private SSH host alias, hostname, IP, or remote username inside receipt JSON or tracked files.
- Flags `--no-docker`, `--allow-dirty`, `--linux-only`, and `--windows-only` **always** force `push_eligible: false`.
- Keep `unemulated_ci_targets` explicit so macOS and full remote host-doctor runs are never misreported as emulated by Linux Docker.

### Recommended Operator Sequence
1. Run `python scripts/local_ci.py --matrix full`.
2. Run `python scripts/pre_push_gate.py --ref HEAD --remote origin`.
3. Push `origin/main` and watch every GitHub Actions matrix job to green.
4. Only after `origin/main` CI is green, create and push the SemVer tag and GitHub Release.

## 3. `scripts/pre_push_gate.py` & Hook Chaining

`scripts/pre_push_gate.py` enforces verification receipts, Tag-After-Green-CI, and noreply commit identity before bytes leave the workstation.

Modes:
- **Standalone:** `python scripts/pre_push_gate.py --ref HEAD --remote origin`
- **Git `pre-push` hook stdin:** reads `<local_ref> <local_sha> <remote_ref> <remote_sha>` lines from stdin (handles branch/tag deletions where `local_sha` is all zeroes cleanly).

Fail-closed checks (exit `1` on any failure):
1. Receipt exists at `<git-common-dir>/local-ci-receipts/<local_sha>.json` with `version == 1`.
2. `head_sha == local_sha` and `tree_sha == git rev-parse <local_sha>^{tree}`.
3. `tree_clean is True` and `push_eligible is True`.
4. `windows_passed is True`, `docker_linux_passed is True`, `"3.11" in linux_python_versions`.
5. `gates["windows_311"] == "pass"` and `gates["linux_311"] == "pass"`.
6. Receipt age is within `--max-age-hours` (default `24`).
7. **Tag-After-Green-CI:** Refuses pushing `refs/tags/v*` unless `<local_sha>^{commit}` is already an ancestor of `origin/main`.
8. **Noreply identity:** Rejects commits in the pushed range whose author or committer email does not match `*@users.noreply.github.com`.

### Non-Destructive Hook Chaining
Never overwrite or bypass an existing global privacy-guard `pre-push` hook (and never pass `--no-verify`). To chain `scripts/pre_push_gate.py` alongside an existing hook, invoke it conditionally only inside repos that ship it, preserving stdin across both hooks:

```sh
#!/bin/sh
# Save stdin so both external privacy-guard and repo pre_push_gate inspect all refs.
payload="$(cat)"
if [ -f "scripts/pre_push_gate.py" ]; then
  printf '%s\n' "$payload" | python scripts/pre_push_gate.py || exit $?
fi
# Continue to existing privacy-guard hook checks using "$payload".
```

## 4. Git Operations Standard

### Line Endings (`.gitattributes`)
- Default text handling: `* text=auto eol=lf` plus explicit LF rules for source, config, docs, scripts, and web assets (`*.py`, `*.js`, `*.mjs`, `*.json`, `*.yml`, `*.yaml`, `*.md`, `*.sh`, `*.toml`, `*.txt`, `*.css`, `*.svg`).
- Explicit `binary` rules for images, archives, wheels, and PDFs (`*.png`, `*.jpg`, `*.jpeg`, `*.webp`, `*.ico`, `*.zip`, `*.whl`, `*.pdf`, `*.tar`, `*.gz`).
- Always audit existing index blobs (`git ls-files --eol`) before introducing or tightening `.gitattributes` to prevent surprise diffs on generated bundles.

### Tree & Blob Hygiene (`scripts/check_tree_hygiene.py --root DIR`)
Pure-stdlib Python 3.11 checker that works both in normal clones and `.git`-free `git archive` exports:
- **Always checked on disk:** case-insensitive path collisions (fatal on Windows/macOS), CRLF/mixed EOLs in text files, forbidden build/runtime artifacts (`.hermes-package.json`, root `package.json`, `.plugin-under-test.mjs`, tracked `.venv*`/`.swarm`/`.worktrees`), Python 3.11 AST syntax check across runtime and `scripts/*.py`, and global `os.name`/`sys.platform` mutation hazards in `tests/*.py`.
- **Additional checks when `.git` is present:** index blob EOL audit (`git ls-files --eol`) and stray `100755` executable bits on non-shebang text files (`git ls-files -s`).

### Atomic Commits, Identity & Worktree Hygiene
- Keep commits small, single-purpose, and atomic.
- Commit with UTC timestamps (`TZ=UTC`) and GitHub noreply identity (`<id>+<username>@users.noreply.github.com`).
- Never use `--no-verify`.
- Keep `.worktrees/` ignored globally, prune retired worktrees promptly, and never delete a worktree tied to active work.
- Maintain `1` permanent branch (`main`) and `<= 5` active branches total.

### Tag-After-Green-CI
1. Merge verified commits to `main` and wait for every CI job to pass.
2. Bump versions strictly via `scripts/bump_version.py` (single canonical source in `plugin.yaml`).
3. Create annotated SemVer tag `vX.Y.Z` only on a green `origin/main` commit.
4. Push the tag and publish a matching GitHub Release (`gh release create vX.Y.Z --generate-notes`).

## 5. GitHub Operations Standard

### CI Workflow (`.github/workflows/ci.yml`)
- Top-level `permissions: contents: read` (least privilege; never `write-all`).
- Explicit `concurrency` with `cancel-in-progress: true` per ref/event.
- Explicit `timeout-minutes` on every job.
- Pin GitHub Actions to verified Node-24-compatible majors (eliminate Node 20 deprecation warnings by inspecting live `action.yml` `runs.using` before upgrading).
- Keep local and remote gates aligned: `bump_version.py --check`, `verify_doc_truth.py`, `check_tree_hygiene.py`, `check_workflows.py`, Python 3.11 AST check, bundle build + parity check, `surface.test.mjs`, `pytest`, and official SDK validate/doctor jobs.

### Workflow Policy Gate (`scripts/check_workflows.py --root DIR`)
Pure-stdlib Python 3.11 validator enforcing:
- Least-privilege `permissions` (rejects missing or `write-all`).
- `timeout-minutes` on every job and `concurrency` on push/PR CI workflows.
- Zero deprecated workflow commands (`::set-output`, `::save-state`).
- Zero untrusted context interpolation (`github.event.issue.title`, `github.event.issue.body`, `github.event.pull_request.title`, `github.event.pull_request.body`, `github.event.comment.body`, `github.head_ref`) inside `run:` blocks.
- Current Node-24-compatible action majors (flags legacy `actions/checkout@v4`, `actions/setup-python@v5`, `actions/setup-node@v4` or older).
- Required local-vs-CI gate commands present in `ci.yml`.

### Read-Only Governance Audit (`scripts/github_ops_audit.py`)
Strictly read-only auditor (uses only GET `gh api` requests or `--offline-fixture PATH`; never executes remote mutations):
- Checks `delete_branch_on_merge` enabled.
- Reports `has_wiki` enabled as an informational advisory when unused.
- Verifies default branch protection via classic protection or an active branch ruleset covering `~DEFAULT_BRANCH` with `required_status_checks`, `non_fast_forward`, and `deletion`.
- Enforces active branch count (`<= 5`).
- Enforces SemVer `v*` tag-to-published-GitHub-Release parity (draft releases do not count).
- Flags when the latest completed default-branch CI run failed.
- Prints exact opt-in `gh` remediation commands for human review; supports `--json` and `--strict` (exit `1` on warning/error findings, `0` in advisory mode, `2` on invalid input).

### PR Discipline, Releases & Branch Rulesets
- Keep PRs focused (one area per PR; split diffs exceeding `15` files or `600` lines unless approved).
- Fill PR templates verbatim (write `n/a — <reason>` rather than bare `n/a`); separate compile/unit proof from live runtime proof and mark unverified work Draft.
- Enable `delete_branch_on_merge` and protect `main` with an active ruleset requiring green CI status checks and blocking force-pushes and deletion.
- Publish a GitHub Release with generated release notes for every SemVer tag `vX.Y.Z`.

## 6. Cross-OS Troubleshooting Matrix

| Symptom | Root Cause | Durable Fix |
|---|---|---|
| Tests pass on Windows but fail on Linux/macOS with path separator or permission errors | Global `os.name` or `sys.platform` mutation leaked across tests, or Windows-only path logic ran on POSIX | Keep platform checks injectable/monkeypatched per test with teardown; verify POSIX paths in Python 3.11 Docker and flag global mutations in `scripts/check_tree_hygiene.py`. |
| Path equality/containment assertions fail unexpectedly on macOS | `/var` is a symlink to `/private/var` (and `/tmp` to `/private/tmp`), so raw paths differ from `.resolve()` output | Always normalize both sides with `Path.resolve()` after symlink checks; verify macOS explicitly since Linux Docker does not emulate `macos-latest`. |
| `desktop/plugin.js` parity check fails immediately after checkout on Windows | CRLF autocrlf conversion dirtied the tracked bundle or altered its SHA-256 relative to the LF build output | Enforce LF in `.gitattributes`, run `scripts/check_tree_hygiene.py` on the live index, and compare SHA-256 bytes in `.git`-free `git archive` exports. |
| Windows worktree cleanup or SQLite unlink raises `PermissionError` / `WinError 32` | Open file handles or read-only `.git` pack attributes block immediate deletion | Close SQLite connections before teardown, clear read-only flags, and retry unlink with bounded backoff (see [security-and-concurrency-invariants.md](./security-and-concurrency-invariants.md)). |
| Remote Docker CI fails with missing `hermes_sdk`, stale Python deps, or missing image tag | Base image `local-ci-hermes-py:3.X` is absent or lags pinned `hermes-agent` / `react` dependencies | Rebuild only the namespaced `local-ci-hermes-py:3.X` image under `~/.cache/local-ci/images/` on `<ssh-host>` with `--cpus`/`--memory` caps; never run global `docker system prune`. |
| `scripts/local_ci.py` exits `2` refusing local Docker | `forbid_local_docker: true` is set in `$HOME/.config/local-ci/config.json` and no SSH host resolved | Set `HERMES_CI_SSH_HOST`, configure `ssh_host` in `$HOME/.config/local-ci/config.json`, or pass `--ssh-host <alias>` (use `--force-local-docker` only intentionally). |
| `scripts/pre_push_gate.py` blocks a tag push | Tag target commit is not an ancestor of `origin/main` (violates Tag-After-Green-CI) | Push `main` first, wait for all CI matrix jobs to turn green, fetch `origin/main`, then push the tag. |
| `scripts/check_workflows.py` fails on action versions | Workflow still references Node-20-deprecated majors | Query latest release tags via read-only `gh api`, confirm `runs.using: node24` in `action.yml`, then update `.github/workflows/ci.yml`. |
