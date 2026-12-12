# Report 3 — Operations, evidence and limits

This report is the operational half of the consultation package: how the plugin is installed,
verified, upgraded, rolled back and removed; where its state lives and for how long; what CI and the
101-question audit actually prove; what the one live model-backed run proved and what it broke; and
which rows of the evidence are still `UNVERIFIED`. Every claim names its instrument.

Two rules govern the document, and they are the project's own: **a row names the command, run id or
file that produced it**, and **`UNVERIFIED` is a legal answer that may not be inferred away** from an
adjacent green row (`docs/SUPPORT-MATRIX.md:16-21`).

## 1. The candidate, and the three SHAs

More than one identity is in play here, and conflating them is the commonest way an operational claim
goes wrong.

| Identity | Value | Evidence for |
|---|---|---|
| Audit candidate | `3857258` | The tree the 101 questions were answered against; **no CI run exists for it** |
| Fix candidate (code) | `a51475f` | The fixes; green run `48878797674` (superseded) |
| Docs head | `f7f8d4a` | Ledger, live-lab and citation alignment on `a51475f` |
| Current code (CI evidence) | `66c2e70` | Run `48940243523` green on all five jobs; the counts in §9 and §12 belong to this SHA |
| Canonical version | `24.0.0` (`packages/plugin/plugin.yaml:2`) | Frozen; **not published** |

Sources: `docs/v25/audit-ledger.md:21-27`, `docs/SUPPORT-MATRIX.md:3-12`. The audit-chain rows above are
history: current evidence — run `48940243523` and every suite count quoted in §9, §12 and §16 — belongs to
code `66c2e70`, not to `a51475f`. The evidence root
`docs/v25/findings/` holds 13 auditor packages plus verification artifacts — 38 tracked JSON files at
`f7f8d4a`, of which 25 are `reverify*.json`.

`MKT-04` (P1) recorded that the workflow matrix was defined but never run for `3857258`
(`docs/v25/audit-ledger.md:101,150-152`). The chain is: freeze a SHA → audit packages (frozen, never
rewritten) → fixes on a new SHA → reverify artifacts per fix and per SHA → CI for the fix SHA. A
receipt saying "CI green, audit complete" without naming both SHAs stitches two trees into one claim.

## 2. Install: what it does, how it fails

```bash
python scripts/install.py --dry-run   # print the plan, change nothing
python scripts/install.py             # plugin, desktop half, skills; enable in config
python scripts/install.py --verify    # SHA-256 parity, manifests, config, versions, namespaces, imports
```

The installer writes three targets (plugin tree, desktop half, each bundled skill), edits
`$HERMES_HOME/config.yaml` line-by-line to add `plugins.enabled` and
`plugins.entries.hermes-swarm.allow_gateway_injection`, and leaves `.install-manifest.json` inside each
target (`scripts/install.py:61`; asserted in CI at `ci.yml:129-134`). The config edit is line-based on
purpose — a YAML dump would destroy comments — with a `config.yaml.bak-hermes-swarm` backup and a
`yaml.safe_load` validation that restores the backup and exits `1` on failure
(`scripts/install.py:23-29`).

The copy is staged and swapped, not mirrored: build in a staging directory, rename the live directory
to `<name>.old-<pid>`, rename staging into place, then best-effort removal
(`scripts/install.py:961-968`, `998`, `1040`). That closes the mixed-version window in which a running
gateway could see half-old Python and half-new JS.

| Failure | Behaviour |
|---|---|
| PyYAML absent | exit `2`, typed `DEPENDENCY_MISSING` naming PyYAML and the pip command; no traceback; target never created (`scripts/_prereq.py:12-16`; `OPS-01`) |
| Home not writable | exit `1`, typed envelope with what/path/cause/fix (`scripts/install.py:14-21`; `OS-03`) |
| Target file locked (Windows) | exit `3` `PARTIAL_LOCKED`, siblings intact, manifest records `partial_locked` and `--verify` later refuses it (`scripts/install.py:12,1138,1175-1177`) |
| Config would not parse after edit | exit `1`, backup restored (`scripts/install.py:27-29`) |
| BOM before the first `plugins:` key | fixed (`OS-04`): read `utf-8-sig`, rewritten with the same BOM, one block, duplicate refused |
| Crash mid-swap | `plugin.old-*` remains, no automatic sweep (`INS-08`) |

The exit vocabulary is shared by the three recovery scripts, which matters when a wrapper interprets
it: `0` success, `1` fatal/verify, `2` dependency, `3` in use, `4` live process, `5` schema.

**`--verify` is not a health check.** It re-reads each `.install-manifest.json`, recomputes SHA-256 per
file, compares the installed tree against the *checkout it is run from* (source parity), and re-checks
desktop and skill versions, namespaces and imports (`scripts/install.py:1154-1156,1222,1246-1249`).
On a long-lived host whose installed copy predates the checkout it therefore fails with SHA-256 drift,
which is expected drift, not a broken install (`docs/SUPPORT-MATRIX.md:104`; `README.md:131`). The rule
is: install, then verify, on the same tree, before citing a result (`docs/SUPPORT-MATRIX.md:142-143`).
The lab did exactly that and counted 153 files (`docs/v25/live-lab-report.md:10`).

`--verify` does not prove the host loads the plugin. That is `hermes plugins doctor <path> --ci`, the
host's own validator: 9 tools and 18 hooks in the lab (`docs/v25/live-lab-report.md:10-11`). CI runs it
against the *installed* tree and adds a negative fixture — an unknown hook injected into a copy of the
manifest must make the same command exit non-zero (`ci.yml:281-317`). A gate that has only ever passed
is unproven; this one is falsifiable by construction.

## 3. Uninstall: order is the safety property

