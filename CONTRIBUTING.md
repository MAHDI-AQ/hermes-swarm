# Contributing to Hermes Swarm

Hermes Swarm is a **100% plugin-only** Hermes Agent extension built exclusively on the public `hermes_sdk` Python SDK and the public `@hermes/plugin-sdk` Desktop SDK. Contributions must never import private Hermes core internals, monkey-patch `hermes-agent`, or add third-party Python runtime dependencies.

## Before You Start

- Read [Architecture Overview](docs/architecture/overview.md) for the `v1.0.1` scaling, prefix-cache, workspace, and SDK composition design.
- Read [Configuration & Tools Reference](docs/reference/configuration-and-tools.md) for the canonical tools, slash commands, settings, and REST API contract.
- Read [AGENTS.md](AGENTS.md) for standing repository invariants and validation gates.
- Participation is governed by [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## Development Setup

Requirements:
- Python `>= 3.11` (`< 4.0`)
- Node.js `>= 20` (used only to bundle `desktop-src/` and run `desktop-src/surface.test.mjs`; the shipped `desktop/plugin.js` has zero npm runtime dependencies)
- Hermes Agent `>= 1.1.0` (for `hermes plugins validate --require-sdk` and `hermes plugins doctor`)

```bash
git clone https://github.com/MAHDI-AQ/hermes-swarm.git
cd hermes-swarm

# Option A: run pytest directly inside your installed Hermes Agent virtual environment
# (hermes_sdk is already installed there; add test-only packages if needed):
# pip install pytest pyyaml fastapi httpx

# Option B: create a standalone contributor venv with test-only deps + hermes_sdk from hermes-agent:
python -m venv .venv
# Activate .venv, then install test-only dependencies (runtime has zero Python deps):
pip install pytest pyyaml fastapi httpx
git clone --depth 1 --branch v1.1.1 https://github.com/NousResearch/hermes-agent.git /tmp/hermes-agent
pip install --no-deps -e /tmp/hermes-agent
```

## Contributor Install Workflow

The repository root IS the unified Hermes Marketplace package (`plugin.yaml`, `__init__.py`, `pyproject.toml`, `dashboard/`, `desktop/plugin.js`, `skills/`).

- End users install with `hermes plugins install MAHDI-AQ/hermes-swarm --enable`.
- Contributors install and update a local checkout normally via the Hermes CLI (never symlink or NTFS-junction the repo into `$HERMES_HOME/plugins/`):

```bash
hermes plugins install "file://$PWD" --enable
hermes plugins doctor hermes-swarm --ci
```

For clean-room CI tests, pass a temporary `HERMES_HOME=/tmp/hermes-swarm-dev`.

## Verification Commands

Run all gates locally before opening a pull request:

| Purpose | Command |
|---|---|
| Python unit & behavioral suite | `pytest tests -q --tb=short` |
| Version lockstep & AST literal gate | `python scripts/bump_version.py --check` |
| Documentation truth & leak gate | `python scripts/verify_doc_truth.py` |
| Build Desktop bundle (`< 500 KB`) | `node desktop-src/build.mjs` |
| Desktop bundle freshness check | `git diff --exit-code -- desktop/plugin.js` |
| Desktop SDK-purity & SSR surface test | `node desktop-src/surface.test.mjs` |
| Official Marketplace SDK admission gate | `hermes plugins validate . --require-sdk --install-deps` |
| Official host plugin health check | `hermes plugins doctor . --ci` |

## Local-First CI Before Pushing or Opening a PR

To catch cross-OS and clean-checkout failures before spending public GitHub Actions runs, run the local-first CI runner on a clean `git archive HEAD` export. See [docs/engineering/github-git-and-local-ci-ops.md](docs/engineering/github-git-and-local-ci-ops.md) for the full design and troubleshooting guide.

| Task | Command |
|---|---|
| Fast clean-export check (Windows + Linux 3.11) | `python scripts/local_ci.py --matrix fast` |
| Full clean-export matrix (Windows + Linux 3.11/3.12/3.13) | `python scripts/local_ci.py --matrix full` |
| Diagnostic Windows-only check (`push_eligible: false`) | `python scripts/local_ci.py --no-docker` |
| Tree, EOL, exec-bit, AST & cross-OS test hygiene | `python scripts/check_tree_hygiene.py` |
| GitHub Actions workflow security & gate parity check | `python scripts/check_workflows.py` |
| Pre-push receipt, tag-ancestry & noreply identity gate | `python scripts/pre_push_gate.py --ref HEAD --remote origin` |

Passing `--matrix full` on a clean tree writes a SHA-bound receipt under `<git-common-dir>/local-ci-receipts/<SHA>.json` with `push_eligible: true`, verified by `pre_push_gate.py`. Use `--no-docker` only for quick local debugging — it always marks `push_eligible: false`.

### Remote SSH Docker Offload (Optional)

If your workstation is RAM-contentioned, configure a remote Linux Docker host outside the repository via the `HERMES_CI_SSH_HOST` environment variable or `$HOME/.config/local-ci/config.json`:

```json
{
  "ssh_host": "<ssh-host>",
  "remote_cache_dir": "~/.cache/local-ci",
  "remote_docker_cpus": 6,
  "remote_docker_memory": "4g",
  "forbid_local_docker": true
}
```

Private SSH host aliases, usernames, and hostnames are never written into git or receipt JSON files.

## Repository Layout

| Path | Ownership |
|---|---|
| `__init__.py`, `swarm_*.py` | Public `hermes_sdk.Plugin` entrypoint, scaling, prefix cache, `advanced-delegation` interop, dual workspace engine, resilience, SQLite store, tools, hooks, and slash commands |
| `plugin.yaml`, `pyproject.toml` | Canonical manifest (`version` single source of truth) and zero-dependency package metadata |
| `dashboard/` | Standalone pure-REST FastAPI router (`/api/plugins/hermes-swarm/`) compatible with `plugins.isolation: host` |
| `desktop-src/`, `desktop/plugin.js` | Modular ES Desktop source (`@hermes/plugin-sdk` + `react` only), zero-dependency bundler, SSR contract test, and committed `< 500 KB` bundle |
| `skills/swarm/SKILL.md` | Bundled read-only orchestration skill |
| `docs/` | Diataxis documentation and official Marketplace catalog template |
| `scripts/` | Version management (`bump_version.py`), doc/catalog verification (`verify_doc_truth.py`), local-first CI (`local_ci.py`), tree/workflow/GitHub hygiene (`check_tree_hygiene.py`, `check_workflows.py`, `github_ops_audit.py`), and pre-push gate (`pre_push_gate.py`) |
| `tests/` | Hermetic behavioral test suites covering SDK compliance, scaling, caching, delegation interop, workspace isolation, resilience, and public purity |

## Coding & Review Standards

- **SDK Purity:** Import strictly from the 14 public `hermes_sdk` modules in Python (never `agent.*`, `tools.*`, `hermes_cli.*`, `gateway.*`, `persistence.*`, or unexported `hermes_sdk.*` internals) and strictly from `@hermes/plugin-sdk` and `react` in Desktop JS.
- **No Shadowing Core Package Names:** Never add top-level `tools.py` or `utils.py` modules at repo root (they collide with Hermes core package names during `--require-sdk` AST inspection). Use `swarm_*.py` module names and relative imports (`from . import ...`).
- **Single-Source Versioning:** Never hand-edit version strings across files; run `python scripts/bump_version.py --patch|--minor|--major|--set X.Y.Z`.
- **Security Reports:** Never post vulnerabilities in public issues or pull requests; follow [SECURITY.md](SECURITY.md).
