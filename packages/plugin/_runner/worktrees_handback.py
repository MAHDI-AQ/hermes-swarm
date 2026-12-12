"""CAS worktree handback artifact collection and clean scope worktree integration."""

from __future__ import annotations

import contextlib
import os
from typing import Any

from .state import (
    _bus,
    _event_owner_for_scope,
    _json_loads,
    _path_utils,
    _read_config_value,
    logger,
)
from .work_packet import _step_fetch, _steps_in_scope, _update_step_packet

_ROOT_LATCH: Any = None


def _root_latch_mod() -> Any:
    """Load ``_guard.root_latch`` on first use, in package and flat/bare import modes alike.

    A module-level import is unsafe: ``_guard/__init__`` eagerly imports ``paths``, which reads
    ``runtime_state`` while ``runtime_state`` is still importing ``_runner`` (ARCH-01 flat imports).
    """
    global _ROOT_LATCH
    if _ROOT_LATCH is not None:
        return _ROOT_LATCH
    try:  # package mode (host loader and tests): <pkg>._guard.root_latch
        from .._guard import root_latch as mod
    except Exception:  # bare mode: the plugin dir is on sys.path (state.py put it there)
        import importlib

        mod = importlib.import_module("_guard.root_latch")
    _ROOT_LATCH = mod
    return _ROOT_LATCH


from .worktrees_git import (
    _HANDBACK_DEFAULT_MAX_BYTES,
    _HANDBACK_SKIP_DIRS,
    _add_worktree_native,
    _classify_handback_kind,
    _ensure_submodules,
    _git_error_is_lock_contention,
    _git_identity_fallback_args,
    _git_repo_lock,
    _git_worktree_is_healthy,
    _handback_skip_rel,
    _reap_stale_index_lock,
    _registered_worktree_for_branch,
    _remove_worktree_dir_force,
    _run_git,
    _safe_wt_slug,
    _worktree_dir_for_lane,
    _write_wt_sidecar,
)


def _git_changed_rel_paths(wt_abs: str, base_sha: str = "") -> tuple[bool, list[str]]:
    """Collect modified/untracked (non-ignored) deliverable paths via git status + git diff."""
    chk = _run_git(wt_abs, ["rev-parse", "--is-inside-work-tree"])
    if chk.returncode != 0 or chk.stdout.strip().lower() != "true":
        return False, []

    rel_paths: list[str] = []
    seen: set[str] = set()

    def _add_rel(candidate: str) -> None:
        c = str(candidate or "").strip().replace("\\", "/").lstrip("./")
        if not c or _handback_skip_rel(c):
            return
        if c not in seen:
            seen.add(c)
            rel_paths.append(c)

    st_proc = _run_git(wt_abs, ["status", "--porcelain=v1", "-z", "-uall"], text=False)
    if st_proc.returncode == 0 and st_proc.stdout:
        tokens = st_proc.stdout.decode("utf-8", errors="replace").split("\x00")
        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]
            idx += 1
            if len(tok) < 4:
                continue
            xy = tok[:2]
            raw_rel = tok[3:]
            if "R" in xy or "C" in xy:
                # Rename/copy emits the source path as the next NUL token
                idx += 1
            if "D" in xy and xy.strip() in ("D", "DD", "AD", "MD", "RD"):
                continue
            norm_rel = raw_rel.replace("\\", "/")
            if norm_rel.endswith("/"):
                dir_clean = norm_rel.rstrip("/")
                if not _handback_skip_rel(dir_clean):
                    sub_abs = os.path.join(wt_abs, dir_clean)
                    if os.path.isdir(sub_abs) and not _path_utils.is_symlink_or_reparse(sub_abs):
                        for r_root, r_dirs, r_files in os.walk(sub_abs):
                            r_dirs[:] = [
                                d for d in r_dirs
                                if d not in _HANDBACK_SKIP_DIRS
                                and not _path_utils.is_symlink_or_reparse(os.path.join(r_root, d))
                            ]
                            for fn in sorted(r_files):
                                fp = os.path.join(r_root, fn)
                                _add_rel(os.path.relpath(fp, wt_abs))
            else:
                _add_rel(norm_rel)

    if base_sha:
        diff_proc = _run_git(
            wt_abs,
            ["diff", "--name-only", "-z", "--diff-filter=ACMR", f"{base_sha}..HEAD"],
            text=False,
        )
        if diff_proc.returncode == 0 and diff_proc.stdout:
            for raw_rel in diff_proc.stdout.decode("utf-8", errors="replace").split("\x00"):
                if raw_rel:
                    _add_rel(raw_rel)

    return True, rel_paths