```bash
python scripts/uninstall.py            # preflight, remove, then disable in config.yaml
python scripts/uninstall.py --dry-run
python scripts/uninstall.py --force    # may leave a partial tree; documented as such
```

The old flow removed files and then disabled the plugin whatever happened, so one held file could leave
a half-removed tree that was already disabled — `OPS-07`. The fix is the order
(`scripts/uninstall.py:16-33`):

1. refuse while a live gateway/desktop pid owns the home (`4 / LIVE_PROCESS`) or a file in a target is
   held (`3 / IN_USE`) — zero mutations either way;
2. detach every target atomically by same-volume rename into
   `$HERMES_HOME/.hermes-swarm-quarantine/<stamp>/` — all leave or none do;
3. delete the quarantine;
4. only then disable `hermes-swarm` in `config.yaml`.

A journal at `.hermes-swarm-uninstall.json` records the phase, so a crash between detach and disable
converges on the next run and quarantine residue from a late-released handle is deleted by a second
run; re-running is idempotent (`scripts/uninstall.py:29-33`).

Two limits are stated rather than implied: `--force` trades the partial-tree guarantee for completion
and still exits `3` while a held file sits in quarantine; and uninstall deliberately does **not** delete
swarm data — removing `$HERMES_HOME/plugin-data/swarm-bus/` is a separate explicit decision
(`PRIVACY.md:68-75`). An operator who uninstalls "to clean up" and finds history on disk has not hit a
bug.

## 4. Upgrade and rollback

```bash
python scripts/rollback.py --to <ref|dir> --dry-run    # plan + DB probe, changes nothing
python scripts/rollback.py --to <ref|dir>              # snapshot, install, verify, DB probe
python scripts/rollback.py --drill --to <prev> --candidate <tree>   # install → upgrade → rollback
```

The target is a git ref (extracted with `git archive`) or a directory containing `scripts/install.py`
and `packages/plugin/` (`docs/ROLLBACK.md:6-14`). Six steps, each with a declared failure
(`docs/ROLLBACK.md:31-38`): read both versions (`1`), refuse on a live pid (`4`, nothing changed), copy
the live bus database and round-trip one scope through the **target** build (`5`, nothing changed),
snapshot plugin/desktop/skills/config under `$HERMES_HOME/.hermes-swarm-backups/<stamp>-<version>/`,
install with *that release's* installer and verify, then round-trip through the installed build.

The property that matters for a data-bearing plugin: **the probe works on a copy**, so a rollback never
rewrites or downgrades swarm history (`docs/ROLLBACK.md:40-41`). The bus is additive
(`API_VERSION = 3`), so an older build boots against a newer database by adding missing tables and
columns; if the round-trip fails the documented choices are a separate data restore or an explicit
`--allow-schema-downgrade` with a warning (`docs/ROLLBACK.md:53-68`).

`--drill` runs the whole ladder in a throwaway home — install, upgrade, rollback, verify, bus
round-trip — and prints `drill: OK` (`docs/ROLLBACK.md:70-96`), asserted by
`test_v25_ops_recovery.py::test_rollback_drill_two_versions`. It creates its own scope
(`sw_drill_anchor`) so the round-trip is real.

The boundary is documented, not hidden: releases before the v24 installer — newest tag `v21.0.0` —
predate `--hermes-home` and `--verify` and expect a pre-existing `config.yaml`; the env fallback reaches
them but cannot complete verification, so a full drill needs a same-generation tree
(`docs/ROLLBACK.md:24-27`; `docs/v25/audit-ledger.md:107`). Rolling forward is a reinstall plus
`--verify`, or a restore from the directory snapshot (`docs/ROLLBACK.md:101-119`).

Not proven: a real Windows upgrade with a file actually held (`docs/SUPPORT-MATRIX.md:123`), and a
24 → 25 upgrade with an **open scope** (`:122`).

## 5. Version lockstep

The manifest is the single source of truth (`packages/plugin/plugin.yaml:2`); four other carriers must
agree: `packages/desktop/.hermes-package.json:4`, `skills/swarm/SKILL.md:4`,
`skills/swarm-cooperation/SKILL.md:4`, and the bundle fallback `packages/desktop/plugin.js:102`
(`PLUGIN_VERSION_FALLBACK`).

Two automated gates check different things:

- **Registration smoke** (`ci.yml:113-127`) loads the *installed* tree and compares manifest, desktop
  package and both skills, then asserts 9 `hive_*` tools, required hooks, the `swarm` command, the
  config entry and `allow_gateway_injection`.
- **Docs consistency** (`ci.yml:381-399`) compares desktop package and skills against the manifest,
  requires `README.md` and `docs/SUPPORT-MATRIX.md` to mention the version, and fails if `README.md` or
  `CONTRIBUTING.md` quotes a test count at all (`:405-413`).

Both assert **agreement plus a semver shape, never the literal**: a gate hard-coding `24.0.0` would go
red on every bump. The invariant is restated in `AGENTS.md` and `README.md:269`.

Why it matters operationally: the cockpit compares its build version against the live gateway and shows
a skew banner on mismatch (`UI-07`, `docs/v25/audit-ledger.md:94`). Drift therefore does not fail
loudly at install — it produces a cockpit quietly announcing a mismatch, or a fallback string that
disagrees with the Python half it talks to.

`24.0.0` is frozen and **not published**: GitHub Releases is empty and the newest tag is `v21.0.0`, so
installation is from a checkout (`docs/SUPPORT-MATRIX.md:5-7`; `SECURITY.md:3-9`).

## 6. Configuration and the two meanings of "profile"

Config lives under `plugins.entries.hermes-swarm.config`, validated against the manifest's
`config_schema`. Defaults encode policy, not taste: `retention_days` `14` with `0` = keep forever
(`plugin.yaml:145-150`), `claims_enforce` `auto/off/warn/refuse`, `isolation_mode` worktrees vs shared
claims, and `0 = unlimited` for `default_epoch_cap` and `max_cost_usd_default`.

