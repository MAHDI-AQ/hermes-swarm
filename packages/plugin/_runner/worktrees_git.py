"""Git worktree provisioning, repo locking, junction unlinking & rebase commits."""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .state import _bus, _json_loads, _path_utils


_SECRET_INCLUDE_RE = re.compile(r"(?:^|[\\/])(?:\.env(?:\.|$)|\.git(?:[\\/]|$)|.*(?:secret|credential|private_key).*|\S+\.(?:pem|key|pfx|p12)$)", re.IGNORECASE)


def _safe_wt_slug(val: str, fallback: str = "lane") -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in str(val or "").strip())
    return cleaned.strip("_-") or fallback


_GIT_LOCKS_GUARD = threading.Lock()


_GIT_REPO_RLOCKS: dict[str, threading.RLock] = {}


_GIT_LOCK_DEPTH = threading.local()


_GIT_LOCK_STALE_S = 60.0


_KNOWN_DEP_JUNCTION_DIRS = (
    ".venv",
    "venv",
    "node_modules",
    ".next",
    "target",
    "dist",
    "build",
    "__pycache__",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
)


_HANDBACK_EXTS = frozenset({".png", ".jpg", ".jpeg", ".svg", ".pdf", ".html", ".json", ".log", ".md", ".csv"})


_HANDBACK_SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache"})


_HANDBACK_DEFAULT_MAX_BYTES = 20 * 1024 * 1024


def _classify_handback_kind(ext: str) -> str:
    low = (ext or "").lower()
    if low in (".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif"):
        return "screenshot"
    if low in (".patch", ".diff"):
        return "diff"
    if low == ".log":
        return "log"
    if low in (".md", ".html", ".pdf", ".csv", ".json", ".txt", ".rst"):
        return "report"
    return "file"


def _handback_skip_rel(rel: str) -> bool:
    clean = str(rel or "").strip().replace("\\", "/").lstrip("./")
    if not clean or clean in (".", ".."):
        return True
    parts = [p for p in clean.split("/") if p]
    if not parts or any(p in _HANDBACK_SKIP_DIRS for p in parts) or ".." in parts:
        return True
    if _SECRET_INCLUDE_RE.search(clean) or _path_utils.has_ntfs_ads_or_trailing_junk(clean):
        return True
    return False


def _run_git(
    cwd: str | os.PathLike[str],
    args: list[str],
    *,
    timeout: int = 20,
    input_data: str | bytes | None = None,
    text: bool = True,
) -> subprocess.CompletedProcess[Any]:
    cmd: list[str] = ["git"]
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
    cmd.extend(["-C", str(cwd), *args])
    return subprocess.run(
        cmd,
        input=input_data,
        capture_output=True,
        text=text,
        timeout=timeout,
        check=False,
    )


def _git_identity_fallback_args(cwd: str | os.PathLike[str]) -> list[str]:
    """Return fallback git -c user.name/user.email args only when unset in git config."""
    extra: list[str] = []
    un = _run_git(cwd, ["config", "--get", "user.name"])
    if un.returncode != 0 or not str(un.stdout or "").strip():
        extra.extend(["-c", "user.name=Hermes Swarm"])
    ue = _run_git(cwd, ["config", "--get", "user.email"])
    if ue.returncode != 0 or not str(ue.stdout or "").strip():
        extra.extend(["-c", "user.email=swarm@local"])
    return extra


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        try:
            k32 = ctypes.windll.kernel32
            handle = k32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong(0)
                if k32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return int(exit_code.value) == 259  # STILL_ACTIVE
                return True
            finally:
                k32.CloseHandle(handle)
        except Exception:
            pass
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _resolve_git_common_dir(project_root: str | os.PathLike[str]) -> Path:
    proj = _path_utils.norm_abs_path(project_root)
    if proj.is_dir():
        with contextlib.suppress(Exception):
            proc = _run_git(proj, ["rev-parse", "--git-common-dir"], timeout=10)
            if proc.returncode == 0 and str(proc.stdout or "").strip():
                raw_cd = str(proc.stdout).strip()
                cand = Path(raw_cd)
                if not cand.is_absolute():
                    cand = proj / cand
                resolved = _path_utils.norm_abs_path(cand, resolve_symlinks=True)
                if resolved.is_dir():
                    return resolved
        dot_git = proj / ".git"
        if dot_git.is_dir():
            return _path_utils.norm_abs_path(dot_git, resolve_symlinks=True)
    return _path_utils.norm_abs_path(proj, resolve_symlinks=True)


