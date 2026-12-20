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
import weakref
from pathlib import Path
from typing import Any

from .state import _bus, _json_loads, _path_utils, logger


_SECRET_INCLUDE_RE = re.compile(
    r"(?:^|[\\/])(?:"
    r"\.env(?:\.|$)"
    r"|\.git(?:[\\/]|$)"
    r"|id_(?:rsa|ed25519|ecdsa|dsa)(?:\.|$)"
    r"|\.(?:npmrc|netrc|pypirc)$"
    r"|[^\\/]*\.(?:pem|key|pfx|p12)$"
    r"|[^\\/]*\.(?:db|sqlite|sqlite3)(?:-(?:wal|shm|journal))?$"
    r"|.*(?:secret|credential|private_key).*"
    r")",
    re.IGNORECASE,
)


def _safe_wt_slug(val: str, fallback: str = "lane") -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in str(val or "").strip())
    return cleaned.strip("_-") or fallback


_GIT_LOCKS_GUARD = threading.Lock()


_GIT_REPO_RLOCKS: weakref.WeakValueDictionary[str, threading.RLock] = weakref.WeakValueDictionary()


_GIT_LOCK_DEPTH = threading.local()


_GIT_LOCK_STALE_S = 60.0


# A crashed `git` leaves an empty .git/index.lock behind; git then refuses every
# mutation for that repository until someone deletes it by hand. A live git
# index write is short-lived, so a lock older than this is treated as stale.
_INDEX_LOCK_STALE_S = 5.0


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
    # PROJ-10: hydrated polyglot trees. They are only an entry here so worktree removal detaches
    # the junction BEFORE anything walks into it (the real vendor/target dir must never be
    # deleted through a worktree path).
    "vendor",
    ".gradle",
    ".cargo",
)


_HANDBACK_EXTS = frozenset({".png", ".jpg", ".jpeg", ".svg", ".pdf", ".html", ".json", ".log", ".md", ".csv"})


_HANDBACK_SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache"})


_HANDBACK_DEFAULT_MAX_BYTES = 20 * 1024 * 1024

#: PROJ-08 / GP7-03: single-file auto-commit byte cap (0 = unlimited; configurable).
MAX_SINGLE_FILE_COMMIT_BYTES = 0

#: PROJ-08 / GP7-04: notebook output-strip byte threshold (0 = disabled; never silently wipe .ipynb).
NOTEBOOK_OUTPUT_STRIP_BYTES = 0


def _run_git_scaled(
    cwd: str | os.PathLike[str],
    args: list[str],
    *,
    timeout: int = 20,
    input_data: str | bytes | None = None,
    text: bool = True,
) -> subprocess.CompletedProcess[Any]:
    """Run git, retrying once with a larger timeout for big trees/diffs (PROJ-08).

    ``git status``/``add``/``diff`` can exceed the default 20 s on a large worktree. The
    retry is bounded so a genuinely hung command still raises ``TimeoutExpired`` for the
    caller to surface as a typed commit failure.
    """
    try:
        return _run_git(cwd, args, timeout=timeout, input_data=input_data, text=text)
    except subprocess.TimeoutExpired:
        return _run_git(
            cwd,
            args,
            timeout=int(min(300, max(120, timeout * 4))),
            input_data=input_data,
            text=text,
        )


def _strip_oversized_notebook_outputs(
    wt_abs: str,
    rel: str,
    *,
    max_bytes: int = NOTEBOOK_OUTPUT_STRIP_BYTES,
) -> str:
    """Strip cell outputs from an oversized ``.ipynb`` before staging (PROJ-08).

    A base64 screenshot pasted into a notebook is the usual reason a commit blows past a
    repo's file-size limit. Clearing ``outputs`` keeps the code and markdown the worker
    wrote; returns a note when rewritten and ``""`` when the notebook was left alone.
    Never raises: a malformed notebook is committed exactly as the worker wrote it.
    """
    if max_bytes <= 0:
        return ""
    path = os.path.join(wt_abs, rel)
    try:
        size = os.path.getsize(path)
    except OSError:
        return ""
    if size <= max_bytes:
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            nb = json.load(fh)
    except (OSError, ValueError):
        return ""
    if not isinstance(nb, dict) or not isinstance(nb.get("cells"), list):
        return ""
    stripped = 0
    for cell in nb["cells"]:
        if not isinstance(cell, dict) or str(cell.get("cell_type") or "") != "code":
            continue
        outputs = cell.get("outputs")
        if isinstance(outputs, list) and outputs:
            stripped += len(outputs)
            cell["outputs"] = []
        if cell.get("execution_count") is not None:
            cell["execution_count"] = None
    if not stripped:
        return ""
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(nb, ensure_ascii=False, indent=1) + "\n")
        new_size = os.path.getsize(path)
    except (OSError, ValueError) as exc:
        return f"notebook {rel}: could not rewrite after stripping outputs ({exc})"
    return (
        f"notebook {rel}: stripped {stripped} oversized cell output(s) before commit "
        f"({size} -> {new_size} bytes)"
    )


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


def _strip_dot_prefix(rel: str) -> str:
    """Remove a leading ``./`` only — ``str.lstrip("./")`` would eat the dot of ``.env.test``."""
    out = str(rel or "").strip().replace("\\", "/")
    while out.startswith("./"):
        out = out[2:]
    return out


def _handback_skip_rel(rel: str) -> bool:
    clean = _strip_dot_prefix(rel)
    if not clean or clean in (".", ".."):
        return True
    parts = [p for p in clean.split("/") if p]
    if not parts or any(p in _HANDBACK_SKIP_DIRS for p in parts) or ".." in parts:
        return True
    if _SECRET_INCLUDE_RE.search(clean) or _path_utils.has_ntfs_ads_or_trailing_junk(clean):
        return True
    return False


_GIT_REDIRECT_ENV_RE = re.compile(
    r"^GIT_(?:DIR|WORK_TREE|INDEX_FILE|OBJECT_DIRECTORY|COMMON_DIR|CEILING_DIRECTORIES"
    r"|ALTERNATE_OBJECT_DIRECTORIES|NAMESPACE|PREFIX|SUPER_PREFIX|CONFIG|EXEC_PATH)$",
    re.IGNORECASE,
)


def _git_exec_env() -> dict[str, str]:
    """Environment for plugin-owned git commands with repo-redirecting GIT_* variables removed.

    A shell (or hook) that exports GIT_DIR/GIT_WORK_TREE/GIT_INDEX_FILE must not silently
    retarget provisioning, commit or integration at a different repository: git's -C is the
    only repository selector the plugin uses.
    """
    env = {str(k): str(v) for k, v in os.environ.items() if not _GIT_REDIRECT_ENV_RE.match(str(k))}
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    return env


def _run_git(
    cwd: str | os.PathLike[str],
    args: list[str],
    *,
    timeout: int = 20,
    input_data: str | bytes | None = None,
    text: bool = True,
) -> subprocess.CompletedProcess[Any]:
    cmd: list[str] = ["git", "-c", "core.quotepath=false"]
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
    cmd.extend(["-C", str(cwd), *args])
    kw: dict[str, Any] = {
        "input": input_data,
        "capture_output": True,
        "text": text,
        "timeout": timeout,
        "check": False,
        "env": _git_exec_env(),
    }
    if text:
        kw["encoding"] = "utf-8"
        kw["errors"] = "replace"
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(cmd, **kw)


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
        # Never fall through to os.kill(pid, 0) on Windows (CTRL_C_EVENT kills the console group).
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = ctypes.c_void_p
            handle = k32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return ctypes.get_last_error() == 5
            try:
                exit_code = ctypes.c_ulong(0)
                if k32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(exit_code)):
                    return int(exit_code.value) == 259  # STILL_ACTIVE
                return True
            finally:
                k32.CloseHandle(ctypes.c_void_p(handle))
        except Exception:
            return False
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
                        # A recorded owner that is provably dead frees the lock immediately (a
                        # crashed holder must not block every later mutation for the full timeout).
                        # A lock with no readable owner falls back to age-only reaping.
                        dead_owner = bool(owner_pid > 0 and not _pid_is_alive(owner_pid))
                        if (dead_owner and age >= 1.0) or (owner_pid <= 0 and age >= _GIT_LOCK_STALE_S):
                            with contextlib.suppress(OSError):
                                os.unlink(lock_path)
                                reaped = True
                    if reaped:
                        continue
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"Timed out acquiring cross-process git lock {lock_path} "
                            f"(another git mutation holds it; remove the file only if no git process is running)"
                        )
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
    # Walk up to depth 16 (followlinks=False) for nested monorepo junctions (e.g. apps/web/node_modules),
    # pruning .git and every detached symlink/reparse point so targets are NEVER traversed or deleted.
    root_depth = len(root.parts)
    visited_dirs: set[tuple[int, int]] = set()
    with contextlib.suppress(OSError):
        for cur_root, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
            cur_p = Path(cur_root)
            with contextlib.suppress(OSError):
                st = os.lstat(cur_root)
                sig = (int(st.st_dev), int(st.st_ino))
                if sig != (0, 0):
                    if sig in visited_dirs:
                        dirnames[:] = []
                        continue
                    visited_dirs.add(sig)
            depth = len(cur_p.parts) - root_depth
            keep_dirs: list[str] = []
            for dname in dirnames:
                if dname == ".git":
                    continue
                cand = cur_p / dname
                if _path_utils.is_symlink_or_reparse(cand):
                    _try_detach(cand)
                    continue  # never descend into a junction/symlink
                if depth < 16:
                    keep_dirs.append(dname)
            dirnames[:] = keep_dirs
            for fname in filenames:
                fcand = cur_p / fname
                if _path_utils.is_symlink_or_reparse(fcand):
                    _try_detach(fcand)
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


