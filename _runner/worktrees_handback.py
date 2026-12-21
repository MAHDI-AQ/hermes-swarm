"""CAS worktree handback artifact collection and clean scope worktree integration."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import time
from typing import Any

from .state import (
    _bus,
    _db_write,
    _event_owner_for_scope,
    _json_loads,
    _path_utils,
    _read_config_value,
    logger,
)
from .work_packet import (
    _reopen_closing_scope,
    _step_fetch,
    _steps_in_scope,
    _update_step_packet,
    resolve_review_tree,
)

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
    _SECRET_INCLUDE_RE,
    _add_worktree_native,
    _apply_worktreeinclude,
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
    _unborn_head,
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


def _hydrate_inspection_deps(proj: str, wt_abs: str) -> list[str]:
    """Hydrate an inspection worktree with the project's dependency caches (never secrets).

    Reuses ``_apply_worktreeinclude`` from the builder path so secret filtering, symlink
    rejection, and test-env read-only protection stay identical (GIT-05).
    """
    hydrated: list[str] = []
    for dep_name in ("node_modules", ".venv"):
        src_dep = str(_path_utils.norm_abs_path(os.path.join(proj, dep_name)))
        dst_dep = str(_path_utils.norm_abs_path(os.path.join(wt_abs, dep_name)))
        if (
            os.path.isdir(src_dep)
            and not os.path.exists(dst_dep)
            and not _path_utils.has_reparse_or_symlink_ancestor(src_dep)
        ):
            with contextlib.suppress(Exception):
                if os.name == "nt":
                    mk = subprocess.run(
                        ["cmd", "/c", "mklink", "/J", dst_dep, src_dep],
                        capture_output=True,
                        check=False,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    if mk.returncode == 0 and os.path.exists(dst_dep):
                        hydrated.append(dep_name)
                else:
                    os.symlink(src_dep, dst_dep)
                    if os.path.exists(dst_dep):
                        hydrated.append(dep_name)
    with contextlib.suppress(Exception):
        inc = _apply_worktreeinclude(proj, wt_abs)
        if isinstance(inc, dict):
            hydrated.extend(str(x) for x in (inc.get("copied") or ()))
            hydrated.extend(str(x) for x in (inc.get("linked") or ()))
    return hydrated


def judge_worktree_path(bus_root: str, scope_id: str, judge_key: str) -> str:
    """Stable directory of a judge's inspection worktree (same layout as lane worktrees)."""
    wt_dir, _hashed = _judge_worktree_dir(bus_root, scope_id, judge_key)
    return str(wt_dir)


def _judge_worktree_dir(bus_root: str, scope_id: str, judge_key: str) -> tuple[str, bool]:
    lane_name = f"_judge_{_safe_wt_slug(judge_key, 'judge')}"
    return _worktree_dir_for_lane(bus_root, scope_id, lane_name)


