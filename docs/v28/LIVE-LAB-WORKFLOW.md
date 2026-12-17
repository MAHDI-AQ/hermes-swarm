# Real-model WSL live-lab workflow

A real-model live lab is a **release gate for `0.28.0`** (legacy `v28.0.0`). Unit tests, `SwarmBench`, and CI are
necessary but **not a substitute** for a real-model run: only the live lab proves that a real model,
the installed plugin, the gateway, and the swarm tools work together on an actual project task.
A green unit/SwarmBench CI run without a completed live lab is not release evidence.

**Current status: PASS.** The recorded run in [`live-lab-report.md`](live-lab-report.md) is the
persistent-gateway + attached-client **PASS** run (session `20261217T101227Z`): scope opened, seat
bound to scope with zero `no_scope` errors, builder and verifier steps completed, verifier returned
an independent `PASS`, coordinator resumed after seat progress, and the scope closed
`verified=true` with a hash-matched deliverable. The earlier FAIL run's defects were fixed by
live-fix1/live-fix2 (`3c918e7`, `57eceb6`) and re-measured by this run; the live-lab gate for
`0.28.0` is satisfied.

This runbook is written for the dedicated WSL2 distro `hermes-lab`. Commands use placeholders
(`<distro-user>`, `<path-to-repo>`, `<run-id>`, `<swarm-id>`, `<gateway-port>`) and shell variables —
never personal paths, usernames, emails, or API keys.

## Non-negotiable rules

1. **Never touch the primary Hermes install.** Do not run the lab against `~/.hermes`, an existing
   profile, or the host gateway. Every run gets a fresh throwaway `HERMES_HOME` under
   `$HOME/lab/<run-id>/` and is deleted afterwards.
2. **Use the host's configured model route.** The current lab route is DeepSeek 4.1 Flash, configured
   on the host (primary `config.yaml` + credentials) — not in this repository. If the host route
   changes, the lab follows the host and nothing in the repo changes.
3. **Never hardcode provider/model IDs, base URLs, API keys/tokens, account IDs, personal data, or
   model capability values in the plugin repo.** Model capability values (context window, pricing,
   tokens/sec, benchmark numbers, speed/memory claims, provider-specific limits) belong to the host
   configuration or the lab report — never to code, tests, fixtures, skills, docs, or commits here.
   The route name is mentioned in this runbook only to identify the current lab setup.
4. **Secrets stay in the throwaway home** (`chmod 600`), are copied in at runtime, and are deleted at
   teardown. Raw logs, raw DBs, transcripts with credentials, and raw evidence never enter the repo:
   only the sanitized report does.
5. **A live lab does not replace CI.** Both the CI/SwarmBench gates and the real-model live lab must
   be green before tagging `v28.0.0`.

## Prerequisites

- WSL2 with the `hermes-lab` distro present (`wsl -l -q` lists `hermes-lab`).
- Hermes CLI on `PATH` inside `hermes-lab` (`hermes --version` prints the host version).
- Python 3.11+ with PyYAML (needed by `scripts/install.py`) and `git` in the distro.
- The repo checkout reachable from WSL, e.g. `/mnt/c/<path-to-repo>/hermes-swarm-native` or a fresh
  clone under `$HOME/lab/src/`.
- The host's configured model route already works in the primary install; the lab reuses it as-is.

## Step 0 — create a throwaway home (placeholder variables)

Run inside the distro:

```bash
wsl -d hermes-lab
```

Then:

```bash
REPO=/mnt/c/<path-to-repo>/hermes-swarm-native   # or ~/lab/src/hermes-swarm-native
RUN_ID=$(date -u +%Y%m%dT%H%M%SZ)
LAB_ROOT="$HOME/lab/$RUN_ID"
LAB_HOME="$LAB_ROOT/hermes-home"
LAB_PROJECT="$LAB_ROOT/project"
EVIDENCE="$LAB_ROOT/evidence"

mkdir -p "$LAB_HOME" "$LAB_PROJECT" "$EVIDENCE"
export HERMES_HOME="$LAB_HOME"

# Guard: refuse to run against the primary Hermes home.
[ "$HERMES_HOME" != "$HOME/.hermes" ] && [ -d "$LAB_HOME" ] || {
  echo "REFUSING: HERMES_HOME must be a fresh throwaway directory, not $HOME/.hermes"; exit 1;
}
case "$HERMES_HOME" in
  "$HOME/.hermes"|"$HOME/.hermes/"*|"") echo "REFUSING: primary HERMES_HOME"; exit 1;;
esac
echo "LAB_HOME=$HERMES_HOME EVIDENCE=$EVIDENCE"
```

