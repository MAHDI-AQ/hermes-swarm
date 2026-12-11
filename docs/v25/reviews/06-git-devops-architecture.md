# Review 06 — Git/DevOps and Architecture Boundaries

**Subject:** `hermes-swarm-native` @ `8eec919` (`audit(v25): record SCALE/DATA/GIT/API wave`)
**Lens:** git/DevOps execution model, ownership boundaries, module boundaries, install/versioning/marketplace readiness
**Mode:** read-only review. No code edits, no installs, no git writes, no live model calls.
**Reviewed at the frozen SHA**, not the working tree (the tree carries in-flight fixes for `_runner/worktrees*.py`, `_hooks/pre_tool.py`, `_tools/scope_lifecycle.py`, and an untracked `test_v25_git_isolation.py`).

## Verdict

**FAIL — not releasable for this lens.** The *mechanics* of git usage are competent and in several places better than typical (atomic installer with hash parity, no clone-per-worker, no third-party services, no `shell=True`). The failure is in the **contract** between git outcomes and the swarm's tool/board surface, plus one hole in the enforcement layer that invalidates the reason worktrees exist.

- **2 P0 open** (RV06-01 `git -C` escape; RV06-02 close discards the integrate verdict), both confirmed in `docs/v25/findings/git.json` and re-verified against the code at `8eec919`.
- **5 P1 open** (silent isolation downgrade; hook/submodule policy; fixed 20 s subprocess timeout; missing negative invariant in tests/docs; docs+skill asserting guarantees the code does not provide).
- The design is **directionally right**: native `git worktree` managed by git, no clone-per-worker, no forge APIs. The recommended fix is *not* more code — it is **removing three layers of plugin-owned lifecycle that duplicate git** and making the remaining contract explicit.

Method note: `git.json` was measured at `5e78998`; `8eec919` is docs-only (`git show 8eec919 --stat` = 5 files under `docs/v25`). Every code path cited below was re-read at `8eec919` and still exists at the cited line.

---

## Strengths (keep)

1. **Native worktrees, not clones.** `git worktree add -B <branch> <dir> <base>` (`_runner/worktrees_git.py:407`) — shared object database, no per-worker clone, no remote, no forge API. Confirmed: zero GitHub/GitLab API code in `packages/plugin`, `packages/desktop/src`, `scripts`; the only network-facing git operation is `git push`, gated as Tier-3.
2. **Cross-process and in-process serialization works.** Eight concurrent lanes serialized to `max_concurrent_merges=1`, 7 merged + 1 conflict, integrate worktree clean (GIT-03). The per-repo RLock plus lockfile (`worktrees_git.py:176-250`) is correct on the happy path.
3. **Conflict handling is correct at the runner layer.** `merge` → on failure collect U-paths → `merge --abort` → record `state='conflict'` + `refinery_packet` (`worktrees_git.py:624-655`). No partial merge is left behind; `project_root` stays byte-identical.
4. **Dirty-`project_root` protection is real.** Overlapping dirty/staged paths are refused with `apply_error='dirty_project_root_conflict'` and the index entry preserved (`worktrees_handback.py:405-440`); non-overlapping dirty files survive a fast-forward.
5. **Commit-path hygiene.** Staging uses a NUL pathspec file with junction/secret/ignored filtering (`worktrees_git.py:471-545`) instead of `git add -A`; commit return code and `rev-parse HEAD` are checked; identity fallback is `-c` scoped, not a global config write (`worktrees_git.py:113-122`).
6. **Windows resilience that usually costs nothing.** `core.longpaths=true` on every call (`:100-101`), hashed worktree dir for long paths (`:344-355`), real 298-char and unicode filename round-trip proven (GIT-05), NTFS junction detach before removal verified to preserve targets on 3.11/3.12 (GIT-01).
7. **Installer is production-grade.** Stage → hash → atomic directory swap → per-file `os.replace` fallback under Windows locks, `.install-manifest.json` with SHA-256 per file, `--verify` compares installed vs repo, `PARTIAL_LOCKED` exit code 3 (`scripts/install.py:648-812`, `:817-882`). Uninstall is a 22-line wrapper so there is one code path (`scripts/uninstall.py`).
8. **Version lockstep is enforced by tooling, not by discipline.** `--verify` fails on `plugin.yaml` vs `.hermes-package.json` vs every `skills/*/SKILL.md` version (`install.py:918-932`); CI runs `install → verify` in a throwaway `HERMES_HOME` on Windows/macOS/Linux with Python 3.11 (`.github/workflows/ci.yml:64-75`).
9. **CI builds the desktop bundle before tests.** `node packages/desktop/build.mjs` precedes the surface tests (`ci.yml:49-62`), so SSR checks exercise the current source rather than a stale `plugin.js`.
10. **No `shell=True` anywhere in git execution**, so command construction is not injectable through arguments (see RV06-09 for the one `cmd.exe` exception).

