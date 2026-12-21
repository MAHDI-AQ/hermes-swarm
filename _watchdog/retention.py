"""Watchdog retention: hourly retention pass and passive WAL checkpoint policy."""
from __future__ import annotations

import collections
import contextlib
import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any

from . import state as _state

# ---------------------------------------------------------------------------
# Passive WAL checkpoint throttle (SCALE-04-WAL)
# ---------------------------------------------------------------------------
# The throttle is anchored on BOTH clocks:
#   * ``time.monotonic()`` elapsed time (never steps backwards), and
#   * the caller's wall value (``now``), which may be an injected/projected clock.
#
# The decision uses ``max(monotonic_elapsed, bounded_wall_elapsed)``:
#   * a *backward* wall step is never read as "checked recently" - it can only
#     un-throttle, so a stepped-back clock cannot suppress maintenance for the
#     duration of the step;
#   * a *forward* wall step credits at most one interval, so a single jump yields
#     at most one checkpoint instead of being amplified;
#   * clock-jump-triggered checkpoints are budgeted (``WAL_CLOCK_JUMP_BUDGET`` per
#     monotonic interval window), so a clock that keeps jumping (either direction)
#     cannot force a checkpoint storm.
#
# Suppressing a checkpoint never lets the WAL grow without bound: SQLite's own
# 1000-page autocheckpoint still caps it, and this helper only runs a non-blocking
# ``PRAGMA wal_checkpoint(PASSIVE)`` when the companion ``-wal`` exceeds 16 MiB.
WAL_CLOCK_JUMP_BUDGET = 4
_WAL_ANCHOR_CAP = 256
# db_key -> (monotonic_ts, wall_ts) of the last non-throttled evaluation.
_WAL_ANCHORS: collections.OrderedDict[str, tuple[float, float]] = collections.OrderedDict()
# db_key -> (monotonic_window_start, jump_checkpoints_used_in_window).
_WAL_JUMP_WINDOW: collections.OrderedDict[str, tuple[float, int]] = collections.OrderedDict()


def _wal_anchor_set(db_key: str, mono_now: float, wall_now: float) -> None:
    with _state._STATE_LOCK:
        _WAL_ANCHORS[db_key] = (float(mono_now), float(wall_now))
        _WAL_ANCHORS.move_to_end(db_key)
        while len(_WAL_ANCHORS) > _WAL_ANCHOR_CAP:
            _WAL_ANCHORS.popitem(last=False)


def _wal_anchor_get(db_key: str) -> tuple[float, float] | None:
    with _state._STATE_LOCK:
        # An external clear of the wall anchor (watchdog stop, test reset) invalidates the
        # monotonic anchor too, so a restarted service takes a fresh decision immediately.
        if db_key not in _state._LAST_WAL_CHECK_TS:
            _WAL_ANCHORS.pop(db_key, None)
            return None
        return _WAL_ANCHORS.get(db_key)


def _wal_jump_window(db_key: str, mono_now: float, interval: float) -> tuple[float, int]:
    """Return (window_start, used) for the current monotonic interval window."""
    with _state._STATE_LOCK:
        win = _WAL_JUMP_WINDOW.get(db_key)
    if win is not None and (mono_now - float(win[0])) < interval:
        return float(win[0]), int(win[1])
    return float(mono_now), 0


def _wal_jump_window_set(db_key: str, start: float, used: int) -> None:
    with _state._STATE_LOCK:
        _WAL_JUMP_WINDOW[db_key] = (float(start), int(used))
        _WAL_JUMP_WINDOW.move_to_end(db_key)
        while len(_WAL_JUMP_WINDOW) > _WAL_ANCHOR_CAP:
            _WAL_JUMP_WINDOW.popitem(last=False)


def _reset_wal_throttle_state() -> None:
    """Clear the monotonic anchors/clock-jump budgets (test isolation, watchdog stop)."""
    with _state._STATE_LOCK:
        _WAL_ANCHORS.clear()
        _WAL_JUMP_WINDOW.clear()
        _state._LAST_WAL_CHECK_TS.clear()