#: Directories hydrated into a worktree as a junction/symlink so a lane never re-installs an
#: ecosystem tree (PROJ-10): JS deps, virtualenvs, a Go/PHP ``vendor``, cargo's ``target`` and
#: the Gradle/Cargo caches are all huge and read-mostly.
_HYDRATE_JUNCTION_DIRS = ("node_modules", ".venv", "venv", "vendor", "target", ".gradle", ".cargo")

#: A ``.worktreeinclude`` entry that is a *test* environment file, not a secret: copied read-only
#: into the worktree so tests can run (PROJ-10) and still never staged (``_handback_skip_rel``
#: drops every ``.env*`` path before ``git add``).
_TEST_ENV_INCLUDE_RE = re.compile(
    r"^\.env(?:\.(?:test|tests|local|e2e|ci|example|sample|test\.local|local\.test))+$",
    re.IGNORECASE,
)

#: Names that must never be copied into a worktree, even when ``.worktreeinclude`` lists them.
_TEST_ENV_DENY_RE = re.compile(
    r"(?:secret|credential|private|prod|production|token|password|passwd|\.pem$|\.key$|\.p12$|\.pfx$)",
    re.IGNORECASE,
)


def _guard_paths_module() -> Any:
    """Load ``_guard.paths`` lazily, in package and flat/bare import modes alike.

    A module-level import is unsafe: ``_guard/__init__`` eagerly imports ``paths``, which reads
    the host runtime state while ``_runner`` is still loading.
    """
    try:  # package mode (host loader and tests): <pkg>._guard.paths
        from .._guard import paths as mod

        return mod
    except Exception:
        pass
    try:  # bare/flat mode: the plugin dir is on sys.path
        import importlib

        return importlib.import_module("_guard.paths")
    except Exception:
        return None


def _resolve_provisioning_repo(project_root: str, lane_paths: Any = ()) -> dict[str, Any]:
    """Which repository a lane rooted at *project_root* must be provisioned from (PROJ-09)."""
    guard = _guard_paths_module()
    fn = getattr(guard, "umbrella_repo_target", None) if guard is not None else None
    if not callable(fn):
        return {"repo": project_root, "mode": "repo", "repos": []}
    try:
        return dict(fn(project_root, lane_paths) or {})
    except Exception:
        return {"repo": project_root, "mode": "repo", "repos": []}


def _run_git_env(
    cwd: str | os.PathLike[str],
    args: list[str],
    *,
    extra_env: dict[str, str] | None = None,
    timeout: int = 20,
    input_data: str | bytes | None = None,
    text: bool = True,
) -> subprocess.CompletedProcess[Any]:
    """``_run_git`` with an explicit environment overlay (a private index file, for example)."""
    cmd: list[str] = ["git", "-c", "core.quotepath=false"]
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
    cmd.extend(["-C", str(cwd), *args])
    env = _git_exec_env()
    if extra_env:
        env.update({str(k): str(v) for k, v in extra_env.items()})
    kw: dict[str, Any] = {
        "input": input_data,
        "capture_output": True,
        "text": text,
        "timeout": timeout,
        "check": False,
        "env": env,
    }
    if text:
        kw["encoding"] = "utf-8"
        kw["errors"] = "replace"
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(cmd, **kw)


def _unborn_head(repo: str | os.PathLike[str]) -> bool:
    """True when *repo* is a real work tree whose ``HEAD`` has no commit yet (PROJ-02)."""
    head = _run_git(repo, ["rev-parse", "--verify", "HEAD"], timeout=10)
    if head.returncode == 0 and str(head.stdout or "").strip():
        return False
    sym = _run_git(repo, ["symbolic-ref", "--quiet", "HEAD"], timeout=10)
    return sym.returncode == 0 and bool(str(sym.stdout or "").strip())


def _unborn_baseline_commit(repo: str) -> dict[str, Any]:
    """Mint an unreachable root commit of the current working tree for an unborn ``HEAD`` (PROJ-02).

    ``git worktree add`` cannot branch from a commit that does not exist, which is why a
    ``git init`` repo used to fall back to shared claims. A private ``GIT_INDEX_FILE`` stages the
    tree and ``git commit-tree`` writes the commit object; ``HEAD``, the real index and every ref
    stay exactly as the user left them, so the baseline is a *base*, not a commit on their branch.
    """
    import tempfile

    tmp_dir = ""
    try:
        tmp_dir = tempfile.mkdtemp(prefix="swarm-idx-")
        env = {"GIT_INDEX_FILE": os.path.join(tmp_dir, "index")}
        add = _run_git_env(repo, ["add", "-A"], extra_env=env, timeout=180)
        if add.returncode != 0:
            return {"ok": False, "error": (add.stderr or add.stdout or "git add failed").strip()[:300]}
        # Strip secrets/credentials from the private index before minting the unborn baseline commit (GIT-02).
        ls = _run_git_env(repo, ["ls-files", "-z"], extra_env=env, timeout=60, text=False)
        if ls.returncode == 0 and ls.stdout:
            tracked = [p.decode("utf-8", errors="replace") for p in ls.stdout.split(b"\x00") if p]
            secret_paths = [p for p in tracked if _SECRET_INCLUDE_RE.search(p)]
            if secret_paths:
                rm_payload = ("\x00".join(secret_paths) + "\x00").encode("utf-8")
                _run_git_env(
                    repo,
                    ["rm", "--cached", "--ignore-unmatch", "--pathspec-from-file=-", "--pathspec-file-nul"],
                    extra_env=env,
                    input_data=rm_payload,
                    text=False,
                    timeout=60,
                )
        tree = _run_git_env(repo, ["write-tree"], extra_env=env, timeout=60)
        tree_sha = str(tree.stdout or "").strip()
        if tree.returncode != 0 or not tree_sha:
            return {"ok": False, "error": (tree.stderr or "git write-tree failed").strip()[:300]}
        id_args = _git_identity_fallback_args(repo)
        commit = _run_git_env(
            repo,
            [*id_args, "commit-tree", tree_sha, "-m", "swarm baseline: pre-launch working tree (unborn HEAD)"],
            timeout=60,
        )
        sha = str(commit.stdout or "").strip()
        if commit.returncode != 0 or not sha:
            return {"ok": False, "error": (commit.stderr or "git commit-tree failed").strip()[:300]}
        return {"ok": True, "commit": sha, "tree": tree_sha}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}
    finally:
        if tmp_dir:
            with contextlib.suppress(OSError):
                shutil.rmtree(tmp_dir, ignore_errors=True)


def _shared_unborn_baseline(repo: str, bus_root: str, *, base_hint: str = "") -> dict[str, Any]:
    """One baseline commit per *repo* shared by every lane (PROJ-02).

    Two lanes that each minted their own root commit would have no common ancestor and git
    refuses to merge unrelated histories, so the commit is cached under the bus root keyed by the
    repository path.
    """
    if base_hint:
        return {"ok": True, "commit": base_hint, "cached": False}
    cache_path = os.path.join(os.path.abspath(str(bus_root or "")), "unborn-baseline.json")
    cached: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        parsed = json.loads(Path(cache_path).read_text(encoding="utf-8"))
        if isinstance(parsed, dict):
            cached = parsed
    key = _path_utils.norm_case_key(repo)
    entry = cached.get(key) if isinstance(cached.get(key), dict) else {}
    if entry.get("commit"):
        verify = _run_git(repo, ["cat-file", "-e", f"{entry['commit']}^{{commit}}"], timeout=10)
        if verify.returncode == 0:
            return {"ok": True, "commit": str(entry["commit"]), "cached": True}
    minted = _unborn_baseline_commit(repo)
    if not minted.get("ok"):
        return {"ok": False, "commit": "", "cached": False, "error": minted.get("error")}
    cached[key] = {"commit": minted["commit"], "tree": minted.get("tree") or "", "ts": time.time()}
    with contextlib.suppress(Exception):
        Path(cache_path).parent.mkdir(parents=True, exist_ok=True)
        Path(cache_path).write_text(json.dumps(cached, indent=0, sort_keys=True), encoding="utf-8")
    return {"ok": True, "commit": str(minted["commit"]), "cached": False}