---

## Findings

| ID | Sev | Title | Status vs audit |
|---|---|---|---|
| RV06-01 | **P0** | A worker can write and commit into `project_root` via `git -C`/`--git-dir`; the isolation invariant is unenforced | confirms GIT-02, reframed |
| RV06-02 | **P0** | Close discards the integrate verdict, reports `verified:true`, then deletes the evidence | confirms GIT-07 |
| RV06-03 | **P1** | Requested worktree isolation degrades to shared claims silently (no log, no board note) | **new** |
| RV06-04 | **P1** | Leaf git outcomes are not part of the `hive_submit` contract (`conflict` flag unreachable; `commit_failed` returns `ok:true`) | **new** (GIT-06 caveat) |
| RV06-05 | **P1** | Lane commits bypass repo hooks (`--no-verify`) and submodules are left empty; policy undocumented | confirms GIT-04 |
| RV06-06 | **P1** | Every git call has a fixed 20 s timeout; a large repo fails provisioning, which then degrades silently | **new** |
| RV06-07 | **P1** | The isolation invariant exists in no test and in no invariants list | **new** |
| RV06-08 | **P1** | Skill reference + architecture dossier assert guarantees the code no longer provides ("mirrors … into main workspace", "strict confinement") | **new** (doc) |
| RV06-09 | P2 | Junction hydration shells out to `cmd /c mklink` with unquoted `&`; failure is swallowed | **new** |
| RV06-10 | P2 | Stale `index.lock` blocks every later integration, undetected and unreported | confirms GIT-08 |
| RV06-11 | P2 | Re-provisioning is not idempotent: `-B` resets an existing branch; cleanup never collects lane branches | **new** |
| RV06-12 | P2 | Worktrees live inside the SQL database directory, with no config knob, no retention, no uninstall path | **new** |
| RV06-13 | P2 | Lossy `_safe_wt_slug` can collide two lanes onto one branch | **new** |
| RV06-14 | P2 | One lifecycle is split across three modules that cross-import 27 private symbols | **new** |
| RV06-15 | P2 | Three parallel sources of truth for worktree ownership; a cross-process lock, a sidecar, and a directory scan that git already answers | **new** (over-engineering) |
| RV06-16 | P2 | Handback copies every changed *source* file into CAS on every submit, completion, integrate and cleanup | **new** (over-engineering) |
| RV06-17 | P2 | Docs drift on thresholds, commit strategy, and integrate behaviour | **new** (doc) |

---

### RV06-01 — P0 — `git -C` escape: the isolation invariant is enforced by a regex that does not match git's grammar

**Evidence.** The only gate that classifies a shell command as mutating is `_MUTATING_SHELL_PATTERNS`, whose git arm requires the subcommand to immediately follow the verb:

```python
# packages/plugin/_guard/shell_lex.py:31
re.compile(r"(?:^|[\s;|&(])git\s+(?:apply|checkout|reset|clean|restore|merge|rebase|cherry-pick|commit|rm|mv)\b", re.I)
```

Git's real grammar is `git [<global-option>…] <subcommand> [<args>]`. Every global option (`-C`, `-c`, `--git-dir`, `--work-tree`, `--no-pager`, `--namespace`, `-p`) moves the subcommand out of the pattern's reach. When `is_mut_shell` is false, `pre_tool.py:845` short-circuits (`continue`) and the worktree confinement block at `pre_tool.py:862-875` never runs — the hook falls back to the shell `cwd`, which is inside the worker's own worktree, so the command is allowed.

Measured through the real `pre_tool_call` hook (GIT-02): `git -C <root> checkout <lane> -- src/app.py` and `git -C <root> commit -am x` both returned `action=None`; executing them moved `project_root` HEAD to a new commit on `main`, with `merge_queue` empty and no `swarm/<scope>/integrate` branch. The same hole lets a coordinator materialize source past its `docs/**` clamp, and lets `git -C <root> worktree add ../evil-wt`, `clean -fd`, `apply`, `branch -D`, `tag` through (only `reset --hard` and `push` hit Tier-3, via a different matcher).