def collect_worktree_handback_files(
    conn: Any,
    scope_id: str,
    step_id: int,
    lane_name: str,
    wt_path: str,
    started_ts: float = 0.0,
    *,
    project_root: str = "",
    base_sha: str = "",
    max_file_bytes: int | None = None,
) -> list[dict[str, Any]]:
    """Harvest non-ignored changed worktree files into CAS blobs (NEVER overwrites project_root)."""
    if not wt_path or not os.path.isdir(wt_path):
        return []
    wt_abs = str(_path_utils.norm_abs_path(wt_path))
    step_row = _step_fetch(conn, scope_id, int(step_id)) if (conn is not None and step_id) else None
    step_pkt = _json_loads((step_row or {}).get("work_packet_json"), {})
    sc_row = _bus.scope_get(conn, scope_id) if conn is not None else None
    resolved_base = str(base_sha or step_pkt.get("base_sha") or "").strip()
    if not resolved_base and sc_row:
        resolved_base = str(_json_loads(sc_row.get("loop_spec_json"), {}).get("base_sha") or "").strip()

    root_swarm_id = str((sc_row or {}).get("root_swarm_id") or scope_id)
    owner_sess = ""
    if conn is not None:
        root_owner_fn = getattr(_bus, "_scope_root_owner", None)
        if callable(root_owner_fn):
            with contextlib.suppress(Exception):
                owner_sess = str(root_owner_fn(conn, scope_id) or "").strip()
        if not owner_sess:
            owner_sess = _event_owner_for_scope(conn, sc_row, scope_id)

    db_file_str = ""
    if conn is not None:
        with contextlib.suppress(Exception):
            db_row = conn.execute("PRAGMA database_list").fetchone()
            cand_db = str(db_row[2] or "") if db_row else ""
            if cand_db and cand_db != ":memory:":
                db_file_str = cand_db

    if max_file_bytes is None:
        cfg_max = _read_config_value(None, "worktree_handback_max_file_bytes", default=None)
        eff_max_bytes = _path_utils.clamp_nonneg_int(cfg_max, _HANDBACK_DEFAULT_MAX_BYTES, allow_zero_unlimited=True)
    else:
        eff_max_bytes = _path_utils.clamp_nonneg_int(max_file_bytes, _HANDBACK_DEFAULT_MAX_BYTES, allow_zero_unlimited=True)

    is_git, git_rels = _git_changed_rel_paths(wt_abs, base_sha=resolved_base)
    if not is_git:
        git_rels = []
        for root, dirs, files in os.walk(wt_abs):
            dirs[:] = [
                d for d in sorted(dirs)
                if d not in _HANDBACK_SKIP_DIRS and not _path_utils.is_symlink_or_reparse(os.path.join(root, d))
            ]
            for fname in sorted(files):
                rel_cand = os.path.relpath(os.path.join(root, fname), wt_abs).replace("\\", "/")
                if not _handback_skip_rel(rel_cand):
                    git_rels.append(rel_cand)

    prev_entries: dict[str, dict[str, Any]] = {}
    for prev in (step_pkt.get("handback_files") or []):
        if isinstance(prev, dict) and prev.get("rel_path"):
            prev_entries[str(prev["rel_path"])] = dict(prev)

    collected: list[dict[str, Any]] = []
    art_fn = getattr(_bus, "artifact_add", None)
    blob_fn = getattr(_bus, "blob_store_file", None)

    for rel in git_rels:
        if _handback_skip_rel(rel):
            continue
        fpath = os.path.join(wt_abs, rel)
        if not os.path.isfile(fpath):
            continue
        if _path_utils.is_symlink_or_reparse(fpath) or not _path_utils.is_within_root(fpath, wt_abs, resolve_symlinks=True):
            continue
        try:
            st = os.stat(fpath)
            if eff_max_bytes > 0 and st.st_size > eff_max_bytes:
                continue
        except OSError:
            continue

        ext = os.path.splitext(fpath)[1].lower()
        prev_rec = prev_entries.get(rel)
        if (
            prev_rec is not None
            and int(prev_rec.get("size") or -1) == int(st.st_size)
            and abs(float(prev_rec.get("mtime") or 0.0) - float(st.st_mtime)) < 0.01
            and int(prev_rec.get("artifact_id") or 0) > 0
            and str(prev_rec.get("uri") or "").startswith("swarm-blob://")
        ):
            art_id = int(prev_rec["artifact_id"])
            blob_uri = str(prev_rec.get("uri") or "")
            blob_sha = str(prev_rec.get("sha256") or "")
            blob_mime = str(prev_rec.get("mime") or "")
        else:
            art_id = 0
            blob_uri = ""
            blob_sha = ""
            blob_mime = ""
            blob_bytes = int(st.st_size)
            kind = _classify_handback_kind(ext)
            if callable(blob_fn):
                with contextlib.suppress(Exception):
                    b_res = blob_fn(
                        fpath,
                        root_swarm_id,
                        kind=kind,
                        name=rel,
                        db_path=db_file_str or None,
                        owner_session=owner_sess,
                    )
                    if isinstance(b_res, dict):
                        blob_uri = str(b_res.get("uri") or "")
                        blob_sha = str(b_res.get("sha256") or "")
                        blob_mime = str(b_res.get("mime") or "")
                        blob_bytes = int(b_res.get("bytes") or blob_bytes)
            if callable(art_fn) and conn is not None:
                with contextlib.suppress(Exception):
                    meta_obj: dict[str, Any] = {"rel_path": rel, "worktree_handback": True}
                    if blob_uri:
                        meta_obj["uri"] = blob_uri
                    if blob_sha:
                        meta_obj["sha256"] = blob_sha
                    if blob_mime:
                        meta_obj["mime"] = blob_mime
                    a_res = art_fn(
                        conn,
                        scope_id,
                        lane_name,
                        rel,
                        type_value=kind,
                        meta=meta_obj,
                        step_id=int(step_id),
                        mime_type=blob_mime,
                        byte_size=blob_bytes,
                        sha256=blob_sha,
                        uri=blob_uri,
                    )
                    art_id = int((a_res or {}).get("id") or 0)
        collected.append(
            {
                "rel_path": rel,
                "artifact_id": art_id,
                "uri": blob_uri,
                "sha256": blob_sha,
                "mime": blob_mime,
                "size": int(st.st_size),
                "mtime": float(st.st_mtime),
            }
        )

    if collected and conn is not None and step_id:
        merged_map = dict(prev_entries)
        for item in collected:
            merged_map[item["rel_path"]] = item
        with contextlib.suppress(Exception):
            _update_step_packet(conn, scope_id, int(step_id), {"handback_files": list(merged_map.values())})
    return collected