Three behaviours matter before an incident:

- Values are **clamped, not trusted**: `retention_days` passes
  `clamp_nonneg_int(..., allow_zero_unlimited=True)` (`packages/plugin/_hooks/config.py:252`), so junk
  cannot silently disable pruning.
- Validation is **forgiving** for enum-like values: an unknown team profile reports a reason
  (`unknown profile 'P9x' (expected one of: P3 | P5 | …)`) and resolves to the default at runtime while
  `profile_spec()` exposes `requested`, `fallback: true`, `valid: false` (`docs/PROFILES.md:49-52`).
  Forgiving is not validating; an operator reading only the absence of an error will believe a typo
  took effect.
- Config changes need a **gateway restart**; code changes need a **new chat**, because a plugin loads
  once per session (`AGENTS.md`). This is the most common "the fix didn't work" report.

| Term | Meaning | Where |
|---|---|---|
| Hermes profile | A separate `$HERMES_HOME` (own config, plugin-data, skills, cron) under `profiles/<name>/` | Host layout; used by the isolated lab |
| Team profile | A seat preset `P3`…`P128` — composition, reporting lines, escalation, verification depth | `docs/PROFILES.md:1-20`; source `packages/plugin/_bus/profiles.py` |

They are unrelated, and conflating them causes two opposite mistakes: treating a team profile as
isolation (it isolates nothing), or a Hermes profile as a capacity plan.

A team profile is explicitly **a preset, not a role cap and not a capacity claim**
(`docs/PROFILES.md:7-17`): nothing limits how many roles, members or lanes you run, a role outside the
composition is a legal custom seat, and no profile names a model, decode width or context window.
Default `P5`; resolution is board record → plugin config → module default, and `capacity.profile` is
deliberately not consulted because it names the engine's decode shape (`:34-48`). Capacity itself is
host-reported (`docs/architecture/07-capacity-and-residency.md`; `docs/v25/plan.md:224-251`), and the
plugin limits only logical active sessions. A swarm that feels slow at P7 is not misconfigured — the
profile never promised throughput.

## 7. Plugin data: layout, size, retention

One root: `$HERMES_HOME/plugin-data/swarm-bus/` (`packages/plugin/path_utils.py:56-59`; Windows default
`%LOCALAPPDATA%\hermes\plugin-data\swarm-bus`, otherwise `~/.hermes/…`, `PRIVACY.md:15-17`).

| Store | Contents | Written |
|---|---|---|
| `swarm_bus.db`, `sessions/<owner_key>/swarm.db` | Scopes, steps, work packets, roster, messages, claims, verdicts, artifact metadata, campaigns, audit chain, `hive_memory` | On swarm open/use |
| `session_lineage.db` | Session ids, compacted tips, scope ids, owning-db path | On join/route |
| `playbooks.db` | Opt-in Reflexion rules | Only with `playbooks_opt_in` (default off) |
| `audit.log` | Append-only JSONL of dashboard/human actions | On human API use |
| `blobs/<safe_root>/<sha256><ext>` | Content-addressed artifacts, 25 MiB cap per blob | On store |
| `scratch/` | Ephemeral worker scratch | During execution |
| `live_state.json` | Short-lived cross-process UI state | While running |

Source: `PRIVACY.md:19-28`. Outside the bus root the tooling adds `config.yaml.bak-hermes-swarm`,
`.hermes-swarm-backups/`, `.hermes-swarm-quarantine/`, `.hermes-swarm-uninstall.json` and each target's
`.install-manifest.json`.

`retention_days` controls cleanup of archived session data and CAS blobs; default `14`, `0` keeps
forever (`plugin.yaml:145-150`; `PRIVACY.md:55-58`). The pass is real, not a comment: `retention_pass`
lives in `packages/plugin/_bus/blobs.py:334` and reports the window it applied (`:483`), and the
watchdog calls it on sweep and on an idle path (`_watchdog/sweep.py:891`,
`_watchdog/retention.py:217-250`, `_watchdog/discovery.py:342`). That closes the historical
"`retention_pass` does not exist" defect from the v23 brief.

Four honest limits (`PRIVACY.md:59-64`): not a secure erase; not every file type (`audit.log` and
project worktrees are separate); **active scopes are never pruned**; OS backups, snapshots and antivirus
indexes may retain copies. Deletion is explicit: uninstall, then remove the bus root
(`PRIVACY.md:66-95`), then clean up worktrees and branches the swarm created. No multi-week wall-clock
observation of pruning exists.

## 8. Logging and the support bundle

Gateway output lands in `$HERMES_HOME/logs/gateway.log`, which the bundle tails
(`docs/SUPPORT-BUNDLE.md:21`); human actions are append-only JSONL in `audit.log` (`PRIVACY.md:24`).
Plugin log records now carry `scope`/`session`/`swarm` correlation on every record — `OPS-02` found 141
of 172 calls omitted any scope token (`docs/v25/audit-ledger.md:106`). Without it a multi-swarm
incident is a grep across interleaved sessions.

```bash
python scripts/support_bundle.py            # -> ./hermes-swarm-support-<utc>.zip
python scripts/support_bundle.py --verify   # adds verify.txt; writes nothing to the host
```

Members (`docs/SUPPORT-BUNDLE.md:5-23`): `meta.json` (installed vs checkout version, Python/platform,
presence, skill versions, manifest summary, dependency availability, home rendered as `$HERMES_HOME`),
`health.json` (bus **counters**, scopes by state, DB size, `PRAGMA integrity_check`), `doctor.txt`, the
log tail, optional `verify.txt`, and a `README.txt` inventory.

