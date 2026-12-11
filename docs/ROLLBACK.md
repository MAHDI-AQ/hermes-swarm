# Rollback and upgrade runbook

`scripts/rollback.py` is the tested way back to a previous `hermes-swarm` release, and
`--drill` is the two-version rehearsal that proves the path before you need it.

```bash
python scripts/rollback.py --to <release> --dry-run          # plan + DB probe, changes nothing
python scripts/rollback.py --to <release>                    # snapshot, install, verify, DB probe
python scripts/rollback.py --drill --to <previous> --candidate .   # install -> upgrade -> rollback
```

`<release>` is either a **git ref** (`git archive` is extracted to a temp directory) or a
**directory** that contains `scripts/install.py` and `packages/plugin/` — for example an
unpacked release archive.

## Before you upgrade (do this once per release)

1. Tag the release you are leaving: `git tag -a v24.0.0 -m "hermes-swarm 24.0.0"`.
   `rollback.py` needs a named target; a bare `HEAD` is not a previous version.
2. Keep the release tree (repo checkout or archive) somewhere the host can read.
3. Record the installed version: `python scripts/install.py --verify` prints it, or read
   `version:` from `$HERMES_HOME/plugins/hermes-swarm/plugin.yaml`.

> **Tag limitation:** releases before the v24 installer (newest tag `v21.0.0`) predate
> `--hermes-home` and `--verify`, and their installer expects an existing `config.yaml`. The
> rollback script's env fallback reaches them, but it cannot complete its verification step; use a
> same-generation tree for a full drill, or a future tag that ships the current installer contract.

## What a rollback does

| step | action | failure behaviour |
|---:|---|---|
| 1 | read installed and target versions; warn when `--to` is newer (that is an upgrade) | `1 / SOURCE_INVALID` |
| 2 | refuse while a live `gateway.pid`/desktop pid owns this `HERMES_HOME` | `4 / LIVE_PROCESS`, nothing changed |
| 3 | copy the live bus database and round-trip one scope (`scope_open` + `scope_get`) through the **target** build | `5 / SCHEMA_INCOMPATIBLE`, nothing changed |
| 4 | snapshot plugin, desktop half, skills, and `config.yaml` under `$HERMES_HOME/.hermes-swarm-backups/<stamp>-<version>/` | `1 / ERROR` |
| 5 | install the target release with **that release's** `install.py`, then `--verify` | snapshot restored, `1 / ERROR` |
| 6 | round-trip one scope through the **installed** target build | warning; files still verify green |

Nothing in `$HERMES_HOME/plugin-data/` is modified: the probe works on a copy, so a
rollback never rewrites or downgrades your swarm history.

### Exit codes

| code | meaning |
|---:|---|
| `0` | rollback installed and verified |
| `1` | source invalid, or install/verify failed — the pre-rollback snapshot was restored |
| `2` | PyYAML missing (`python -m pip install pyyaml`); nothing changed |
| `4` | a live gateway/desktop pid owns this home; stop it and re-run |
| `5` | the target build cannot read the current bus database (`--allow-schema-downgrade` overrides, documented below) |

## Database compatibility

The bus is an additive SQLite schema (`API_VERSION = 3`). An older build boots against a
newer database because `bus.connect()` only adds missing tables/columns, and the probe in
step 3/6 proves it on a **copy** of the live file:

```
db: target code round-tripped scope sw_rollback_probe on a copy of the current database
```

If that round-trip fails, the target release predates a format it needs to read. Then:

- restore `$HERMES_HOME/plugin-data/swarm-bus/` from the pre-upgrade backup (the bus is
  not in the install snapshot: a data restore is a separate decision), or
- pass `--allow-schema-downgrade` to install anyway; history written by the newer build
  may be unreadable, and the run prints a warning after verify.

## The two-version drill (OPS-04)

```bash
# 1. make a "candidate" tree that differs (any copy of the repo with a bumped version)
python scripts/rollback.py --drill --to . --candidate /path/to/candidate-tree --hermes-home /tmp/drill
```

Expected receipt:

```
drill: 24.0.0 -> 24.1.0 -> 24.0.0  (home=/tmp/drill)
stage 1/4 install 24.0.0
verify: OK (..., version=24.0.0, ...)
stage 2/4 upgrade to 24.1.0
verify: OK (..., version=24.1.0, ...)
stage 3/4 roll back to 24.0.0
db: target code round-tripped scope sw_rollback_probe on a copy of the current database
backup: /tmp/drill/.hermes-swarm-backups/<stamp>-24.1.0
verify: OK (..., version=24.0.0, ...)
db: downgraded build round-tripped scope sw_rollback_probe (open)
rollback: OK (installed 24.0.0, backup ...)
stage 4/4 verify 24.0.0 and round-trip one scope on the downgraded build
drill: OK (24.0.0 -> 24.1.0 -> 24.0.0)
```

The drill creates a scope in its own throwaway home (`sw_drill_anchor`) so the round-trip
is real. The temporary home is deleted unless you pass `--keep`.

`tests/test_v25_ops_recovery.py::test_rollback_drill_two_versions` runs exactly this and
also asserts that the snapshot contains the candidate version.

## Rolling forward again

Every rollback writes a plain directory snapshot, so recovering from a bad target build
does not need a new feature:

```bash
python scripts/install.py                     # reinstall the current checkout (roll forward)
python scripts/install.py --verify
```

If the checkout is already the version you want and the installed tree is broken, copy the
snapshot back:

```bash
ls $HERMES_HOME/.hermes-swarm-backups/        # <stamp>-<version>/
```

then restore `plugin/`, `desktop/`, `skills/<name>/`, and `config.yaml` from that directory
into `$HERMES_HOME`, and run `python scripts/install.py --verify`.

## Related commands

- `python scripts/uninstall.py` — removal, with the live-process preflight. Exit `4` means
  a process owns the home; exit `3` means a file is held; both change nothing.
- `python scripts/support_bundle.py` — redacted diagnostics for a rollback that went wrong.
