# Playbooks — verified repository memory

`playbooks.db` is the swarm's own, isolated knowledge store. It has two halves:

| table | owner | what it holds |
|---|---|---|
| `playbook_rules` | `playbooks.py` | Reflexion *guidance* learned from retries (quarantined until proven) |
| `repo_toolchain` | `_bus/playbooks.py` | factual environment discovery for one repository |

Both live in the same database under the swarm bus root
(`<HERMES_HOME>/plugin-data/swarm-bus/playbooks.db`, or `<bus_root>/playbooks.db` for a partitioned
profile). Nothing here is shared across profiles and nothing is written to the repository.

## `repo_toolchain`

One row per canonical repository path. It answers "what worked here before" so a later swarm on the
same repo skips environment discovery:

| column | meaning |
|---|---|
| `repo_key` | canonical POSIX path of the project root (primary key) |
| `repo_label` | basename, for display |
| `package_manager` | lockfile that actually exists: `uv`, `poetry`, `pnpm`, `npm`, `yarn`, `bun`, `cargo`, `go`, `pip`… |
| `test_cmd` | canonical test command for the detected layout (`pytest -q`, `npm test`, `cargo test`, `go test ./...`, `make test`) |
| `build_layout` | `src`, `packages`, `apps`, `app`, `lib`, … or `flat` |
| `evidence_json` | the non-empty facts as they were detected |
| `verified` | `1` only for a **verified** close |
| `source_scope_id` | the swarm that taught the row |
| `hits` | how many closes have confirmed/updated it |
| `promoted_ts` / `updated_ts` | first promotion / last update |

### Promotion policy

* Facts are promoted **only on a verified close** (`hive_scope(action='close')` →
  `record_scope_git_landing` → `promote_on_verified_close`) **and only while
  `playbooks_opt_in` is enabled**, matching the existing playbook store's opt-in posture. An
  unverified or forced close teaches nothing, so a broken guess can never become a silently
  trusted default.
* Reads return a row only when `verified=1` (`lookup_repo_toolchain`); unverified rows remain
  inspectable for debugging.
* A later detection only *fills in* an empty field on conflict — a missing lockfile at close time
  never erases a previously confirmed `package_manager`.
* Detection is deterministic and model-free: lockfile presence, `package.json.scripts.test`,
  `pyproject.toml`/`tests/`, `Cargo.toml`, `go.mod`, `Makefile` targets and source-root names.

### API (`_bus/playbooks.py`)

```python
detect_facts(project_root)                              # -> {repo_key, package_manager, test_cmd, build_layout}
record_repo_toolchain(db_path_or_conn, facts, *, source_scope_id, verified=True)
lookup_repo_toolchain(db_path_or_conn, repo_key)         # -> verified facts or None
promote_on_verified_close(project_root, *, db_path=None, bus_root=None, scope_id="", verified=False)
resolve_db_path(bus_root=None)                           # -> playbooks.db path
```

All functions are fail-safe: a missing table, a locked database or an unreadable file returns
`None`/`{"ok": False}` instead of raising into a close or a command.

## Reversibility facts recorded beside the playbooks

Wave 3.3 stores its audit trail in the swarm database, never in `playbooks.db`:

* `runtime_kv[<root>]` → `base_sha`, `landed_sha`, `integrate_branch`, `last_undo`
* `completion-receipt.json`, `undo-receipt.json`, `harvest-manifest.json` and
  `proof-capsule-<scope>.html` as artifacts on the scope (so `/artifact` can serve the capsule)
* `swarm.db` itself is never deleted by undo, cancel or partial harvest — it remains the forensic
  record after the work is reverted.