Excluded by design: message and step bodies, goal text, member names and prompts, environment
variables, auth/session files, the bus database, and the absolute home path
(`docs/SUPPORT-BUNDLE.md:25-29`). Redaction is one function over every text member: home path in all
three spellings, OS user name, the usual secret key names, `Bearer` values, `sk-` and GitHub token
shapes, emails (`:31-41`), with a test that plants all of them and asserts none survive.

Limits worth stating: redaction is **pattern-based**, so a bespoke header or a token pasted into
excluded content is not guaranteed to be caught; and it is diagnostics, not an export — counters and
versions, not conversations.

## 9. The CI matrix: five jobs, five proofs

`.github/workflows/ci.yml` runs on push to `main`, `master` and `v25-production-readiness`, on every PR,
and on dispatch (`:3-7`); permissions are `contents: read` (`:9-10`); concurrency cancels an in-progress
run for the same ref (`:12-14`) — so **a cancelled run is not evidence**.

| Job | Runs on | What it proves |
|---|---|---|
| `test` (matrix) | ubuntu, macos, windows × Python 3.11 | Suite collects and passes on three OSes; bundle builds; SSR holds against real React installed into `$RUNNER_TEMP`; install + `--verify` succeed in a throwaway home; the installed tree registers |
| `host-doctor` | ubuntu | The **real** CLI installs and its own `doctor --ci` accepts the tree; a manifest with an unknown hook is rejected by that command |
| `docs` | ubuntu | Version lockstep across four carriers; matrix still records a collected count; no counts in `README`/`CONTRIBUTING`; no broken relative links |

Reading a green run: the dependency set is the documented one (`:45-48`), which is what closes `MKT-06`
provably; the SSR step installs React into `$RUNNER_TEMP` (`:57-65`) so the contract does not depend on
a developer machine; the registration smoke is direct import (`:85-175`) and explicitly **not** a
substitute for the doctor, whose job fails closed if the CLI is absent (`:258-266`); artifacts —
receipt, pytest output, positive and negative doctor transcripts — are retained 30 days
(`:201-209,330-339`), so anything a receipt will cite later must be archived.

| Run | SHA | Result |
|---|---|---|
| `48940243523` | `66c2e70` | **Current** — green on all five jobs: Windows `1,055 passed, 13 skipped`; macOS `1,050 passed, 18 skipped`; Linux `1,049 passed, 19 skipped`; host-doctor; docs |
| `48878797674` | `a51475f` | Green on all five jobs (superseded): Windows `949 passed, 8 skipped`; macOS/Linux `941 passed, 16 skipped`; host-doctor; docs |
| `48718007883` | `5e931e8` | Green on three OSes (earlier wave) |
| `48803865663` | `6217c3c` | Green; evidence for `OS-05` and `MKT-04` |
| — | `3857258` | **No run** |

Sources: `docs/v25/audit-ledger.md:157-172`, `docs/SUPPORT-MATRIX.md:9-18`. Local Windows at `66c2e70`
was `1,057 passed, 11 skipped` of `1,068 collected`; the delta is platform skips (`:11-12`). The earlier
`a51475f` run recorded `949 passed, 8 skipped` on Windows and `941 passed, 16 skipped` on macOS and Linux,
of `957` collected — those counts describe that tree, not this one.

What CI cannot prove, and a receipt must not blur: no live gateway E2E (`docs/SUPPORT-MATRIX.md:101`;
process-level only at `:84`); no real Desktop mount (`:85`); no live multi-agent behaviour (`:117`);
no capacity at 50/200 (`:121`); no upgrade-with-open-scope (`:122`); no listing (`:52`). Green means
portable, installable, registrable, internally consistent. It does not mean "works".

## 10. The 101-question audit and the final package set

The audit is a failure-shaped bank, not a feature checklist:

| Artifact | Role |
|---|---|
| `docs/v25/question-bank.yaml` | 101 questions, 13 domains, severity plus a pass oracle each |
| `docs/v25/finding.schema.json` | JSON contract; a `FAIL` without a reproduction is invalid |
| `docs/v25/audit-runbook.md` | Roster, prompt, verification pass, fix waves, gate |
| `docs/v25/audit-ledger.md` | Human status view plus the signed-exception register |
| `docs/v25/findings/*.json` | 13 auditor packages (evidence) + verification artifacts (re-tests) |

Planned severities: 51 P0, 41 P1, 9 P2 (`docs/v25/audit-ledger.md:31-46`). Statuses are `UNVERIFIED`,
`PASS`, `FAIL`, `BLOCKED`, `FIXED`, where `FIXED` means "fix landed, auditor has not re-run" — not a
pass (`:9-15`). The audit owner may not be the finder of a P0/P1 (`:26`).

Two views of the same directory must both be green (`docs/v25/audit-ledger.md:48-60`):

| View | Reading at `3857258` | Purpose |
|---|---|---|
| Verifier-resolved (ledger) | 101 answered, **76 PASS**, 16 open P0/P1 (1 P0, 15 P1) | Did an independent re-test supersede a fixed FAIL? |
| Frozen gate (`audit_score.py`) | 13/13 packages schema-valid, **passed=53**, blockers=33, exit 1 | Refuse to let a verifier PASS launder an auditor FAIL |

The asymmetry is deliberate. Packages are never rewritten after a fix, so the scorer keeps counting the
original `FAIL`; closing the gate needs **re-issued auditor packages** for the fixed questions, not only
re-run probes (`:57-60`). Domain coverage at the candidate: 8/8 everywhere except UI, MKT and OPS at 7/7;
weakest rows were OS (2/8 passed, 5 open) and OPS (1/7 passed, 4 open) (`:43-45`) — exactly where this
report's operational findings came from.

The commands, and what I measured for this report:

```bash
python scripts/audit_score.py --selftest
python scripts/audit_score.py --findings docs/v25/findings --bank docs/v25/question-bank.yaml
```