@contextlib.contextmanager
def _git_repo_lock(project_root: str | os.PathLike[str], timeout_s: float = 30.0):
    """Per-repo git mutation lock: in-process RLock + cross-process lockfile with stale-PID reaping."""
    common_dir = _resolve_git_common_dir(project_root)
    key = _path_utils.norm_case_key(common_dir)
    with _GIT_LOCKS_GUARD:
        rlock = _GIT_REPO_RLOCKS.get(key)
        if rlock is None:
            rlock = threading.RLock()
            _GIT_REPO_RLOCKS[key] = rlock
    eff_timeout = max(0.1, float(timeout_s or 30.0))
    deadline = time.monotonic() + eff_timeout
    if not rlock.acquire(timeout=eff_timeout):
        raise TimeoutError(f"Timed out acquiring git repo lock for {common_dir}")
    depths: dict[str, int] | None = getattr(_GIT_LOCK_DEPTH, "depths", None)
    if depths is None:
        depths = {}
        _GIT_LOCK_DEPTH.depths = depths
    if depths.get(key, 0) > 0:
        depths[key] += 1
        try:
            yield common_dir
        finally:
            depths[key] -= 1
            rlock.release()
        return

    lock_path = common_dir / "hermes-swarm-git.lock"
    acquired_file = False
    try:
        if common_dir.is_dir():
            while True:
                try:
                    fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    try:
                        payload = json.dumps(
                            {"pid": os.getpid(), "tid": threading.get_ident(), "ts": time.time()}
                        ).encode("utf-8")
                        os.write(fd, payload)
                    finally:
                        os.close(fd)
                    acquired_file = True
                    break
                except FileExistsError:
                    reaped = False
                    with contextlib.suppress(OSError):
                        st = os.stat(lock_path)
                        lock_ts = float(st.st_mtime)
                        owner_pid = 0
                        with contextlib.suppress(Exception):
                            raw_meta = _json_loads(lock_path.read_text(encoding="utf-8", errors="ignore"), {})
                            if isinstance(raw_meta, dict):
                                owner_pid = int(raw_meta.get("pid") or 0)
                                if raw_meta.get("ts"):
                                    lock_ts = float(raw_meta["ts"])
                        age = max(0.0, time.time() - lock_ts)
                        if age >= _GIT_LOCK_STALE_S and (owner_pid <= 0 or not _pid_is_alive(owner_pid)):
                            with contextlib.suppress(OSError):
                                os.unlink(lock_path)
                                reaped = True
                    if reaped:
                        continue
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out acquiring cross-process git lock {lock_path}")
                    time.sleep(0.05)
        depths[key] = 1
        yield common_dir
    finally:
        if depths.get(key, 0) > 0:
            depths[key] -= 1
            if depths[key] <= 0:
                depths.pop(key, None)
        if acquired_file:
            with contextlib.suppress(OSError):
                os.unlink(lock_path)
        rlock.release()


def _unlink_single_reparse_or_symlink(p: Path) -> bool:
    """Safely detach a symlink or Windows NTFS directory junction without touching target contents."""
    if not _path_utils.is_symlink_or_reparse(p):
        return False
    if os.name == "nt":
        is_dir_link = False
        with contextlib.suppress(OSError):
            st = os.lstat(p)
            is_dir_link = stat.S_ISDIR(st.st_mode)
        if is_dir_link or os.path.isdir(p):
            try:
                os.rmdir(p)
                return True
            except OSError:
                with contextlib.suppress(OSError):
                    os.unlink(p)
                    return True
                return False
        with contextlib.suppress(OSError):
            os.unlink(p)
            return True
        return False
    with contextlib.suppress(OSError):
        os.unlink(p)
        return True
    return False