**Why this is P0 and not "a missing pattern".** The pattern list is the wrong instrument. Any enumeration loses to: `git -c alias.z=commit z`, `GIT_DIR`/`GIT_WORK_TREE` in the environment, `env git …`, `bash -c '…'`, `xargs git`, `python -c 'subprocess…'` (which `_is_mutating_execute_code` may allow), `git.exe`, and `$(printf git) -C`. Meanwhile the design *depends* on this single check: the worktree model's whole claim is "a lane reaches `project_root` only through the integrate branch and the merge queue". That claim currently reduces to "the model did not try".

**Fix (architectural, not additive).** Resolve the **effective repository and effective work tree** from argv *and* environment before any policy decision: strip leading global options, treat `-C <dir>` / `--work-tree=<dir>` / `GIT_DIR` / `GIT_WORK_TREE` as the target, and compare it to the caller's `worktree_path`. Deny when the effective work tree is outside the caller's worktree, and deny unconditionally when the effective repo is `project_root` for a non-owner. Do the same resolution in `_mut_target_paths` so the *write target* is the resolved repo, not the shell cwd. Add the alias/`env`/`bash -c` forms to the same resolver rather than to the regex list.

**Defence in depth the plugin must own regardless:** a post-tool assertion that `git -C project_root rev-parse HEAD` and the tracked-tree digest are unchanged for every non-owner tool call in a scope. Git cannot enforce "who may run git here"; only the plugin can, so a detection net is mandatory, not optional.

---

### RV06-02 — P0 — close discards the integrate verdict

**Evidence.** `_tools/scope_lifecycle.py:706-716`:

```python
for closed_sid in [*descendants, scope_id]:
    _cleanup_scope_headless_tabs(closed_sid)
    _handback_scope_worktrees(conn, closed_sid)
    wt_proj = _t._scope_project_root(conn, closed_sid)
    if wt_proj and hasattr(_t._driver, "integrate_scope_worktrees"):
        with contextlib.suppress(Exception):
            _t._driver.integrate_scope_worktrees(conn, closed_sid, bus_root=..., project_root=wt_proj)
    if hasattr(_t._driver, "cleanup_scope_worktrees"):   # ← deletes the worktrees next line
```

The return value is discarded and exceptions are suppressed; the worktrees are then removed, erasing the only on-disk hint. Measured (GIT-07): a verified close over `[lane-ok merged, lane-a merged, lane-b conflict]` returned `{ok:true, closed:true, verified:true, summary:"verified close"}`, no key mentioned a conflict, `project_root` and HEAD were unchanged, `src/ok5.py` never landed, and all three worktrees were gone.

Compounding: `integrate_scope_worktrees` refuses to apply **any** lane when **any** lane conflicts (`worktrees_handback.py:396-397`, `if not conflicts:`), and the queue rows for the successful lanes keep `state='merged'` — a word that means "merged onto the integrate branch" to the runner and "shipped" to every human reading the board. There is no `applied` state.

**Fix.** (a) Capture the result and put `merged / applied / apply_method / conflicts / needs_refinery / integrate_ahead` into the close payload; (b) refuse a non-force close when `needs_refinery`, or downgrade `verified` to false with `error_code='integration_conflict'`; (c) split the state machine — `queued → merged (integrate) → applied (project_root)`, plus `conflict` / `commit_failed` / `skipped`; (d) do not remove the integrate worktree while the integrate branch has commits that are not ancestors of `project_root`, and report `integrate_ahead` instead of silently dropping it.

This is a **contract** bug, not a missing feature: the tool that says "done" must carry git's verdict verbatim.

---

### RV06-03 — P1 — requested worktree isolation degrades to shared claims with no signal

**Evidence.** `_tools/spawn.py:738-745`:

```python
if iso_mode in ("worktree", "auto") and wt_proj and hasattr(_t._driver, "provision_worker_worktree"):
    with contextlib.suppress(Exception):
        cand_wt = _t._driver.provision_worker_worktree(...)
        if isinstance(cand_wt, dict) and cand_wt.get("mode") == "worktree" and cand_wt.get("worktree_path"):
            wt_info = cand_wt
```

`provision_worker_worktree` returns `{"ok": False, "fallback": "shared_claims", "reason": …}` for six distinct causes (`worktrees_git.py:375, 379, 381, 385, 411`), and raises an uncaught `subprocess.TimeoutExpired` on the seventh (RV06-06). In every case `wt_info` stays `{}`: the lane runs **un-isolated**, is confined only by `allowed_paths`, and neither the coordinator, the board, nor the log is told. Same shape in `_tools/spawn_warm.py:187-189`.