def provision_judge_worktree(
    project_root: str,
    bus_root: str,
    scope_id: str,
    judge_key: str,
    *,
    target_ref: str = "",
    target_sha: str = "",
) -> dict[str, Any]:
    """Create/refresh a detached, read-only inspection worktree at the tree under review.

    ``git worktree add --detach <wt> <sha>`` keeps the reviewer on the candidate commit without
    ever creating or moving a ``swarm/<scope>/<lane>`` branch, so a judge can neither check out a
    writer's branch nor commit into one. Dependencies are hydrated for real test execution.
    Never raises; a non-git or unresolvable root returns ``ok=False`` with the fallback reason.
    """
    proj = str(_path_utils.norm_abs_path(project_root)) if str(project_root or "").strip() else ""
    if not proj or not os.path.isdir(proj):
        return {"ok": False, "mode": "project_root", "reason": "project_root directory missing"}
    b_root = str(_path_utils.norm_abs_path(bus_root)) if str(bus_root or "").strip() else ""
    if not b_root:
        return {"ok": False, "mode": "project_root", "reason": "no swarm bus root for a worktree"}
    try:
        chk = _run_git(proj, ["rev-parse", "--is-inside-work-tree"])
    except Exception as exc:
        return {"ok": False, "mode": "project_root", "reason": f"git unavailable: {exc}"}
    if chk.returncode != 0 or str(chk.stdout or "").strip().lower() != "true":
        return {"ok": False, "mode": "project_root", "reason": "not a git repository"}

    sha = ""
    for ref in (str(target_sha or "").strip(), str(target_ref or "").strip()):
        if not ref:
            continue
        cand = _run_git(proj, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
        if cand.returncode == 0 and str(cand.stdout or "").strip():
            sha = str(cand.stdout).strip()
            break
    if not sha:
        head = _run_git(proj, ["rev-parse", "HEAD"])
        sha = str(head.stdout or "").strip()
    if not sha:
        return {"ok": False, "mode": "project_root", "reason": "no inspectable commit (empty repository)"}

    wt_dir, is_hashed = _judge_worktree_dir(b_root, scope_id, judge_key)
    os.makedirs(os.path.dirname(wt_dir), exist_ok=True)
    reused = False
    if is_hashed:
        # Same sidecar as lane worktrees so scope cleanup can find a hashed inspection tree.
        _write_wt_sidecar(wt_dir, scope_id, f"_judge_{_safe_wt_slug(judge_key, 'judge')}", "")
    try:
        with _git_repo_lock(proj):
            if _git_worktree_is_healthy(wt_dir):
                reused = True
                cur = str(_run_git(wt_dir, ["rev-parse", "HEAD"]).stdout or "").strip()
                if cur != sha:
                    co = _run_git(wt_dir, ["checkout", "--detach", "--force", sha])
                    if co.returncode != 0:
                        # A worktree we cannot move is not usable as ground truth: rebuild it.
                        _remove_worktree_dir_force(wt_dir)
                        _run_git(proj, ["worktree", "prune"])
                        reused = False
            if not _git_worktree_is_healthy(wt_dir):
                if os.path.isdir(wt_dir):
                    _run_git(proj, ["worktree", "prune"])
                    if not _git_worktree_is_healthy(wt_dir):
                        _remove_worktree_dir_force(wt_dir)
                add = _add_worktree_native(proj, wt_dir, "--detach", wt_dir, sha)
                if add.returncode != 0:
                    return {
                        "ok": False,
                        "mode": "project_root",
                        "reason": (add.stderr or add.stdout or "git worktree add --detach failed").strip()[:300],
                    }
                reused = False
            _ensure_submodules(wt_dir)
    except TimeoutError as exc:
        return {"ok": False, "mode": "project_root", "reason": f"repo lock stale: {exc}"}
    except Exception as exc:
        return {"ok": False, "mode": "project_root", "reason": f"worktree provisioning failed: {exc}"}

    hydrated = _hydrate_inspection_deps(proj, wt_dir)
    return {
        "ok": True,
        "mode": "judge_worktree",
        "detached": True,
        "worktree_path": wt_dir.replace("\\", "/"),
        "candidate_sha": sha,
        "reused": reused,
        **( {"hydrated": hydrated} if hydrated else {}),
    }


def bind_judge_workspace(
    conn: Any,
    scope_id: str,
    *,
    lane_key: str,
    profile: Any,
    step: Any = None,
    packet: dict | None = None,
    project_root: str = "",
    bus_root: str = "",
    target_step_id: int = 0,
) -> dict[str, Any]:
    """One shared binding for cold spawn, warm reassignment, wake and judge dispatch.

    Resolves the tree under review (``resolve_review_tree``), provisions/refreshes the detached
    inspection worktree and returns the step-packet updates a launch needs: ``worktree_path``,
    ``cwd``/``workspace_root``, ``SWARM_WORKSPACE_ROOT`` in ``env``, the review Base/Candidate
    SHAs and the ``judge_worktree`` flag the packet compiler and guard read. Non-judges and
    write-capable roles are a no-op (``skipped``), and every failure is a typed dict, never an
    exception — a judge without a worktree still runs (against project_root) rather than failing
    its launch.
    """
    if not bool(getattr(profile, "can_judge", False)):
        return {"ok": False, "skipped": True, "reason": "role is not a judge"}
    step_row = _step_fetch(conn, scope_id, step) if isinstance(step, int) else dict(step or {})
    pkt = dict(packet if packet is not None else _json_loads((step_row or {}).get("work_packet_json"), {}))
    if target_step_id and not int(pkt.get("verify_of_step") or 0):
        pkt["verify_of_step"] = int(target_step_id)
        pkt["target_step_id"] = int(target_step_id)
    root = str(project_root or "").strip() or str(pkt.get("project_root") or "").strip()
    b_root = str(bus_root or "").strip()
    if not b_root:
        with contextlib.suppress(Exception):
            db_p = str(conn.execute("PRAGMA database_list").fetchone()[2] or "")
            if db_p and db_p != ":memory:":
                b_root = os.path.dirname(os.path.abspath(db_p))
    if not root or not b_root:
        return {"ok": False, "reason": "no project_root/bus_root to bind an inspection tree"}
    try:
        tree = resolve_review_tree(conn, scope_id, step_row or {}, pkt, project_root=root)
    except Exception as exc:
        return {"ok": False, "reason": f"review tree resolution failed: {exc}"}
    kind = str(tree.get("kind") or "")
    cand = str(tree.get("candidate_sha") or "").strip()
    if kind not in ("lane", "integrate") or not cand:
        # Nothing submitted to inspect yet: never pretend project_root is the candidate.
        return {"ok": False, "reason": tree.get("reason") or f"no candidate tree ({kind or 'none'})", "review_tree": tree}
    # One inspection tree per judge lane: a refresh (new candidate) moves it, it never accumulates
    # a directory per target step.
    judge_key = str(lane_key or "").strip() or "judge"
    prov = provision_judge_worktree(root, b_root, scope_id, judge_key, target_sha=cand)
    if not prov.get("ok"):
        return {"ok": False, "reason": prov.get("reason") or "judge worktree unavailable", "review_tree": tree}
    wt_path = str(prov.get("worktree_path") or "").strip()
    base = str(tree.get("base_sha") or "").strip()
    return {
        "ok": bool(wt_path),
        "mode": "judge_worktree",
        "worktree_path": wt_path,
        "candidate_sha": cand,
        "base_sha": base,
        "review_kind": kind,
        "review_branch": str(tree.get("branch") or ""),
        "target_step_id": int(tree.get("target_step_id") or target_step_id or 0),
        "review_tree": tree,
        "pkt_updates": {
            "worktree_path": wt_path,
            "cwd": wt_path,
            "workspace_root": wt_path,
            "env": {"SWARM_WORKSPACE_ROOT": wt_path},
            "base_sha": base,
            "judge_worktree": True,
            "review_tree": {
                "kind": kind,
                "branch": str(tree.get("branch") or ""),
                "base_sha": base,
                "candidate_sha": cand,
                "integrate_branch": str(tree.get("integrate_branch") or ""),
                "target_step_id": int(tree.get("target_step_id") or 0),
            },
        },
    }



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


# ── Wave 2.2 (VER-02): combined-tree verification before project_root is mutated ──

_INTEGRATION_TIMEOUT_DEFAULT_S = 600.0
_INTEGRATION_TIMEOUT_MIN_S = 5.0
_INTEGRATION_TIMEOUT_MAX_S = 1800.0
_TEST_RUNNER_NAMES = ("pytest", "npm_test", "vitest", "jest", "cargo", "go")
_NO_TESTS_MARKERS = (
    "no tests ran",
    "no tests collected",
    "collected 0 items",
    "no test files found",
    "no tests found",
    "0 passing",
    "tests: 0 total",
)


def _looks_like_no_tests(run: dict[str, Any], command: str) -> bool:
    """True when the runner found nothing to run, which proves nothing and blocks nothing.

    A repo with no collected tests is not a red combined tree: pytest exits 5, jest exits 1 with
    "No tests found". Blocking a close on that would make every test-less repo unclosable.
    """
    rc = int(run.get("returncode") or 0)
    if rc == 0:
        return False
    text = f"{run.get('stdout_tail') or ''}\n{run.get('stderr_tail') or ''}".lower()
    if any(marker in text for marker in _NO_TESTS_MARKERS):
        return True
    return rc == 5 and "pytest" in str(command or "").lower()


_MISSING_RUNNER_MODULES = ("pytest", "jest", "vitest", "mocha", "playwright", "tsc", "cargo", "go")


def _looks_like_runner_unavailable(run: dict[str, Any]) -> bool:
    """True when the runner itself could not start, so the run proves nothing about the tree.

    A missing interpreter/module is an environment gap (the agent must fix its toolchain), not
    evidence that the combined tree is broken, so it must never block project_root.
    """
    rc = int(run.get("returncode") or 0)
    if rc == 0:
        return False
    text = f"{run.get('stdout_tail') or ''}\n{run.get('stderr_tail') or ''}".lower()
    if "command not found" in text or "is not recognized as an internal or external command" in text:
        return True
    if "no module named" in text and any(name in text for name in _MISSING_RUNNER_MODULES):
        return True
    if "cannot find module" in text and any(name in text for name in _MISSING_RUNNER_MODULES):
        return True
    return "errno 2" in text and "no such file" in text


def _integration_timeout_s() -> float:
    """Bounded wall clock for the integration suite (same env knob as the oracle runner)."""
    raw = os.environ.get("HERMES_SWARM_ORACLE_TIMEOUT_S", "")
    try:
        value = float(raw) if str(raw).strip() else _INTEGRATION_TIMEOUT_DEFAULT_S
    except Exception:
        value = _INTEGRATION_TIMEOUT_DEFAULT_S
    return max(_INTEGRATION_TIMEOUT_MIN_S, min(_INTEGRATION_TIMEOUT_MAX_S, value))


def _scope_oracle_doc(conn: Any, scope_id: str) -> dict[str, Any]:
    row = None
    with contextlib.suppress(Exception):
        row = conn.execute(
            "SELECT oracle_manifest_json FROM scopes WHERE scope_id=?", (scope_id,)
        ).fetchone()
    doc = _json_loads((row["oracle_manifest_json"] if row is not None else "{}"), {})
    return doc if isinstance(doc, dict) else {}


def _bind_runner_interpreter(command: str, toolchain: dict[str, Any]) -> str:
    """Run a detected ``python -m …`` with the interpreter the preflight actually probed.

    The manifest records an absolute python (``binaries.python``) that has the runner importable;
    a bare ``python`` on PATH can be a different venv without it, which used to turn a healthy
    combined tree red with "No module named pytest".
    """
    cmd = str(command or "").strip()
    if not cmd:
        return cmd
    binaries = toolchain.get("binaries")
    py = str(toolchain.get("python") or (binaries.get("python") if isinstance(binaries, dict) else "") or "").strip()
    if not py:
        return cmd
    for prefix in ("python -m ", "python3 -m "):
        if cmd.startswith(prefix):
            return f'"{py}" -m {cmd[len(prefix):]}'
    return cmd


def _integration_test_command(conn: Any, scope_id: str, int_wt: str) -> dict[str, str]:
    """The scope's primary test command, read from ``oracle_manifest_json`` (preflight)."""
    doc = _scope_oracle_doc(conn, scope_id)
    raw_toolchain = doc.get("toolchain")
    toolchain: dict[str, Any] = raw_toolchain if isinstance(raw_toolchain, dict) else {}
    raw_details = toolchain.get("command_details")
    details: list[Any] = raw_details if isinstance(raw_details, list) else []
    for detail in details:
        entry = detail if isinstance(detail, dict) else {}
        name = str(entry.get("name") or "").strip()
        cmd = str(entry.get("command") or "").strip()
        if name in _TEST_RUNNER_NAMES and cmd:
            return {"command": _bind_runner_interpreter(cmd, toolchain), "source": f"oracle_manifest:{name}"}
    raw_cmds = toolchain.get("commands")
    for cmd in raw_cmds if isinstance(raw_cmds, list) else []:
        text = str(cmd or "").strip()
        if text:
            return {"command": _bind_runner_interpreter(text, toolchain), "source": "oracle_manifest:command"}
    if not toolchain:
        # Never probed for this scope: let the preflight look at the integrate tree itself, so the
        # detected runner matches the tree that is about to land.
        probe_fn = getattr(_bus, "oracle_manifest_commands", None)
        if callable(probe_fn):
            with contextlib.suppress(Exception):
                cmds = [str(c).strip() for c in (probe_fn(conn, scope_id, project_root=int_wt) or []) if str(c).strip()]
                if cmds:
                    fresh = _scope_oracle_doc(conn, scope_id)
                    raw_fresh = fresh.get("toolchain")
                    fresh_tc: dict[str, Any] = raw_fresh if isinstance(raw_fresh, dict) else {}
                    return {
                        "command": _bind_runner_interpreter(cmds[0], fresh_tc),
                        "source": "preflight:integrate_worktree",
                    }
    return {"command": "", "source": ""}


def _run_integration_command(command: str, cwd: str, timeout_s: float) -> dict[str, Any]:
    """Run the combined-tree suite once in *cwd*; bounded tails, never raises."""
    result: dict[str, Any] = {
        "ok": False,
        "command": command,
        "returncode": -1,
        "stdout_tail": "",
        "stderr_tail": "",
        "timed_out": False,
        "elapsed_ms": 0,
    }
    if not command or not cwd or not os.path.isdir(cwd):
        result["stderr_tail"] = "no runnable command or worktree"
        return result
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "PYTHONDONTWRITEBYTECODE": "1"}
    kwargs: dict[str, Any] = {
        "cwd": cwd,
        "capture_output": True,
        "text": True,
        "errors": "replace",
        "timeout": timeout_s,
        "env": env,
        "shell": True,
    }
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    started = time.monotonic()
    proc: Any = None
    try:
        proc = subprocess.run(command, **kwargs)
    except subprocess.TimeoutExpired as exc:
        result["timed_out"] = True
        result["stdout_tail"] = str(exc.stdout or "")[-4000:]
        result["stderr_tail"] = (str(exc.stderr or "") or f"timed out after {int(timeout_s)}s")[-4000:]
    except OSError as exc:
        result["stderr_tail"] = f"could not start: {exc}"[-4000:]
    except Exception as exc:
        result["stderr_tail"] = f"integration oracle error: {exc}"[-4000:]
    result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    if proc is not None:
        result["returncode"] = int(proc.returncode or 0)
        result["stdout_tail"] = str(proc.stdout or "")[-4000:]
        result["stderr_tail"] = str(proc.stderr or "")[-4000:]
        result["ok"] = result["returncode"] == 0
    return result