def _unlink_worktree_junctions(wt_dir: str | os.PathLike[str]) -> list[str]:
    """Detach Windows NTFS directory junctions and POSIX symlinks inside wt_dir before removal."""
    root = Path(wt_dir)
    unlinked: list[str] = []
    if _path_utils.is_symlink_or_reparse(root):
        if _unlink_single_reparse_or_symlink(root):
            unlinked.append(str(root))
        return unlinked
    if not root.is_dir():
        return unlinked

    checked: set[str] = set()

    def _try_detach(cand: Path) -> None:
        ck = _path_utils.norm_case_key(cand)
        if ck in checked:
            return
        checked.add(ck)
        if _unlink_single_reparse_or_symlink(cand):
            unlinked.append(str(cand))

    # Check known dep dirs directly at top level first (even if scandir skips broken targets).
    for dep_name in _KNOWN_DEP_JUNCTION_DIRS:
        _try_detach(root / dep_name)

    top_dirs: list[Path] = []
    with contextlib.suppress(OSError):
        with os.scandir(root) as it:
            for entry in it:
                if entry.name == ".git":
                    continue
                cand = Path(entry.path)
                if _path_utils.is_symlink_or_reparse(cand):
                    _try_detach(cand)
                elif entry.is_dir(follow_symlinks=False):
                    top_dirs.append(cand)

    # Also check one level deeper for hydrated dep junctions (e.g. packages/web/node_modules)
    # without ever recursing into a reparse point or symlink target.
    for sub in top_dirs:
        for dep_name in _KNOWN_DEP_JUNCTION_DIRS:
            _try_detach(sub / dep_name)
    return unlinked


def _worktree_dir_for_lane(
    bus_root: str | os.PathLike[str],
    scope_id: str,
    lane_name: str,
    *,
    allow_existing_legacy: bool = True,
) -> tuple[str, bool]:
    """Return ``(wt_dir, is_hashed)``, hashing long paths under ``<bus_root>/wt/<hash>`` for Windows MAX_PATH."""
    b_abs = str(_path_utils.norm_abs_path(bus_root))
    sc_slug = _safe_wt_slug(scope_id, "scope")
    ln_slug = _safe_wt_slug(lane_name, "lane")
    legacy_dir = os.path.join(b_abs, "worktrees", sc_slug, ln_slug)
    if allow_existing_legacy and (
        os.path.isdir(os.path.join(legacy_dir, ".git"))
        or os.path.isfile(os.path.join(legacy_dir, ".git"))
        or os.path.isdir(legacy_dir)
    ):
        return legacy_dir, False
    digest = hashlib.sha256(f"{scope_id}\0{lane_name}".encode("utf-8")).hexdigest()[:12]
    short_dir = os.path.join(b_abs, "wt", digest)
    if os.path.isdir(os.path.join(short_dir, ".git")) or os.path.isfile(os.path.join(short_dir, ".git")):
        return short_dir, True
    if (
        (os.name == "nt" and len(legacy_dir) > 100)
        or len(legacy_dir) > 180
        or len(sc_slug) > 48
        or len(ln_slug) > 48
    ):
        return short_dir, True
    return legacy_dir, False


def _write_wt_sidecar(wt_dir: str, scope_id: str, lane_name: str, branch_name: str) -> None:
    with contextlib.suppress(Exception):
        meta_path = f"{os.path.abspath(wt_dir)}.meta.json"
        with open(meta_path, "w", encoding="utf-8") as fh:
            json.dump({"scope_id": str(scope_id), "lane_name": str(lane_name), "branch_name": str(branch_name)}, fh)