Selftest: `good=0 (want 0) bad=1 (want 1) empty=2 (want 2) -> PASS` — the gate can fail, which is the
point (`docs/v25/README.md:16-18`). Full gate against a `git archive` export of the tracked packages at
`f7f8d4a`: **exit 1**, `records=113 questions=101 passed=53 unresolved=50 blockers=35`,
`RESULT: FAIL`, blocker list still naming frozen `FAIL`s (`SEC-01`, `GIT-02`, `OS-07`, `OPS-07`, …).

Two details belong in any honest reading:

1. **`records=113`, not 101.** `reverify4-ops.json` and `reverify5-ops.json` carry a `findings` array
   without the verifier markers the loader looks for (`scripts/audit_score.py:41-51`), so their 12
   records are scored as packages instead of skipped as artifacts — hence `blockers=35` against the
   ledger's 33 at `3857258`. The verdict is unchanged; the counts are not interchangeable.
2. **The command is directory-sensitive.** In a worktree that also holds the concurrent `final-*.json`
   receipts (21 untracked files when measured) the same command exits `1` with `records=275
   questions=0` and `RESULT: FAIL (invalid finding records)` — receipts are not packages, and the loader
   rejects rather than skips them. Run the gate against a frozen export.

Fix waves, each with its own re-verification artifact (`docs/v25/audit-ledger.md:64-132`): `5e931e8`
(ARCH, SEC-01/02/03, LIFE, 3-OS CI), `5e78998` (COLD-03/05/08), `6614c3a` (GIT/DATA/SCALE/API core),
`35620dd` (git env/shell escape, verifier self-PASS, Tier-3 attestation, capacity, COLD-03-R1),
`a73f05a` (UI-03/06/07, OS-01/03/04/07, GIT-02 alias bodies, OPS-01/02/05/06/07), `6217c3c` (OS-05,
MKT-04/06, OPS-04 drill). Re-verification at `68b43b7`/`6217c3c` is recorded as
`reverify4-*`/`reverify5-*`; one re-test, `reverify3-git-escalation.json`, **failed** at `3857258` and
produced `a73f05a`. A re-verification that can fail is the only kind worth citing.

The exception register is empty (`:154-160`), with the rule stated rather than implied: no P0 exception,
and a P1 exception without an expiry "is not an exception; it is a release lie" — an unmeasured risk
that survives the release minus the person who knew about it.

## 11. The live WSL2 lab

One isolated run answered "does a swarm actually build something": a dedicated WSL2 Ubuntu distro with
its own `$HERMES_HOME`, stock Hermes Agent `1.0.1`, no primary profile or storage touched
(`docs/v25/live-lab-report.md:3-5`).

Setup: install with `--hermes-home`; `--verify` → 153 files; `doctor --ci` → 9 tools, 18 hooks
(`:10-11`); one goal in a throwaway git repo — a self-contained neon Snake game in a single
`index.html` (canvas, arrows/WASD, score, increasing speed, pause `P`, restart `R`, game-over overlay,
mobile touch buttons, no libraries, no network) (`:14-19`), observed through `/swarm status`, the board
DAG, logs and the files.

What worked (`:25-36`): scope opened, work planned, coder/documenter/verifier team spawned, coordinator
alive across the run, work merged to `master` via `swarm(coder): submit step #2`. The deliverable was
genuinely self-contained — 18,229 bytes, inline CSS/JS, no external references, no network calls.
Headless Chromium advanced the loop (`window.__rafTicks` 151 → 415); keyboard turned the snake, food
raised the score and lowered `speedMs` (140 → 136 → 132), pause and restart worked, the overlay appeared
on wall collision, best score persisted. QA reported **18/19** plus desktop/mobile/game-over
screenshots (`:70-75`). This is the strongest behavioural evidence in the repository: a model-backed
orchestration built, verified and merged a real artifact end to end.

Four P1 defects (`:40-45`):

| # | Defect | Why P1 |
|---|---|---|
| 1 | A worktree-isolated coder is told the **project-root** path and repeatedly writes it; the guard blocks it until the worker writes inside its own worktree | Containment works, the instruction contradicts it — the failure is a stall, not an error |
| 2 | `hive_submit(outcome='done')` refuses until a passing verification run exists, and a single-file page has no default check | The gate is right; the missing default made the coder invent one after repeated retries |
| 3 | The project-root **escape latch** fires on any unclaimed root change — including the user's own screenshot or helper script — then blocks all lane mutations with no obvious recovery | Correct containment with no acknowledgement path becomes an outage |
| 4 | A lane-started browser process **survived `/swarm stop`** | Orphaned headless Chrome holding a profile is the "reported success while the child lives" class |

Five P2 findings (`:46-50`): a timing-sensitive mobile tap assertion produced a **false FAIL** (tapping
"up" while moving right advances one cell first, `(11,12) → (12,11)`, read as a wrong turn — hence 18/19;
the check, not the game, is wrong); a read-only verifier could not write its report under the project
root and `hive_post(grant_paths=…)` is rejected for read-only roles; browser tooling was
environment-sensitive (`Page.enable` missing from one CDP harness, Playwright absent, custom CDP
fallback); a one-file goal expanded to 3–6 tasks; and an escalation resolution failed internally.

The report's recommendations are specific (`:52-68`): map project-root paths to the worktree for direct
file tools (or put the exact worktree path in the first error); give every step a default verification
command; make the escape latch recoverable via an explicit acknowledge action; kill lane-owned process
trees on stop; make QA tap/turn assertions tick-aware; state the verifier's write location; cap planning
for single-artifact goals.