## Step 1 — install from the repo and verify doctor

```bash
cd "$REPO"

# Optional: print the plan without touching anything.
python3 scripts/install.py --hermes-home "$HERMES_HOME" --dry-run

# Install plugin, desktop half, and skills into the throwaway home and enable in its config.yaml.
python3 scripts/install.py --hermes-home "$HERMES_HOME"

# Verify SHA-256 parity, manifests, config enablement, versions, namespaces, imports.
python3 scripts/install.py --hermes-home "$HERMES_HOME" --verify

# Host-side doctor: runtime discovery, manifest parsing, import, registration.
HERMES_HOME="$HERMES_HOME" hermes plugins doctor hermes-swarm --ci | tee "$EVIDENCE/doctor.txt"
```

Every command must exit `0`. Record in the evidence directory:

```bash
git -C "$REPO" rev-parse HEAD > "$EVIDENCE/repo-commit.txt"
git -C "$REPO" status --short > "$EVIDENCE/repo-status.txt"
HERMES_HOME="$HERMES_HOME" hermes --version > "$EVIDENCE/hermes-version.txt"
python3 scripts/install.py --hermes-home "$HERMES_HOME" --verify > "$EVIDENCE/verify.txt" 2>&1
```

## Step 2 — point the throwaway home at the host's configured route

Copy **only** the route configuration and credentials the host route needs from the primary home
into the throwaway home (never symlink, never copy the whole primary home, never serialize their
contents into the repo or report):

```bash
PRIMARY_HOME="$HOME/.hermes"

cp "$PRIMARY_HOME/config.yaml" "$LAB_HOME/config.yaml"
[ -f "$PRIMARY_HOME/.env" ] && cp "$PRIMARY_HOME/.env" "$LAB_HOME/.env"
[ -f "$PRIMARY_HOME/auth.json" ] && cp "$PRIMARY_HOME/auth.json" "$LAB_HOME/auth.json"
chmod 600 "$LAB_HOME/config.yaml" "$LAB_HOME/.env" "$LAB_HOME/auth.json" 2>/dev/null || true
```

Notes:

- Do not edit `config.yaml` to hardcode a different model/provider; use whatever route the host is
  configured for. At the time of writing that is DeepSeek 4.1 Flash.
- Do not copy sessions, memories, plugins, or credentials for unrelated providers.
- Verify the isolated home can answer a minimal prompt before spending tokens on the lab task:

```bash
cd "$LAB_PROJECT"
HERMES_HOME="$LAB_HOME" hermes chat -Q -q "Reply with OK only." | tee "$EVIDENCE/route-smoke.txt"
```

- Never print `.env`, `auth.json`, or `config.yaml` into logs, transcripts, chat, or the repo; if a
  command might echo them, pipe through redaction first or omit the command output.

## Step 3 — run a real project task

Use a throwaway git project inside the lab root and a neutral lab identity:

```bash
cd "$LAB_PROJECT"
git init -q
printf '# Lab project\n' > README.md
git add README.md
git -c user.name=lab -c user.email=lab@example.invalid commit -qm "chore: init lab project"
```

Start a fresh session against the isolated home:

```bash
cd "$LAB_PROJECT"
HERMES_HOME="$LAB_HOME" hermes chat --accept-hooks
```

Inside the session, launch a real task end to end. Example for the software-lab scenario:

```text
/swarm build a complete mini web game in a single self-contained index.html:
a neon Snake game on canvas, arrow keys and WASD, score, increasing speed,
pause with P, restart with R, game-over overlay, mobile touch buttons,
no external libraries or network.
```

Observe the run while it executes (the only supported read path inside a live session):

```text
/swarm status
/swarm history --all
/swarm history --inspect <swarm-id>
```

The same data is available through the tool:

```text
hive_scope(action="status")
hive_scope(action="history", limit=20)
hive_scope(action="history", scope_id="<swarm-id>")
```

For a scripted, non-interactive run instead of an interactive TTY, capture the full event stream:

```bash
cd "$LAB_PROJECT"
HERMES_HOME="$LAB_HOME" hermes chat -q "/swarm <your real project goal>" \
  --format stream-json -Q > "$EVIDENCE/session.jsonl"
```

