"""Worktree facade & cleanup_scope_worktrees combining git ops and CAS handback."""

from __future__ import annotations

import contextlib
import os
import shutil
from typing import Any

from .state import _db_write, _json_loads, _path_utils
from .worktrees_git import (
    _git_repo_lock,
    _remove_single_worktree,
    _run_git,
    _safe_wt_slug,
    _unlink_worktree_junctions,
)
from .worktrees_handback import _collect_scope_worktree_handbacks
from .worktrees_git import (
    _SECRET_INCLUDE_RE,
    _GIT_LOCKS_GUARD,
    _GIT_REPO_RLOCKS,
    _GIT_LOCK_DEPTH,
    _GIT_LOCK_STALE_S,
    _KNOWN_DEP_JUNCTION_DIRS,
    _HANDBACK_EXTS,
    _HANDBACK_SKIP_DIRS,
    _HANDBACK_DEFAULT_MAX_BYTES,
    _classify_handback_kind,
    _handback_skip_rel,
    _git_identity_fallback_args,
    _pid_is_alive,
    _resolve_git_common_dir,
    _unlink_single_reparse_or_symlink,
    _worktree_dir_for_lane,
    _write_wt_sidecar,
    provision_worker_worktree,
    _has_reparse_inside_worktree,
    _stage_and_commit_worktree,
    enqueue_and_rebase_worktree,
)
from .worktrees_handback import (
    _git_changed_rel_paths,
    collect_worktree_handback_files,
    integrate_scope_worktrees,
)


def cleanup_scope_worktrees(
    project_root: str | os.PathLike[str],
    bus_root: str | os.PathLike[str],
    scope_id: str,
    *,
    conn: Any = None,
) -> dict[str, Any]:
    """Collect any pending CAS worktree handbacks (when conn given), remove all worktrees, and clear roster paths."""
    proj = str(_path_utils.norm_abs_path(project_root)) if str(project_root or "").strip() else ""
    b_abs = str(_path_utils.norm_abs_path(bus_root))
    sc_slug = _safe_wt_slug(scope_id, "scope")
    wt_root = os.path.join(b_abs, "worktrees", sc_slug)
    hashed_root = os.path.join(b_abs, "wt")
    removed: list[str] = []

    if conn is not None:
        with contextlib.suppress(Exception):
            _collect_scope_worktree_handbacks(conn, scope_id, project_root=proj)

    lock_cm = _git_repo_lock(proj) if (proj and os.path.isdir(proj)) else contextlib.nullcontext()
    with lock_cm:
        if os.path.isdir(wt_root):
            for entry in os.listdir(wt_root):
                sub = os.path.join(wt_root, entry)
                _remove_single_worktree(proj, sub)
                removed.append(sub.replace("\\", "/"))
            _unlink_worktree_junctions(wt_root)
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
                meta_p = f"{sub}.meta.json"
                if os.path.isfile(meta_p):
                    meta = _json_loads(open(meta_p, encoding="utf-8", errors="ignore").read(), {})
                    if str(meta.get("scope_id") or "") == str(scope_id):
                        matches_scope = True
                if not matches_scope:
                    br_proc = _run_git(sub, ["rev-parse", "--abbrev-ref", "HEAD"])
                    if br_proc.returncode == 0 and br_proc.stdout.strip().startswith(branch_prefix):
                        matches_scope = True
                if matches_scope:
                    _remove_single_worktree(proj, sub)
                    removed.append(sub.replace("\\", "/"))

        if proj and os.path.isdir(proj):
            _run_git(proj, ["worktree", "prune"])

    if conn is not None and scope_id:
        with contextlib.suppress(Exception):
            _db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE roster SET worktree_path = '' WHERE scope_id = ? AND COALESCE(worktree_path, '') != ''",
                    (scope_id,),
                ),
            )
    return {"ok": True, "removed": removed, "count": len(removed)}