def _activate_unborn_shadow(project_root: str, bus_root: str, scope_id: str) -> dict[str, Any]:
    """Register a ``shadow_git`` repository for an unborn-HEAD repo (PROJ-02).

    ``shadow_git.ensure_shadow_repo`` deliberately refuses a folder that *is* a git work tree, so
    the unborn case builds the same shape here: a separate git dir under the bus root whose work
    tree is the project. Integrity probes, tree digests and ``undo`` then work from commit zero
    without touching the user's branch, index or refs.
    """
    try:
        from . import shadow_git as sg
    except Exception as exc:
        return {"ok": False, "error": f"shadow_git unavailable: {exc}"[:200]}
    try:
        git_dir = sg.shadow_dir(bus_root, scope_id)
        if not git_dir:
            return {"ok": False, "error": "bus root or scope id missing"}
        os.makedirs(git_dir, exist_ok=True)
        if not os.path.isfile(os.path.join(git_dir, "HEAD")):
            init = sg._git(git_dir, project_root, ["init", "--quiet"])
            if init.returncode != 0:
                return {"ok": False, "error": (init.stderr or "shadow init failed").strip()[:200]}
            for key, value in (
                ("core.worktree", project_root),
                ("core.bare", "false"),
                ("core.autocrlf", "false"),
                ("core.safecrlf", "false"),
                ("user.email", "swarm-shadow@localhost"),
                ("user.name", "hermes-swarm shadow"),
            ):
                sg._git(git_dir, project_root, ["config", key, value])
            sg._write_excludes(git_dir)
        sg._write_registry(str(bus_root), project_root, scope_id, git_dir)
        head = sg._head(git_dir, project_root)
        if not head:
            snap = sg.snapshot(git_dir, project_root, message=f"shadow baseline for {scope_id} (unborn HEAD)")
            head = str(snap.get("sha") or "")
        return {"ok": bool(head), "git_dir": git_dir, "head": head}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}


def _link_dir(src: str, dst: str) -> bool:
    """Expose *src* at *dst* with an NTFS junction or a POSIX symlink (never a copy)."""
    try:
        if os.name == "nt":
            proc = subprocess.run(["cmd", "/c", "mklink", "/J", dst, src], capture_output=True, check=False)
            return proc.returncode == 0 and os.path.isdir(dst)
        os.symlink(src, dst)
        return True
    except (OSError, ValueError):
        return False


def _make_readonly(path: str) -> None:
    """Mark a copied test-env file read-only so a lane cannot quietly edit it."""
    with contextlib.suppress(OSError):
        os.chmod(path, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)


def _hydrate_worktree_deps(project_root: str, wt_dir: str) -> dict[str, Any]:
    """Junction the polyglot dependency trees into a fresh worktree (PROJ-10)."""
    linked: list[str] = []
    shared: dict[str, str] = {}
    cargo_target = str(os.environ.get("CARGO_TARGET_DIR") or "").strip()
    gradle_home = str(os.environ.get("GRADLE_USER_HOME") or "").strip()
    if cargo_target and os.path.isdir(cargo_target):
        shared["cargo_target_dir"] = cargo_target
    if gradle_home and os.path.isdir(gradle_home):
        shared["gradle_user_home"] = gradle_home
    for dep_name in _HYDRATE_JUNCTION_DIRS:
        if dep_name == "target" and shared.get("cargo_target_dir"):
            # The shared CARGO_TARGET_DIR is already what cargo will use; a second junction would
            # silently point the lane at a different build cache.
            continue
        src = str(_path_utils.norm_abs_path(os.path.join(project_root, dep_name)))
        dst = str(_path_utils.norm_abs_path(os.path.join(wt_dir, dep_name)))
        if not os.path.isdir(src) or os.path.exists(dst):
            continue
        if _path_utils.has_reparse_or_symlink_ancestor(src):
            continue
        if _link_dir(src, dst):
            linked.append(dep_name)
    return {"linked": linked, "shared": shared}


def _apply_worktreeinclude(project_root: str, wt_dir: str) -> dict[str, Any]:
    """Copy (or link) the user's ``.worktreeinclude`` entries into the worktree (PROJ-10).

    A listed path is honoured only when it is not a secret: directories are linked, plain files
    are copied, and a *test* env file (``.env.test``, ``.env.local``, …) is copied **read-only**
    so the suite can run. Production/secret-shaped names are refused even when listed, and every
    copied env file is still excluded from ``git add`` by ``_handback_skip_rel``.
    """
    out: dict[str, Any] = {"copied": [], "linked": [], "protected_test_env": [], "refused": []}
    inc_file = os.path.join(project_root, ".worktreeinclude")
    if not os.path.isfile(inc_file):
        return out
    with contextlib.suppress(OSError):
        with open(inc_file, encoding="utf-8", errors="ignore") as fh:
            lines = fh.readlines()
        for raw_ln in lines:
            rel = str(raw_ln or "").strip()
            if not rel or rel.startswith("#"):
                continue
            rel = _strip_dot_prefix(rel)
            parts = [part for part in rel.split("/") if part]
            if not parts or ".." in parts or _path_utils.has_ntfs_ads_or_trailing_junk(rel):
                out["refused"].append(rel)
                continue
            base_name = parts[-1]
            is_test_env = bool(_TEST_ENV_INCLUDE_RE.match(base_name))
            if _TEST_ENV_DENY_RE.search(base_name) or (_SECRET_INCLUDE_RE.search(rel) and not is_test_env):
                out["refused"].append(rel)
                continue
            src = os.path.join(project_root, rel)
            dst = os.path.join(wt_dir, rel)
            if _path_utils.is_symlink_or_reparse(src) or _path_utils.has_reparse_or_symlink_ancestor(src):
                out["refused"].append(rel)
                continue
            try:
                root_real = os.path.realpath(project_root)
                src_real = os.path.realpath(src)
                if os.path.commonpath([os.path.normcase(src_real), os.path.normcase(root_real)]) != os.path.normcase(root_real):
                    out["refused"].append(rel)
                    continue
            except (OSError, ValueError):
                out["refused"].append(rel)
                continue
            if os.path.isdir(src):
                if not os.path.exists(dst) and _link_dir(src, dst):
                    out["linked"].append(rel)
                continue
            if not os.path.isfile(src) or os.path.exists(dst):
                continue
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
                if is_test_env:
                    _make_readonly(dst)
                    out["protected_test_env"].append(rel)
                out["copied"].append(rel)
            except OSError:
                out["refused"].append(rel)
    return out


def _pre_dirty_tracked_paths(project_root: str) -> list[str]:
    """Tracked files the human left modified before the swarm launched (PROJ-07)."""
    try:
        proc = _run_git_scaled(project_root, ["status", "--porcelain=v1", "-z", "-uno"], text=False)
    except (subprocess.TimeoutExpired, OSError):
        return []
    if proc.returncode != 0:
        return []
    tokens = (proc.stdout or b"").decode("utf-8", errors="replace").split("\x00")
    out: list[str] = []
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        idx += 1
        if len(tok) < 4:
            continue
        xy, rel = tok[:2], tok[3:]
        if "R" in xy or "C" in xy:
            if idx < len(tokens):
                idx += 1
        if "D" in xy:
            continue  # a deletion has no content to copy
        rel = rel.replace("\\", "/")
        if _SECRET_INCLUDE_RE.search(rel) or _path_utils.has_ntfs_ads_or_trailing_junk(rel):
            continue
        out.append(rel)
    return sorted(dict.fromkeys(out))


def _file_sha256(path: str) -> str:
    """Content fingerprint of one file (used to tell the human's bytes from a lane's edit)."""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def _pre_dirty_sidecar_path(wt_dir: str) -> str:
    """Where a worktree records the pre-launch human edits it is carrying (PROJ-07).

    It lives in the worktree's own git admin dir, never in the working tree, so nothing in the
    tree can be mistaken for a deliverable and the record disappears with the worktree.
    """
    git_dir = _git_dir_for(wt_dir)
    return os.path.join(str(git_dir), "swarm-pre-dirty.json") if git_dir is not None else ""