def provision_worker_worktree(
    project_root: str | os.PathLike[str],
    bus_root: str | os.PathLike[str],
    scope_id: str,
    lane_name: str,
    base_sha: str = "",
) -> dict[str, Any]:
    """Provision an isolated git worktree under `<bus_root>/worktrees/<scope>/<lane>` or `<bus_root>/wt/<hash>`."""
    proj = str(_path_utils.norm_abs_path(project_root)) if str(project_root or "").strip() else ""
    if not proj or not os.path.isdir(proj):
        return {"ok": False, "fallback": "shared_claims", "reason": "project_root directory missing"}
    try:
        chk = _run_git(proj, ["rev-parse", "--is-inside-work-tree"])
    except Exception as exc:
        return {"ok": False, "fallback": "shared_claims", "reason": f"git unavailable: {exc}"}
    if chk.returncode != 0 or chk.stdout.strip().lower() != "true":
        return {"ok": False, "fallback": "shared_claims", "reason": "not a git repository"}

    head_proc = _run_git(proj, ["rev-parse", base_sha or "HEAD"])
    if head_proc.returncode != 0 or not head_proc.stdout.strip():
        return {"ok": False, "fallback": "shared_claims", "reason": "no valid base commit (empty repo)"}
    resolved_base = head_proc.stdout.strip()

    sc_slug = _safe_wt_slug(scope_id, "scope")
    ln_slug = _safe_wt_slug(lane_name, "lane")
    branch_name = f"swarm/{sc_slug}/{ln_slug}"
    wt_dir, is_hashed = _worktree_dir_for_lane(bus_root, scope_id, lane_name)
    os.makedirs(os.path.dirname(wt_dir), exist_ok=True)

    with _git_repo_lock(proj):
        if os.path.isdir(os.path.join(wt_dir, ".git")) or os.path.isfile(os.path.join(wt_dir, ".git")):
            if is_hashed:
                _write_wt_sidecar(wt_dir, scope_id, lane_name, branch_name)
            return {
                "ok": True,
                "mode": "worktree",
                "worktree_path": wt_dir.replace("\\", "/"),
                "branch_name": branch_name,
                "base_sha": resolved_base,
                "reused": True,
            }

        add_proc = _run_git(proj, ["worktree", "add", "-B", branch_name, wt_dir, resolved_base])
        if add_proc.returncode != 0:
            return {
                "ok": False,
                "fallback": "shared_claims",
                "reason": (add_proc.stderr or add_proc.stdout or "git worktree add failed").strip()[:300],
            }
        if is_hashed:
            _write_wt_sidecar(wt_dir, scope_id, lane_name, branch_name)

    # Hydrate heavy deps via safe junction/symlink + .worktreeinclude (never copying secrets).
    for dep_name in ("node_modules", ".venv"):
        src_dep = str(_path_utils.norm_abs_path(os.path.join(proj, dep_name)))
        dst_dep = str(_path_utils.norm_abs_path(os.path.join(wt_dir, dep_name)))
        if (
            os.path.isdir(src_dep)
            and not os.path.exists(dst_dep)
            and not _path_utils.has_reparse_or_symlink_ancestor(src_dep)
        ):
            with contextlib.suppress(Exception):
                if os.name == "nt":
                    subprocess.run(["cmd", "/c", "mklink", "/J", dst_dep, src_dep], capture_output=True, check=False)
                else:
                    os.symlink(src_dep, dst_dep)
    inc_file = os.path.join(proj, ".worktreeinclude")
    if os.path.isfile(inc_file):
        with contextlib.suppress(Exception):
            for raw_ln in open(inc_file, encoding="utf-8", errors="ignore"):
                rel = raw_ln.strip()
                if not rel or rel.startswith("#") or ".." in rel.replace("\\", "/").split("/"):
                    continue
                if _SECRET_INCLUDE_RE.search(rel) or _path_utils.has_ntfs_ads_or_trailing_junk(rel):
                    continue
                src_p = os.path.join(proj, rel)
                dst_p = os.path.join(wt_dir, rel)
                if os.path.isfile(src_p) and not os.path.exists(dst_p):
                    os.makedirs(os.path.dirname(dst_p), exist_ok=True)
                    shutil.copy2(src_p, dst_p)

    return {
        "ok": True,
        "mode": "worktree",
        "worktree_path": wt_dir.replace("\\", "/"),
        "branch_name": branch_name,
        "base_sha": resolved_base,
        "reused": False,
    }


def _has_reparse_inside_worktree(wt_abs: str, rel: str) -> bool:
    """Return True if *rel* or any parent directory inside *wt_abs* is a symlink/reparse point."""
    clean = str(rel or "").strip().replace("\\", "/").lstrip("./")
    if not clean:
        return False
    cur = Path(wt_abs)
    for part in clean.split("/"):
        if not part or part == ".":
            continue
        cur = cur / part
        if _path_utils.is_symlink_or_reparse(cur):
            return True
    return False