def _collect_scope_worktree_handbacks(conn: Any, scope_id: str, *, project_root: str = "") -> list[dict[str, Any]]:
    """Harvest deliverables from all active/submitted/stopped worktrees in scope_id before cleanup."""
    if conn is None or not scope_id:
        return []
    seen_wts: set[str] = set()
    harvested: list[dict[str, Any]] = []
    steps = _steps_in_scope(conn, scope_id)
    roster = _bus.roster_list(conn, scope_id) if hasattr(_bus, "roster_list") else []
    roster_wt = {
        str(r.get("child_session") or ""): str(r.get("worktree_path") or "").strip()
        for r in roster
        if str(r.get("worktree_path") or "").strip()
    }
    for st in steps:
        pkt = _json_loads(st.get("work_packet_json"), {})
        cs = str(st.get("child_session") or "")
        wt_p = str(pkt.get("worktree_path") or roster_wt.get(cs) or "").strip()
        if not wt_p or not os.path.isdir(wt_p):
            continue
        wt_k = _path_utils.norm_case_key(wt_p)
        if wt_k in seen_wts:
            continue
        seen_wts.add(wt_k)
        lane = str(st.get("lane_key") or st.get("name") or cs or f"step-{st.get('step_id')}")
        harvested.extend(
            collect_worktree_handback_files(
                conn,
                scope_id,
                int(st.get("step_id") or 0),
                lane,
                wt_p,
                float(st.get("started_ts") or 0.0),
                project_root=project_root,
                base_sha=str(pkt.get("base_sha") or ""),
            )
        )
    for r in roster:
        wt_p = str(r.get("worktree_path") or "").strip()
        if not wt_p or not os.path.isdir(wt_p):
            continue
        wt_k = _path_utils.norm_case_key(wt_p)
        if wt_k in seen_wts:
            continue
        seen_wts.add(wt_k)
        lane = str(r.get("role_name") or r.get("child_session") or "lane")
        harvested.extend(
            collect_worktree_handback_files(
                conn,
                scope_id,
                0,
                lane,
                wt_p,
                float(r.get("started_ts") or 0.0),
                project_root=project_root,
            )
        )
    return harvested