**Proven:** one software scenario, one host, model-backed, including merge and browser-level QA.
**Not proven:** knowledge work, crash/restart at four points, 50 members, a 24 → 25 upgrade with an open
scope (`docs/SUPPORT-MATRIX.md:117-123`), any non-Windows live run. The checklist is careful here: row
36 is `PASS (one live software scenario)` and the four P1s are recorded and "**not claimed as fixed**"
(`docs/MARKETPLACE-CHECKLIST.md:55,70-73`). That clause is the difference between a lab report and a
marketing page.

## 12. Marketplace checklist and support matrix

**36 rows**, summary **32 PASS / 4 UNVERIFIED** (`docs/MARKETPLACE-CHECKLIST.md:57-63`). The four open:

| # | Item | Why open |
|---|---|---|
| 3 | Clean-profile cold install | No fresh profile or clean VM; the installed copy predates the branch |
| 29 | Dependency / supply-chain policy | No vendored packages and a zero-dependency bundle, but PyYAML is required and FastAPI/Starlette/Uvicorn are host-provided — "zero runtime dependencies" does not hold as written |
| 30 | Dossiers regenerated for v25 | `docs/architecture/01`–`06` still carry v24 `file:line` pointers |
| 33 | Marketplace listing | No listing, metadata or published release |

The other 32 are concrete and falsifiable: license/manifest agreement, dry-run, temp-home install with
`--verify`, uninstall (read-only files, idempotence), suite counts with the CI run id, one third-party
warning, SSR 121 checks, bundle build numbers, Chromium 123 checks, namespace 9 + 7 with 0 collisions,
audit selftest, the 101-question audit, the five-job run, security policy, advisory channel, privacy
disclosure, the matrix, contribution guide, lockstep, changelog, secret and PII scans, link check, "no
screenshots", templates and CoC, support bundle, zero core/bridge coupling, frozen version, V25.3
matrix, V25.4 red team, and the live scenario (`:20-55`).

Two rows are honesty controls, not feature claims: **row 26** passes *because no screenshots are
tracked* and the README says so (`:45`) — the alternative is decorative mock-ups presented as product
shots; **row 17** passes with the advisory channel *disabled* and the fallback documented (`:36`) — the
alternative is a security page pointing at a form that 404s.

`docs/SUPPORT-MATRIX.md` is the canonical statement of what ran where, separating **Tested**, **Best
effort**, **Unverified**, **Unsupported** (`:16-21`) and stating that `24.0.0` is not published so the
install path is a checkout (`:5-7`).

| Tier | Combinations |
|---|---|
| Supported | Windows 11 x64, Hermes Agent `1.0.0`, PyYAML, a Python that can run the host; macOS/Linux x86_64; WSL2 with its own `$HERMES_HOME` |
| Best effort | Windows 10; macOS Intel; Linux arm64; Python 3.12–3.13; Hermes `>=0.21.4 <1.0.0` |
| Unsupported | Hermes `<0.21.4` (manifest floor, `plugin.yaml:7`); a Python without PyYAML; releases below `24.0.0` |

Per-OS: Windows 11 **Tested** (`1,057/11` local, `1,055/13` CI); macOS **Tested (CI)** `1,050/18`; Linux
x86_64 **Tested (CI)** `1,049/19`; WSL2 **Tested (live lab)**, "one scenario only"; macOS Intel, Linux arm64,
Windows 10 **Unverified** (`:50-61`). Python: `3.11` tested for the suite, `3.14.9` for the scripts,
everything else **Unverified**, with an explicit warning not to infer support from the absence of a
declared minimum (`:63-72`). Counts are a snapshot of one recorded run and live only here (`:93-95`) —
the docs job fails if `README`/`CONTRIBUTING` quote them again.

**The contradiction that was open, and how it closed.** `MKT-05` (P1) found that release status, CI
history and test counts contradicted each other and that the support matrix was 29 commits stale. At
`a51475f` the verdict was **FAIL** (`final-mkt4.json`/`final-mkt6.json`): checklist arithmetic and
labels were fixed, but the ledger still credited FAIL artifacts and the documents contradicted the
live-lab report. The repair chain `a51475f` → `2b13687` → `f7f8d4a` → `f3ce174` ended with
`final-mkt7.json` **PASS**: support matrix, checklist and ledger agree on WSL2, the live scenarios and
the locked-file upgrade, and no FAIL artifact is cited as PASS. Its structural cause remains visible
in the checklist header, which pins "current branch head; see `git log -1`" instead of a SHA
(`docs/MARKETPLACE-CHECKLIST.md:3-4`) — precisely the drift vector the matrix avoids by naming
`a51475f`. This is the most useful finding in the set: every individual gate can be green while the
*narrative* about them is wrong.

## 13. Security posture

The threat model is local: untrusted project content, untrusted teammate output, and a worker that would
rather pass than be verified. The posture rests on a few invariants — claims as write ACLs, one writer
per claim, independent verification, human-only `needs_you`, close as a gate, append-only messages,
`?mode=ro` host telemetry — restated in `AGENTS.md` and `docs/architecture/`.

| Finding | Class | Status |
|---|---|---|
| `SEC-01` | Caller-asserted viewer authorized `/say` and `/approvals/resolve` | P0, fixed `5e931e8`, **PASS** |
| `SEC-02` | Loopback-exempt curl self-approved Tier-3 | P0, fixed `5e931e8`, PASS |
| `SEC-03` | Board/artifact/review content reached agents unlabeled | P0, fixed `5e931e8`, PASS |
| `REV-TIER3` | Tier-3 self-approval via `hive_scope(approval_resolve)` | P0, fixed `35620dd`; host attestation replaces caller assertion |
| `API-03` | WS admitted `Origin: null` then bound any claimed viewer | P1, fixed `6614c3a`, PASS |
| `API-07` | Rate limiting missed mutations; rotating viewer bypassed it | P2, fixed `6614c3a`, PASS |
| `GIT-02` / `OS-07` | Worktree escape via `git -C`, shell aliases; cmd/PowerShell verbs unclassified | P0/P1, fixed `a73f05a`, PASS at `68b43b7` |