The failure is not theoretical: a repo with a `swarm/<scope>/<lane>` branch already checked out somewhere (RV06-13), a non-git subdirectory as `project_root`, an empty repo, a slow `git worktree add`, or a stale lock all convert "isolated lane" into "shared tree with path globs" — precisely the concurrency hazard the worktrees exist to avoid — while `isolation_mode` still reads `worktree`.

**Fix.** Never silently substitute a weaker isolation. Return the provisioning verdict with the lane: set `work_packet.isolation = {requested, actual, reason}`, post a board note / `needs_you` when `actual != requested`, and when `isolation_mode` is explicitly `worktree` (not `auto`) fail the spawn with `error_code='worktree_unavailable'`.

---

### RV06-04 — P1 — leaf git outcomes are not part of the submit contract

**Evidence.** `_tools/submit.py:1049-1051`:

```python
**({"merge_queue": merge_q_res} if merge_q_res else {}),
**({"conflict": True, "conflict_files": [...]} if (merge_q_res and merge_q_res.get("conflict")) else {}),
```

`enqueue_and_rebase_worktree` never returns a `"conflict"` key — it returns `{"ok": False, "state": "conflict", "conflict_files": [...], "refinery_packet": {...}}` (`worktrees_git.py:641-655`). The top-level flag is therefore **dead code**: a conflicting submit answers `ok:true, status:'done'` with the conflict buried one level down. The same applies to `commit_failed` (`:614-621`), which also returns `ok:true, status:'done'` overall (GIT-06 observed exactly this).

**Fix.** Map the runner state to the tool envelope: `conflict` / `commit_failed` / `queued_only` must set a top-level `git_outcome` block and a visible `needs_you` (or `verified:false`), and `hive_submit` must not say `done` when the lane's commit did not happen. One test per state, asserting the key exists — the current dead branch was never executed by any test, which is why it shipped.

---

### RV06-05 — P1 — repo hooks are bypassed and submodules are empty; the policy is undocumented

**Evidence.** `worktrees_git.py:552` — `_run_git(wt_abs, [*id_args, "commit", "--no-verify", "-m", commit_msg])`. A repo `pre-commit` hook that writes a marker and exits 1 never runs, while a direct `git commit` in the same worktree fails (GIT-04). No `git submodule update --init` anywhere after `worktree add`: on a repo with submodules the lane's submodule directory is **empty** — a checkout that silently builds against missing vendored code. LFS pointer files pass through unchanged (real smudge not exercised; UNVERIFIED). Nothing in `docs/` or `packages/plugin/skills/` mentions `--no-verify`, hooks, submodules, or LFS.

**Why it is P1 rather than P2.** Hook policy is where secret scanning, formatters, commit-lint and fast tests live in real repos. Bypassing it is defensible (determinism, no interactive hooks); bypassing it **silently** is not, and the empty-submodule case produces failures that look like the *worker's* bug.

**Fix.** One explicit config knob pair, defaulting to honest: `worktree_hooks: "skip" | "run"` and `worktree_submodules: "init" | "refuse"`. On `run`, surface hook stderr as `state='commit_failed'`. On `refuse`, when `.gitmodules` exists, return `ok=false, reason='uninitialised submodule'` instead of provisioning an empty tree. Document both in the skill reference and in `docs/architecture/03`.

---

### RV06-06 — P1 — fixed 20 s timeout on every git call

**Evidence.** `worktrees_git.py:91-110` — `subprocess.run(..., timeout=20)` for **all** calls: `worktree add` (a full checkout of the base tree), `merge`, `status -uall`, `worktree remove`, `add`. `provision_worker_worktree` calls it outside any `try` (`:407`), so `subprocess.TimeoutExpired` escapes into `spawn_step`'s `contextlib.suppress` → RV06-03's silent downgrade. `worktree add` on a monorepo with 200k files routinely exceeds 20 s on Windows with Defender in the loop.

Secondary: `text=True` without `errors=` (the default) means a non-UTF-8 git message (cp1252 on Windows) raises `UnicodeDecodeError` instead of returning a return code — the two `text=False` calls show the author already knows the hazard.

**Fix.** Per-operation timeouts (`provision: 300`, `merge: 120`, `status: 60`, `config: 10`) exposed in config; catch `TimeoutExpired` in `_run_git` and return a synthetic result carrying `error_code='git_timeout'` so every caller's existing `returncode != 0` path handles it; pass `errors="replace"` with `text=True`.