def _ref_exists(repo_root: str, branch: str) -> bool:
    proc = _run_git(repo_root, ["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"])
    return proc.returncode == 0


def _is_ancestor(repo_root: str, ancestor: str, descendant: str = "HEAD") -> bool:
    proc = _run_git(repo_root, ["merge-base", "--is-ancestor", ancestor, descendant])
    return proc.returncode == 0


def _rows_conflict_files(row: dict[str, Any]) -> list[str]:
    raw = row.get("conflict_files")
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x or "").strip()]
    return _json_loads(row.get("conflict_files_json"), []) or []


def _integration_candidates(c: Any, scope_id: str, rows: list[dict[str, Any]], proj: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Lane branches to integrate plus rows already marked conflicted, and refs that vanished."""
    candidates: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    missing: list[str] = []
    seen: set[str] = set()
    for r in rows:
        st = str(r.get("state") or "").strip().lower()
        br = str(r.get("branch_name") or "").strip()
        if not br or br in seen:
            continue
        if not _ref_exists(proj, br):
            missing.append(br)
            continue
        seen.add(br)
        item = {
            "queue_id": int(r.get("id") or 0),
            "branch_name": br,
            "lane_name": str(r.get("lane_name") or ""),
            "step_id": int(r.get("step_id") or 0),
            "state": st,
            "conflict_files": _rows_conflict_files(r),
        }
        if st in ("conflict", "commit_failed", "abandoned", "dropped", "cancelled"):
            blocked.append(item)
        else:
            candidates.append(item)
    # Metadata fallback: a lane whose step packet records a branch but that never reached the
    # (now legacy) merge queue still integrates through plain git.
    with contextlib.suppress(Exception):
        for st_row in _steps_in_scope(c, scope_id):
            pkt = _json_loads(st_row.get("work_packet_json"), {})
            br = str(pkt.get("branch_name") or "").strip()
            if not br or br in seen:
                continue
            if not _ref_exists(proj, br):
                missing.append(br)
                continue
            seen.add(br)
            candidates.append(
                {
                    "queue_id": 0,
                    "branch_name": br,
                    "lane_name": str(st_row.get("lane_key") or st_row.get("name") or ""),
                    "step_id": int(st_row.get("step_id") or 0),
                    "state": "metadata",
                    "base_sha": str(pkt.get("base_sha") or ""),
                }
            )
    return candidates, blocked, missing


def _ensure_integrate_worktree(proj: str, int_wt: str, int_branch: str, base_sha: str) -> tuple[bool, str, str]:
    """Create/reuse the native integrate worktree; repair stale locks/admin entries once.

    Returns ``(ok, error, worktree_path)``. Git's own registration wins: if the integrate branch is
    already checked out in another worktree, that worktree is adopted instead of failing.
    """
    registered = _registered_worktree_for_branch(proj, int_branch)
    if registered and _git_worktree_is_healthy(registered):
        sub = _ensure_submodules(registered)
        return (True, "", registered) if sub.get("ok") else (False, f"submodule init failed: {sub.get('error')}", registered)
    if _git_worktree_is_healthy(int_wt):
        sub = _ensure_submodules(int_wt)
        return (True, "", int_wt) if sub.get("ok") else (False, f"submodule init failed: {sub.get('error')}", int_wt)
    if os.path.isdir(int_wt):
        _run_git(proj, ["worktree", "prune"])
        if not _git_worktree_is_healthy(int_wt):
            _remove_worktree_dir_force(int_wt)
    chk = _run_git(proj, ["rev-parse", "--verify", int_branch])
    if chk.returncode != 0:
        br = _run_git(proj, ["branch", int_branch, base_sha or "HEAD"])
        if br.returncode != 0:
            return False, (br.stderr or br.stdout or "git branch integrate failed").strip()[:300], ""
    add = _add_worktree_native(proj, int_wt, int_wt, int_branch)
    if add.returncode != 0:
        adopted = _registered_worktree_for_branch(proj, int_branch)
        if adopted and _git_worktree_is_healthy(adopted):
            return True, "", adopted
        return False, (add.stderr or add.stdout or "git worktree add integrate failed").strip()[:300], ""
    sub = _ensure_submodules(int_wt)
    if not sub.get("ok"):
        return False, f"submodule init failed: {sub.get('error')}", int_wt
    return True, "", int_wt


def _project_dirty_paths(proj: str) -> set[str]:
    dirty: set[str] = set()
    st_p = _run_git(proj, ["status", "--porcelain=v1", "-z", "-uall"], text=False)
    if st_p.returncode == 0 and st_p.stdout:
        toks = st_p.stdout.decode("utf-8", errors="replace").split("\x00")
        ti = 0
        while ti < len(toks):
            item = toks[ti]
            ti += 1
            if len(item) < 4:
                continue
            xy = item[:2]
            rel = item[3:].replace("\\", "/").lstrip("./")
            if "R" in xy or "C" in xy:
                ti += 1
            if rel:
                dirty.add(rel)
    return dirty


def _post_human_overlap_escalation(
    conn: Any,
    scope_id: str,
    project_root: str,
    overlap: list[str],
    int_branch: str,
) -> bool:
    """Pin a ``needs_you`` when a swarm delta and the human's dirty bytes share a file.

    Escalation is the *only* thing a true file overlap does: no lane branch is rewritten, no
    uncommitted human work is clobbered. Deduped per (scope, branch) so repeated close attempts do
    not flood the board.
    """
    post_fn = getattr(_bus, "post_msg", None)
    if not callable(post_fn) or not scope_id or not overlap:
        return False
    marker = f"human_edit_overlap:{int_branch}"
    body = (
        f"{marker}: your uncommitted edits overlap the swarm delta in {project_root!r} at "
        f"{', '.join(overlap[:6])}. Nothing was merged, staged or overwritten — the lane branches "
        f"are intact and will fast-forward once those files are committed, stashed or moved aside."
    )
    try:
        row = conn.execute(
            "SELECT 1 FROM messages WHERE scope_id=? AND kind='need_decision' AND body LIKE ? "
            "AND (resolved_ts IS NULL OR resolved_ts=0) LIMIT 1",
            (scope_id, marker + "%"),
        ).fetchone()
        if row is not None:
            return False
        sc_row = _bus.scope_get(conn, scope_id) or {}
        owner = str(sc_row.get("owner_session") or "").strip() or "swarm-guard"
        post_fn(conn, scope_id, owner, "swarm-guard", "need_decision", body, urgency="high", pin=True)
        logger.debug("human/swarm overlap escalated for %s: %s", scope_id, overlap[:6])
        return True
    except Exception as exc:
        logger.debug("human overlap escalation skipped for %s: %s", scope_id, exc)
        return False


def integrate_scope_worktrees(
    store: Any,
    scope_id: str,
    *,
    bus_root: str = "",
    project_root: str = "",
) -> dict[str, Any]:
    """Integrate verified lane branches into ``project_root`` with native ``git merge``.

    Truth comes from git, not from queue state: every recorded lane branch is checked against
    ``project_root`` HEAD, merged onto ``swarm/<scope>/integrate`` with plain git, and the queue
    rows are updated to ``applied`` only after the integrate branch actually lands. Conflicts are
    returned with ``conflict_files`` and leave the worktrees/branches in place. No worktree,
    branch, or queue row is deleted here.
    """
    c = getattr(store, "conn", None) or (store if hasattr(store, "execute") else None)
    close_c = False
    if c is None and isinstance(store, (str, os.PathLike)):
        c = _bus.connect(str(store))
        close_c = True
    if c is None:
        return {"ok": False, "error": "no store connection for integrate_scope_worktrees", "error_code": "no_store"}
    try:
        proj = str(_path_utils.norm_abs_path(project_root)) if project_root else ""
        if not proj:
            sc_row = _bus.scope_get(c, scope_id) or {}
            lp = _json_loads(sc_row.get("loop_spec_json"), {})
            raw_proj = str((lp.get("project_root") or lp.get("cwd") or "") if isinstance(lp, dict) else "").strip()
            proj = str(_path_utils.norm_abs_path(raw_proj)) if raw_proj else ""

        _collect_scope_worktree_handbacks(c, scope_id, project_root=proj)

        mq_list = getattr(_bus, "merge_queue_list", None)
        mq_upd = getattr(_bus, "merge_queue_update", None)
        mq_enq = getattr(_bus, "merge_queue_enqueue", None)
        sc_slug = _safe_wt_slug(scope_id, "scope")
        int_branch = f"swarm/{sc_slug}/integrate"
        base_out: dict[str, Any] = {
            "ok": True,
            "scope_id": scope_id,
            "integrate_branch": int_branch,
            "merged": [],
            "conflicts": [],
            "applied": False,
            "apply_method": "",
            "mirrored_handback_count": 0,
            "needs_refinery": False,
            "landed_count": 0,
            "candidate_count": 0,
        }
        if not callable(mq_list):
            base_out["note"] = "merge_queue unavailable"
            return base_out
        if not (proj and os.path.isdir(proj)):
            base_out["note"] = "no project root"
            return base_out
        in_repo = _run_git(proj, ["rev-parse", "--is-inside-work-tree"])
        if in_repo.returncode != 0 or str(in_repo.stdout or "").strip().lower() != "true":
            base_out["note"] = "project root is not a git repository"
            return base_out

        b_root = str(_path_utils.norm_abs_path(bus_root)) if bus_root else ""
        if not b_root:
            with contextlib.suppress(Exception):
                db_p = str(c.execute("PRAGMA database_list").fetchone()[2] or "")
                if db_p and db_p != ":memory:":
                    b_root = str(os.path.dirname(os.path.abspath(db_p)))
        int_wt, int_hashed = _worktree_dir_for_lane(b_root, scope_id, "_integrate") if b_root else ("", False)
        rows = list(mq_list(c, scope_id, limit=200) or [])
        candidates, blocked, missing_refs = _integration_candidates(c, scope_id, rows, proj)

        merged: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        applied = False
        apply_method = ""
        apply_error = ""
        apply_conflict_files: list[str] = []
        human_edit_paths: list[str] = []
        human_overlap: list[str] = []
        stale_lock_reaped = False

        try:
            with _git_repo_lock(proj):
                # Rows that previously conflicted but whose branch is now an ancestor are landed.
                for item in list(blocked):
                    if _is_ancestor(proj, item["branch_name"]):
                        blocked.remove(item)
                        if item.get("queue_id") and callable(mq_upd):
                            mq_upd(c, int(item["queue_id"]), state="applied", resolution_summary="Landed on project_root (already an ancestor)")
                        item["state"] = "applied"
                        merged.append({**item, "landed": True})
                for item in blocked:
                    conflicts.append(
                        {
                            "queue_id": item.get("queue_id", 0),
                            "branch_name": item["branch_name"],
                            "lane_name": item.get("lane_name", ""),
                            "conflict_files": item.get("conflict_files") or [],
                            "state": item.get("state") or "conflict",
                        }
                    )

                landed_now: list[dict[str, Any]] = []
                pending: list[dict[str, Any]] = []
                for item in candidates:
                    if _is_ancestor(proj, item["branch_name"]):
                        landed_now.append(item)
                    else:
                        pending.append(item)

                if pending and int_wt:
                    os.makedirs(os.path.dirname(int_wt), exist_ok=True)
                    int_ok, int_err, int_wt_eff = _ensure_integrate_worktree(proj, int_wt, int_branch, "")
                    if not int_ok:
                        apply_error = int_err or "integrate worktree unavailable"
                    else:
                        int_wt = int_wt_eff or int_wt
                        if int_hashed:
                            _write_wt_sidecar(int_wt, scope_id, "_integrate", int_branch)
                        id_args = _git_identity_fallback_args(int_wt)
                        for item in pending:
                            br = item["branch_name"]
                            mp = _run_git(int_wt, [*id_args, "merge", "--no-edit", br])
                            if mp.returncode != 0:
                                m_err = str(mp.stderr or mp.stdout or "")
                                if _git_error_is_lock_contention(m_err):
                                    reap = _reap_stale_index_lock(int_wt, force=True)
                                    if reap.get("reaped"):
                                        stale_lock_reaped = True
                                        mp = _run_git(int_wt, [*id_args, "merge", "--no-edit", br])
                            if mp.returncode == 0:
                                merged.append({**item, "landed": False})
                                continue
                            cf = _run_git(int_wt, ["diff", "--name-only", "--diff-filter=U"])
                            cfiles = [ln.strip() for ln in (cf.stdout or "").splitlines() if ln.strip()]
                            _run_git(int_wt, ["merge", "--abort"])
                            if item.get("queue_id") and callable(mq_upd):
                                mq_upd(
                                    c,
                                    int(item["queue_id"]),
                                    state="conflict",
                                    conflict_files=cfiles,
                                    resolution_summary=f"Conflict merging {br} onto {int_branch} (native git merge)",
                                )
                            merged.append({**item, "landed": False, "state": "conflict", "conflict_files": cfiles})
                            conflicts.append(
                                {
                                    "queue_id": item.get("queue_id", 0),
                                    "branch_name": br,
                                    "lane_name": item.get("lane_name", ""),
                                    "conflict_files": cfiles,
                                }
                            )

                # Apply only when every candidate merged and no conflict remains (all-or-nothing).
                if not conflicts and not apply_error and (landed_now or pending):
                    chk_int = _run_git(proj, ["rev-parse", "--verify", int_branch])
                    if chk_int.returncode != 0:
                        apply_error = "integrate branch missing"
                    elif _is_ancestor(proj, int_branch):
                        applied = True
                        apply_method = "already_up_to_date"
                    else:
                        dirty_set = _project_dirty_paths(proj)
                        dirty_owner = _root_latch_mod().classify_dirty_paths(
                            c, scope_id, dirty_set, project_root=proj
                        )
                        # Human co-editing (Wave 1.2): a dirty project-root path that no lane leases
                        # is the operator's uncommitted work, not a reason to reject the whole repo.
                        human_dirty = set(dirty_owner["human"]) | set(dirty_owner["unknown"])
                        human_edit_paths = sorted(human_dirty)
                        diff_int = _run_git(proj, ["diff", "--name-only", "-z", f"HEAD...{int_branch}"], text=False)
                        int_changed = {
                            p.replace("\\", "/").lstrip("./")
                            for p in (diff_int.stdout or b"").decode("utf-8", errors="replace").split("\x00")
                            if p.strip()
                        }
                        overlapping = sorted(dirty_set & int_changed)
                        if overlapping:
                            # Only a true file-level overlap escalates: the same path has both the
                            # human's uncommitted bytes and a swarm delta, so neither side can land
                            # without losing the other.
                            apply_error = "dirty_project_root_conflict"
                            apply_conflict_files = overlapping
                            human_overlap = [p for p in overlapping if p in human_dirty]
                            conflicts.append(
                                {
                                    "queue_id": 0,
                                    "branch_name": int_branch,
                                    "lane_name": "project_root",
                                    "conflict_files": overlapping,
                                    "edited_by": _root_latch_mod().HUMAN_HOLDER,
                                    "human_overlap": human_overlap,
                                    "error": "project_root has uncommitted changes overlapping integrated files",
                                }
                            )
                            _post_human_overlap_escalation(c, scope_id, proj, overlapping, int_branch)
                        else:
                            ff = _run_git(proj, ["merge", "--ff-only", int_branch])
                            if ff.returncode == 0:
                                applied = True
                                apply_method = "ff-only"
                            else:
                                proj_id = _git_identity_fallback_args(proj)
                                mg = _run_git(proj, [*proj_id, "merge", "--no-edit", int_branch])
                                if mg.returncode == 0:
                                    applied = True
                                    apply_method = "merge"
                                else:
                                    if _git_error_is_lock_contention(str(mg.stderr or mg.stdout or "")):
                                        if _reap_stale_index_lock(proj, force=True).get("reaped"):
                                            stale_lock_reaped = True
                                            mg = _run_git(proj, [*proj_id, "merge", "--no-edit", int_branch])
                                            if mg.returncode == 0:
                                                applied = True
                                                apply_method = "merge"
                                    if not applied:
                                        cf_p = _run_git(proj, ["diff", "--name-only", "--diff-filter=U"])
                                        cfiles_p = [ln.strip() for ln in (cf_p.stdout or "").splitlines() if ln.strip()]
                                        _run_git(proj, ["merge", "--abort"])
                                        apply_error = (mg.stderr or mg.stdout or "git merge integrate into project_root failed").strip()[:300]
                                        apply_conflict_files = cfiles_p
                                        conflicts.append(
                                            {
                                                "queue_id": 0,
                                                "branch_name": int_branch,
                                                "lane_name": "project_root",
                                                "conflict_files": cfiles_p,
                                                "error": apply_error,
                                            }
                                        )

                head_sha = str(_run_git(proj, ["rev-parse", "HEAD"]).stdout or "").strip()
                landed_branches = [it["branch_name"] for it in [*landed_now, *pending] if _is_ancestor(proj, it["branch_name"])]
                landed_set = set(landed_branches)
                for item in landed_now:
                    merged.append({**item, "landed": True})
                for item in merged:
                    if item["branch_name"] not in landed_set:
                        continue
                    item["landed"] = True
                    if item.get("queue_id") and callable(mq_upd):
                        mq_upd(
                            c,
                            int(item["queue_id"]),
                            state="applied",
                            resolution_summary=f"Landed on project_root via {apply_method or 'existing'} at {head_sha[:12]}",
                        )
                # No row may keep claiming success when the apply was skipped or failed.
                if not applied:
                    for item in merged:
                        if item.get("queue_id") and callable(mq_upd) and item["branch_name"] not in landed_set:
                            mq_upd(
                                c,
                                int(item["queue_id"]),
                                state="merged",
                                resolution_summary=(
                                    f"Merged onto {int_branch} but NOT landed on project_root"
                                    + (f": {apply_error}" if apply_error else " (apply skipped)")
                                )[:2000],
                            )
                # Record metadata-only lanes that were never queued so the board can see them.
                if applied and callable(mq_enq):
                    for item in candidates:
                        if item.get("queue_id") or not item.get("step_id"):
                            continue
                        if item["branch_name"] in landed_set:
                            with contextlib.suppress(Exception):
                                mq_enq(
                                    c,
                                    scope_id,
                                    int(item["step_id"]),
                                    str(item.get("lane_name") or item["branch_name"]),
                                    item["branch_name"],
                                    str(item.get("base_sha") or ""),
                                    state="applied",
                                )
                landed_count = len(landed_set)
                candidate_count = len(candidates)
                unlanded = [it["branch_name"] for it in candidates if it["branch_name"] not in landed_set]
                out = {
                    **base_out,
                    "merged": merged,
                    "conflicts": conflicts,
                    "applied": applied,
                    "apply_method": apply_method,
                    "needs_refinery": bool(conflicts),
                    "landed_count": landed_count,
                    "candidate_count": candidate_count,
                    "unlanded": unlanded,
                    "missing_branches": missing_refs,
                    "integrate_worktree": str(int_wt) if int_wt else "",
                    "human_edit_paths": human_edit_paths,
                    "human_overlap": human_overlap,
                }
                if stale_lock_reaped:
                    out["stale_index_lock_reaped"] = True
                if apply_error:
                    out["apply_error"] = apply_error
                    out["error_code"] = "dirty_project_root_conflict" if apply_error == "dirty_project_root_conflict" else "integration_failed"
                if apply_conflict_files:
                    out["conflict_files"] = apply_conflict_files
                if conflicts:
                    agg: list[str] = []
                    for cf_item in conflicts:
                        for fp in cf_item.get("conflict_files") or []:
                            if fp not in agg:
                                agg.append(fp)
                    out["conflict_files"] = agg or out.get("conflict_files", [])
                    out.setdefault("error_code", "integration_conflict")
                if candidate_count and landed_count < candidate_count:
                    out.setdefault("error_code", "integration_unlanded")
                out["ok"] = bool(not conflicts and not apply_error and landed_count == candidate_count)
                return out
        except TimeoutError as exc:
            out = {**base_out, "ok": False, "error_code": "repo_lock_stale", "error": str(exc)}
            return out
    finally:
        if close_c and c is not None:
            with contextlib.suppress(Exception):
                c.close()

