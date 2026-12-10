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
)
from .work_packet import _step_fetch, _steps_in_scope, _update_step_packet
from .worktrees_git import (
    _HANDBACK_DEFAULT_MAX_BYTES,
    _HANDBACK_SKIP_DIRS,
    _classify_handback_kind,
    _git_identity_fallback_args,
    _git_repo_lock,
    _handback_skip_rel,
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


def integrate_scope_worktrees(
    store: Any,
    scope_id: str,
    *,
    bus_root: str = "",
    project_root: str = "",
) -> dict[str, Any]:
    """Harvest CAS handbacks, drain merge_queue onto integrate branch under repo lock, and cleanly apply to project_root."""
    c = getattr(store, "conn", None) or (store if hasattr(store, "execute") else None)
    close_c = False
    if c is None and isinstance(store, (str, os.PathLike)):
        c = _bus.connect(str(store))
        close_c = True
    if c is None:
        return {"ok": False, "error": "no store connection for integrate_scope_worktrees"}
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
        if not callable(mq_list):
            return {"ok": True, "scope_id": scope_id, "merged": [], "conflicts": [], "note": "merge_queue unavailable"}
        rows = list(mq_list(c, scope_id, limit=200) or [])
        queued = [r for r in rows if str(r.get("state") or "").lower() in ("queued", "pending")]
        existing_conflicts = [r for r in rows if str(r.get("state") or "").lower() == "conflict"]
        sc_slug = _safe_wt_slug(scope_id, "scope")
        int_branch = f"swarm/{sc_slug}/integrate"
        b_root = str(_path_utils.norm_abs_path(bus_root)) if bus_root else ""
        if not b_root:
            with contextlib.suppress(Exception):
                db_p = str(c.execute("PRAGMA database_list").fetchone()[2] or "")
                if db_p and db_p != ":memory:":
                    b_root = str(os.path.dirname(os.path.abspath(db_p)))
        int_wt, int_hashed = _worktree_dir_for_lane(b_root, scope_id, "_integrate") if b_root else ("", False)
        merged: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = list(existing_conflicts)
        applied = False
        apply_method = ""
        apply_error = ""
        apply_conflict_files: list[str] = []

        if proj and os.path.isdir(proj):
            with _git_repo_lock(proj):
                if queued and int_wt:
                    os.makedirs(os.path.dirname(int_wt), exist_ok=True)
                    if not os.path.isdir(int_wt):
                        chk = _run_git(proj, ["rev-parse", "--verify", int_branch])
                        if chk.returncode != 0:
                            _run_git(proj, ["branch", int_branch, "HEAD"])
                        _run_git(proj, ["worktree", "add", int_wt, int_branch])
                    if int_hashed:
                        _write_wt_sidecar(int_wt, scope_id, "_integrate", int_branch)
                    id_args = _git_identity_fallback_args(int_wt)
                    for qr in queued:
                        qid = int(qr.get("id") or 0)
                        br = str(qr.get("branch_name") or "").strip()
                        if not br:
                            continue
                        mp = _run_git(int_wt, [*id_args, "merge", "--no-edit", br])
                        if mp.returncode == 0:
                            if qid and callable(mq_upd):
                                mq_upd(c, qid, state="merged", resolution_summary=f"Auto-integrated {br} onto {int_branch}")
                            merged.append({"queue_id": qid, "branch_name": br, "lane_name": qr.get("lane_name")})
                        else:
                            cf = _run_git(int_wt, ["diff", "--name-only", "--diff-filter=U"])
                            cfiles = [ln.strip() for ln in (cf.stdout or "").splitlines() if ln.strip()]
                            _run_git(int_wt, ["merge", "--abort"])
                            if qid and callable(mq_upd):
                                mq_upd(c, qid, state="conflict", conflict_files=cfiles, resolution_summary=f"Conflict integrating {br}")
                            conflicts.append({"queue_id": qid, "branch_name": br, "lane_name": qr.get("lane_name"), "conflict_files": cfiles})

                # Cleanly apply verified integrate branch back to project_root ONLY when zero conflicts exist.
                if not conflicts:
                    chk_int = _run_git(proj, ["rev-parse", "--verify", int_branch])
                    if chk_int.returncode == 0:
                        anc_chk = _run_git(proj, ["merge-base", "--is-ancestor", int_branch, "HEAD"])
                        if anc_chk.returncode == 0:
                            applied = True
                            apply_method = "already_up_to_date"
                        else:
                            # Detect dirty working-tree edits overlapping files modified by int_branch.
                            dirty_set: set[str] = set()
                            st_p = _run_git(proj, ["status", "--porcelain=v1", "-z", "-uall"], text=False)
                            if st_p.returncode == 0 and st_p.stdout:
                                toks = st_p.stdout.decode("utf-8", errors="replace").split("\x00")
                                ti = 0
                                while ti < len(toks):
                                    t_item = toks[ti]
                                    ti += 1
                                    if len(t_item) < 4:
                                        continue
                                    txy = t_item[:2]
                                    trel = t_item[3:].replace("\\", "/").lstrip("./")
                                    if "R" in txy or "C" in txy:
                                        ti += 1
                                    if trel:
                                        dirty_set.add(trel)
                            diff_int = _run_git(proj, ["diff", "--name-only", "-z", f"HEAD...{int_branch}"], text=False)
                            int_changed = {
                                p.replace("\\", "/").lstrip("./")
                                for p in (diff_int.stdout or b"").decode("utf-8", errors="replace").split("\x00")
                                if p.strip()
                            }
                            overlapping_dirty = sorted(dirty_set & int_changed)
                            if overlapping_dirty:
                                apply_error = "dirty_project_root_conflict"
                                apply_conflict_files = overlapping_dirty
                                conflicts.append(
                                    {
                                        "queue_id": 0,
                                        "branch_name": int_branch,
                                        "lane_name": "project_root",
                                        "conflict_files": overlapping_dirty,
                                        "error": "project_root has uncommitted changes overlapping integrated files",
                                    }
                                )
                            else:
                                ff_proc = _run_git(proj, ["merge", "--ff-only", int_branch])
                                if ff_proc.returncode == 0:
                                    applied = True
                                    apply_method = "ff-only"
                                else:
                                    proj_id_args = _git_identity_fallback_args(proj)
                                    m3_proc = _run_git(proj, [*proj_id_args, "merge", "--no-edit", int_branch])
                                    if m3_proc.returncode == 0:
                                        applied = True
                                        apply_method = "merge"
                                    else:
                                        cf_p = _run_git(proj, ["diff", "--name-only", "--diff-filter=U"])
                                        cfiles_p = [ln.strip() for ln in (cf_p.stdout or "").splitlines() if ln.strip()]
                                        _run_git(proj, ["merge", "--abort"])
                                        apply_error = (m3_proc.stderr or m3_proc.stdout or "git merge integrate into project_root failed").strip()[:300]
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

        out: dict[str, Any] = {
            "ok": len(conflicts) == 0 and not apply_error,
            "scope_id": scope_id,
            "integrate_branch": int_branch,
            "merged": merged,
            "conflicts": conflicts,
            "applied": applied,
            "apply_method": apply_method,
            "mirrored_handback_count": 0,
            "needs_refinery": len(conflicts) > 0,
        }
        if apply_error:
            out["apply_error"] = apply_error
        if apply_conflict_files:
            out["conflict_files"] = apply_conflict_files
        return out
    finally:
        if close_c and c is not None:
            with contextlib.suppress(Exception):
                c.close()