def _read_pre_dirty_sidecar(wt_dir: str) -> dict[str, str]:
    path = _pre_dirty_sidecar_path(wt_dir)
    if not path or not os.path.isfile(path):
        return {}
    try:
        parsed = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(parsed, dict):
        return {}
    files = parsed.get("files")
    return {str(k): str(v) for k, v in files.items()} if isinstance(files, dict) else {}


def _write_pre_dirty_sidecar(wt_dir: str, fingerprints: dict[str, str], baseline: str) -> None:
    path = _pre_dirty_sidecar_path(wt_dir)
    if not path:
        return
    with contextlib.suppress(OSError):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Path(path).write_text(
            json.dumps({"label": "human:external", "files": fingerprints, "baseline_commit": baseline}, indent=0, sort_keys=True),
            encoding="utf-8",
        )


def _copy_pre_dirty_edits(project_root: str, wt_dir: str, *, base_sha: str = "", limit: int = 0) -> dict[str, Any]:
    """Copy pre-launch working-tree edits into a lane and record them as ``human:external`` (PROJ-07).

    A dirty checkout is not a reason to lose work or to hand a lane a tree that differs from the
    one the human sees, so the same bytes are copied into the worktree. They are captured once in
    an explicit ``human:external`` baseline commit — the record, pointed at by
    ``refs/human/external/<scope>`` — and the lane branch is then reset back to its base with the
    files left **uncommitted**, exactly as they are in the human's checkout. That keeps the two
    invariants that matter: the worker sees the real tree, and the human's uncommitted bytes are
    never attributed to (or merged by) the lane. ``_stage_and_commit_worktree`` skips a
    pre-launch file whose bytes are still the human's, so an untouched edit can never ride into a
    lane commit and collide with the human's own working tree at integration.
    """
    all_dirty = _pre_dirty_tracked_paths(project_root)
    files = all_dirty[: max(1, int(limit))] if int(limit or 0) > 0 else all_dirty
    copied: list[str] = []
    for rel in files:
        src = os.path.join(project_root, rel)
        dst = os.path.join(wt_dir, rel)
        if not os.path.isfile(src) or os.path.isdir(src):
            continue
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            copied.append(rel)
        except OSError:
            continue
    out: dict[str, Any] = {"files": copied, "label": "human:external", "baseline_commit": "", "ref": ""}
    if not copied:
        return out
    payload = ("\x00".join(copied) + "\x00").encode("utf-8")
    try:
        add = _run_git_scaled(
            wt_dir,
            ["add", "--pathspec-from-file=-", "--pathspec-file-nul"],
            input_data=payload,
            text=False,
            timeout=int(min(300, max(30, 10 + len(copied)))),
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        out["error"] = f"git add of pre-launch edits failed: {exc}"[:200]
        return out
    if add.returncode != 0:
        out["error"] = (add.stderr or add.stdout or b"git add failed").decode("utf-8", errors="replace")[:200]
        return out
    reset_to = str(base_sha or "").strip() or "HEAD"
    fingerprints = {k: v for k, v in ((rel, _file_sha256(os.path.join(wt_dir, rel))) for rel in copied) if v}
    id_args = _git_identity_fallback_args(wt_dir)
    commit = _run_git(
        wt_dir,
        [*id_args, "commit", "-m", f"human:external baseline: {len(copied)} pre-launch tracked edit(s)"],
    )
    if commit.returncode != 0:
        out["error"] = (commit.stderr or commit.stdout or "git commit failed").strip()[:200]
        # Never leave human edits staged in the worker index after a blocked hook (GIT-04).
        with contextlib.suppress(Exception):
            _run_git(wt_dir, ["reset", "--mixed", reset_to], timeout=60)
        out["fingerprints"] = fingerprints
        _write_pre_dirty_sidecar(wt_dir, fingerprints, "")
        return out
    sha = _run_git(wt_dir, ["rev-parse", "HEAD"])
    baseline = str(sha.stdout or "").strip()
    out["baseline_commit"] = baseline
    out["fingerprints"] = fingerprints
    reset_target = str(base_sha or "").strip() or "HEAD~1"
    reset = _run_git(wt_dir, ["reset", "--mixed", reset_target], timeout=60)
    if reset.returncode != 0:
        out["error"] = (reset.stderr or reset.stdout or "git reset failed").strip()[:200]
        return out
    _write_pre_dirty_sidecar(wt_dir, out["fingerprints"], baseline)
    return out


def _record_human_baseline(repo: str, scope_id: str, info: dict[str, Any], *, conn: Any = None) -> dict[str, Any]:
    """Persist the ``human:external`` baseline so it is findable later (PROJ-07).

    The durable, git-native record is a ref (``refs/human/external/<scope>``) pointing at the
    baseline commit, created with ``update-ref`` so no branch, tag or ``HEAD`` moves. When the
    caller has a bus connection the same facts are recorded as a workspace fact too; a missing
    connection is not an error, because the ref is the record of truth for the tree.
    """
    out: dict[str, Any] = {"ref": "", "recorded_fact": False}
    sha = str((info or {}).get("baseline_commit") or "").strip()
    if not (repo and scope_id and sha):
        return out
    ref = f"refs/human/external/{_safe_wt_slug(scope_id, 'scope')}"
    proc = _run_git(repo, ["update-ref", ref, sha], timeout=20)
    if proc.returncode == 0:
        out["ref"] = ref
        (info or {})["ref"] = ref
    if conn is None:
        return out
    put = getattr(_bus, "fact_put", None)
    if not callable(put):
        return out
    try:
        put(
            conn,
            scope_id,
            "workspace.pre_launch_dirty",
            {
                "files": list((info or {}).get("files") or []),
                "count": len(list((info or {}).get("files") or [])),
                "baseline_commit": sha,
                "ref": out["ref"],
            },
            kind="env",
            namespace="workspace",
            confidence=0.95,
            author_session="human:external",
            evidence_ref="pre_dirty_baseline",
        )
        out["recorded_fact"] = True
    except Exception as exc:
        logger.debug("human baseline fact skipped: %s", exc)
    return out


def worktree_base_sha(project_root: str, *candidates: Any) -> str:
    """Resolve the real 40-hex commit a lane worktree must branch from (SILENT-06).

    A recorded historical base (fork, resume, retried launch) wins over ``HEAD``: a fork that
    branched from today's tip would re-run the work the fork was created to redo. Candidates are
    ignored unless they are a full 40-hex commit id (a 16-hex tree fingerprint or a short sha is
    never a base), and the project's current ``HEAD`` is the last resort.
    """
    for cand in candidates:
        txt = str(cand or "").strip().lower()
        if len(txt) == 40 and all(ch in "0123456789abcdef" for ch in txt):
            return txt
    root = str(project_root or "").strip()
    if not root or not os.path.isdir(root):
        return ""
    try:
        proc = _run_git(root, ["rev-parse", "HEAD"])
    except Exception:
        return ""
    txt = (proc.stdout or "").strip().lower()
    if proc.returncode == 0 and len(txt) == 40 and all(ch in "0123456789abcdef" for ch in txt):
        return txt
    return ""


def _register_worktree_row(
    conn: Any,
    scope_id: str,
    wt_path: str,
    branch_name: str,
    base_sha: str,
    bus_root: Any,
    *,
    step_id: int = 0,
) -> None:
    """Record a provisioned worktree in the ``worktrees`` table (SILENT-02), never raising."""
    if conn is None or not str(scope_id or "").strip() or not str(wt_path or "").strip():
        return
    try:
        reg = getattr(_bus, "worktree_register", None)
        if not callable(reg):
            return
        reg(
            conn,
            str(scope_id),
            str(wt_path),
            step_id=int(step_id or 0),
            lane_key="",
            branch_name=str(branch_name or ""),
            base_sha=str(base_sha or ""),
            bus_root=str(bus_root or ""),
            status="active",
        )
    except Exception as exc:  # pragma: no cover - bookkeeping must never fail a provisioning
        logger.debug("worktree row registration skipped: %s", exc)


def provision_worker_worktree(
    project_root: str | os.PathLike[str],
    bus_root: str | os.PathLike[str],
    scope_id: str,
    lane_name: str,
    base_sha: str = "",
    *,
    allow_dep_install: bool = False,
    lane_paths: Any = (),
    conn: Any = None,
    step_id: int = 0,
) -> dict[str, Any]:
    """Provision a native git worktree under `<bus_root>/worktrees/<scope>/<lane>` or `<bus_root>/wt/<hash>`.

    Git owns the branch/index/admin bookkeeping; this function only records the returned
    path/branch/base metadata in the work packet. Submodules are initialised with
    ``git submodule update --init --recursive``.

    Beyond the branch itself this function makes the lane *runnable*:

    * PROJ-09 — an umbrella folder (``frontend/.git`` + ``backend/.git``) is provisioned from the
      nested repository the lane's paths belong to instead of failing on "not a git repository";
    * PROJ-02 — an unborn ``HEAD`` gets a shared baseline root commit (and a ``shadow_git``
      repository) so integrity probes and tree digests work from commit zero;
    * PROJ-07 — pre-launch tracked edits are copied in and committed as a ``human:external``
      baseline instead of being silently absent from the lane;
    * PROJ-10 — ``node_modules``/``.venv``/``vendor``/``target``/``.gradle``/``.cargo`` are
      junctioned and ``.worktreeinclude`` test-env files are copied read-only.
    """
    proj = str(_path_utils.norm_abs_path(project_root)) if str(project_root or "").strip() else ""
    if not proj or not os.path.isdir(proj):
        return {"ok": False, "fallback": "shared_claims", "reason": "project_root directory missing"}
    target = _resolve_provisioning_repo(proj, lane_paths)
    nested_repos = list(target.get("repos") or [])
    repo = str(target.get("repo") or "").strip() or proj
    if str(target.get("mode") or "") in ("ambiguous", "no_repo") and not str(target.get("repo") or "").strip():
        # An umbrella folder with several repositories and no path to disambiguate: guessing one
        # would provision a worktree of the wrong project, so refuse with the topology named.
        return {
            "ok": False,
            "fallback": "shared_claims",
            "reason": str(target.get("reason") or "no repository to provision from"),
            "nested_repos": nested_repos,
            "provisioning_repo": "",
            "next": "Pass project_root=<subrepo> for the lane, or declare paths= so the subrepo can be resolved.",
        }
    if not os.path.isdir(repo):
        return {
            "ok": False,
            "fallback": "shared_claims",
            "reason": f"no repository to provision from: {target.get('reason') or 'project root is not a repository'}",
            "nested_repos": nested_repos,
            "provisioning_repo": "",
            "next": "Pass project_root=<subrepo> for the lane, or declare paths= so the subrepo can be resolved.",
        }
    try:
        chk = _run_git(repo, ["rev-parse", "--is-inside-work-tree"])
    except Exception as exc:
        return {"ok": False, "fallback": "shared_claims", "reason": f"git unavailable: {exc}", "nested_repos": nested_repos}
    if chk.returncode != 0 or chk.stdout.strip().lower() != "true":
        return {
            "ok": False,
            "fallback": "shared_claims",
            "reason": "not a git repository",
            "nested_repos": nested_repos,
            "provisioning_repo": repo,
        }

    unborn = False
    shadow_info: dict[str, Any] = {}
    baseline_info: dict[str, Any] = {}
    head_proc = _run_git(repo, ["rev-parse", base_sha or "HEAD"])
    if head_proc.returncode != 0 or not head_proc.stdout.strip():
        if not _unborn_head(repo):
            return {"ok": False, "fallback": "shared_claims", "reason": "no valid base commit (empty repo)"}
        unborn = True
        baseline_info = _shared_unborn_baseline(repo, str(bus_root), base_hint=str(base_sha or ""))
        if not baseline_info.get("ok"):
            return {
                "ok": False,
                "fallback": "shared_claims",
                "reason": f"unborn HEAD and no baseline commit could be minted: {baseline_info.get('error') or 'unknown'}",
                "unborn_head": True,
            }
        shadow_info = _activate_unborn_shadow(repo, str(bus_root), scope_id)
        head_proc = _run_git(repo, ["rev-parse", baseline_info["commit"]])
        if head_proc.returncode != 0 or not head_proc.stdout.strip():
            return {"ok": False, "fallback": "shared_claims", "reason": "unborn HEAD baseline commit disappeared"}
    resolved_base = head_proc.stdout.strip()

    sc_slug = _safe_wt_slug(scope_id, "scope")
    ln_slug = _safe_wt_slug(lane_name, "lane")
    branch_name = f"swarm/{sc_slug}/{ln_slug}"
    wt_dir, is_hashed = _worktree_dir_for_lane(bus_root, scope_id, lane_name)
    os.makedirs(os.path.dirname(wt_dir), exist_ok=True)
    submodule_info: dict[str, Any] = {"ok": True, "submodules": False}
    provenance: dict[str, Any] = {
        "nested_repos": nested_repos,
        "unborn_head": unborn,
    }
    if os.path.normcase(repo) != os.path.normcase(proj):
        provenance["provisioning_repo"] = repo
    if shadow_info:
        provenance["shadow_git"] = shadow_info
    if baseline_info.get("commit"):
        provenance["unborn_baseline_commit"] = str(baseline_info["commit"])
        provenance["unborn_baseline_cached"] = bool(baseline_info.get("cached"))

    with _git_repo_lock(repo):
        if _git_worktree_is_healthy(wt_dir):
            if is_hashed:
                _write_wt_sidecar(wt_dir, scope_id, lane_name, branch_name)
            submodule_info = _ensure_submodules(wt_dir)
            if not submodule_info.get("ok"):
                return {
                    "ok": False,
                    "fallback": "shared_claims",
                    "worktree_path": wt_dir.replace("\\", "/"),
                    "branch_name": branch_name,
                    "reason": f"submodule init failed: {submodule_info.get('error')}",
                    "submodules": submodule_info,
                }
            _register_worktree_row(
                conn, scope_id, wt_dir.replace("\\", "/"), branch_name, resolved_base, bus_root, step_id=step_id
            )
            return {
                "ok": True,
                "mode": "worktree",
                "worktree_path": wt_dir.replace("\\", "/"),
                "branch_name": branch_name,
                "base_sha": resolved_base,
                "reused": True,
                **provenance,
                **({"submodules": submodule_info} if submodule_info.get("submodules") else {}),
            }

        # A directory left behind without a live admin entry is stale; git cannot add over it.
        if os.path.isdir(wt_dir):
            _run_git(repo, ["worktree", "prune"])
            if not _git_worktree_is_healthy(wt_dir):
                _remove_worktree_dir_force(wt_dir)

        add_proc = _add_worktree_native(repo, wt_dir, "-B", branch_name, wt_dir, resolved_base)
        if add_proc.returncode != 0:
            return {
                "ok": False,
                "fallback": "shared_claims",
                "reason": (add_proc.stderr or add_proc.stdout or "git worktree add failed").strip()[:300],
                **provenance,
            }
        if is_hashed:
            _write_wt_sidecar(wt_dir, scope_id, lane_name, branch_name)
        submodule_info = _ensure_submodules(wt_dir)
        if not submodule_info.get("ok"):
            # Refuse a half-provisioned lane instead of handing a worker empty submodule dirs.
            _run_git(repo, ["worktree", "remove", "--force", wt_dir])
            _run_git(repo, ["worktree", "prune"])
            return {
                "ok": False,
                "fallback": "shared_claims",
                "reason": f"submodule init failed: {submodule_info.get('error')}",
                "submodules": submodule_info,
            }

    # Hydrate polyglot dependency trees (junction/symlink only, never a copy).
    hydration = _hydrate_worktree_deps(proj if os.path.isdir(proj) else repo, wt_dir)
    # `.worktreeinclude`: user-listed extras, with test-env files copied read-only.
    includes = _apply_worktreeinclude(proj, wt_dir)
    # PROJ-07: pre-dirty tracked edits ride along under an explicit human:external baseline.
    pre_dirty: dict[str, Any] = {}
    if not unborn:
        pre_dirty = _copy_pre_dirty_edits(proj, wt_dir, base_sha=resolved_base)
        if pre_dirty.get("files"):
            _record_human_baseline(repo, scope_id, pre_dirty, conn=conn)

    out: dict[str, Any] = {
        "ok": True,
        "mode": "worktree",
        "worktree_path": wt_dir.replace("\\", "/"),
        "branch_name": branch_name,
        "base_sha": resolved_base,
        "reused": False,
        **provenance,
        **({"hydration": hydration} if (hydration.get("linked") or hydration.get("shared")) else {}),
        **(
            {
                "worktreeinclude": {
                    "copied": includes.get("copied") or [],
                    "linked": includes.get("linked") or [],
                    "protected_test_env": includes.get("protected_test_env") or [],
                    "refused": includes.get("refused") or [],
                }
            }
            if (includes.get("copied") or includes.get("linked") or includes.get("refused"))
            else {}
        ),
        **(
            {
                "pre_dirty": {
                    "files": pre_dirty.get("files") or [],
                    "count": len(pre_dirty.get("files") or []),
                    "label": "human:external",
                    "baseline_commit": str(pre_dirty.get("baseline_commit") or ""),
                    "ref": str(pre_dirty.get("ref") or ""),
                    **({"error": pre_dirty["error"]} if pre_dirty.get("error") else {}),
                }
            }
            if pre_dirty.get("files")
            else {}
        ),
    }
    _register_worktree_row(
        conn, scope_id, wt_dir.replace("\\", "/"), branch_name, resolved_base, bus_root, step_id=step_id
    )
    return out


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
    """Stage filtered non-junction, non-secret, non-ignored paths and commit cleanly, checking returncodes.

    Every failure is reported as ``(False, reason, False)`` — git timeouts on status/add/diff,
    an oversized single file (PROJ-08) and hook/lock rejections all surface as ``commit_failed``
    instead of silently leaving the lane's work uncommitted.
    """
    wt_abs = str(_path_utils.norm_abs_path(worktree_path))
    try:
        st_proc = _run_git_scaled(wt_abs, ["status", "--porcelain=v1", "-z", "-uall"], text=False)
    except subprocess.TimeoutExpired:
        return False, "git status timed out (the worktree is very large or the index is locked)", False
    except OSError as exc:
        return False, f"git status could not start: {exc}"[:300], False
    if st_proc.returncode != 0:
        err = (st_proc.stderr or st_proc.stdout or b"git status failed").decode("utf-8", errors="replace").strip()
        return False, err[:300], False
    raw_out = st_proc.stdout or b""
    if not raw_out:
        return True, "", False

    paths_to_stage: list[str] = []
    seen: set[str] = set()
    # PROJ-09: a nested repository inside the worktree is its own commit target. Staging it would
    # embed a gitlink (or silently swallow the sub-repo's files) in the parent lane's commit.
    guard = _guard_paths_module()
    detect_fn = getattr(guard, "detect_nested_repo_roots", None) if guard is not None else None
    owner_fn = getattr(guard, "nested_repo_root_for_path", None) if guard is not None else None
    nested_roots: list[dict[str, Any]] = []
    if callable(detect_fn):
        with contextlib.suppress(Exception):
            nested_roots = list(detect_fn(wt_abs) or [])
    subrepo_changes: list[str] = []
    # PROJ-07: files copied in from a dirty project_root stay the human's until the lane changes
    # them. Their bytes are fingerprinted at provision time, so an untouched edit is never staged
    # under the worker's name (which would collide with the human's live working tree at
    # integration).
    pre_dirty_fp = _read_pre_dirty_sidecar(wt_abs)

    def _add_path(candidate: str, *, allow_missing: bool = False) -> None:
        c = str(candidate or "").strip().replace("\\", "/").lstrip("./")
        if not c or c in seen or _handback_skip_rel(c):
            return
        fp = pre_dirty_fp.get(c)
        if fp and _file_sha256(os.path.join(wt_abs, c)) == fp:
            return
        if nested_roots and callable(owner_fn):
            with contextlib.suppress(Exception):
                if owner_fn(os.path.join(wt_abs, c), nested_roots):
                    subrepo_changes.append(c)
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

    if subrepo_changes:
        logger.warning(
            "swarm worktree commit: %d path(s) belong to a nested repository and were left for it (%s)",
            len(subrepo_changes),
            ", ".join(subrepo_changes[:4]),
        )
    if not paths_to_stage:
        return True, "", False

    # PROJ-08 / GP7-03: honor 0 = unlimited; only reject oversized files when explicitly capped.
    max_file_bytes = int(MAX_SINGLE_FILE_COMMIT_BYTES or 0)
    oversized: list[str] = []
    if max_file_bytes > 0:
        for rel in paths_to_stage:
            try:
                size = os.path.getsize(os.path.join(wt_abs, rel))
            except OSError:
                continue
            if size > max_file_bytes:
                oversized.append(f"{rel} ({size / (1024 * 1024):.1f} MiB)")
    if oversized:
        limit_mib = max_file_bytes // (1024 * 1024)
        return (
            False,
            (
                f"refusing to commit oversized file(s) over {limit_mib} MiB: "
                + ", ".join(oversized[:5])
                + (" …" if len(oversized) > 5 else "")
                + f". Add generated data/binaries to .gitignore or publish them with hive_artifact "
                f"(nothing over {limit_mib} MiB is auto-committed)."
            )[:600],
            False,
        )

    # PROJ-08 / GP7-04: honor 0 = disabled; never silently wipe .ipynb cell outputs unless configured.
    nb_strip_bytes = int(NOTEBOOK_OUTPUT_STRIP_BYTES or 0)
    if nb_strip_bytes > 0:
        for rel in paths_to_stage:
            if rel.lower().endswith(".ipynb"):
                note = _strip_oversized_notebook_outputs(wt_abs, rel, max_bytes=nb_strip_bytes)
                if note:
                    logger.warning("swarm worktree commit: %s", note)

    nul_payload = ("\x00".join(paths_to_stage) + "\x00").encode("utf-8")
    try:
        add_proc = _run_git_scaled(
            wt_abs,
            ["add", "--pathspec-from-file=-", "--pathspec-file-nul"],
            timeout=int(min(300, max(30, 10 + len(paths_to_stage)))),
            input_data=nul_payload,
            text=False,
        )
    except subprocess.TimeoutExpired:
        return (
            False,
            f"git add timed out while staging {len(paths_to_stage)} path(s) (a huge file or a locked index)",
            False,
        )
    except OSError as exc:
        return False, f"git add could not start: {exc}"[:300], False
    if add_proc.returncode != 0:
        err = (add_proc.stderr or add_proc.stdout or b"git add failed").decode("utf-8", errors="replace").strip()
        return False, err[:300], False

    try:
        cached_chk = _run_git_scaled(wt_abs, ["diff", "--cached", "--quiet"], timeout=30)
    except subprocess.TimeoutExpired:
        return False, "git diff --cached timed out (the staged diff is too large to verify)", False
    except OSError as exc:
        return False, f"git diff could not start: {exc}"[:300], False
    if cached_chk.returncode == 0:
        return True, "", False

    id_args = _git_identity_fallback_args(wt_abs)
    # Repository hooks are part of the repo's policy (secret scanning, lint, commit-msg):
    # never bypass them. A hook failure surfaces as commit_failed with its stderr.
    try:
        c_proc = _run_git(wt_abs, [*id_args, "commit", "-m", commit_msg])
    except subprocess.TimeoutExpired:
        return False, "git commit timed out (a pre-commit hook may be hanging)", False
    except OSError as exc:
        return False, f"git commit could not start: {exc}"[:300], False
    if c_proc.returncode != 0:
        err = (c_proc.stderr or c_proc.stdout or "git commit failed").strip()
        if _git_error_is_lock_contention(err):
            if _reap_stale_index_lock(wt_abs, force=True).get("reaped"):
                c_proc = _run_git(wt_abs, [*id_args, "commit", "-m", commit_msg])
                if c_proc.returncode == 0:
                    sha_proc = _run_git(wt_abs, ["rev-parse", "HEAD"])
                    return True, (sha_proc.stdout or "").strip(), True
                err = (c_proc.stderr or c_proc.stdout or "git commit failed").strip()
        return False, err[:300], False

    sha_proc = _run_git(wt_abs, ["rev-parse", "HEAD"])
    return True, (sha_proc.stdout or "").strip(), True


def _integrate_plan(conn: Any, scope_id: str, *, bus_root: str = "", project_root: str = "") -> dict[str, Any]:
    """Which integrate branch this scope's lanes must land on (TOPO-06).

    The bus decides the topology (``_bus.scope_integrate_plan``); this function only supplies a
    safe default when the bus is older or the call is offline. A child scope resolves to its
    *parent's* integrate branch so ``project_root`` is never mutated underneath sibling lanes.
    """
    fn = getattr(_bus, "scope_integrate_plan", None)
    if callable(fn) and conn is not None:
        try:
            res = fn(conn, scope_id)
            if isinstance(res, dict) and res.get("ok"):
                return res
        except Exception as exc:
            logger.debug("scope_integrate_plan failed (%s): %s", scope_id, exc)
    return {
        "ok": True,
        "scope_id": scope_id,
        "integrate_scope_id": scope_id,
        "target": "own_integrate",
        "mutates_project_root": True,
        "parent_scope_id": "",
        "parent_live_lanes": 0,
        "reason": "integrate topology unavailable; this scope owns its own integrate branch",
    }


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

    plan = _integrate_plan(conn, scope_id, bus_root=str(bus_root or ""), project_root=proj)
    int_scope = str(plan.get("integrate_scope_id") or scope_id)
    decide = {
        "integrate_target": str(plan.get("target") or "own_integrate"),
        "integrate_scope_id": int_scope,
        "mutates_project_root": bool(plan.get("mutates_project_root", True)),
        "parent_scope_id": str(plan.get("parent_scope_id") or ""),
        "integrate_reason": str(plan.get("reason") or ""),
    }
    sc_slug = _safe_wt_slug(int_scope, "scope")
    int_branch = f"swarm/{sc_slug}/integrate"
    int_wt, int_hashed = _worktree_dir_for_lane(bus_root, int_scope, "_integrate")
    os.makedirs(os.path.dirname(int_wt), exist_ok=True)

    _lock_cm = _git_repo_lock(proj)
    try:
        _lock_cm.__enter__()
    except TimeoutError as _lock_exc:
        # Never let a stale repo lock look like a successful submit: surface it as a state the
        # caller (hive_submit / hive_scope) can report instead of swallowing the exception.
        if qid and callable(upd_fn):
            upd_fn(
                conn,
                qid,
                state="repo_lock_stale",
                resolution_summary=f"Git repo lock unavailable: {_lock_exc}"[:2000],
            )
        return {
            "ok": False,
            "state": "repo_lock_stale",
            "queue_id": qid,
            "branch_name": branch_name,
            "integrate_branch": int_branch,
            **decide,
            "error": str(_lock_exc),
            "error_code": "repo_lock_stale",
        }
    try:
        registered_int = _registered_worktree_for_branch(proj, int_branch)
        if registered_int and _git_worktree_is_healthy(registered_int):
            int_wt = registered_int
        if not os.path.isdir(int_wt):
            chk_int = _run_git(proj, ["rev-parse", "--verify", int_branch])
            if chk_int.returncode != 0:
                br_proc = _run_git(proj, ["branch", int_branch, base_sha or "HEAD"])
                if br_proc.returncode != 0:
                    err = (br_proc.stderr or br_proc.stdout or "git branch integrate failed").strip()[:300]
                    return {"ok": False, "state": "error", "queue_id": qid, "error": err}
            add_int = _add_worktree_native(proj, int_wt, int_wt, int_branch)
            if add_int.returncode != 0:
                err = (add_int.stderr or add_int.stdout or "git worktree add integrate failed").strip()[:300]
                return {"ok": False, "state": "error", "queue_id": qid, "error": err}
        if int_hashed:
            _write_wt_sidecar(int_wt, scope_id, "_integrate", int_branch)
        sub_int = _ensure_submodules(int_wt)
        if not sub_int.get("ok"):
            return {
                "ok": False,
                "state": "error",
                "queue_id": qid,
                "error": f"integrate worktree submodule init failed: {sub_int.get('error')}"[:300],
            }

        # Stage filtered non-junction/non-secret/non-ignored changes & commit (hooks run).
        if worktree_path and os.path.isdir(worktree_path):
            c_ok, c_info, _did_commit = _stage_and_commit_worktree(
                worktree_path, f"swarm({lane_name}): submit step #{step_id}"
            )
            if not c_ok:
                if qid and callable(upd_fn):
                    upd_fn(
                        conn,
                        qid,
                        state="commit_failed",
                        resolution_summary=f"Failed to commit worktree {lane_name}: {c_info}",
                    )
                return {
                    "ok": False,
                    "state": "commit_failed",
                    "queue_id": qid,
                    "branch_name": branch_name,
                    "integrate_branch": int_branch,
                    **decide,
                    "error": c_info,
                }

        id_args = _git_identity_fallback_args(int_wt)
        m_proc = _run_git(int_wt, [*id_args, "merge", "--no-edit", branch_name])
        if m_proc.returncode != 0:
            m_err = (m_proc.stderr or m_proc.stdout or "")
            if _git_error_is_lock_contention(str(m_err)):
                if _reap_stale_index_lock(int_wt, force=True).get("reaped") or _reap_stale_index_lock(proj, force=True).get("reaped"):
                    m_proc = _run_git(int_wt, [*id_args, "merge", "--no-edit", branch_name])
        if m_proc.returncode == 0:
            if qid and callable(upd_fn):
                upd_fn(conn, qid, state="merged", resolution_summary=f"Integrated {branch_name} onto {int_branch} (native git merge)")
            return {"ok": True, "state": "merged", "queue_id": qid, "integrate_branch": int_branch, **decide}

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
        out = {
            "ok": False,
            "state": "conflict",
            "queue_id": qid,
            "branch_name": branch_name,
            "integrate_branch": int_branch,
            **decide,
            "conflict_files": conflict_files,
            "refinery_packet": {
                "lane_name": lane_name,
                "branch_name": branch_name,
                "integrate_branch": int_branch,
                "conflict_files": conflict_files,
                "queue_id": qid,
            },
        }
        if not conflict_files:
            out["error"] = (m_proc.stderr or m_proc.stdout or "git merge failed").strip()[:300]
        return out
    finally:
        _lock_cm.__exit__(None, None, None)


def _git_dir_for(repo_root: str | os.PathLike[str]) -> Path | None:
    """Resolve the git dir of *repo_root*, following a worktree ``.git`` pointer file."""
    proj = _path_utils.norm_abs_path(repo_root)
    dot_git = Path(proj) / ".git"
    if dot_git.is_dir():
        return _path_utils.norm_abs_path(dot_git, resolve_symlinks=True)
    if dot_git.is_file():
        with contextlib.suppress(OSError):
            line = dot_git.read_text(encoding="utf-8", errors="ignore").strip()
            if line.lower().startswith("gitdir:"):
                raw = line.split(":", 1)[1].strip()
                cand = Path(raw)
                if not cand.is_absolute():
                    cand = Path(proj) / cand
                if cand.is_dir():
                    return _path_utils.norm_abs_path(cand, resolve_symlinks=True)
    with contextlib.suppress(Exception):
        proc = _run_git(proj, ["rev-parse", "--absolute-git-dir"], timeout=10)
        if proc.returncode == 0 and str(proc.stdout or "").strip():
            cand = Path(str(proc.stdout).strip())
            if cand.is_dir():
                return _path_utils.norm_abs_path(cand, resolve_symlinks=True)
    return None


def _reap_stale_index_lock(
    repo_root: str | os.PathLike[str],
    *,
    min_age_s: float = _INDEX_LOCK_STALE_S,
    force: bool = False,
) -> dict[str, Any]:
    """Delete ``.git/index.lock`` only when it is old enough to belong to a dead git process.

    Returns ``{reaped, path, age_s, reason}``; never raises. Even when ``force=True``, a fresh
    lock younger than *min_age_s* is NEVER deleted (protects concurrent IDE/user git commands,
    GIT-03).
    """
    git_dir = _git_dir_for(repo_root)
    if git_dir is None:
        return {"reaped": False, "reason": "no_git_dir"}
    lock_path = Path(git_dir) / "index.lock"
    if not lock_path.is_file():
        return {"reaped": False, "path": str(lock_path), "reason": "absent"}
    try:
        age = max(0.0, time.time() - float(lock_path.stat().st_mtime))
    except OSError as exc:
        return {"reaped": False, "path": str(lock_path), "reason": "stat_failed", "error": str(exc)[:200]}
    effective_min_age = max(0.0, float(min_age_s if min_age_s is not None else _INDEX_LOCK_STALE_S))
    if age < effective_min_age:
        return {"reaped": False, "path": str(lock_path), "age_s": round(age, 3), "reason": "fresh_lock"}
    try:
        os.unlink(str(lock_path))
    except OSError as exc:
        return {"reaped": False, "path": str(lock_path), "age_s": round(age, 3), "reason": "unlink_failed", "error": str(exc)[:200]}
    return {"reaped": True, "path": str(lock_path), "age_s": round(age, 3), "reason": "stale_lock_reaped"}


def _git_error_is_lock_contention(err_text: str) -> bool:
    low = str(err_text or "").lower()
    return "index.lock" in low or ("unable to create" in low and "file exists" in low)


def _git_worktree_is_healthy(wt_dir: str | os.PathLike[str]) -> bool:
    """True when *wt_dir* still resolves to a usable git work tree (admin entry intact)."""
    if not os.path.isdir(wt_dir):
        return False
    with contextlib.suppress(Exception):
        proc = _run_git(wt_dir, ["rev-parse", "--is-inside-work-tree"], timeout=10)
        return proc.returncode == 0 and str(proc.stdout or "").strip().lower() == "true"
    return False


def _registered_worktree_for_branch(repo_root: str, branch_name: str) -> str:
    """Return the path git has registered for *branch_name*, or "" (git owns this bookkeeping)."""
    if not (repo_root and branch_name):
        return ""
    with contextlib.suppress(Exception):
        proc = _run_git(repo_root, ["worktree", "list", "--porcelain"], timeout=10)
        if proc.returncode != 0:
            return ""
        cur = ""
        for line in str(proc.stdout or "").splitlines():
            if line.startswith("worktree "):
                cur = line[len("worktree ") :].strip()
            elif line.strip() == f"branch refs/heads/{branch_name}" and cur:
                return cur.replace("\\", "/")
    return ""


def _has_gitmodules(repo_root: str | os.PathLike[str]) -> bool:
    """True when *repo_root* declares submodules — the only reason to spawn ``git submodule``."""
    try:
        return os.path.isfile(os.path.join(os.fspath(repo_root), ".gitmodules"))
    except (TypeError, OSError, ValueError):
        return False


def _submodule_paths(repo_root: str | os.PathLike[str]) -> tuple[bool, list[str]]:
    """Return ``(has_gitmodules, uninitialised_paths)`` for *repo_root*."""
    if not _has_gitmodules(repo_root):
        return False, []
    missing: list[str] = []
    with contextlib.suppress(Exception):
        proc = _run_git(repo_root, ["submodule", "status"], timeout=20)
        if proc.returncode == 0:
            for line in str(proc.stdout or "").splitlines():
                if line.startswith("-"):
                    parts = line[1:].strip().split()
                    if len(parts) >= 2:
                        missing.append(parts[1])
    return True, missing


def _ensure_submodules(repo_root: str | os.PathLike[str], *, timeout: int = 180) -> dict[str, Any]:
    """Initialise submodules with native ``git submodule update --init --recursive``.

    Repos without ``.gitmodules`` are a no-op. Local file-protocol remotes are enabled for
    this one command so vendored/relative submodules initialise without a global config flip.
    """
    if not _has_gitmodules(repo_root):
        # No `.gitmodules` => nothing to initialise, so never spawn `git submodule status`
        # or `git submodule update` (1.2-1.9 s per worktree spawn on Windows). This is the
        # common case for every ordinary repository: the whole cost of touching a worktree
        # stays in `git worktree add`, not in a no-op submodule probe.
        return {"ok": True, "submodules": False, "initialised": []}
    has_gitmod, missing = _submodule_paths(repo_root)
    if not has_gitmod:  # pragma: no cover - _has_gitmodules already answered
        return {"ok": True, "submodules": False, "initialised": []}
    proc = _run_git(
        repo_root,
        ["-c", "protocol.file.allow=always", "submodule", "update", "--init", "--recursive"],
        timeout=timeout,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "git submodule update --init failed").strip()
        return {"ok": False, "submodules": True, "missing_before": missing, "error": err[:300]}
    _, still_missing = _submodule_paths(repo_root)
    if still_missing:
        return {
            "ok": False,
            "submodules": True,
            "missing_before": missing,
            "missing_after": still_missing,
            "error": "submodule directories still uninitialised after update",
        }
    return {"ok": True, "submodules": True, "initialised": missing}


def _rmtree_clear_readonly(wt_dir: str) -> None:
    """Remove a directory tree on Windows/POSIX, clearing read-only bits safely."""
    import stat
    import sys

    def _on_exc(func: Any, path: str, _exc: BaseException) -> None:
        with contextlib.suppress(OSError):
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)

    if sys.version_info >= (3, 12):
        shutil.rmtree(wt_dir, onexc=_on_exc)
    else:
        shutil.rmtree(wt_dir, onerror=lambda fn, p, _ei: _on_exc(fn, p, OSError()))