def _wal_throttle_decision(
    db_key: str,
    *,
    wall_now: float,
    monotonic_now: float,
    interval: float,
    force: bool,
) -> tuple[bool, str, float]:
    """Decide whether this DB may run a passive checkpoint now.

    Returns ``(allow, kind, elapsed_s)`` where ``kind`` is one of ``forced``,
    ``first``, ``elapsed``, ``clock_backward``, ``clock_forward``, or ``throttled``.
    ``interval`` must be non-negative.
    """
    if force:
        _wal_anchor_set(db_key, monotonic_now, wall_now)
        return True, "forced", float(interval)
    anchor = _wal_anchor_get(db_key)
    if anchor is None:
        _wal_anchor_set(db_key, monotonic_now, wall_now)
        return True, "first", float(interval)
    last_mono, last_wall = anchor
    mono_elapsed = max(0.0, monotonic_now - last_mono)
    wall_elapsed = wall_now - last_wall
    if interval <= 0.0 or mono_elapsed >= interval:
        # True elapsed time dominates: the caller's clock cannot delay maintenance.
        _wal_anchor_set(db_key, monotonic_now, wall_now)
        return True, "elapsed", mono_elapsed
    if wall_elapsed < 0.0:
        kind = "clock_backward"
    elif wall_elapsed >= interval:
        kind = "clock_forward"
    else:
        return False, "throttled", max(mono_elapsed, max(0.0, wall_elapsed))
    # A clock jump (either direction) may un-throttle, but only within a bounded
    # budget per monotonic interval so repeated jumps cannot cause a checkpoint storm.
    win_start, used = _wal_jump_window(db_key, monotonic_now, interval)
    if used >= WAL_CLOCK_JUMP_BUDGET:
        return False, "throttled", max(mono_elapsed, float(interval))
    _wal_jump_window_set(db_key, win_start, used + 1)
    _wal_anchor_set(db_key, monotonic_now, wall_now)
    return True, kind, max(mono_elapsed, float(interval))


def _conn_main_db_file(conn: sqlite3.Connection) -> str:
    try:
        for _seq, name, filename in conn.execute("PRAGMA database_list").fetchall():
            if str(name) == "main":
                return str(filename or "").strip()
    except Exception:
        pass
    return ""


def maybe_passive_wal_checkpoint(
    conn: sqlite3.Connection,
    *,
    now: float | None = None,
    threshold_bytes: int | None = None,
    interval_s: float | None = None,
    force: bool = False,
    mono_now: float | None = None,
) -> dict[str, Any]:
    """Every 60s per DB, run non-blocking PRAGMA wal_checkpoint(PASSIVE) if companion -wal exceeds 16 MiB.

    The 60s throttle is anchored on monotonic elapsed time plus a bounded projection of the
    caller's wall value, so a backward clock step cannot suppress checkpoints and a forward
    step cannot force a checkpoint storm (see the module-level notes). ``mono_now`` is a test
    seam for the monotonic clock; production callers never pass it.
    """
    eff_now = float(now) if now is not None else time.time()
    mono_now = time.monotonic() if mono_now is None else float(mono_now)
    eff_thresh = _state.WAL_PASSIVE_THRESHOLD_BYTES if threshold_bytes is None else max(0, int(threshold_bytes))
    eff_interval = _state.WAL_MAINT_INTERVAL_S if interval_s is None else max(0.0, float(interval_s))
    db_file = _conn_main_db_file(conn)
    if not db_file or db_file in (":memory:", "file::memory:") or db_file.startswith("file:"):
        return {"ok": True, "checkpointed": False, "reason": "in_memory"}
    db_key = os.path.normcase(os.path.abspath(db_file))
    allow, decision, elapsed_s = _wal_throttle_decision(
        db_key,
        wall_now=eff_now,
        monotonic_now=mono_now,
        interval=eff_interval,
        force=force,
    )
    if not allow:
        return {
            "ok": True,
            "checkpointed": False,
            "reason": "throttled",
            "throttle_kind": decision,
            "elapsed_s": round(float(elapsed_s), 3),
            "db_path": db_file,
        }
    with _state._STATE_LOCK:
        # Wall timestamp kept for observability/compat; the decision above is the throttle.
        _state._LAST_WAL_CHECK_TS[db_key] = eff_now
    clock_jump = decision in ("clock_backward", "clock_forward")
    wal_path = db_file + "-wal"
    try:
        wal_size = os.path.getsize(wal_path) if os.path.isfile(wal_path) else 0
    except OSError:
        wal_size = 0
    if wal_size <= eff_thresh:
        return {
            "ok": True,
            "checkpointed": False,
            "reason": "below_threshold",
            "wal_bytes": wal_size,
            "threshold_bytes": eff_thresh,
            "throttle_kind": decision,
            "db_path": db_file,
        }
    try:
        row = conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        busy, log_frames, ckpt_frames = (int(row[0]), int(row[1]), int(row[2])) if row is not None else (0, 0, 0)
        return {
            "ok": True,
            "checkpointed": True,
            "mode": "PASSIVE",
            "wal_bytes": wal_size,
            "busy": busy,
            "log_frames": log_frames,
            "checkpointed_frames": ckpt_frames,
            "throttle_kind": decision,
            "clock_jump": clock_jump,
            "db_path": db_file,
        }
    except Exception as exc:
        _state._log.debug("watchdog passive WAL checkpoint failed (%s): %s", db_file, exc)
        return {"ok": False, "checkpointed": False, "error": str(exc), "db_path": db_file}