The run is complete only when the deliverable exists in `$LAB_PROJECT`, the swarm reported a final
state (`/swarm status` shows the scope closed/complete, or the failure is recorded), and evidence
has been captured before any cleanup.

## Step 4 — capture evidence (before teardown)

From an operator shell in `hermes-lab`, outside the Hermes session, with `HERMES_HOME="$LAB_HOME"`:

```bash
cd "$REPO"

# 1. Redacted diagnostics bundle: versions, bus counters, doctor output, gateway tail.
python3 scripts/support_bundle.py \
  --hermes-home "$HERMES_HOME" \
  --out "$EVIDENCE/support-bundle.zip" \
  --log-lines 2000

# 2. Plugin/gateway log.
cp "$HERMES_HOME/logs/gateway.log" "$EVIDENCE/gateway.log"

# 3. Bus and board state snapshot (read-only copies of the SQLite files, for lab-only analysis).
mkdir -p "$EVIDENCE/swarm-bus"
cp "$HERMES_HOME/plugin-data/swarm-bus/swarm_bus.db" "$EVIDENCE/swarm-bus/" 2>/dev/null || true
cp "$HERMES_HOME/plugin-data/swarm-bus/swarm_bus.db-wal" "$EVIDENCE/swarm-bus/" 2>/dev/null || true
cp "$HERMES_HOME/plugin-data/swarm-bus/swarm_bus.db-shm" "$EVIDENCE/swarm-bus/" 2>/dev/null || true
cp "$HERMES_HOME/state.db" "$EVIDENCE/state.db" 2>/dev/null || true

# 4. Optional: board state JSON from the gateway API, if the gateway is running on this port.
curl -fsS "http://127.0.0.1:<gateway-port>/api/plugins/hermes-swarm/state" \
  -o "$EVIDENCE/board-state.json" || true
```

Capture `hive_scope` output explicitly. Either copy the JSON returned by
`hive_scope(action="status")` / `hive_scope(action="history", ...)` from the session into
`$EVIDENCE/hive-scope-status.json` and `$EVIDENCE/hive-scope-history.json`, or use the slash commands
above and save their rendered output. Inside a live swarm, direct enumeration of the plugin's
internal `swarm-bus` storage is blocked by the plugin guard — `hive_scope`, `/swarm status`, and
`/swarm history` are the supported read paths; the raw-file copies above are taken afterwards by the
operator for offline analysis only.

Agent transcripts:

- Interactive sessions: full transcripts live in `$LAB_HOME/state.db` (`sessions` / `messages`
  tables) — copied above as `state.db`. The gateway's root-owner `GET /transcript` route (see
  `docs/BOARD-API.md`) can also export a paginated transcript while the gateway runs.
- Scripted sessions: `$EVIDENCE/session.jsonl` (from `--format stream-json`) is the verbatim event
  stream including every tool call and response.

Never commit `gateway.log`, `swarm_bus.db`, `state.db`, `session.jsonl`, or `support-bundle.zip`
contents to the repository. They may contain goals, prompts, paths, or credentials.

## Step 5 — write the sanitized live-lab report

Write the report to `docs/v28/live-lab-report.md` (or a run-suffixed file referenced from it). Before
writing, sanitize every quoted line:

- Replace absolute home paths with `$HERMES_HOME`, `/home/<distro-user>/...`, or `<lab-root>`.
- Replace usernames, hostnames, emails, session IDs, and tokens with placeholders.
- Remove API keys, bearer headers, `.env` values, and `auth.json` content entirely.
- Do not include model capability values (context window, pricing, throughput, benchmark claims) or
  provider/model IDs; describe the route only as "host-configured route (current lab route: DeepSeek
  4.1 Flash)".
- Scan the draft before saving:

```bash
grep -nEi 'sk-[A-Za-z0-9]|ghp_|github_pat_|api[_-]?key|bearer |password|/home/|/mnt/c/|@[A-Za-z0-9.-]+\.[A-Za-z]{2,}' \
  "$REPORT_DRAFT" || echo "sanitized: no obvious secrets or personal paths"
```

### Report template