def _stage_and_commit_worktree(worktree_path: str, commit_msg: str) -> tuple[bool, str, bool]:
    """Stage filtered non-junction, non-secret, non-ignored paths and commit cleanly, checking returncodes."""
    wt_abs = str(_path_utils.norm_abs_path(worktree_path))
    st_proc = _run_git(wt_abs, ["status", "--porcelain=v1", "-z", "-uall"], text=False)
    if st_proc.returncode != 0:
        err = (st_proc.stderr or st_proc.stdout or b"git status failed").decode("utf-8", errors="replace").strip()
        return False, err[:300], False
    raw_out = st_proc.stdout or b""
    if not raw_out:
        return True, "", False

    paths_to_stage: list[str] = []
    seen: set[str] = set()

    def _add_path(candidate: str, *, allow_missing: bool = False) -> None:
        c = str(candidate or "").strip().replace("\\", "/").lstrip("./")
        if not c or c in seen or _handback_skip_rel(c):
            return
        if not allow_missing:
            full = os.path.join(wt_abs, c)
            if _has_reparse_inside_worktree(wt_abs, c):
                return
            if not os.path.exists(full):
                return
        seen.add(c)
        paths_to_stage.append(c)

    tokens = raw_out.decode("utf-8", errors="replace").split("\x00")
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        idx += 1
        if len(tok) < 4:
            continue
        xy = tok[:2]
        raw_rel = tok[3:]
        is_del = "D" in xy
        if "R" in xy or "C" in xy:
            if idx < len(tokens):
                old_rel = tokens[idx]
                idx += 1
                if old_rel:
                    _add_path(old_rel, allow_missing=True)
        norm_rel = raw_rel.replace("\\", "/")
        if norm_rel.endswith("/") and not is_del:
            dir_clean = norm_rel.rstrip("/")
            if not _handback_skip_rel(dir_clean) and not _has_reparse_inside_worktree(wt_abs, dir_clean):
                sub_abs = os.path.join(wt_abs, dir_clean)
                if os.path.isdir(sub_abs):
                    for r_root, r_dirs, r_files in os.walk(sub_abs):
                        r_dirs[:] = [
                            d for d in r_dirs
                            if d not in _HANDBACK_SKIP_DIRS
                            and not _path_utils.is_symlink_or_reparse(os.path.join(r_root, d))
                        ]
                        for fn in sorted(r_files):
                            fp = os.path.join(r_root, fn)
                            if not _path_utils.is_symlink_or_reparse(fp):
                                _add_path(os.path.relpath(fp, wt_abs))
        else:
            _add_path(norm_rel, allow_missing=is_del)

    if not paths_to_stage:
        return True, "", False

    nul_payload = ("\x00".join(paths_to_stage) + "\x00").encode("utf-8")
    add_proc = _run_git(
        wt_abs,
        ["add", "--pathspec-from-file=-", "--pathspec-file-nul"],
        input_data=nul_payload,
        text=False,
    )
    if add_proc.returncode != 0:
        err = (add_proc.stderr or add_proc.stdout or b"git add failed").decode("utf-8", errors="replace").strip()
        return False, err[:300], False

    cached_chk = _run_git(wt_abs, ["diff", "--cached", "--quiet"])
    if cached_chk.returncode == 0:
        return True, "", False

    id_args = _git_identity_fallback_args(wt_abs)
    c_proc = _run_git(wt_abs, [*id_args, "commit", "--no-verify", "-m", commit_msg])
    if c_proc.returncode != 0:
        err = (c_proc.stderr or c_proc.stdout or "git commit failed").strip()
        return False, err[:300], False

    sha_proc = _run_git(wt_abs, ["rev-parse", "HEAD"])
    return True, (sha_proc.stdout or "").strip(), True