def _maybe_retention_pass(conn: sqlite3.Connection) -> None:
    """Run the bus hourly retention pass against ``conn``'s main DB (skips in-memory DBs)."""
    b = _state._bus()
    if b is None:
        return
    ret_fn = getattr(b, "retention_pass", None)
    if not callable(ret_fn):
        return
    db_file = _conn_main_db_file(conn)
    if not db_file or db_file in (":memory:", "file::memory:") or db_file.startswith("file:"):
        return
    eff_root = None
    try:
        root_fn = getattr(b, "swarm_bus_root", None)
        eff_root = root_fn(db_file) if callable(root_fn) else None
        ret_fn(conn, max_budget_ms=50.0, bus_root=eff_root)
    except Exception as exc:
        _state._log.debug("watchdog retention_pass skipped: %s", exc)
        return
    # v9 self-healing: an external cleaner that removed <bus_root>/wt/<hash> must not strand an
    # open swarm. Re-materialize missing checkouts from swarm/<scope>/<lane> on the same hourly tick
    # as retention (bounded, best-effort, confined to <bus_root>/wt/).
    repair_fn = getattr(b, "repair_open_worktrees", None)
    if callable(repair_fn):
        try:
            repair_fn(conn, bus_root=eff_root, limit=8)
        except Exception as exc:
            _state._log.debug("watchdog worktree repair skipped: %s", exc)
    # LIFE2-09: the worktrees are gone, so the lane/integrate branches they held are the only
    # remaining record of a finished swarm. Delete just the ones git reports fully merged.
    maybe_gc_merged_swarm_branches(conn)


# ---------------------------------------------------------------------------
# LIFE2-09: GC merged ``refs/heads/swarm/*`` branches after Tier-2 retention
# ---------------------------------------------------------------------------
#: Tier-2 retention is the hourly tick; the branch sweep itself is throttled per DB so a
#: 10s watchdog poll never turns into 10s of ``git for-each-ref`` work.
BRANCH_GC_INTERVAL_S = 3600.0
BRANCH_GC_MAX_ROOTS = 8
BRANCH_GC_TIMEOUT_S = 10.0
SWARM_BRANCH_PREFIX = "swarm/"
#: Only this many refs are considered per repo per pass (a 50-swarm repo has ~100).
BRANCH_GC_MAX_REFS = 400
_LAST_BRANCH_GC: collections.OrderedDict[str, float] = collections.OrderedDict()
_GC_ROOT_KEYS = ("project_root", "repo_root", "cwd", "workspace", "root_dir")


def _reset_branch_gc_throttle() -> None:
    """Drop the per-DB branch-GC throttle anchors (test isolation, watchdog stop)."""
    with _state._STATE_LOCK:
        _LAST_BRANCH_GC.clear()


def git_available() -> bool:
    """True when a ``git`` executable is on PATH (the GC degrades to a no-op otherwise)."""
    return bool(shutil.which("git"))


_GIT_ENV_SCRUB_KEYS = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY", "GIT_NAMESPACE", "GIT_PREFIX",
)


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_SCRUB_KEYS}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return env


