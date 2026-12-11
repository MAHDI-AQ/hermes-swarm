"""Worktree facade & cleanup_scope_worktrees combining git ops and CAS handback."""

from __future__ import annotations

import contextlib
import os
import shutil
from typing import Any

from .state import _db_write, _json_loads, _path_utils
from .worktrees_git import (
    _git_repo_lock,
    _git_worktree_is_healthy,
    _reap_stale_index_lock,
    _remove_single_worktree,
    _run_git,
    _safe_wt_slug,
    _unlink_worktree_junctions,
)
from .worktrees_handback import _collect_scope_worktree_handbacks


def _git_worktree_cleanup_ledger(proj: str, scope_id: str, int_branch: str) -> dict[str, Any]:
    """Report — never delete — lane/integrate branches whose commits never reached project_root."""
    sc_slug = _safe_wt_slug(scope_id, "scope")
    prefix = f"swarm/{sc_slug}/"
    orphan: list[dict[str, Any]] = []
    unlanded_integrate = 0
    with contextlib.suppress(Exception):
        proc = _run_git(proj, ["for-each-ref", "--format=%(refname:short)", f"refs/heads/{prefix}"])
        if proc.returncode == 0:
            for br in [ln.strip() for ln in str(proc.stdout or "").splitlines() if ln.strip()]:
                anc = _run_git(proj, ["merge-base", "--is-ancestor", br, "HEAD"])
                if anc.returncode == 0:
                    continue
                if br == int_branch:
                    cnt = _run_git(proj, ["rev-list", "--count", f"HEAD..{br}"])
                    with contextlib.suppress(ValueError):
                        unlanded_integrate = int(str(cnt.stdout or "0").strip() or 0)
                    continue
                ahead = _run_git(proj, ["rev-list", "--count", f"HEAD..{br}"])
                try:
                    ahead_n = int(str(ahead.stdout or "0").strip() or 0)
                except ValueError:
                    ahead_n = 0
                orphan.append({"branch_name": br, "commits_ahead": ahead_n})
    return {"orphan_branches": orphan, "unlanded_integrate_commits": unlanded_integrate}


def cleanup_scope_worktrees(
    project_root: str | os.PathLike[str],
    bus_root: str | os.PathLike[str],
    scope_id: str,
    *,
    conn: Any = None,
) -> dict[str, Any]:
    """Collect pending CAS handbacks, remove worktrees natively, and report unmerged branches.

    Removal is ``git worktree remove --force`` + ``git worktree prune``; a stale ``index.lock``
    is repaired instead of blocking cleanup. An integrate worktree whose branch still holds
    commits that are not ancestors of project_root HEAD is preserved (work is never discarded),
    and unmerged lane branches are reported, not deleted.
    """
    proj = str(_path_utils.norm_abs_path(project_root)) if str(project_root or "").strip() else ""
    b_abs = str(_path_utils.norm_abs_path(bus_root))
    sc_slug = _safe_wt_slug(scope_id, "scope")
    int_branch = f"swarm/{sc_slug}/integrate"
    wt_root = os.path.join(b_abs, "worktrees", sc_slug)
    hashed_root = os.path.join(b_abs, "wt")
    removed: list[str] = []
    preserved: list[dict[str, str]] = []
    stale_lock_reaped = False

    if conn is not None:
        with contextlib.suppress(Exception):
            _collect_scope_worktree_handbacks(conn, scope_id, project_root=proj)

    lock_cm = _git_repo_lock(proj) if (proj and _git_worktree_is_healthy(proj)) else contextlib.nullcontext()
    with lock_cm:
        if proj and os.path.isdir(proj):
            if _reap_stale_index_lock(proj).get("reaped"):
                stale_lock_reaped = True
        if os.path.isdir(wt_root):
            for entry in os.listdir(wt_root):
                sub = os.path.join(wt_root, entry)
                if entry == "_integrate" and proj and os.path.isdir(proj):
                    # Never delete the integrate worktree while its branch holds unlanded commits.
                    cnt = _run_git(proj, ["rev-list", "--count", f"HEAD..{int_branch}"])
                    try:
                        unlanded = int(str(cnt.stdout or "0").strip() or 0) if cnt.returncode == 0 else 0
                    except ValueError:
                        unlanded = 0
                    if unlanded > 0:
                        preserved.append({"path": sub.replace("\\", "/"), "reason": "integrate_branch_unlanded", "commits_ahead": str(unlanded)})
                        continue
                _remove_single_worktree(proj, sub)
                removed.append(sub.replace("\\", "/"))
            _unlink_worktree_junctions(wt_root)
            if preserved:
                # Keep the directory that still holds preserved worktrees (git admin entries point here).
                with contextlib.suppress(OSError):
                    os.rmdir(wt_root)
            else:
                shutil.rmtree(wt_root, ignore_errors=True)

        if os.path.isdir(hashed_root):
            branch_prefix = f"swarm/{sc_slug}/"
            for entry in os.listdir(hashed_root):
                if entry.endswith(".meta.json"):
                    continue
                sub = os.path.join(hashed_root, entry)
                if not os.path.isdir(sub):
                    continue
                matches_scope = False
                is_integrate = False
                meta_p = f"{sub}.meta.json"
                if os.path.isfile(meta_p):
                    meta = _json_loads(open(meta_p, encoding="utf-8", errors="ignore").read(), {})
                    if str(meta.get("scope_id") or "") == str(scope_id):
                        matches_scope = True
                        is_integrate = str(meta.get("lane_name") or "") in ("_integrate",)
                if not matches_scope:
                    br_proc = _run_git(sub, ["rev-parse", "--abbrev-ref", "HEAD"])
                    if br_proc.returncode == 0 and br_proc.stdout.strip().startswith(branch_prefix):
                        matches_scope = True
                        is_integrate = br_proc.stdout.strip() == int_branch
                if matches_scope:
                    if is_integrate and proj and os.path.isdir(proj):
                        cnt = _run_git(proj, ["rev-list", "--count", f"HEAD..{int_branch}"])
                        try:
                            unlanded = int(str(cnt.stdout or "0").strip() or 0) if cnt.returncode == 0 else 0
                        except ValueError:
                            unlanded = 0
                        if unlanded > 0:
                            preserved.append({"path": sub.replace("\\", "/"), "reason": "integrate_branch_unlanded", "commits_ahead": str(unlanded)})
                            continue
                    _remove_single_worktree(proj, sub)
                    removed.append(sub.replace("\\", "/"))

        if proj and os.path.isdir(proj):
            _run_git(proj, ["worktree", "prune"])

    ledger = _git_worktree_cleanup_ledger(proj, scope_id, int_branch) if (proj and os.path.isdir(proj)) else {"orphan_branches": [], "unlanded_integrate_commits": 0}

    if conn is not None and scope_id:
        with contextlib.suppress(Exception):
            _db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE roster SET worktree_path = '' WHERE scope_id = ? AND COALESCE(worktree_path, '') != ''",
                    (scope_id,),
                ),
            )
    out: dict[str, Any] = {
        "ok": True,
        "removed": removed,
        "count": len(removed),
        "preserved": preserved,
        "orphan_branches": ledger.get("orphan_branches") or [],
        "unlanded_integrate_commits": ledger.get("unlanded_integrate_commits") or 0,
    }
    if stale_lock_reaped:
        out["stale_index_lock_reaped"] = True
    return out

