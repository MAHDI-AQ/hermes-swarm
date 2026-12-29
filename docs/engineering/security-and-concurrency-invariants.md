# Security, Isolation & High-Concurrency State-Machine Invariants

Read this playbook BEFORE modifying `swarm_workspace.py`, `swarm_verify.py`, `swarm_oracles.py`, `swarm_coupling.py`, `swarm_retro.py`, `swarm_prefix.py`, `swarm_store.py`, `swarm_tools.py`, `swarm_resilience.py`, `swarm_outbox.py`, or `dashboard/plugin_api.py` I/O and SQLite paths.

Related playbooks: [AGENTS.md](../../AGENTS.md) | [host-contract-and-verification.md](./host-contract-and-verification.md) | [swarm-operations-and-kaizen.md](./swarm-operations-and-kaizen.md)

## 1. Adversarial Path Canonicalization & Symlink-Before-I/O

Substring matching is NEVER containment. Every external, worker-supplied, manifest-derived, or HTTP-supplied path must pass canonical validation before any filesystem operation.

### Windows & Cross-OS Canonicalization Checklist
- **Reject extended/device prefixes immediately:** Reject `\\?\`, `\\.\`, and `\\?\UNC\` (and forward-slash equivalents) BEFORE calling `is_absolute()` or stripping prefixes (`\\?\` stripping turns `\\?\UNC\host\share` into a relative `UNC\...` escape).
- **Reject NTFS Alternate Data Streams (`:`):** Reject `:` on EVERY path segment (not just `parts[0]`), allowing drive letters only in validated root positions where expected.
- **Normalize/reject trailing dots and spaces on Windows:** On `os.name == "nt"`, reject or strip trailing `.` and spaces on EVERY path segment before matching `read_only_paths` or `owned_paths` (`src/locked.py.` and `src/locked.py ` alias `src/locked.py` on NTFS).
- **Exact glob semantics:** Compile single `*` strictly as `[^/]*`; ONLY `**` may cross `/`. Verify `src/*` does NOT authorize `src/sub/a.py`.
- **Forbidden roots:** Reject `/` and `$HOME` as workspace roots.

### Mandatory Symlink-Before-I/O Containment Rule
Before ANY `open`, `read`, `write`, `copy`, `unlink`, `rmtree`, or directory walk on external or manifest-derived paths:
1. Normalize relative paths and reject absolute paths and `..` traversal components.
2. Assert `not p.is_symlink()` on the target AND every parent segment inside the workspace root.
3. Assert `p.resolve().is_relative_to(resolved_root)` transitively.
4. Apply uniformly across ALL surfaces:
   - `restore_non_git_backup` (never delete/overwrite outside root via tampered manifest)
   - `integrate_non_git_copy`
   - REST `/artifact` reader (`dashboard/plugin_api.py`)
   - `.swarm/LANDMINES.md` reader (`swarm_retro.py`)
   - Office/artifact/visual readers (`swarm_oracles.py`)
   - Import-coupling directory walker (`swarm_coupling.py`)

### Zero Unconditional `.swarm/` Bypass & Fail-Closed Hooks
- **Rule order:** Evaluate `read_only_paths` BEFORE any allow rule.
- **No `.swarm/` bypass for workers:** Pass `allow_swarm_artifacts=False` in worker write hooks. Workers spill reports strictly through `swarm_submit`, NEVER via raw writes to `.swarm/artifacts/<run_id>/` (e.g., `HANDOVER.md`, `proof_capsule.json`) or sibling `.swarm/workspaces/`.
- **Fail-closed write hook (`swarm_hooks.py`):**
  - If a tool in `_FILE_WRITE_TOOLS` yields empty extracted `targets=[]`, return `ToolBlock` (never skip the scope loop).
  - If `policy.check_write(...)` raises any exception, return `ToolBlock` (never return `None`/allow).
- **Hardened patch/diff parser:** Strip `a/` / `b/` prefixes at most ONCE; parse `diff --git` headers and `copy from`/`copy to`; unescape C-quoted paths (`+++ "b/secrets\056env"`); split trailing timestamps cleanly.
- **Hardened terminal guard:** Match `git(?:\.exe)?` with quoted/interleaved flags (`git -c "a b" push`); block shared-`.git` mutations (`config`, `update-ref`, `remote`, `branch -f`); block single `../` escapes from worktrees; wrap `workdir.resolve()` in `try/except -> ToolBlock`.

### Segment-Exact Protected Test-Tamper Guard (`swarm_verify.py`)
- Never use loose substring checks (`"test" in seg` or `"spec" in seg`, which false-match `attest`, `contest`, `latest`, `inspect`, `perspective`).
- Require `_rule_explicitly_authorizes_tests` to match exact test/spec path segments or filenames AND verify that the authorizing rule actually matches `rel_path`.
- Protect test harness configs and directories under `strict`/`adversarial`: `conftest.py`, `pytest.ini`, `jest.config.*`, `vitest.config.*`, `spec/`, `tests_*`, plus runner manifests under `adversarial`.

## 2. Parser, Resource DoS & Env-Flag Guards

- **Bounded stream reads:** Never call unbounded `read_bytes()`, `read_text()`, or `zf.read()` on untrusted or workspace files. Stream-read with a hard byte cap (`stream.read(MAX_BYTES + 1)`) and reject/truncate deterministically before parsing.
- **ZIP bomb protection (`swarm_oracles.py`):** Never trust `ZipInfo.file_size` headers. Enforce hard caps on entry count (`<= 5000`), decompression ratio (`<= 100x`), and actual streamed uncompressed bytes.
- **XML entity protection:** Reject any payload containing `<!DOCTYPE` or `<!ENTITY` (case-insensitive) BEFORE calling `xml.etree.ElementTree.fromstring`.
- **Linear-time regexes:** Bound character classes (`[^'"\r\n;]{1,256}`, bounded PEM blocks) to prevent catastrophic backtracking. Anchor scans over large single-line inputs with `str.find`/`str.rfind` to avoid quadratic regex / GIL stalls.
- **REST payload caps (`dashboard/plugin_api.py`):** Cap `item_ids <= 200`, `note <= 500` chars, and bounded `outbox_pending` payload sizes; return HTTP 400/422 on overflow.
- **Env boolean flag trap:** Never test boolean environment variables with `os.getenv(k) is not None` (setting `"0"` or `"false"` turns the flag ON). Parse explicit truthy sets or unset/pop variables cleanly.
- **Required DoS oracles:** Spoofed-header ZIP bomb, 300-byte XML billion-laughs payload, 70 KB repeated `"import "` ReDoS timing guard (`< 100ms`), oversized `/artifact` & `LANDMINES.md` stream cap, and `len(item_ids) == 250` HTTP 400/422 check.

## 3. Redact-Before-Clamp & Complete Sink Inventory

### The Redact-Before-Clamp Law (`swarm_prefix.py`, `swarm_resilience.py`)
- Redact untrusted/worker text FIRST, discard the raw reference immediately, and perform any token-budget clamping or shrink loops strictly on the **already-redacted** copy (`redacted_result.summary`). Never re-read raw `result.summary` inside a shrink loop.

### Minimum Secret Pattern Coverage
- Env-style assignments with arbitrary prefixes (`[A-Za-z0-9_]*_API_KEY`, `*_TOKEN`, `*_SECRET`, `*_PASSWORD`).
- JSON / YAML key-value pairs with optional quotes before `[:=]`.
- URL embedded credentials (`scheme://user:pass@host`), HTTP `Authorization: Basic ...` and `Bearer ...`, JWT triples (`eyJ...`), and registry/package tokens.

### Complete Persisted & Emitted Sink Inventory
Every sink below MUST pass through redaction with `services` forwarded (plus local fail-closed fallback):
1. `circuit_breaker.reason` in SQLite
2. `packets.error` in SQLite
3. `refusal_resolution_json` in SQLite
4. `verify_verdict_json` and `oracle_report` payloads
5. `conflicts_json` and spilled conflict patches
6. `.swarm/artifacts/<run_id>/` reports, `HANDOVER.md`, and `proof_capsule.json`
7. `.swarm/LANDMINES.md` reader (symlink check + bounded stream read + host `sanitize_memory_context` + **local fail-closed prompt-injection sanitizer fallback** when SDK import fails)
8. HTTP 500 error details in `dashboard/plugin_api.py`

- **Required oracle:** Sink-completeness canary test injecting JSON, env, URL, Basic, and JWT secrets plus prompt-injection tags under tight token caps across every tool/hook/DB/artifact/REST sink and asserting `0` canary occurrences survive.

## 4. SQLite & High-Concurrency (`M=36`) State-Machine Integrity

### Transaction & Connection Discipline (`swarm_store.py`, `swarm_hooks.py`, `dashboard/plugin_api.py`)
- **Single write transaction helper:** Route ALL SQLite writes through one `_write_tx()` context manager using `_safe_rollback(conn)` (checks `conn.in_transaction` before rolling back). Ban bare `conn.execute("ROLLBACK")` anywhere in the codebase (enforced via AST test).
- **Atomic `BEGIN IMMEDIATE` RMW:** Execute every read-modify-write transition inside a SINGLE `BEGIN IMMEDIATE` transaction:
  - Circuit-breaker updates (terminal `402` trip must never be overwritten by an interleaved sibling `200 OK`)
  - Spin counter increments
  - `POST /control` status check + `undo_status='undoing'` claim (prevents concurrent double-undo)
  - `prune_old_runs` victim selection + deletion
  - Immutable ID allocation (never `MAX()+1` outside `BEGIN IMMEDIATE`)
- **Connection pooling & timeouts:** Reuse thread-local SQLite connections and release them symmetrically in `finally { close() }` (no connection-per-call storms at `M=36`). Enforce `PRAGMA busy_timeout >= 10000` everywhere (never downgrade to `5000`).
- **DDL migration guard:** Short-circuit `_init_schema` when `PRAGMA user_version >= SCHEMA_VERSION`. Never swallow `sqlite3.OperationalError` during `BEGIN IMMEDIATE` DDL migrations. Validate migrations with integrity/FK checks and rollback/restore tests.

### Circuit-Breaker Cooldown Preservation (`swarm_resilience.py`, `swarm_hooks.py`)
- `record_success()` MUST NOT clear `tripped` while `retry_after_until > now`.
- When `retry_after_until == 0` on a tripped breaker, compute expiry from `updated_at + retry_after_s`.
- `on_tool_before_call` MUST block `delegate_task` during active `transient_capacity` cooldowns as well as terminal `billing_or_auth` trips.

### Crash-Restart Reclamation & Dispatch/Provision Atomicity (`swarm_tools.py`)
- **Stale packet reclamation:** Enforce `packet_timeout_s` via stale-`running` packet reclamation (automatic and explicit) so process crashes/restarts never deadlock `available_slots = 0`.
- **Explicit `packet_ids` re-dispatch:** Validate allowed statuses (`queued`, `failed`, `refused`) and upstream DAG satisfaction; reset stale `refused`, `error`, `finished_at`, and `verify_verdict` fields cleanly.
- **Provision-before-commit:** Provision ALL wave workspaces BEFORE committing `status='dispatched'`. On partial provisioning failure, roll back all newly created worktrees/directories so zero orphaned `dispatched` packets or worktrees remain.

### Windows Worktree Locking, Atomic Writes & Multi-Wave Undo (`swarm_workspace.py`, `swarm_tools.py`)
- **Repo lock & Windows backoff:** Guard `ensure_worktree_committed` with `_get_repo_lock`. Use `>= 2s` exponential backoff in Windows `safe_remove_tree` for transient antivirus/indexer file-handle locks.
- **Undo preservation on post-merge cleanup errors:** Isolate best-effort post-merge worktree cleanup `OSError` so `pre_integrate_ref` and `undo_status='available'` ALWAYS persist inside `finally`.
- **Post-integrate drift & branch-deleted undo:** Verify post-integrate SHA-256 drift before destructive non-Git backup restore (block undo if user edited files after integration). On Git undo, mark branch-deleted packets `reverted` (or preserve `refs/swarm-undo/`).
- **Atomic artifact writes:** Write all manifests, patches, `HANDOVER.md`, and proof capsules via temp file + `os.replace` (never direct truncated writes).
- **Multi-builder verifiers & Conflict Refinery:** Align `isolated_copy` `_IGNORED_DIRS`; explicitly reject or merge multi-builder worktree verifier packets; propagate Refinery outcomes cleanly and block when `conflicting_files` is empty.

### File Locks, Cursors & Lifecycle Concurrency Guards
- **File locks:** Evict dead PIDs immediately (no fixed 30s stall). After `O_RDWR` takeover of a released lock, re-read and verify own lock `token` before claiming acquisition.
- **Wakeups & cursors:** Persist monotonic `wakeSeq` across restarts; deliver missed synthetic events when `ev_wseq > since_wake_seq`; suppress duplicate wakeups while a receiver is blocked in `wait`; avoid URL query truncation (`> 2048` chars) via scoped filters or POST bodies; never advance `lastReadSeq` past unacknowledged mentions or earlier unread posts.
- **Lifecycle:** Downgrade ghost `working` members on restart when task state is terminal; hold state lock across kill-check + model switch; verify worktree cleanliness before reuse; emit explicit `create`/`subscribe` control events; require loopback auth by default when optional env override is unset.

### Required Concurrency & Fault-Injection Oracles
1. AST lint asserting `0` bare `ROLLBACK` calls outside `_safe_rollback`.
2. Multi-thread barrier test racing `402` trip vs `200 OK` completion and concurrent `POST /control` `undo` calls.
3. 36-thread simultaneous hook write test asserting `busy_timeout >= 10000`, `user_version` short-circuit, and zero lock-storm failures.
4. `429 Retry-After: 60` + sibling `record_success()` overlap test asserting `is_blocking()` stays `True` and `on_tool_before_call` returns `ToolBlock`.
5. Crash-restart test reclaiming stale `running` packets past `packet_timeout_s` + mid-wave provision exception rollback test.
6. Post-merge `cleanup_git_worktree` `OSError` test asserting `undo_status='available'` persists + post-integrate user-edit drift blocking non-Git undo.