Sources: `docs/v25/audit-ledger.md:72-74,100,116-120`; coverage by `test_v25_security_redteam.py` with
negative controls (`docs/MARKETPLACE-CHECKLIST.md:54`).

Supporting facts: **no plugin-originated network egress** — no analytics, telemetry, crash reporter or
phone-home; the only outbound traffic is the host's model and tool traffic (`PRIVACY.md:42-53`). **Host
data is read-only**: `state.db` is opened `?mode=ro` and never created or migrated (`:36-40`). Secret
and PII scans are checklist rows with the fake fixtures named rather than hidden
(`docs/MARKETPLACE-CHECKLIST.md:42-43`), and the advisory channel is disabled but documented with a
minimal public-issue fallback (`SECURITY.md:15-22`).

Residuals: `Origin: null` is still accepted for Desktop compatibility — defense-in-depth only and
documented (`docs/MARKETPLACE-CHECKLIST.md:54`); the WS path binds a claimed viewer only after host
attestation, so this is a weaker origin signal, not an authorization bypass. And the whole posture is
**local trust**: anyone reaching the gateway's loopback port is inside the perimeter by design. This is
a desktop tool, not a multi-tenant service, and the documents do not pretend otherwise.

## 14. Known residuals

| Residual | Severity | State |
|---|---|---|
| `OS-02` — macOS APFS case-collision and TCC-protected paths unmeasured | P1 | `UNVERIFIED`: macOS CI is green but the APFS/TCC probe was never run; claim and glob keys are case-sensitive on every POSIX host (`docs/v25/audit-ledger.md:96`) |
| Wrapper-class containment is enumerated, not proved complete | P1-class risk | `GIT-02` PASS at `68b43b7` for exact `!eval`/subshell alias bodies; `OS-07` PASS for the enumerated cmd/PowerShell verbs (`:83,100`). An unenumerated wrapper spelling is untested, not proven safe; script dispatch is allowed but arms the latch (`:120`) |
| `MKT-05` — documents contradict each other | P1 | **PASS** `final-mkt7.json` at `f3ce174`; the earlier FAIL is retained in `audit-history/` |
| Four live-lab P1 usability defects | P1 | Open by declaration: worktree path confusion, submit-without-verification, escape-latch recovery, orphan browser (`docs/v25/live-lab-report.md:40-50`) |
| Five live-lab P2s | P2 | False-FAIL tap assertion, verifier write location, browser tooling fragility, task inflation, escalation resolution error |
| `DATA-07` audit-chain truncation | P0 → PASS_WITH_RESIDUALS | Anchor and receipt added; residual is the verification window (`:82`) |
| `SCALE-04` wall-clock leases | P1 → PASS_WITH_RESIDUALS | Monotonic projection landed; edge residual in lease/stall (`:79-80`) |
| `OS-03` fail-open hook | P1 → PASS_WITH_RESIDUALS | Typed install/read-only/ACL errors; hook fail-open remains P2 (`:97`) |
| `OS-05` process attribution | P1 → PASS_WITH_RESIDUALS | Lease registers and kills the tree; P3 attribution residual (`:99`) |
| Review residuals R1–R5 | P3 | Stuck-closing recovery has no caller; forced close names no step; README/ledger SHA prose; HEAD/OPTIONS answer 405; `children_max` has two input sources (`:116-128`) |
| `INS-08` stale `.old-*` tree | P2 → PASS | Reaped by install/verify/uninstall (`final-ins.json` at `8c2d2df`); no automatic sweep residual remains |
| Dossiers 01–06 not regenerated | checklist 30 | `file:line` pointers are v24-era |
| No published release or listing | checklist 33 | Newest tag `v21.0.0`; install from checkout |
| Supply-chain statement overreaches | checklist 29 | "Zero runtime dependencies" is not true as written |

Three need a sentence because they are easy to mis-sort. `OS-02` is not "macOS is unsupported": macOS
CI passes, but the filesystem and privacy-control behaviours that would break path claims were never
measured — no evidence is not negative evidence. The wrapper-class residual is structural: verb and
alias classification is a denylist of spellings, so the honest claim is "the enumerated forms are
blocked", never "shell escape is impossible"; the latch is the second layer, which is why
allowed-but-latched script dispatch is documented rather than treated as a hole. And the live-lab
defects are usability defects with security-adjacent symptoms: none is an authorization bypass, but two
can leave a host in a state the operator did not ask for.

## 15. The release gate: command, interpretation, order

```bash
python scripts/audit_score.py --selftest
python scripts/audit_score.py --findings \
  docs/v25/findings/final-sec.json docs/v25/findings/final-scale.json \
  docs/v25/findings/final-git5.json docs/v25/findings/final-api2.json \
  docs/v25/findings/final-ui.json docs/v25/findings/final-os7.json \
  docs/v25/findings/final-mkt7.json docs/v25/findings/final-ops.json \
  docs/v25/findings/final-arch.json docs/v25/findings/install-matrix.json \
  docs/v25/findings/final-cold.json docs/v25/findings/final-life.json \
  docs/v25/findings/final-data.json \
  --bank docs/v25/question-bank.yaml

pytest packages/plugin/tests -q --tb=short
node packages/desktop/build.mjs
node packages/desktop/tests/surface.test.mjs
node packages/desktop/tests/browser_verify.mjs
python scripts/check_tool_namespaces.py --ours packages/plugin/plugin.yaml
python scripts/install.py --dry-run
```

Sources: `docs/v25/release-gate.md`, `docs/v25/README.md:14-31`,
`docs/MARKETPLACE-CHECKLIST.md:75-98`, `docs/SUPPORT-MATRIX.md:127-143`.