def _remove_worktree_dir_force(wt_dir: str, *, retries: int = 4) -> bool:
    """Remove *wt_dir* with bounded exponential backoff for transient AV/Defender locks (GIT-12)."""
    delays = (0.1, 0.25, 0.5, 1.0)
    attempts = max(1, int(retries))
    for i in range(attempts):
        if not os.path.isdir(wt_dir):
            return True
        _unlink_worktree_junctions(wt_dir)
        try:
            _rmtree_clear_readonly(wt_dir)
        except OSError:
            if i + 1 < attempts:
                time.sleep(delays[min(i, len(delays) - 1)])
                continue
            return False
        if not os.path.isdir(wt_dir):
            return True
        if i + 1 < attempts:
            time.sleep(delays[min(i, len(delays) - 1)])
    return not os.path.isdir(wt_dir)


def _add_worktree_native(project_root: str, wt_dir: str, *args: str) -> subprocess.CompletedProcess[Any]:
    """Run ``git worktree add``, repairing a stale index.lock / stale admin entry once."""
    add_proc = _run_git(project_root, ["worktree", "add", *args])
    if add_proc.returncode == 0:
        return add_proc
    err = add_proc.stderr or add_proc.stdout or ""
    if _git_error_is_lock_contention(str(err)):
        if _reap_stale_index_lock(project_root, force=True).get("reaped"):
            add_proc = _run_git(project_root, ["worktree", "add", *args])
            if add_proc.returncode == 0:
                return add_proc
            err = add_proc.stderr or add_proc.stdout or ""
    low = str(err).lower()
    if "already registered" in low or "already exists" in low or "already checked out" in low:
        _run_git(project_root, ["worktree", "prune"])
        if os.path.isdir(wt_dir) and not _git_worktree_is_healthy(wt_dir):
            _remove_worktree_dir_force(wt_dir)
        add_proc = _run_git(project_root, ["worktree", "add", *args])
    return add_proc


