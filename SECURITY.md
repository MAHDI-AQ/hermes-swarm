# Security Policy

## Supported Versions

| Version | Status |
|---|---|
| `1.x` (`1.0.0`, `main` branch) | Supported — security fixes land on `main` and ship as `1.x.y` patch releases. |
| Pre-1.0 development tags (`< 1.0.0`) | Unsupported — upgrade to `1.0.0` or newer before reporting. |

The canonical source version in `plugin.yaml` is `1.0.0`.

## Reporting a Vulnerability

Please report security vulnerabilities privately via **GitHub Security Advisories**:

<https://github.com/MAHDI-AQ/hermes-swarm/security/advisories/new>

If the private advisory form is unavailable, open a minimal public issue stating only that you need a private security contact, with **no exploit details, payloads, logs, or hostnames**.

Do not include API keys, tokens, credentials, or personal data in any report. Provide minimal synthetic reproduction steps. Maintainers triage reports on a best-effort basis; there is no bug bounty program.

## Security Boundaries & In-Scope Components

In scope:
- Python plugin runtime (`__init__.py`, `swarm_*.py`) built strictly on public `hermes_sdk` APIs.
- Standalone Dashboard REST router (`dashboard/plugin_api.py`).
- Hermes Desktop source (`desktop-src/`) and built bundle (`desktop/plugin.js`).
- Bundled read-only skill (`skills/swarm/SKILL.md`) and maintenance scripts (`scripts/`).
- Workspace path confinement (`git rev-parse --show-toplevel` root/home rejection, `owned_paths`/`read_only_paths` guards, and Non-Git write-scope locks).
- Circuit-breaker and packet-budget enforcement (`max_swarm_depth`, `max_total_packets_per_run`, billing/auth halt handling).

Out of scope:
- Upstream `hermes-agent` core, Hermes Desktop host internals, and external model providers.
- Third-party plugins, skills, or MCP servers (including `advanced-delegation`, which is maintained by Nous Research).
- Vulnerabilities requiring an attacker who already holds local shell access or write access to `$HERMES_HOME` or the repository checkout.
- Model-generated code quality defects; always review and verify outputs before deploying to production.

## Security Guarantees by Design

- **Zero Core Overrides:** Passed statically by `hermes plugins validate . --require-sdk`. The plugin never patches or rebinds Hermes core modules.
- **No Direct Credential Reads:** The plugin never reads user credential files directly; model provider authentication is handled exclusively by Hermes Agent.
- **No Self-Updaters:** Neither the Python runtime nor `desktop/plugin.js` downloads or overwrites code at runtime.
- **Desktop SDK Surface Purity:** `desktop/plugin.js` imports strictly `@hermes/plugin-sdk` and `react` with zero `eval`, `new Function`, dynamic non-SDK imports, script injection, or app DOM manipulation.
- **Host Isolation Compatible:** `dashboard/plugin_api.py` serves pure local JSON REST responses with zero streaming endpoints.

## Related Documents

- [PRIVACY.md](PRIVACY.md) — local-first storage, retention, and data removal.
- [CONTRIBUTING.md](CONTRIBUTING.md) — verification gates and contributor guidelines.
