# Support bundle

One command collects redacted diagnostics for a stalled or failing swarm:

```bash
python scripts/support_bundle.py
# -> ./hermes-swarm-support-<utc>.zip
```

Options: `--hermes-home <dir>` (default `$HERMES_HOME`), `--out <zip>`,
`--log-lines N` (default 200), `--no-doctor`, `--verify` (runs `install.py --verify`;
slower, and it writes nothing).

## What is in it

| member | contents |
|---|---|
| `meta.json` | installed vs checkout version, Python/platform, plugin/desktop presence, installed skill versions, install-manifest summary, dependency availability, `HERMES_HOME` rendered as `$HERMES_HOME` |
| `health.json` | bus counters only: rows in `scopes`/`members`/`steps`/`messages`/`claims`/`verdicts`/`artifacts`, scopes by state, latest scope timestamp, DB size, `PRAGMA integrity_check` |
| `doctor.txt` | `hermes plugins doctor hermes-swarm --ci` when the CLI is on `PATH` |
| `logs/gateway-tail.log` | the last `--log-lines` lines of `$HERMES_HOME/logs/gateway.log` |
| `verify.txt` | only with `--verify` |
| `README.txt` | the same inventory, so the recipient knows what they received |

## What is deliberately not collected

Message and step bodies, goal text (`vision_anchor`), member names, member prompts,
environment variables, auth/session files, the bus database itself, and the absolute
`HERMES_HOME` path.

## Redaction

Every text member passes through one function before it reaches the zip:

- `$HERMES_HOME` (native, forward-slash, and backslash forms) → `$HERMES_HOME`
- the OS user name → `<user>`
- `api_key`, `apikey`, `token`, `secret`, `password`, `authorization`, `session_key`,
  `access_token`, `refresh_token`, `client_secret` (with `:` or `=`) → `<redacted>`
- `Bearer <value>` → `Bearer <redacted>`
- `sk-…` and `ghp_…`/`github_pat_…` keys → `<redacted>`
- email addresses → `<email>`

`tests/test_v25_ops_recovery.py::test_support_bundle_redacts_secrets_and_paths` plants an
API key, a bearer token, an `sk-` key, an email, and the home path in the gateway log and
asserts none of them (and no user name) survive in any member.

The bundle is diagnostics, not a data export: read it before sharing. It carries counters
and versions, not conversations.