---

### RV06-07 — P1 — the invariant the design exists to protect has no test and no written statement

**Evidence.** Two test files touch worktrees (`test_v19_worktrees_packs_oracles.py`, `test_v24_wave0_worktree_direct_tools.py`); neither asserts the negative invariant (a worker tool call must leave `project_root`'s HEAD and tree digest unchanged), and neither exercises `pre_tool_call` with a git command. `AGENTS.md` lists session isolation, fail-safe handlers and no-idle-polling as invariants; `docs/ARCHITECTURE.md` never states "project_root is written only by the integration path (and the owner)". GIT-02's oracle was tested at the *runner* layer ("three outcomes") and passed; the *attack surface* was untested and failed.

**Fix.** Add the invariant to `AGENTS.md` and `docs/ARCHITECTURE.md` §4, and a `tests/test_v25_git_isolation.py` that classifies `git -C/-c/--git-dir/--work-tree`, `env GIT_DIR`, `bash -c`, and `xargs git` forms as blocked for a worktree coder, plus one post-tool digest assertion. This is the instrument that would have caught RV06-01 and RV06-04; without it, any future refactor of the lexer silently reopens them.

---

### RV06-08 — P1 — the skill and the architecture dossier promise behaviour the code does not deliver

**Evidence.**
- `packages/plugin/skills/swarm/references/worktrees-and-oracles.md`: "**Auto-Commit & Automatic Handback** … AND **mirrors** newly-created/modified deliverables … **into … main workspace** on `integrate`/`close`" and "**Strict Confinement**: Worktree workers are confined to their own `worktree_path` … — writes to `project_root` or sibling worktrees are blocked." Both statements are false at this SHA: there is no mirroring step anywhere in `integrate_scope_worktrees` (it merges a branch), and confinement is bypassable (RV06-01).
- `docs/architecture/03`: `integrate_scope_worktrees` "…mirrors recorded `handback_files` to `project_root`…" (same stale model), `enqueue_and_rebase_worktree` "Auto-commits … (`git add -A && git commit`)" (actual: filtered NUL pathspec + `--no-verify`, `:536-552`), and `_worktree_dir_for_lane` hashing threshold "`> 140` on Windows" (actual: `> 100`, `worktrees_git.py:349`).

**Why P1.** These are not cosmetic: the coordinator's close decision is made from the skill text, and the model is told its deliverables were mirrored into the main workspace. That belief is exactly what makes RV06-02's silent no-op survivable. Wrong docs here are a contributing cause, not a footnote.

**Fix.** Rewrite both to describe the real pipeline in git terms — lane branch → integrate branch → fast-forward/merge → `project_root`, with conflicts refusing the whole apply — and state explicitly what is *not* done (no mirroring, hooks skipped by default, submodules not initialised).

---

### RV06-09 — P2 — `cmd /c mklink` hydration: unquoted `&` and silent failure

**Evidence.** `worktrees_git.py:418-430` builds `subprocess.run(["cmd", "/c", "mklink", "/J", dst, src], capture_output=True, check=False)` with no error handling beyond `contextlib.suppress`. Verified construction (`subprocess.list2cmdline`): a project root containing `&` yields

```
cmd /c mklink /J C:\R&D\wt\node_modules C:\R&D\node_modules
```

`cmd.exe` treats `&` as a command separator, so the junction is not created as intended and a second command token is interpreted. `check=False` plus `suppress(Exception)` means the lane simply has no `node_modules`/`.venv`, and every downstream test failure looks like the worker's fault. Paths with spaces are quoted but `^`, `&`, `,`, `;` are not.

**Fix.** Do not shell through `cmd.exe`: create junctions via `ctypes` (`CreateSymbolicLinkW`/reparse point) or `os.symlink(..., target_is_directory=True)` under developer mode, and if you keep `mklink`, use `cmd /c "" mklink /J "dst" "src" ""` and **log** a failure into the lane's work packet as `deps_hydrated: false`.

---

### RV06-10 — P2 — stale `index.lock` permanently blocks integration, undetected

**Evidence.** An empty `.git/index.lock` (what a killed git leaves) makes `integrate_scope_worktrees` return `apply_error='error: Unable to create …/index.lock: File exists…'`, and cleanup does not remove it; the next integrate fails identically (GIT-08). The plugin's own lockfile behaves the same way for a dead owner with a fresh timestamp: `TimeoutError` after the full 30 s, then `hive_submit` catches and logs it (`submit.py:1016-1020`) — a completed step whose merge was silently skipped.

**Fix.** On a failed mutation, parse for `index.lock`/`hermes-swarm-git.lock`, verify the recorded PID is dead **and** that no live git process holds the repo, reap, retry once; otherwise return `error_code='repo_lock_stale'` with path and age, and propagate it through submit and close instead of swallowing it. Note git's own `worktree prune` never removes `index.lock`; this is genuinely the plugin's job.

---

### RV06-11 — P2 — re-provisioning resets branches; cleanup never collects them

**Evidence.** `worktrees_git.py:407` uses `git worktree add -B <branch>`, which **resets** an existing branch to the base commit rather than reusing it; `cleanup_scope_worktrees` calls `_remove_single_worktree(proj, sub)` with no `branch_name` (`worktrees.py:73, 97`), so `git branch -D` at `:674` never runs and every lane branch survives close (confirmed: `swarm/sw-crash3/ghost` survived). Two consequences: refs grow without bound across a campaign, and a reopened scope that re-provisions the same lane name silently rewinds a branch whose commits may have been merged onto `integrate` but never applied. The safe primitives git offers are unused: `-b` when absent, `git worktree add <dir> <existing-branch>` when present, and `git worktree lock` for a long-running lane.

**Fix.** Distinguish create from reuse (never `-B`), `git worktree lock` provisioned lanes, and add a retention pass at close: delete lane branches that are ancestors of the integrate branch *and* of `project_root`; **report** (do not delete) branches that are not, so the ledger shows lanes whose work never landed.

---

### RV06-12 — P2 — worktrees live inside the SQL bus directory

**Evidence.** `bus_root` is the directory of `swarm_bus.db` (`_tools/common.py:44-56`) and every worktree is created under `<bus_root>/worktrees/…` or `<bus_root>/wt/<sha12>` (`worktrees_git.py:337-355`). So a full working copy of the user's repo — including whatever the lane writes — lives under `$HERMES_HOME/plugin-data`, next to the coordination store.

Consequences: (a) `retention_days` (default 14) is documented as pruning "archived swarm session data and blobs" — a sweep that walks the bus root would delete live worktrees and leave `.git/worktrees/*` admin entries dangling in the user's repo; (b) user backups of `$HERMES_HOME` now include full checkouts; (c) `scripts/uninstall.py` deletes installed halves only, so worktree directories and the corresponding `project_root/.git/worktrees/*` entries survive an uninstall (documented for the bus, not for worktrees).

**Fix.** A `worktree_root` config (default `<project_root>/../.hermes-worktrees/<project-hash>` or `%LOCALAPPDATA%/hermes/worktrees`), excluded from retention by construction; `uninstall --purge-worktrees` that runs `git worktree prune` per known project root; and a doctor check for worktrees whose admin entry points at a missing directory.

---

### RV06-13 — P2 — lossy slugs can collide two lanes onto one branch

**Evidence.** `_safe_wt_slug` (`worktrees_git.py:25-27`) maps every non-`[A-Za-z0-9_-]` character to `_`. `lane-a` and `lane/a` both become `lane_a`; `feat:login` and `feat_login` collide too. The worktree directory is disambiguated by `sha256(scope_id\0lane_name)` (`:344`) but the branch name is not, so the second lane either fails `worktree add` ("already checked out") → silent downgrade (RV06-03), or, after the first is removed, `-B` resets the first lane's branch (RV06-11).

**Fix.** Append `-<sha8(scope_id\0lane_name)>` to the lane slug when the slug is not injective (or always), and assert uniqueness against `git worktree list --porcelain` before `add`.

---

### RV06-14 — P2 — one lifecycle split across three modules that cross-import internals

**Evidence.** Provision/lock/commit/enqueue/remove live in `worktrees_git.py` (681 L, 20 call sites); cleanup lives in `worktrees.py` (112 L, 2 call sites); handback **and integration** live in `worktrees_handback.py` (487 L, 17 call sites). `worktrees.py` re-exports 27 private symbols from the other two purely so callers keep working; `integrate_scope_worktrees` — the merge-queue drain — sits in the module named "handback", and `cleanup` sits in the facade while its primitives sit in `git`.

**Fix.** Four modules with one job each: `git_exec.py` (argv/env resolution, timeouts, error classification — the RV06-01/06-06 layer), `worktree_lifecycle.py` (provision/reuse/lock/remove/prune), `merge_queue.py` (enqueue/drain/apply/state machine), `handback.py` (CAS deliverables only). No module should import another's private names; the facade should export these four, not 27 internals.

---

### RV06-15 — P2 — three parallel sources of truth for "which worktrees belong to this scope"

**Evidence.** Ownership is inferred from (a) `roster.worktree_path`, (b) a `<dir>.meta.json` sidecar (`_write_wt_sidecar`), and (c) scanning `<bus_root>/wt/*` and running `git rev-parse --abbrev-ref HEAD` to test a `swarm/<scope>/` prefix (`worktrees.py:76-99`). A fourth, implicit source is git's own admin directory. The sidecar exists only because the directory name is hashed — i.e. the hashing scheme created the need for the metadata that then needs its own cleanup, corruption handling and matching rules.

Git already answers this question better: `git worktree list --porcelain` returns every worktree with its branch, path and `locked`/`prunable` state. The plugin's ledger (roster/merge-queue) already answers "which lanes exist". A sidecar and a directory scan add a third, weaker answer.

**Fix.** Enumerate from `git worktree list --porcelain`, filter by branch prefix `swarm/<scope>/`, and reconcile against the roster; keep the roster row as the authority and treat git's list as ground truth for existence. Delete the sidecar and the hash-suffix branch inference. This also removes the "is it legacy or hashed?" branch in `_worktree_dir_for_lane` (`allow_existing_legacy`, `:331-343`).

---

### RV06-16 — P2 — handback duplicates every changed source file into CAS, four times per lane

**Evidence.** `_git_changed_rel_paths` returns **all** modified/untracked non-ignored paths (`worktrees_handback.py:48-91`), and `collect_worktree_handback_files` stores each one as a CAS blob and an `artifacts` row up to `worktree_handback_max_file_bytes` (default 20 MiB, `:175, 200-236`), then rewrites the whole `work_packet_json` (`:250-255`). It runs on every `hive_submit`, on every terminal step outcome, again before integrate, and again on cleanup. For source code, the bytes already exist as git objects in the lane commit — this copies them a second time into SQLite-adjacent storage and writes one row per file.

The CAS is justified for deliverables that are *not* in the tree (screenshots, logs, reports, gitignored output). For source it is write amplification and a second, weaker record of the truth.

**Fix.** Restrict CAS handback to `_HANDBACK_EXTS` ∪ (untracked & gitignored) and represent source deliverables by `(branch, commit sha, path)` + a link into the Files tab; make the harvest idempotent with a per-lane watermark instead of an mtime heuristic.

---

### RV06-17 — P2 — documentation drift

**Evidence.** `docs/architecture/03:207-208` says the hash triggers at `> 140` on Windows; the code says `> 100` (`worktrees_git.py:349`). `:228` says `git add -A && git commit`; the code uses a filtered NUL pathspec and `--no-verify`. `:230` says integrate "mirrors recorded `handback_files` to `project_root`"; the code merges the integrate branch and never mirrors. `README.md:154-172` honestly lists "CI has not run" and "needs Git", but no user-facing document mentions `--no-verify`, submodules, branch retention, or `index.lock` recovery.

**Fix.** One paragraph in `docs/architecture/03` + the skill reference that states the real pipeline, the hook/submodule policy, retention of lane branches and the lock-recovery behaviour; and derive thresholds from constants rather than restating them.

---

## Keep / Change / Defer

**Keep**
- Native `git worktree` + `merge` + `merge --abort` as the only mutation primitives; no clone-per-worker; no forge APIs; no `shell=True`.
- `core.longpaths`, hashed worktree dirs, NUL-pathspec staging, checked return codes, `-c`-scoped identity fallback.
- The in-process per-repo `RLock` keyed by the resolved common git dir — it is what makes merge order deterministic (GIT-03).
- The atomic install/verify/uninstall triple and the CI matrix that runs it on three OSes.

**Change (this milestone)**
1. Replace the git arm of `_MUTATING_SHELL_PATTERNS` with an **argv+env effective-repo resolver**, used by both the mutation test and the write-target test; add the post-tool `project_root` digest/HEAD assertion. (RV06-01)
2. Make git outcomes part of the tool contract: `applied` state, `git_outcome` block on `hive_submit`/`hive_scope(close)`, no `verified:true` when `needs_refinery`, no worktree deletion while `integrate_ahead > 0`. (RV06-02, RV06-04)
3. Make isolation degradation loud: `isolation={requested,actual,reason}` on every lane, board note on mismatch, hard failure when `isolation_mode='worktree'`. (RV06-03)
4. Per-operation timeouts + `TimeoutExpired` → structured error; `errors="replace"`. (RV06-06)
5. Hook and submodule policy as explicit config, documented. (RV06-05)
6. Rewrite the skill reference and dossier git sections to match the code; add the invariant to `AGENTS.md`. (RV06-07, RV06-08)

**Defer (v26, but budgeted)**
- Collapse the three ownership sources into `git worktree list --porcelain` + roster. (RV06-15)
- Split `worktrees_*` into `git_exec` / `worktree_lifecycle` / `merge_queue` / `handback`. (RV06-14)
- Move worktrees out of the bus root behind a `worktree_root` config; add retention and `uninstall --purge-worktrees`. (RV06-12)
- Replace `cmd /c mklink` with a real junction API, or drop dep hydration entirely in favour of "install in the lane". (RV06-09)
- Narrow CAS handback to non-source deliverables. (RV06-16)
- Branch retention reporting, `-B` → create-or-reuse, `worktree lock`, collision-proof slugs. (RV06-11, RV06-13)

---

## Proposed ownership boundary

The rule: **git owns repository state; the plugin owns authority and truth.** Everything below is either delegated fully or owned fully — no shared custody.

| Concern | Owner | Notes |
|---|---|---|
| Create/remove/prune worktrees, create/delete branches, merge, conflict detection, `merge --abort` | **git** | Already true; keep it. The plugin never parses diffs to *decide* a conflict. |
| Worktree enumeration (`worktree list --porcelain`), prunable/locked state | **git** | Replace the sidecar + directory scan (RV06-15). |
| Which lanes exist, lane→branch mapping, step/attempt identity | **plugin ledger** | Roster + merge-queue rows; not a filesystem convention. |
| Merge *order* and mutual exclusion | **plugin** (in-process RLock) | Drop the cross-process lockfile or make it a heartbeat lease; git already serialises refs/index. |
| When work may merge (verification, claims, oracle) | **plugin** | Git has no concept of a gate. |
| The `applied` decision and the close verdict | **plugin**, reporting git's result verbatim | This is where RV06-02 broke. |
| Effective-repo enforcement (`-C`, `-c`, `GIT_DIR`, aliases, wrappers) and post-hoc `project_root` integrity | **plugin** | Git cannot know who is allowed to run git where. This is the one boundary the plugin must not delegate and must not implement as a regex. |
| Hook policy (`run`/`skip`), submodule init, LFS, dep hydration | **plugin policy, per repo, explicit config, documented** | Git's defaults (hooks run, submodules not initialised) are wrong for an unattended lane; the plugin must choose and say so. |
| Stale `index.lock` / lockfile remediation | **plugin detects, git semantics decide** | Reap only when no live git process holds the repo; surface `repo_lock_stale` rather than retrying blind. |
| Branch/worktree retention | **plugin policy** | Report unapplied branches; never silently delete work that has not landed. |
| Where worktrees live on disk | **plugin config**, git-agnostic | Out of the SQL data directory. |
| Install/upgrade/verify/uninstall | **plugin repo scripts + CI** | Already strong; add a `git --version` precondition and a bundle-freshness gate (`git diff --exit-code` after `build.mjs`). |

**Marketplace/versioning readiness (summary).** Installer, manifest parity, three-OS CI and version lockstep are in good shape for a marketplace submission. Three gaps block a clean "worktree-capable" claim: no `git` precondition check in `install.py` (only a README sentence), no bundle-freshness gate in CI (the build step overwrites a stale `plugin.js`, so a stale committed bundle is invisible), and no uninstall path for worktrees/`project_root/.git/worktrees/*` entries. None of these are architectural; all three are cheap.

---

## Unverified / limits of this review

- LFS smudge behaviour in a lane and POSIX symlink removal were not exercised (GIT-04 marks LFS pointer-only, symlink UNVERIFIED); I did not run them either.
- RV06-09's `cmd.exe` parsing is derived from the constructed command line (`subprocess.list2cmdline`), not from an executed `mklink` under a `&` path.
- RV06-12's retention-sweep hazard is inferred from the documented `retention_days` semantics and `bus_root == dirname(swarm_bus.db)`; I did not locate the sweep's exact walk root.
- All code citations are at `8eec919`. The working tree contains in-flight changes to `worktrees*.py`, `pre_tool.py` and `scope_lifecycle.py` that may address parts of RV06-01/02/03; they are **not** part of this review and must be re-reviewed as a diff.