| Exit | Meaning | Action |
|---|---|---|
| `0` | No P0/P1 blocker, coverage complete | Proceed to the remaining rows; a green score is necessary, not sufficient |
| `1` | Unresolved P0/P1, invalid record, or coverage gap | Read the blocker list; for a fixed question, re-issue the package rather than argue with the scorer |
| `2` | Measured nothing | Fix the invocation — an empty run is not a pass |

The current `1` is expected and correct: the explicit final set returns
`records=101 questions=101 passed=99 unresolved=2 blockers=1`; the only blocker is **OS-02**
(`UNVERIFIED`, APFS/TCC), and `ARCH-08` is the one non-blocking P2 FAIL. INS-03, INS-06 and INS-08
were re-issued PASS in `final-ins.json` at `8c2d2df`.
The earlier directory-wide invocation returned `records=113 ... blockers=35` because it scored
historical artifacts; `docs/v25/release-gate.md` is the authoritative command. The ledger's per-domain
view is the other half of the same gate (`docs/v25/audit-ledger.md:57-60`); release needs both, plus
zero open P0/P1 and complete coverage (`docs/v25/plan.md:214`;
`docs/MARKETPLACE-CHECKLIST.md:105`).

Order (`docs/v25/plan.md:211-220`): freeze the SHA and clean the tree → full audit with zero P0/P1 →
suite, build, surface, browser, live gateway, namespace, install matrix → clean-profile install and live
scenarios → bump lockstep, rebuild `plugin.js`, regenerate docs → one release commit or a short verified
series → tag only after the receipt is green → write the receipt (source, gate, build, installed, live,
pushed, `UNVERIFIED`) → publish last.

Two steps are cheap to skip and expensive to skip: **freeze the worktree** for the whole pipeline, since
step five changes four version carriers plus a generated bundle and would orphan step three's evidence;
and **archive the receipts**, because CI artifacts expire after 30 days (`ci.yml:209`).

What must not be called green: a score from a dirty tree (§10); a run at a different SHA (`3857258` has
none); a cancelled or superseded run (`ci.yml:12-14`); `--verify` on a host whose install predates the
checkout; or "all tests pass" from an earlier wave — the count moved 240 → 364 → 433 → 464 → 500 → 594
→ 957 → 1,068 collected across this branch (`docs/v25/audit-ledger.md:117,157-158,186-202`), and each
number belongs to a SHA: `1,068` is `66c2e70`.

## 16. Proven versus unverified

| Claim | Status | Instrument |
|---|---|---|
| Install, `--verify`, uninstall, rollback refuse correctly | **Proven** | `test_v25_install_matrix.py`, `test_v25_ops_recovery.py`, CI install on three OSes |
| Rollback is data-safe (probe on a copy) | **Proven** | drill receipt + `test_rollback_drill_two_versions` |
| Version lockstep across five carriers | **Proven** | registration smoke + docs job |
| Suite passes on Windows/macOS/Linux | **Proven** | run `48940243523` at `66c2e70` (Windows `1,055/13`, macOS `1,050/18`, Linux `1,049/19`) |
| Doctor accepts the tree, rejects a broken manifest | **Proven** | `host-doctor` incl. negative fixture |
| Desktop build, SSR, headless Chromium | **Proven** | 23 modules; 121 SSR checks; 123 browser checks |
| One live model-backed software scenario | **Proven (n=1)** | WSL2 lab; QA 18/19 |
| 101/101 answered, 76 PASS / 16 open at `3857258` | **Proven as recorded** | ledger + 13 packages + 16 artifacts |
| Blockers fixed and independently re-verified; gate refuses only on OS-02 | **Proven** | `reverify*`/`final-*` at named SHAs; explicit gate `records=101 ... blockers=1` |
| Live gateway E2E | **Unverified** | `docs/SUPPORT-MATRIX.md:101` |
| Real Desktop app mount | **Unverified** | `:85` |
| Knowledge-work scenario, crash/restart, 50 members | **Unverified** | `:119-121` |
| 24 → 25 upgrade with an open scope; held-file upgrade | **Unverified** | `:122-123` |
| macOS APFS/TCC; clean-profile install; listing | **Unverified / absent** | `OS-02`; checklist 3, 33 |

## 17. Open questions for the consultant

1. **What is the minimum useful live E2E?** The gap between 121 SSR and 123 browser checks and a real
   Desktop mount against a real gateway is exactly where `UI-03`/`UI-07` lived; a `TestClient` gateway
   harness plus a mounted bundle would close most of it (`docs/SUPPORT-MATRIX.md:85,101`).
2. **Should the audit gate score re-verification directly?** Today two views must agree by re-issuing
   packages, and the artifact heuristic already misclassifies two `reverify` files (§10). A first-class
   `supersedes` edge removes both the manual step and the shape-sensitivity.
3. **What is the right recovery affordance for the escape latch** — a named acknowledge action
   (auditable) or scoping the latch to claimed paths (quieter)? (`docs/v25/live-lab-report.md:52-68`)
4. **How much of `OS-02` can CI buy?** A case-collision probe is cheap on macOS runners; TCC needs a
   signed app and a human. Splitting it into a measurable half and an environment-bound half would stop
   one `UNVERIFIED` carrying two different risks.

## 18. Reading order

Read in this order: `docs/MARKETPLACE-CHECKLIST.md` → `docs/SUPPORT-MATRIX.md` →
`docs/v25/audit-ledger.md` → `docs/v25/live-lab-report.md` → `docs/ROLLBACK.md`,
`docs/SUPPORT-BUNDLE.md`, `PRIVACY.md` → `.github/workflows/ci.yml`.

A reader who finishes that can state, without reading code, which claims are proven, which are
unverified, and which fail today. That is this report's standard: not "the project is ready", but "here
is exactly what is known, what is not, and what would have to be true to close the gap".