def _branch_new_commits(proj: str, branch: str) -> int:
    proc = _run_git(proj, ["rev-list", "--count", f"HEAD..{branch}"])
    try:
        return int(str(proc.stdout or "0").strip() or 0) if proc.returncode == 0 else 0
    except ValueError:
        return 0


def _lane_evidenced_tree_shas(conn: Any, scope_id: str, step_id: int, *, limit: int = 20) -> list[str]:
    if not step_id:
        return []
    rows: list[Any] = []
    with contextlib.suppress(Exception):
        rows = conn.execute(
            "SELECT git_tree_sha FROM artifacts WHERE scope_id=? AND step_id=? AND type='evidence'"
            " AND COALESCE(git_tree_sha, '')!='' ORDER BY id DESC LIMIT ?",
            (scope_id, int(step_id), int(limit)),
        ).fetchall()
    return [str((r["git_tree_sha"] if r is not None else "") or "").strip() for r in rows]


def _combined_tree_needs_run(
    conn: Any,
    scope_id: str,
    proj: str,
    int_wt: str,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    """Decide whether the merged integrate tree must be tested as a *combination*.

    A single lane whose tree was already verified at exactly this ``git_tree_sha`` needs no second
    run; two or more writer branches (or a tree no lane ever evidenced) must be proven together.
    """
    with_commits: list[str] = []
    for item in items:
        branch = str(item.get("branch_name") or "").strip()
        if branch and _branch_new_commits(proj, branch) > 0:
            with_commits.append(branch)
    if not with_commits:
        return {"run": False, "reason": "no_lane_commits", "branches": []}
    if len(with_commits) >= 2:
        return {"run": True, "reason": "multiple_writers", "branches": with_commits}
    tree_sha = ""
    with contextlib.suppress(Exception):
        tree_sha = str(_bus.compute_git_tree_sha(int_wt) or "").strip()
    lane_step_ids = [int(item.get("step_id") or 0) for item in items if str(item.get("branch_name") or "").strip() in with_commits]
    evidenced: list[str] = []
    for sid in lane_step_ids:
        evidenced.extend(_lane_evidenced_tree_shas(conn, scope_id, sid))
    if tree_sha and tree_sha in evidenced:
        return {"run": False, "reason": "single_lane_tree_already_evidenced", "branches": with_commits, "tree_sha": tree_sha}
    return {"run": True, "reason": "tree_differs_from_evidenced_lane", "branches": with_commits, "tree_sha": tree_sha}


def _record_integration_evidence(
    conn: Any,
    scope_id: str,
    *,
    ok: bool,
    command: str,
    returncode: int,
    stderr_tail: str,
    stdout_tail: str,
    tree_sha: str,
    commit_sha: str,
    int_branch: str,
    branches: list[str],
    reason: str = "",
    elapsed_ms: int = 0,
) -> int:
    """Persist one ``integration_evidence`` artifact bound to the integrate tree's fingerprint."""
    art_fn = getattr(_bus, "artifact_add", None)
    if not callable(art_fn):
        return 0
    max_body = int(getattr(_bus, "MAX_ARTIFACT_BODY", 100_000) or 100_000)
    body = f"$ {command or '(none)'}\nexit={int(returncode)}" + (f"\n{stderr_tail}" if stderr_tail else "")
    meta = {
        "kind": "integration_evidence",
        "ok": bool(ok),
        "command": str(command or ""),
        "returncode": int(returncode),
        "stderr_tail": str(stderr_tail or "")[:2000],
        "stdout_tail": str(stdout_tail or "")[:1000],
        "integration_branch": str(int_branch or ""),
        "integrate_commit_sha": str(commit_sha or ""),
        "candidate_branches": list(branches),
        "verified_tree_sha": str(tree_sha or ""),
        "reason": str(reason or ""),
        "elapsed_ms": int(elapsed_ms or 0),
    }
    name = f"integration-evidence-{(commit_sha or tree_sha or 'tree')[:12]}"
    with contextlib.suppress(Exception):
        art = art_fn(
            conn,
            scope_id,
            "integration-gate",
            name,
            type_value="evidence",
            body=body[:max_body],
            meta=meta,
            git_tree_sha=str(tree_sha or ""),
        )
        return int((art or {}).get("id") or 0)
    return 0


def verify_integrate_tree(
    conn: Any,
    scope_id: str,
    proj: str,
    int_wt: str,
    int_branch: str,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    """Run the scope oracle inside the merged integrate worktree; record the evidence.

    Returns ``{"ran", "ok", "command", "returncode", "stderr_tail", ...}``. ``ran=False`` means
    nothing had to be proven (no lane commits, or the single lane's tree was already evidenced on
    exactly this tree) — the integration then proceeds unchanged.
    """
    decision = _combined_tree_needs_run(conn, scope_id, proj, int_wt, items)
    branches = list(decision.get("branches") or [])
    out: dict[str, Any] = {
        "ran": False,
        "ok": True,
        "command": "",
        "source": "",
        "returncode": 0,
        "stderr_tail": "",
        "stdout_tail": "",
        "branches": branches,
        "reason": str(decision.get("reason") or ""),
        "tree_sha": str(decision.get("tree_sha") or ""),
        "commit_sha": "",
        "artifact_id": 0,
        "elapsed_ms": 0,
    }
    if not decision.get("run"):
        return out
    commit_sha = str(_run_git(int_wt, ["rev-parse", "HEAD"]).stdout or "").strip()
    tree_sha = str(out.get("tree_sha") or "").strip()
    if not tree_sha:
        with contextlib.suppress(Exception):
            tree_sha = str(_bus.compute_git_tree_sha(int_wt) or "").strip()
    out["commit_sha"] = commit_sha
    out["tree_sha"] = tree_sha
    picked = _integration_test_command(conn, scope_id, int_wt)
    out["command"] = str(picked.get("command") or "")
    out["source"] = str(picked.get("source") or "")
    if not out["command"]:
        out["ran"] = False
        out["reason"] = f"{decision.get('reason') or 'unknown'}: no test command in the scope oracle"
        _record_integration_evidence(
            conn,
            scope_id,
            ok=True,
            command="",
            returncode=0,
            stderr_tail="",
            stdout_tail="",
            tree_sha=tree_sha,
            commit_sha=commit_sha,
            int_branch=int_branch,
            branches=branches,
            reason=out["reason"],
        )
        return out
    run = _run_integration_command(out["command"], int_wt, _integration_timeout_s())
    no_tests = (not run.get("ok")) and _looks_like_no_tests(run, out["command"])
    unavailable = (not run.get("ok")) and not no_tests and _looks_like_runner_unavailable(run)
    out.update(
        {
            "ran": not (no_tests or unavailable),
            "ok": bool(run.get("ok")) or no_tests or unavailable,
            "returncode": int(run.get("returncode") or 0),
            "stdout_tail": str(run.get("stdout_tail") or ""),
            "stderr_tail": str(run.get("stderr_tail") or ""),
            "elapsed_ms": int(run.get("elapsed_ms") or 0),
            "timed_out": bool(run.get("timed_out")),
        }
    )
    if no_tests:
        out["reason"] = f"{out.get('reason') or 'combined tree'}: runner collected no tests"
    elif unavailable:
        out["reason"] = f"{out.get('reason') or 'combined tree'}: runner unavailable in this environment"
        out["runner_unavailable"] = True
    out["artifact_id"] = _record_integration_evidence(
        conn,
        scope_id,
        ok=bool(out["ok"]),
        command=out["command"],
        returncode=out["returncode"],
        stderr_tail=out["stderr_tail"],
        stdout_tail=out["stdout_tail"],
        tree_sha=tree_sha,
        commit_sha=commit_sha,
        int_branch=int_branch,
        branches=branches,
        reason="" if out["ok"] else "combined-tree verification failed",
        elapsed_ms=out["elapsed_ms"],
    )
    with contextlib.suppress(Exception):
        _bus._publish_scope_event(
            conn,
            "integration.tested" if out["ok"] else "integration.test_failed",
            scope_id=scope_id,
            payload={
                "integration_branch": int_branch,
                "integrate_commit_sha": commit_sha,
                "ok": bool(out["ok"]),
                "command": out["command"][:200],
                "returncode": out["returncode"],
                "candidate_branches": branches[:8],
            },
        )
    return out


def _persist_integration_test_failure(conn: Any, scope_id: str, gate: dict[str, Any], int_branch: str = "") -> None:
    """Record ``integration_test_failed`` on the scope doc (command, returncode, stderr tail)."""
    payload = {
        "scope_id": scope_id,
        "command": str(gate.get("command") or "")[:400],
        "returncode": int(gate.get("returncode") or 0),
        "stderr_tail": str(gate.get("stderr_tail") or "")[:2000],
        "integration_branch": str(int_branch or ""),
        "integrate_commit_sha": str(gate.get("commit_sha") or ""),
        "candidate_branches": list(gate.get("branches") or [])[:12],
        "tree_sha": str(gate.get("tree_sha") or ""),
        "artifact_id": int(gate.get("artifact_id") or 0),
        "ts": round(time.time(), 3),
    }

    def _op() -> None:
        doc = _scope_oracle_doc(conn, scope_id)
        doc = dict(doc) if isinstance(doc, dict) else {}
        doc["integration_test_failed"] = payload
        conn.execute(
            "UPDATE scopes SET oracle_manifest_json=? WHERE scope_id=?",
            (json.dumps(doc, ensure_ascii=False), scope_id),
        )

    with contextlib.suppress(Exception):
        _db_write(conn, _op)


def _trigger_integration_repair(
    conn: Any,
    scope_id: str,
    int_branch: str,
    items: list[dict[str, Any]],
    gate: dict[str, Any],
) -> dict[str, Any]:
    """Reopen the scope and hand the failed combination to the existing @refinery → @verifier chain.

    The rows did merge onto ``swarm/<scope>/integrate``; they simply cannot land while the combined
    tree is red. Marking those rows ``conflict`` is what the conflict refinery seeds from, so the
    chain gets the lane goals, diffs and files without a second (divergent) code path.
    """
    upd = getattr(_bus, "merge_queue_update", None)
    summary = (
        f"Combined-tree verification failed on {int_branch}: {str(gate.get('command') or '')[:160]}"
        f" (exit {int(gate.get('returncode') or 0)}); not applied to project_root"
    )
    marked = 0
    for item in items:
        qid = int(item.get("queue_id") or 0)
        if not qid or not callable(upd):
            continue
        with contextlib.suppress(Exception):
            upd(conn, qid, state="conflict", resolution_summary=summary[:2000])
            marked += 1
    _reopen_closing_scope(conn, scope_id)
    chain: dict[str, Any] = {"ok": False, "reason": "refinery unavailable"}
    ref_fn = getattr(_bus, "ensure_conflict_refinery", None)
    if callable(ref_fn):
        with contextlib.suppress(Exception):
            chain = ref_fn(conn, scope_id, strict=True, integrate_branch=int_branch) or chain
    with contextlib.suppress(Exception):
        post_fn = getattr(_bus, "post_msg", None)
        if callable(post_fn):
            sc_row = _bus.scope_get(conn, scope_id) or {}
            owner = str(sc_row.get("owner_session") or "").strip() or "swarm-guard"
            post_fn(
                conn,
                scope_id,
                owner,
                "swarm-guard",
                "need_decision",
                (
                    f"integration_test_failed: the merged tree on {int_branch} failed "
                    f"`{str(gate.get('command') or '')[:160]}` (exit {int(gate.get('returncode') or 0)}). "
                    "project_root was NOT modified. The conflict refinery chain repairs the combination; "
                    f"tail: {str(gate.get('stderr_tail') or '')[-600:]}"
                ),
                urgency="high",
                pin=True,
            )
    return {"marked_conflict_rows": marked, "chain": chain}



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
        # Never silently truncate the merge queue at 200 entries on large swarms (GP7-07).
        rows = list(mq_list(c, scope_id, limit=10_000) or [])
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
                            conflicts.append(
                                {
                                    "queue_id": item.get("queue_id", 0),
                                    "branch_name": br,
                                    "lane_name": item.get("lane_name", ""),
                                    "conflict_files": cfiles,
                                }
                            )

                # Wave 2.2 (VER-02): prove the COMBINED tree inside the integrate worktree before
                # project_root is fast-forwarded. Two writers (or a tree no single lane evidenced)
                # must pass the scope's own oracle together, not just one lane at a time.
                gate_items = [*landed_now, *pending]
                combined_gate: dict[str, Any] = {}
                combined_failed = False
                gate_ready = bool(
                    not conflicts
                    and not apply_error
                    and int_wt
                    and os.path.isdir(int_wt)
                    and gate_items
                )

            # The suite runs OUTSIDE the repo lock on purpose: a multi-minute test run must never
            # starve another lane's worktree add / commit behind a 30 s lock timeout.
            gated_commit = ""
            if gate_ready:
                try:
                    combined_gate = verify_integrate_tree(
                        c, scope_id, proj, int_wt, int_branch, gate_items
                    )
                except Exception as gate_exc:
                    # GP7-02: never swallow a verifier crash and land untested code onto project_root.
                    logger.warning("verify_integrate_tree crashed for %s: %s", scope_id, gate_exc)
                    combined_gate = {
                        "ran": True,
                        "ok": False,
                        "reason": "verify_integrate_tree_error",
                        "stderr_tail": f"{type(gate_exc).__name__}: {gate_exc}"[:500],
                    }
                combined_failed = bool(
                    (combined_gate.get("ran") and not combined_gate.get("ok"))
                    or (combined_gate and combined_gate.get("ok") is False)
                )
                gated_commit = str(combined_gate.get("commit_sha") or "")

            with _git_repo_lock(proj):
                if gate_ready and gated_commit:
                    now_commit = str(_run_git(int_wt, ["rev-parse", "HEAD"]).stdout or "").strip()
                    if now_commit and now_commit != gated_commit:
                        # The integrate branch moved while the suite ran: that combination is not
                        # the one we just tested, so do not land it on that evidence.
                        combined_failed = True
                        combined_gate = {
                            **combined_gate,
                            "ok": False,
                            "reason": "integrate_branch_moved_during_gate",
                            "stderr_tail": (
                                "integrate branch advanced from "
                                f"{gated_commit[:12]} to {now_commit[:12]} while the combined-tree "
                                "suite ran; re-run the integration"
                            ),
                        }
                # Apply only when every candidate merged, no conflict remains and the combined
                # tree is green (all-or-nothing).
                if not conflicts and not apply_error and not combined_failed and (landed_now or pending):
                    chk_int = _run_git(proj, ["rev-parse", "--verify", int_branch])
                    is_unborn = False
                    with contextlib.suppress(Exception):
                        is_unborn = bool(_unborn_head(proj))
                    if chk_int.returncode != 0:
                        apply_error = "integrate branch missing"
                    elif (not is_unborn) and _is_ancestor(proj, int_branch):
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
                        if is_unborn:
                            diff_int = _run_git(proj, ["ls-tree", "-r", "--name-only", "-z", int_branch], text=False)
                            tracked_head: set[str] = set()
                        else:
                            diff_int = _run_git(proj, ["diff", "--name-only", "-z", f"HEAD...{int_branch}"], text=False)
                            ls_hd = _run_git(proj, ["ls-tree", "-r", "--name-only", "-z", "HEAD"], text=False)
                            tracked_head = {
                                p.replace("\\", "/").lstrip("./")
                                for p in (ls_hd.stdout or b"").decode("utf-8", errors="replace").split("\x00")
                                if p.strip()
                            }
                        int_changed = {
                            p.replace("\\", "/").lstrip("./")
                            for p in (diff_int.stdout or b"").decode("utf-8", errors="replace").split("\x00")
                            if p.strip()
                        }
                        # Case-insensitive overlap check on Windows + ignored-file clobber guard (GIT-09).
                        if os.name == "nt":
                            dirty_cmp = {p.lower(): p for p in dirty_set}
                            overlapping_set = {p for p in int_changed if p.lower() in dirty_cmp}
                            tracked_cmp = {p.lower() for p in tracked_head}
                        else:
                            overlapping_set = set(dirty_set & int_changed)
                            tracked_cmp = tracked_head
                        for rel_c in int_changed:
                            rel_key = rel_c.lower() if os.name == "nt" else rel_c
                            if (not is_unborn) and rel_key not in tracked_cmp and os.path.lexists(os.path.join(proj, rel_c)):
                                overlapping_set.add(rel_c)
                        overlapping = sorted(overlapping_set)
                        if overlapping:
                            # Only a true file-level overlap escalates: the same path has both the
                            # human's uncommitted/ignored bytes and a swarm delta, so neither side can land
                            # without losing the other.
                            apply_error = "dirty_project_root_conflict"
                            apply_conflict_files = overlapping
                            human_overlap = [
                                p for p in overlapping
                                if (p in human_dirty or (os.name == "nt" and any(p.lower() == h.lower() for h in human_dirty)))
                            ]
                            conflicts.append(
                                {
                                    "queue_id": 0,
                                    "branch_name": int_branch,
                                    "lane_name": "project_root",
                                    "conflict_files": overlapping,
                                    "edited_by": _root_latch_mod().HUMAN_HOLDER,
                                    "human_overlap": human_overlap,
                                    "error": "project_root has uncommitted/ignored changes overlapping integrated files",
                                }
                            )
                            _post_human_overlap_escalation(c, scope_id, proj, overlapping, int_branch)
                        elif is_unborn:
                            # Unborn HEAD integration (GIT-10): point HEAD's branch ref at int_branch
                            # and update the index/working tree without losing untouched user files.
                            sym = _run_git(proj, ["symbolic-ref", "--quiet", "HEAD"], timeout=10)
                            head_ref = str(sym.stdout or "").strip()
                            int_sha = str(chk_int.stdout or "").strip()
                            if head_ref and int_sha:
                                ur = _run_git(proj, ["update-ref", head_ref, int_sha], timeout=20)
                                rt = None
                                rt_exc: Exception | None = None
                                if ur.returncode == 0:
                                    try:
                                        rt = _run_git(proj, ["read-tree", "-u", "-m", int_sha], timeout=60)
                                    except Exception as exc:
                                        rt_exc = exc
                                else:
                                    rt = ur
                                if ur.returncode == 0 and rt is not None and rt.returncode == 0:
                                    applied = True
                                    apply_method = "unborn-init"
                                else:
                                    # GP7-08 / GW-07: roll back the unborn ref move if read-tree failed or raised.
                                    if ur.returncode == 0:
                                        try:
                                            rb = _run_git(proj, ["update-ref", "-d", head_ref, int_sha], timeout=20)
                                            if rb.returncode != 0:
                                                logger.warning(
                                                    "unborn ref rollback failed for %s (%s): %s",
                                                    scope_id, head_ref, (rb.stderr or rb.stdout or "").strip()[:200],
                                                )
                                        except Exception as rb_exc:
                                            logger.warning("unborn ref rollback raised for %s (%s): %s", scope_id, head_ref, rb_exc)
                                    err_txt = (
                                        f"{type(rt_exc).__name__}: {rt_exc}"
                                        if rt_exc is not None
                                        else (rt.stderr or rt.stdout or "unborn repo init failed")
                                    )
                                    apply_error = str(err_txt).strip()[:300]
                            else:
                                apply_error = "unborn HEAD symbolic ref unavailable"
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
                # A red combined tree is a real integration failure: leave project_root untouched,
                # persist the evidence, reopen the scope and hand the combination to the existing
                # @refinery → @verifier chain instead of landing unproven bytes.
                integration_repair: dict[str, Any] = {}
                if combined_failed:
                    _persist_integration_test_failure(c, scope_id, combined_gate, int_branch)
                    with contextlib.suppress(Exception):
                        integration_repair = _trigger_integration_repair(
                            c,
                            scope_id,
                            int_branch,
                            [it for it in gate_items if it.get("branch_name") not in landed_set],
                            combined_gate,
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
                if combined_gate.get("ran"):
                    out["integration_test"] = {
                        "ok": bool(combined_gate.get("ok")),
                        **({"reason": str(combined_gate.get("reason"))} if combined_gate.get("reason") else {}),
                        "command": str(combined_gate.get("command") or ""),
                        "source": str(combined_gate.get("source") or ""),
                        "returncode": int(combined_gate.get("returncode") or 0),
                        "stdout_tail": str(combined_gate.get("stdout_tail") or "")[-2000:],
                        "stderr_tail": str(combined_gate.get("stderr_tail") or "")[-2000:],
                        "branches": list(combined_gate.get("branches") or []),
                        "integrate_commit_sha": str(combined_gate.get("commit_sha") or ""),
                        "tree_sha": str(combined_gate.get("tree_sha") or ""),
                        "artifact_id": int(combined_gate.get("artifact_id") or 0),
                        "elapsed_ms": int(combined_gate.get("elapsed_ms") or 0),
                    }
                if combined_failed:
                    out["error_code"] = "integration_test_failed"
                    out["needs_refinery"] = True
                    out["integration_failed"] = True
                    out["integration_repaired"] = bool(
                        (integration_repair.get("chain") or {}).get("refinery_step_id")
                    )
                    out["repair"] = integration_repair
                out["ok"] = bool(
                    not conflicts and not apply_error and not combined_failed and landed_count == candidate_count
                )
                return out
        except TimeoutError as exc:
            out = {**base_out, "ok": False, "error_code": "repo_lock_stale", "error": str(exc)}
            return out
    finally:
        if close_c and c is not None:
            with contextlib.suppress(Exception):
                c.close()