```markdown
# Live lab report — <run-id>

- Date (UTC): <YYYY-MM-DDTHH:MM:SSZ>
- Distro / OS: `hermes-lab`, WSL2 (<os-release pretty name>)
- Repo commit: `<short-sha>` on `<branch>`
- Plugin version: `<version from manifest>` — installed from repo via `scripts/install.py`
- Hermes CLI: `<version from hermes --version>`
- Model route: host-configured route (current lab route: DeepSeek 4.1 Flash); no credentials,
  provider/model IDs, or capability values recorded here
- Throwaway home: `$HERMES_HOME` (`/home/<distro-user>/lab/<run-id>/hermes-home`); primary home
  untouched: yes/no

## Install and doctor

- `install.py --dry-run`: pass/fail (summary)
- `install.py`: pass/fail
- `install.py --verify`: pass/fail (files checked)
- `hermes plugins doctor hermes-swarm --ci`: pass/fail (tools/hooks registration result)

## Task

- Goal: <goal summary, no secrets>
- Project: throwaway git repo at `<lab-root>/project`
- Session mode: interactive / scripted (`--format stream-json`)
- Outcome: success / partial / failure
- Duration: <start> → <end> (UTC)

## What worked

- <behaviour verified end to end with evidence reference>

## Findings

| # | Severity | Finding | Evidence (sanitized) |
|---|---|---|---|
| 1 | P1/P2/P3 | <finding> | `<quoted log line with placeholders>` |

## Evidence inventory (lab-only unless noted)

- `evidence/doctor.txt`, `evidence/verify.txt`, `evidence/repo-commit.txt`
- `evidence/gateway.log`
- `evidence/swarm-bus/swarm_bus.db` (+ `-wal`/`-shm` if present)
- `evidence/state.db` (agent transcripts)
- `evidence/session.jsonl` (scripted transcript, if any)
- `evidence/hive-scope-status.json`, `evidence/hive-scope-history.json`
- `evidence/board-state.json` (if gateway API used)
- `evidence/support-bundle.zip` (redacted; sha256: `<sha256>`)

## What was not proven

- <explicit gaps; do not claim untested surfaces>

## Cleanup

- Lab processes stopped: yes/no
- Throwaway home, project, scratch, and copied credentials deleted: yes/no
- Primary Hermes install untouched and still running: yes/no
- Raw logs/DBs/transcripts removed from the machine or kept only outside the repo: yes/no

## Release-gate decision

- Real-model live lab for `v28.0.0`: PASS / FAIL / BLOCKED
- Gate rationale: <unit/SwarmBench/CI results are not a substitute; this lab is required>
```

## Step 6 — teardown

Stop anything started from the throwaway home, remove it (it contains the copied route credentials),
and confirm the primary home was not modified:

```bash
# Stop any lab-owned gateway/agent processes.
HERMES_HOME="$HERMES_HOME" hermes gateway stop 2>/dev/null || true
pkill -f "$LAB_ROOT" 2>/dev/null || true
pgrep -af "$LAB_ROOT" && echo "WARNING: lab processes still running" || true

# Remove the throwaway home (with copied credentials), project, evidence, and scratch.
rm -rf "$LAB_ROOT"

# Remove any lab-only git/SSH/browser credentials or shell exports.
unset HERMES_HOME
grep -RIl "$LAB_ROOT" "$HOME/lab" 2>/dev/null | head || true
rm -rf "$HOME/lab"

# Confirm the primary install directory and home still exist untouched.
test -d "$HOME/.hermes" && echo "primary HERMES_HOME intact"
```

- Delete bare WSL shell history entries or env files that captured `LAB_HOME` or route secrets.
- Do not leave the `hermes-lab` distro holding a copy of the primary credentials after teardown.
- Keep only the sanitized report (and, if retained as a release artifact, the already-redacted
  `support-bundle.zip`) outside the lab; raw evidence stays out of the repo.

## Release gate for `v28.0.0`

- **Required:** at least one completed real-model live lab on the release-candidate commit in
  `hermes-lab`, with the host-configured route, a sanitized report committed at
  `docs/v28/live-lab-report.md`, and teardown confirmed.
- **Not a substitute:** green unit tests, `SwarmBench v28`, and all CI jobs — they are necessary but
  never satisfy the live-lab gate. Conversely, a live lab does not waive CI.
- **Gate refuses if:** the run used the primary Hermes home, provider/model IDs, credentials, personal
  data, or model capability values were hardcoded in the plugin repo, raw logs/DBs/transcripts were
  committed, or teardown left credentials or processes behind.