def enqueue_and_rebase_worktree(
    conn: Any,
    scope_id: str,
    step_id: int,
    lane_name: str,
    branch_name: str,
    worktree_path: str,
    project_root: str,
    bus_root: str,
    base_sha: str = "",
) -> dict[str, Any]:
    """Enqueue completed worker branch and attempt locked integration onto swarm/<scope>/integrate."""
    enq_fn = getattr(_bus, "merge_queue_enqueue", None)
    upd_fn = getattr(_bus, "merge_queue_update", None)
    q_row = enq_fn(conn, scope_id, int(step_id), lane_name, branch_name, base_sha, state="queued") if callable(enq_fn) else {"id": 0}
    qid = int((q_row or {}).get("id") or 0)
    proj = str(_path_utils.norm_abs_path(project_root)) if str(project_root or "").strip() else ""
    if not (proj and os.path.isdir(proj) and branch_name):
        return {"ok": False, "state": "queued", "queue_id": qid}

    sc_slug = _safe_wt_slug(scope_id, "scope")
    int_branch = f"swarm/{sc_slug}/integrate"
    int_wt, int_hashed = _worktree_dir_for_lane(bus_root, scope_id, "_integrate")
    os.makedirs(os.path.dirname(int_wt), exist_ok=True)

    with _git_repo_lock(proj):
        if not os.path.isdir(int_wt):
            chk_int = _run_git(proj, ["rev-parse", "--verify", int_branch])
            if chk_int.returncode != 0:
                br_proc = _run_git(proj, ["branch", int_branch, base_sha or "HEAD"])
                if br_proc.returncode != 0:
                    err = (br_proc.stderr or br_proc.stdout or "git branch integrate failed").strip()[:300]
                    return {"ok": False, "state": "error", "queue_id": qid, "error": err}
            add_int = _run_git(proj, ["worktree", "add", int_wt, int_branch])
            if add_int.returncode != 0:
                err = (add_int.stderr or add_int.stdout or "git worktree add integrate failed").strip()[:300]
                return {"ok": False, "state": "error", "queue_id": qid, "error": err}
        if int_hashed:
            _write_wt_sidecar(int_wt, scope_id, "_integrate", int_branch)

        # Stage filtered non-junction/non-secret/non-ignored changes & commit (checked returncode).
        if worktree_path and os.path.isdir(worktree_path):
            c_ok, c_info, _did_commit = _stage_and_commit_worktree(
                worktree_path, f"swarm({lane_name}): submit step #{step_id}"
            )
            if not c_ok:
                if qid and callable(upd_fn):
                    upd_fn(
                        conn,
                        qid,
                        state="conflict",
                        resolution_summary=f"Failed to commit worktree {lane_name}: {c_info}",
                    )
                return {
                    "ok": False,
                    "state": "commit_failed",
                    "queue_id": qid,
                    "branch_name": branch_name,
                    "integrate_branch": int_branch,
                    "error": c_info,
                }

        id_args = _git_identity_fallback_args(int_wt)
        m_proc = _run_git(int_wt, [*id_args, "merge", "--no-edit", branch_name])
        if m_proc.returncode == 0:
            if qid and callable(upd_fn):
                upd_fn(conn, qid, state="merged", resolution_summary=f"Fast-path integrated {branch_name} onto {int_branch}")
            return {"ok": True, "state": "merged", "queue_id": qid, "integrate_branch": int_branch}

        cf_proc = _run_git(int_wt, ["diff", "--name-only", "--diff-filter=U"])
        conflict_files = [ln.strip() for ln in (cf_proc.stdout or "").splitlines() if ln.strip()]
        _run_git(int_wt, ["merge", "--abort"])
        if qid and callable(upd_fn):
            upd_fn(
                conn,
                qid,
                state="conflict",
                conflict_files=conflict_files,
                resolution_summary=f"Conflict integrating {branch_name} onto {int_branch}; refinery required",
            )
        return {
            "ok": False,
            "state": "conflict",
            "queue_id": qid,
            "branch_name": branch_name,
            "integrate_branch": int_branch,
            "conflict_files": conflict_files,
            "refinery_packet": {
                "lane_name": lane_name,
                "branch_name": branch_name,
                "integrate_branch": int_branch,
                "conflict_files": conflict_files,
                "queue_id": qid,
            },
        }


def _remove_single_worktree(project_root: str, wt_dir: str, branch_name: str = "") -> None:
    if not wt_dir:
        return
    # Always detach NTFS junctions / POSIX symlinks BEFORE git worktree remove AND shutil.rmtree
    # so target dependency directories (.venv, node_modules, etc.) are NEVER traversed or deleted.
    _unlink_worktree_junctions(wt_dir)
    if project_root and os.path.isdir(project_root):
        with _git_repo_lock(project_root):
            _run_git(project_root, ["worktree", "remove", "--force", wt_dir])
            _unlink_worktree_junctions(wt_dir)
            shutil.rmtree(wt_dir, ignore_errors=True)
            sidecar = f"{os.path.abspath(wt_dir)}.meta.json"
            if os.path.isfile(sidecar):
                with contextlib.suppress(OSError):
                    os.remove(sidecar)
            if branch_name:
                _run_git(project_root, ["branch", "-D", branch_name])
        return
    _unlink_worktree_junctions(wt_dir)
    shutil.rmtree(wt_dir, ignore_errors=True)
    sidecar = f"{os.path.abspath(wt_dir)}.meta.json"
    if os.path.isfile(sidecar):
        with contextlib.suppress(OSError):
            os.remove(sidecar)