def _remove_single_worktree(project_root: str, wt_dir: str, branch_name: str = "") -> dict[str, Any]:
    """Remove one worktree with native ``git worktree remove --force`` + ``git worktree prune``.

    Always detaches NTFS junctions / POSIX symlinks BEFORE git or shutil can traverse them so
    dependency targets (.venv, node_modules, ...) are never deleted. A stale ``index.lock`` in
    the project repo is repaired rather than left to block every later integration.
    """
    result: dict[str, Any] = {"ok": False, "path": str(wt_dir or ""), "removed": False, "pruned": False, "stale_lock_reaped": False}
    if not wt_dir:
        return result
    # Always detach NTFS junctions / POSIX symlinks BEFORE git worktree remove AND shutil.rmtree
    # so target dependency directories (.venv, node_modules, etc.) are NEVER traversed or deleted.
    _unlink_worktree_junctions(wt_dir)
    if project_root and os.path.isdir(project_root) and _git_worktree_is_healthy(project_root):
        with _git_repo_lock(project_root):
            rm = _run_git(project_root, ["worktree", "remove", "--force", wt_dir])
            if rm.returncode != 0 and _git_error_is_lock_contention(str(rm.stderr or rm.stdout or "")):
                reap = _reap_stale_index_lock(project_root, force=True)
                result["stale_lock_reaped"] = bool(reap.get("reaped"))
                if reap.get("reaped"):
                    rm = _run_git(project_root, ["worktree", "remove", "--force", wt_dir])
            _unlink_worktree_junctions(wt_dir)
            if os.path.isdir(wt_dir):
                # Retry bounded backoff for transient AV/Defender WinError-32 locks before pruning (GIT-12).
                _remove_worktree_dir_force(wt_dir)
                result["fallback_rmtree"] = True
            if not os.path.isdir(wt_dir):
                prune = _run_git(project_root, ["worktree", "prune"])
                result["pruned"] = prune.returncode == 0
            else:
                result["pruned"] = False
            result["removed"] = not os.path.isdir(wt_dir)
            sidecar = f"{os.path.abspath(wt_dir)}.meta.json"
            if os.path.isfile(sidecar):
                with contextlib.suppress(OSError):
                    os.remove(sidecar)
            if branch_name:
                # Branches are kept on purpose: an unmerged lane branch is the only record of work
                # that never landed (cleanup reports it instead of deleting it).
                pass
            result["ok"] = bool(result["removed"])
        return result
    _unlink_worktree_junctions(wt_dir)
    with contextlib.suppress(OSError):
        _rmtree_clear_readonly(wt_dir)
    sidecar = f"{os.path.abspath(wt_dir)}.meta.json"
    if os.path.isfile(sidecar):
        with contextlib.suppress(OSError):
            os.remove(sidecar)
    result["removed"] = not os.path.isdir(wt_dir)
    result["ok"] = bool(result["removed"])
    return result