def _run_git(root: str, args: list[str], *, timeout: float = BRANCH_GC_TIMEOUT_S) -> subprocess.CompletedProcess[str] | None:
    """Run one bounded, non-interactive git command; ``None`` on any spawn/timeout failure."""
    cmd = ["git", "-c", "core.longpaths=true", "-C", str(root), *args] if os.name == "nt" else ["git", "-C", str(root), *args]
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=float(timeout),
            env=_git_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _git_base_branch(root: str, base: str = "") -> str:
    """Resolve the branch lane work merges into: explicit ``base``, else the checked-out HEAD."""
    if str(base or "").strip():
        return str(base).strip()
    proc = _run_git(root, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    if proc is not None and proc.returncode == 0:
        name = str(proc.stdout or "").strip()
        if name:
            return name
    for cand in ("main", "master"):
        probe = _run_git(root, ["rev-parse", "--verify", "--quiet", f"refs/heads/{cand}"])
        if probe is not None and probe.returncode == 0 and str(probe.stdout or "").strip():
            return cand
    return ""


def _checked_out_branches(root: str) -> set[str]:
    """Branches currently checked out in the repo or any of its worktrees (never deleted)."""
    proc = _run_git(root, ["worktree", "list", "--porcelain"])
    out: set[str] = set()
    if proc is None or proc.returncode != 0:
        return out
    for line in str(proc.stdout or "").splitlines():
        line = line.strip()
        if line.startswith("branch refs/heads/"):
            out.add(line[len("branch refs/heads/"):].strip())
    return out


def _branch_tip_ts(root: str, branch: str) -> float:
    """Committer timestamp of the branch tip (0.0 when unknown)."""
    proc = _run_git(root, ["log", "-1", "--format=%ct", branch, "--"])
    if proc is None or proc.returncode != 0:
        return 0.0
    try:
        return float(str(proc.stdout or "").strip() or 0.0)
    except ValueError:
        return 0.0


def gc_merged_swarm_branches(
    root: str | os.PathLike[str],
    *,
    base: str = "",
    min_age_s: float = 0.0,
    now: float | None = None,
    exclude: tuple[str, ...] = (),
    delete: bool = True,
) -> dict[str, Any]:
    """Delete ``refs/heads/swarm/*`` branches git reports fully merged into the base branch.

    Three independent guards keep this safe: a ref is only considered when it lives under
    ``refs/heads/swarm/``, it is skipped when checked out in any worktree, and the merge test is
    ``git merge-base --is-ancestor <ref> <base>`` (``git branch -d`` then re-checks it). Ref
    names outside ``swarm/`` are never touched, an unmerged lane branch is *kept* as the only
    record of work that never landed, and every per-branch failure is swallowed and reported.
    """
    eff_now = float(now) if now is not None else time.time()
    out: dict[str, Any] = {
        "ok": True,
        "root": str(root or ""),
        "base": "",
        "deleted": [],
        "count": 0,
        "kept_unmerged": [],
        "kept_checked_out": [],
        "kept_young": [],
        "skipped": [],
        "errors": [],
    }
    root_s = str(root or "").strip()
    if not root_s or not os.path.isdir(root_s):
        out["ok"] = False
        out["skipped"].append("root_missing")
        return out
    if not git_available():
        out["ok"] = False
        out["skipped"].append("git_unavailable")
        return out
    base_br = _git_base_branch(root_s, base)
    if not base_br:
        out["ok"] = False
        out["skipped"].append("no_base_branch")
        return out
    if not base_br.startswith(SWARM_BRANCH_PREFIX):
        out["base"] = base_br
    else:  # a swarm/ ref is never a base: that would delete sibling lanes wholesale
        out["ok"] = False
        out["skipped"].append("base_is_swarm_branch")
        return out
    refs_proc = _run_git(root_s, ["for-each-ref", "--format=%(refname:short)", f"refs/heads/{SWARM_BRANCH_PREFIX}"])
    if refs_proc is None or refs_proc.returncode != 0:
        out["ok"] = False
        out["errors"].append("for-each-ref failed")
        return out
    refs = [ln.strip() for ln in str(refs_proc.stdout or "").splitlines() if ln.strip()]
    checked_out = _checked_out_branches(root_s)
    for ref in refs[:BRANCH_GC_MAX_REFS]:
        if not ref.startswith(SWARM_BRANCH_PREFIX):
            out["skipped"].append(ref)
            continue
        if ref == base_br or ref in exclude:
            out["skipped"].append(ref)
            continue
        if ref in checked_out:
            out["kept_checked_out"].append(ref)
            continue
        tip_ts = _branch_tip_ts(root_s, ref)
        if min_age_s > 0.0 and tip_ts > 0.0 and (eff_now - tip_ts) < float(min_age_s):
            out["kept_young"].append(ref)
            continue
        anc = _run_git(root_s, ["merge-base", "--is-ancestor", ref, base_br])
        if anc is None:
            out["errors"].append(f"{ref}: merge-base failed")
            continue
        if anc.returncode != 0:
            out["kept_unmerged"].append(ref)
            continue
        if not delete:
            out["skipped"].append(ref)
            continue
        # ``-d`` (never ``-D``): git refuses again if the branch is not fully merged.
        dele = _run_git(root_s, ["branch", "-d", ref])
        if dele is not None and dele.returncode == 0:
            out["deleted"].append(ref)
        else:
            err = str(getattr(dele, "stderr", "") or "").strip()[:160] if dele is not None else "git branch -d failed"
            out["errors"].append(f"{ref}: {err or 'git branch -d failed'}")
    out["count"] = len(out["deleted"])
    out["ok"] = not out["errors"]
    return out


def _gc_project_roots(conn: sqlite3.Connection, *, limit: int = BRANCH_GC_MAX_ROOTS) -> list[str]:
    """Distinct project roots recorded by this partition's scopes (most recent first)."""
    roots: list[str] = []
    seen: set[str] = set()
    try:
        rows = conn.execute(
            "SELECT loop_spec_json, vision_anchor_json FROM scopes ORDER BY created_ts DESC LIMIT 400"
        ).fetchall()
    except sqlite3.Error:
        return roots
    for row in rows:
        try:
            row_d = dict(row)
        except (TypeError, ValueError):
            continue
        found = ""
        for raw in (row_d.get("loop_spec_json"), row_d.get("vision_anchor_json")):
            obj = _state._parse_json_obj(raw)
            for key in _GC_ROOT_KEYS:
                val = obj.get(key)
                if isinstance(val, str) and val.strip():
                    found = val.strip()
                    break
            if found:
                break
        if not found:
            continue
        try:
            key = os.path.normcase(os.path.abspath(found))
        except (OSError, ValueError):
            key = found
        if key in seen:
            continue
        seen.add(key)
        roots.append(found)
        if len(roots) >= max(1, int(limit)):
            break
    return roots


def maybe_gc_merged_swarm_branches(
    conn: sqlite3.Connection | None,
    *,
    now: float | None = None,
    force: bool = False,
    min_age_s: float | None = None,
    max_roots: int = BRANCH_GC_MAX_ROOTS,
) -> dict[str, Any]:
    """Hourly LIFE2-09 pass: GC merged ``swarm/*`` branches of every recorded project root.

    Runs on the same tick as Tier-2 retention (after the worktrees were pruned), throttled per
    database so the 10s poll never pays for it. ``min_age_s`` defaults to the configured
    retention window, so a branch that merged moments ago survives until it ages out. Never
    raises: every root/branch failure is reported in the returned dict.
    """
    out: dict[str, Any] = {"ok": True, "skipped": "", "roots": [], "deleted": 0, "branches": [], "reports": []}
    try:
        if conn is None:
            out["skipped"] = "no_conn"
            return out
        # Throttle before anything else: the 10s poll must not even resolve git on most ticks.
        db_file = _conn_main_db_file(conn)
        db_key = os.path.normcase(os.path.abspath(db_file)) if db_file else ""
        mono_now = time.monotonic()
        with _state._STATE_LOCK:
            last = _LAST_BRANCH_GC.get(db_key)
            if not force and last is not None and (mono_now - float(last)) < BRANCH_GC_INTERVAL_S:
                out["skipped"] = "throttled"
                return out
        if not git_available():
            out["skipped"] = "git_unavailable"
            return out
        b = _state._bus()
        days = 14
        day_fn = getattr(b, "set_retention_days", None) if b is not None else None
        if callable(day_fn):
            try:
                days = int(day_fn(getattr(b, "_RETENTION_DAYS", None)))
            except Exception as exc:  # noqa: BLE001
                _state._log.warning(
                    "branch GC retention_days lookup failed; defaulting to 14: %s",
                    exc,
                )
                days = 14
        if int(days) <= 0 and min_age_s is None:
            # Retention disabled: nothing is old enough to be Tier-2 eligible.
            out["skipped"] = "retention_disabled"
            return out
        eff_age = float(min_age_s) if min_age_s is not None else float(max(0, int(days))) * 86400.0
        with _state._STATE_LOCK:
            _LAST_BRANCH_GC[db_key] = mono_now
            _LAST_BRANCH_GC.move_to_end(db_key)
            while len(_LAST_BRANCH_GC) > 64:
                _LAST_BRANCH_GC.popitem(last=False)
        roots = _gc_project_roots(conn, limit=max_roots)
        out["roots"] = list(roots)
        for root in roots:
            if not os.path.isdir(root):
                out["reports"].append({"ok": False, "root": root, "skipped": ["root_missing"], "count": 0})
                continue
            rep = gc_merged_swarm_branches(root, min_age_s=eff_age, now=now)
            out["reports"].append(rep)
            out["deleted"] += int(rep.get("count") or 0)
            out["branches"].extend(rep.get("deleted") or [])
        out["ok"] = all(bool((r or {}).get("ok", True)) for r in out["reports"])
        with _state._STATE_LOCK:
            _state._STATS["branch_gc"] = dict(out)
        if out["deleted"]:
            _state._log.info("watchdog GC'd %d merged swarm branch(es)", out["deleted"])
        return out
    except Exception as exc:  # noqa: BLE001 - retention must never kill the sweep
        _state._log.debug("watchdog swarm branch GC skipped: %s", exc)
        out["ok"] = False
        out["skipped"] = f"error:{exc}"
        return out


def _maybe_idle_retention_pass(db_path: str | os.PathLike[str] | None = None) -> None:
    """Run an idle retention pass (no live target DB) rooted at the bus root directory."""
    b = _state._bus()
    if b is None:
        return
    ret_fn = getattr(b, "retention_pass", None)
    root_fn = getattr(b, "swarm_bus_root", None)
    if not (callable(ret_fn) and callable(root_fn)):
        return
    try:
        eff_root = Path(root_fn(db_path if db_path is not None else None))
        if eff_root.is_dir():
            ret_fn(None, max_budget_ms=50.0, bus_root=eff_root)
    except Exception as exc:
        _state._log.debug("watchdog idle retention_pass skipped: %s", exc)


def _closing_partition_paths() -> list[str]:
    """Every live partition DB a sweep may own, in the same order discovery would try them.

    Mirrors ``discovery._sweep_once_from_disk``: lineage partitions (any state) plus an
    explicit ``HERMES_SWARM_DB_PATH`` override. The legacy default bus DB stays excluded for
    the same reason discovery excludes it - it is not a live partition.
    """
    out: list[str] = []
    seen: set[str] = set()

    def _add(raw: Any) -> None:
        p = str(raw or "").strip()
        if not p or not os.path.isfile(p):
            return
        norm = os.path.normcase(os.path.abspath(p))
        if norm in seen:
            return
        seen.add(norm)
        out.append(p)

    env_ov = str(os.environ.get("HERMES_SWARM_DB_PATH") or "").strip()
    if env_ov:
        _add(env_ov)
    b = _state._bus()
    lineage_fn = getattr(b, "lineage_active_roots", None) if b is not None else None
    if callable(lineage_fn):
        try:
            for entry in lineage_fn(state=""):
                _add((entry or {}).get("db_path"))
        except Exception as exc:  # noqa: BLE001 - discovery is best effort
            _state._log.debug("watchdog closing-partition lookup failed: %s", exc)
    return out


def _db_has_closing_scope(path: str) -> bool:
    """Read-only probe: does this partition still hold a row in ``state='closing'``?"""
    if not path or not os.path.isfile(path):
        return False
    conn: sqlite3.Connection | None = None
    try:
        uri = Path(path).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=2.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn.execute(
            "SELECT 1 FROM scopes WHERE state='closing' AND closed_ts IS NULL LIMIT 1"
        ).fetchone() is not None
    except (sqlite3.Error, OSError, ValueError):
        return False
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()
