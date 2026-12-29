"""Dual Project Engine: Git Worktree isolation and Non-Git Scoped/Copy workspaces."""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import time
import unicodedata
import uuid
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from . import swarm_resilience

EffectiveWorkspaceMode = Literal["git_worktree", "shared_scoped", "isolated_copy", "remote_scoped"]
UiWorkspaceMode = Literal["git_worktree", "non_git_workspace", "remote_scoped"]

_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".swarm",
        ".git",
        ".worktrees",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "node_modules",
        ".venv",
        "venv",
    }
)
_MAX_MANIFEST_BYTES = 8 * 1024 * 1024
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:$")
_SWARM_PROTECTED_PREFIXES: tuple[str, ...] = (
    ".swarm/artifacts/",
    ".swarm/workspaces/",
    ".swarm/backups/",
)
_SWARM_PROTECTED_DIRS: frozenset[str] = frozenset(
    {".swarm/artifacts", ".swarm/workspaces", ".swarm/backups"}
)
_REPO_LOCKS_GUARD = threading.Lock()
_REPO_LOCKS: OrderedDict[Path, threading.RLock] = OrderedDict()
_MAX_REPO_LOCKS = 64


def _get_repo_lock(repo_root: Path) -> threading.RLock:
    """Return a per-repository reentrant lock to prevent concurrent Git lock races on Windows."""
    key = repo_root.resolve()
    with _REPO_LOCKS_GUARD:
        existing = _REPO_LOCKS.get(key)
        if existing is not None:
            _REPO_LOCKS.move_to_end(key)
            return existing
        lock = threading.RLock()
        _REPO_LOCKS[key] = lock
        while len(_REPO_LOCKS) > _MAX_REPO_LOCKS:
            _REPO_LOCKS.popitem(last=False)
        return lock


class WorkspaceError(ValueError):
    """Raised when workspace resolution, isolation, or scope validation fails."""


def _slug(raw: str, fallback: str) -> str:
    cleaned = _SAFE_SLUG_RE.sub("-", (raw or "").strip()).strip(".-")
    return cleaned[:48] or fallback


def _is_forbidden_root(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return True
    if resolved == resolved.parent:  # filesystem root (/ or C:\)
        return True
    try:
        if resolved == Path.home().resolve():
            return True
    except (RuntimeError, OSError):
        pass
    return False


def _clean_git_env() -> dict[str, str]:
    """Scrub GIT_DIR / GIT_WORK_TREE so nested git calls target the intended repo only."""
    env = dict(os.environ)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX"):
        env.pop(key, None)
    return env


def _run_git(args: Sequence[str], cwd: Path, *, timeout_s: float = 30.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=_clean_git_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
        **swarm_resilience.win32_subprocess_kwargs(),
    )


def detect_git_root(start_dir: Path) -> Path | None:
    """Detect Git repository toplevel, rejecting filesystem root and user $HOME."""
    if not start_dir.exists():
        return None
    target = start_dir if start_dir.is_dir() else start_dir.parent
    try:
        proc = _run_git(["rev-parse", "--show-toplevel"], cwd=target)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    raw_top = proc.stdout.strip()
    if not raw_top:
        return None
    top = Path(raw_top).resolve()
    if _is_forbidden_root(top):
        return None
    return top


def _git_has_head(repo_root: Path) -> bool:
    try:
        proc = _run_git(["rev-parse", "--verify", "HEAD"], cwd=repo_root)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


@dataclass(frozen=True, slots=True)
class WorkspaceResolution:
    """Resolved workspace mode for a swarm run."""

    effective_mode: EffectiveWorkspaceMode
    ui_mode: UiWorkspaceMode
    configured_mode: str
    project_root: Path
    is_git_repo: bool
    git_toplevel: Path | None
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "effective_mode": self.effective_mode,
            "mode": self.ui_mode,
            "configured_mode": self.configured_mode,
            "root": str(self.project_root),
            "is_git_repo": self.is_git_repo,
            "git_toplevel": str(self.git_toplevel) if self.git_toplevel else "",
            "reason": self.reason,
        }


def resolve_workspace_mode(
    project_root: Path,
    configured_mode: str = "auto",
    *,
    terminal_backend: str = "local",
) -> WorkspaceResolution:
    """Resolve Dual Project Engine mode without ever requiring git init on non-Git dirs."""
    mode = (configured_mode or "auto").strip().lower()
    if mode not in {"auto", "git_worktree", "shared_scoped", "isolated_copy", "remote_scoped"}:
        raise WorkspaceError(
            f"Unsupported workspace_mode {configured_mode!r}; expected auto, git_worktree, shared_scoped, isolated_copy, or remote_scoped."
        )
    backend = (terminal_backend or "local").strip().lower()
    if mode == "remote_scoped" or (mode == "auto" and backend in {"ssh", "docker"}):
        return WorkspaceResolution(
            effective_mode="remote_scoped",
            ui_mode="remote_scoped",
            configured_mode=mode,
            project_root=project_root,
            is_git_repo=False,
            git_toplevel=None,
            reason=f"remote_scoped mode (terminal.backend={backend})",
        )

    resolved_root = project_root.resolve()
    if _is_forbidden_root(resolved_root):
        raise WorkspaceError(
            f"Refusing to run swarm at protected filesystem root or home directory: {resolved_root}"
        )
    if not resolved_root.exists():
        resolved_root.mkdir(parents=True, exist_ok=True)

    git_top = detect_git_root(resolved_root)
    is_git = git_top is not None
    has_head = is_git and _git_has_head(git_top) if git_top is not None else False

    if mode == "git_worktree":
        if not is_git or git_top is None:
            raise WorkspaceError(
                f"workspace_mode='git_worktree' requires a valid Git repository (not found at {resolved_root})."
            )
        if not has_head:
            raise WorkspaceError(
                "workspace_mode='git_worktree' requires at least one commit (HEAD) before creating worktrees."
            )
        return WorkspaceResolution(
            effective_mode="git_worktree",
            ui_mode="git_worktree",
            configured_mode=mode,
            project_root=git_top,
            is_git_repo=True,
            git_toplevel=git_top,
            reason="explicit git_worktree mode",
        )

    if mode == "isolated_copy":
        return WorkspaceResolution(
            effective_mode="isolated_copy",
            ui_mode="non_git_workspace",
            configured_mode=mode,
            project_root=resolved_root,
            is_git_repo=is_git,
            git_toplevel=git_top,
            reason="explicit isolated_copy workspace mode",
        )

    if mode == "shared_scoped":
        return WorkspaceResolution(
            effective_mode="shared_scoped",
            ui_mode="non_git_workspace",
            configured_mode=mode,
            project_root=resolved_root,
            is_git_repo=is_git,
            git_toplevel=git_top,
            reason="explicit shared_scoped workspace mode",
        )

    # auto mode
    if is_git and has_head and git_top is not None:
        return WorkspaceResolution(
            effective_mode="git_worktree",
            ui_mode="git_worktree",
            configured_mode="auto",
            project_root=git_top,
            is_git_repo=True,
            git_toplevel=git_top,
            reason="auto-detected Git repository with valid HEAD",
        )

    return WorkspaceResolution(
        effective_mode="shared_scoped",
        ui_mode="non_git_workspace",
        configured_mode="auto",
        project_root=resolved_root,
        is_git_repo=is_git,
        git_toplevel=git_top,
        reason="auto-selected non-Git scoped workspace (zero git init required)",
    )


def _has_device_or_extended_prefix(text: str) -> bool:
    """Detect Windows extended-length, device, NT namespace, and UNC escape prefixes."""
    norm = text.replace("\\", "/")
    if norm in ("//?", "//.", "/??"):
        return True
    if norm.startswith(("//?/", "//./", "/??/")):
        return True
    if norm.lower().startswith("//unc/"):
        return True
    return False


def _is_symlink_or_junction(path: Path) -> bool:
    """Return True if *path* is a symlink or a Windows NTFS junction/reparse point."""
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    if os.name == "nt":
        isjunction_fn = getattr(os.path, "isjunction", None)
        if callable(isjunction_fn):
            try:
                if isjunction_fn(path):
                    return True
            except OSError:
                return True
        try:
            st = os.lstat(path)
            attrs = getattr(st, "st_file_attributes", 0)
            reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
            if bool(attrs & reparse):
                return True
        except FileNotFoundError:
            return False
        except OSError:
            return True
    return False


def _normalize_nt_segment(seg: str, raw_path: str) -> str:
    """Strip NTFS-aliased trailing dots and spaces on Windows, rejecting empty/traversal collapse."""
    if os.name != "nt" or seg in (".", ".."):
        return seg
    cleaned = seg.rstrip(". ")
    if not cleaned or cleaned == "..":
        raise WorkspaceError(f"Invalid Windows path segment {seg!r}: {raw_path}")
    return cleaned


def _atomic_write_text(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    """Atomically write *content* to *path* via same-directory temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(
        f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    )
    try:
        with open(tmp, "w", encoding=encoding) as handle:
            handle.write(content)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_copy_file(src: Path, dst: Path) -> None:
    """Atomically copy *src* to *dst* via same-directory temp file + os.replace."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(
        f".{dst.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    )
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_text_bounded(path: Path, *, max_bytes: int = _MAX_MANIFEST_BYTES) -> str:
    """Stream-read UTF-8 text from *path* rejecting payloads larger than *max_bytes*."""
    with open(path, "rb") as handle:
        raw = handle.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise WorkspaceError(f"File exceeds size limit ({max_bytes} bytes): {path.name}")
    return raw.decode("utf-8")


def _validate_contained_path(root: Path, rel: str) -> Path:
    """Validate *rel* contains no traversal/ADS/symlink/junction and resolves inside *root*."""
    norm = _normalize_rel_rule(rel)
    if norm == "." or _has_glob(norm):
        raise WorkspaceError(f"Invalid concrete relative path: {rel!r}")
    resolved_root = root.resolve()
    cur = resolved_root
    for seg in norm.split("/"):
        cur = cur / seg
        if _is_symlink_or_junction(cur):
            raise WorkspaceError(f"Refusing symlink/junction path component: {rel!r}")
    try:
        resolved_target = cur.resolve()
    except OSError as exc:
        raise WorkspaceError(f"Unresolvable path: {rel!r}") from exc
    if not resolved_target.is_relative_to(resolved_root):
        raise WorkspaceError(f"Path escapes containment root: {rel!r}")
    return cur


def _strip_explicit_dot_slash(posix: str) -> str:
    """Strip only explicit './' prefixes without mangling dotfiles ('.env') or '..'."""
    out = posix
    while out.startswith("./"):
        out = out[2:]
    return out


def _normalize_rel_rule(raw_path: str) -> str:
    """Normalize a relative path or glob rule without resolving against a root."""
    text = unicodedata.normalize("NFC", (raw_path or "").strip())
    if not text or "\x00" in text:
        raise WorkspaceError("Empty path is not permitted")
    if _has_device_or_extended_prefix(text):
        raise WorkspaceError(f"Extended/device path prefix is forbidden: {raw_path}")
    if text.startswith(("/", "\\")):
        raise WorkspaceError(f"Rooted path is forbidden: {raw_path}")
    p = Path(text)
    if p.drive:
        raise WorkspaceError(f"Drive-relative path is forbidden: {raw_path}")
    posix = text.replace("\\", "/")
    raw_parts = posix.split("/")
    if any(":" in part for part in raw_parts):
        raise WorkspaceError(f"Colon/NTFS ADS stream is forbidden: {raw_path}")
    posix = _strip_explicit_dot_slash(posix)
    if posix.startswith("/"):
        raise WorkspaceError(f"Rooted path is forbidden: {raw_path}")
    if not posix or posix == ".":
        return "."
    raw_parts = posix.split("/")
    parts: list[str] = []
    for raw_part in raw_parts:
        if not raw_part or raw_part == ".":
            continue
        if raw_part == "..":
            raise WorkspaceError(f"Path traversal '..' is forbidden: {raw_path}")
        if ":" in raw_part:
            raise WorkspaceError(f"Colon/NTFS ADS stream is forbidden: {raw_path}")
        cleaned = _normalize_nt_segment(raw_part, raw_path)
        parts.append(cleaned)
    if not parts:
        return "."
    return "/".join(parts)


def canonicalize_rel_path(raw_path: str, project_root: Path) -> str:
    """Canonicalize a workspace-relative POSIX path, rejecting traversal and symlink escapes."""
    text = unicodedata.normalize("NFC", (raw_path or "").strip())
    if not text or "\x00" in text:
        raise WorkspaceError("Empty path is not permitted")
    if _has_device_or_extended_prefix(text):
        raise WorkspaceError(f"Extended/device path prefix is forbidden: {raw_path}")

    resolved_root = project_root.resolve()
    p = Path(text)
    if p.is_absolute():
        norm_sep = text.replace("\\", "/")
        root_sep = str(resolved_root).replace("\\", "/")
        if norm_sep.startswith("//") and not root_sep.startswith("//"):
            raise WorkspaceError(f"UNC/network path is forbidden: {raw_path}")
        abs_parts = norm_sep.split("/")
        start_idx = 0
        if p.drive and _DRIVE_PREFIX_RE.match(p.drive):
            start_idx = 1
        elif abs_parts and _DRIVE_PREFIX_RE.match(abs_parts[0]):
            start_idx = 1
        for seg in abs_parts[start_idx:]:
            if not seg:
                continue
            if ":" in seg:
                raise WorkspaceError(f"Colon/NTFS ADS stream is forbidden: {raw_path}")
            if os.name == "nt" and seg not in (".", ".."):
                _normalize_nt_segment(seg, raw_path)
        try:
            resolved_target = p.resolve()
        except OSError as exc:
            raise WorkspaceError(f"Unresolvable path: {raw_path}") from exc
        if not resolved_target.is_relative_to(resolved_root):
            raise WorkspaceError(f"Path escapes project root: {raw_path}")
        rel = resolved_target.relative_to(resolved_root).as_posix()
        if not rel or rel == ".":
            return "."
        return "/".join(_normalize_nt_segment(seg, raw_path) for seg in rel.split("/") if seg) or "."

    rel = _normalize_rel_rule(text)
    if rel == ".":
        return "."

    if _has_glob(rel):
        prefix_parts: list[str] = []
        for seg in rel.split("/"):
            if _has_glob(seg):
                break
            prefix_parts.append(seg)
        if prefix_parts:
            cur = resolved_root
            for seg in prefix_parts:
                cur = cur / seg
                if _is_symlink_or_junction(cur):
                    raise WorkspaceError(
                        f"Path escapes project root via symlink or junction: {raw_path}"
                    )
            try:
                resolved_prefix = cur.resolve()
            except OSError as exc:
                raise WorkspaceError(f"Unresolvable path prefix: {raw_path}") from exc
            if not resolved_prefix.is_relative_to(resolved_root):
                raise WorkspaceError(
                    f"Path escapes project root via symlink or junction: {raw_path}"
                )
        return rel

    candidate = resolved_root
    for seg in rel.split("/"):
        candidate = candidate / seg
        if _is_symlink_or_junction(candidate):
            try:
                resolved_seg = candidate.resolve()
            except OSError as exc:
                raise WorkspaceError(
                    f"Path escapes project root via symlink or junction: {raw_path}"
                ) from exc
            if not resolved_seg.is_relative_to(resolved_root):
                raise WorkspaceError(
                    f"Path escapes project root via symlink or junction: {raw_path}"
                )
    try:
        resolved_target = candidate.resolve()
    except OSError as exc:
        raise WorkspaceError(f"Unresolvable path: {raw_path}") from exc
    if not resolved_target.is_relative_to(resolved_root):
        raise WorkspaceError(
            f"Path escapes project root via symlink or junction: {raw_path}"
        )
    resolved_rel = resolved_target.relative_to(resolved_root).as_posix()
    if not resolved_rel or resolved_rel == ".":
        return "."
    return (
        "/".join(_normalize_nt_segment(seg, raw_path) for seg in resolved_rel.split("/") if seg)
        or "."
    )


def _norm_case(path: str) -> str:
    return path.lower() if os.name == "nt" else path


def _has_glob(pattern: str) -> bool:
    return any(ch in pattern for ch in ("*", "?", "["))


@functools.lru_cache(maxsize=512)
def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Compile a POSIX glob where single '*' matches '[^/]*' and only '**' crosses '/'."""
    out: list[str] = [r"\A"]
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                # Collapse consecutive **/ segments to prevent backtracking blowups.
                if i + 2 < n and pattern[i + 2] == "/":
                    while i + 2 < n and pattern[i : i + 3] == "**/":
                        i += 3
                    out.append("(?:.*/)?")
                else:
                    while i < n and pattern[i] == "*":
                        i += 1
                    out.append(".*")
            else:
                out.append("[^/]*")
                i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        elif ch == "[":
            j = i + 1
            if j < n and pattern[j] in ("!", "^"):
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                out.append(r"\[")
                i += 1
            else:
                stuff = pattern[i + 1 : j].replace("\\", "\\\\")
                if stuff.startswith("!"):
                    out.append("[^/" + stuff[1:] + "]")
                elif stuff.startswith("^"):
                    out.append("[^/" + stuff[1:] + "]")
                else:
                    out.append("(?!/)" + "[" + stuff + "]")
                i = j + 1
        else:
            out.append(re.escape(ch))
            i += 1
    out.append(r"\Z")
    return re.compile("".join(out))


def _path_matches_rule(rel_path: str, rule: str) -> bool:
    p = _norm_case(rel_path.strip("/"))
    r = _norm_case(rule.strip("/"))
    if not r or r == ".":
        return True
    if _has_glob(r):
        if _glob_to_regex(r).match(p) is not None:
            return True
        if r.endswith("/**") and (p == r[:-3] or p.startswith(r[:-3] + "/")):
            return True
        return False
    return p == r or p.startswith(r + "/")


def _glob_overlaps_path(glob_rule: str, path_rule: str) -> bool:
    if _path_matches_rule(path_rule, glob_rule):
        return True
    lit = re.split(r"[*?\[]", glob_rule, maxsplit=1)[0]
    lit_dir = lit.rstrip("/")
    base = path_rule.rsplit("/", 1)[-1]
    looks_like_dir = "." not in base or base.startswith(".")
    if not lit:
        # Leading wildcard (e.g. '*.py', '**/*.py') overlaps any directory scope.
        return looks_like_dir
    # path_rule is equal to or an ancestor of the glob's literal prefix
    # (e.g. 'src' vs 'src/*.py', 'src' vs 'src/**/*.py', 'src' vs 'src/sub/*.py').
    if path_rule == lit_dir or lit.startswith(path_rule + "/"):
        return True
    # path_rule is nested inside the glob's literal prefix (e.g. 'src/sub' vs 'src/**/*.py').
    if path_rule.startswith(lit) and (
        lit.endswith("/") or path_rule == lit or path_rule.startswith(lit + "/")
    ):
        return looks_like_dir
    return False


def _rules_overlap(rule_a: str, rule_b: str) -> bool:
    a = _norm_case(rule_a.strip("/"))
    b = _norm_case(rule_b.strip("/"))
    if not a or not b or a == "." or b == ".":
        return True
    if a == b:
        return True
    if not _has_glob(a) and not _has_glob(b):
        return a.startswith(b + "/") or b.startswith(a + "/")
    if _has_glob(a) and not _has_glob(b):
        return _glob_overlaps_path(a, b)
    if _has_glob(b) and not _has_glob(a):
        return _glob_overlaps_path(b, a)
    # Both globs: check shared directory prefix before first wildcard
    prefix_a = re.split(r"[*?\[]", a, maxsplit=1)[0].rstrip("/")
    prefix_b = re.split(r"[*?\[]", b, maxsplit=1)[0].rstrip("/")
    return (
        prefix_a == prefix_b
        or not prefix_a
        or not prefix_b
        or prefix_a.startswith(prefix_b + "/")
        or prefix_b.startswith(prefix_a + "/")
    )


@dataclass(frozen=True, slots=True)
class ScopeConflict:
    """Overlapping write scope between two concurrent workers."""

    worker_a: str
    worker_b: str
    path_a: str
    path_b: str

    def to_dict(self) -> dict[str, str]:
        return {
            "worker_a": self.worker_a,
            "worker_b": self.worker_b,
            "path_a": self.path_a,
            "path_b": self.path_b,
        }


def detect_scope_conflicts(
    assignments: Mapping[str, Sequence[str]],
    *,
    project_root: Path | None = None,
) -> list[ScopeConflict]:
    """Detect overlapping owned_paths between concurrent writers while allowing sibling files."""
    normalized: list[tuple[str, list[str]]] = []
    for worker_id, paths in assignments.items():
        clean_paths: list[str] = []
        for raw in paths:
            if not raw:
                continue
            if project_root is not None:
                clean_paths.append(canonicalize_rel_path(raw, project_root))
            else:
                clean_paths.append(_normalize_rel_rule(raw))
        if clean_paths:
            normalized.append((worker_id, clean_paths))

    conflicts: list[ScopeConflict] = []
    for i in range(len(normalized)):
        worker_a, paths_a = normalized[i]
        for j in range(i + 1, len(normalized)):
            worker_b, paths_b = normalized[j]
            for pa in paths_a:
                for pb in paths_b:
                    if _rules_overlap(pa, pb):
                        conflicts.append(
                            ScopeConflict(worker_a=worker_a, worker_b=worker_b, path_a=pa, path_b=pb)
                        )
    return conflicts


def check_write_scope(
    target_path: str,
    *,
    project_root: Path,
    owned_paths: Sequence[str] = (),
    read_only_paths: Sequence[str] = (),
    allow_swarm_artifacts: bool = True,
) -> tuple[bool, str]:
    """Enforce read_only_paths first, runtime .swarm guards, and owned_paths confinement."""
    try:
        rel = canonicalize_rel_path(target_path, project_root)
    except WorkspaceError as exc:
        return False, str(exc)

    # 1. Always evaluate read_only_paths BEFORE any allow rule (including .swarm/artifacts/).
    for ro in read_only_paths:
        try:
            clean_ro = canonicalize_rel_path(ro, project_root)
        except WorkspaceError as exc:
            return False, f"Write denied: invalid read_only_paths rule ({exc})"
        if _path_matches_rule(rel, clean_ro):
            return False, f"Write denied: '{rel}' falls under read_only_paths ({clean_ro})"

    # 2. Enforce .swarm runtime directory boundary (zero bypass when allow_swarm_artifacts=False).
    norm_rel = _norm_case(rel.strip("/"))
    is_swarm_runtime = norm_rel in _SWARM_PROTECTED_DIRS or norm_rel.startswith(
        _SWARM_PROTECTED_PREFIXES
    )
    if is_swarm_runtime:
        if not allow_swarm_artifacts:
            return (
                False,
                f"Write denied: '{rel}' targets protected .swarm runtime path",
            )
        return True, "allowed inside .swarm runtime workspace"

    # 3. Enforce owned_paths allowlist if declared.
    if owned_paths:
        for owned in owned_paths:
            try:
                clean_owned = canonicalize_rel_path(owned, project_root)
            except WorkspaceError as exc:
                return False, f"Write denied: invalid owned_paths rule ({exc})"
            if _path_matches_rule(rel, clean_owned):
                return True, f"allowed within owned_paths ({clean_owned})"
        return (
            False,
            f"Write denied: '{rel}' is outside declared owned_paths {list(owned_paths)}",
        )

    return True, "allowed within project_root"


@dataclass(frozen=True, slots=True)
class WorkspaceLease:
    """Provisioned worker workspace lease (Git worktree or Non-Git workspace)."""

    mode: EffectiveWorkspaceMode
    run_id: str
    worker_id: str
    workspace_path: Path
    branch_name: str = ""
    owned_paths: tuple[str, ...] = ()
    read_only_paths: tuple[str, ...] = ()
    pre_manifest: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "run_id": self.run_id,
            "worker_id": self.worker_id,
            "workspace_path": str(self.workspace_path),
            "branch_name": self.branch_name,
            "owned_paths": list(self.owned_paths),
            "read_only_paths": list(self.read_only_paths),
            "pre_manifest_count": len(self.pre_manifest),
        }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def capture_manifest(
    root: Path,
    *,
    scope_paths: Sequence[str] = (),
) -> dict[str, str]:
    """Capture a SHA-256 provenance manifest of files under root (optionally scoped)."""
    resolved = root.resolve()
    if not resolved.is_dir():
        return {}
    clean_scopes = [canonicalize_rel_path(s, resolved) for s in scope_paths if s]
    manifest: dict[str, str] = {}
    for current, dirnames, filenames in os.walk(resolved):
        cur_path = Path(current)
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in _IGNORED_DIRS and not _is_symlink_or_junction(cur_path / d)
        )
        for filename in sorted(filenames):
            full = cur_path / filename
            if _is_symlink_or_junction(full):
                continue
            rel = full.relative_to(resolved).as_posix()
            if clean_scopes and not any(_path_matches_rule(rel, rule) for rule in clean_scopes):
                continue
            try:
                manifest[rel] = _sha256_file(full)
            except OSError:
                continue
    return manifest


@dataclass(frozen=True, slots=True)
class ManifestDiff:
    """Difference between pre- and post-execution SHA-256 provenance manifests."""

    added: tuple[str, ...] = ()
    modified: tuple[str, ...] = ()
    deleted: tuple[str, ...] = ()
    out_of_scope: tuple[str, ...] = ()
    unchanged_count: int = 0

    @property
    def changed_files(self) -> tuple[str, ...]:
        return tuple(sorted({*self.added, *self.modified, *self.deleted}))

    def to_dict(self) -> dict[str, Any]:
        return {
            "added": list(self.added),
            "modified": list(self.modified),
            "deleted": list(self.deleted),
            "out_of_scope": list(self.out_of_scope),
            "unchanged_count": self.unchanged_count,
        }


def diff_manifests(
    pre: Mapping[str, str],
    post: Mapping[str, str],
    *,
    owned_paths: Sequence[str] = (),
    read_only_paths: Sequence[str] = (),
    sibling_owned_paths: Sequence[str] = (),
) -> ManifestDiff:
    """Compare pre/post SHA-256 manifests and flag any out-of-scope mutations."""
    pre_keys = set(pre.keys())
    post_keys = set(post.keys())
    added = sorted(post_keys - pre_keys)
    deleted = sorted(pre_keys - post_keys)
    modified = sorted(k for k in (pre_keys & post_keys) if pre[k] != post[k])
    unchanged = sum(1 for k in (pre_keys & post_keys) if pre[k] == post[k])

    out_of_scope: list[str] = []
    all_changed = sorted({*added, *modified, *deleted})
    for rel in all_changed:
        if any(_path_matches_rule(rel, ro) for ro in read_only_paths):
            out_of_scope.append(rel)
            continue
        if owned_paths and not any(_path_matches_rule(rel, owned) for owned in owned_paths):
            if sibling_owned_paths and any(
                _path_matches_rule(rel, sib) for sib in sibling_owned_paths
            ):
                continue
            out_of_scope.append(rel)

    return ManifestDiff(
        added=tuple(added),
        modified=tuple(modified),
        deleted=tuple(deleted),
        out_of_scope=tuple(out_of_scope),
        unchanged_count=unchanged,
    )


def _validate_git_ref(ref: str, label: str = "ref") -> str:
    cleaned = (ref or "").strip()
    if not cleaned:
        raise WorkspaceError(f"Git {label} must be non-empty")
    if (
        cleaned.startswith("-")
        or any(ch.isspace() for ch in cleaned)
        or "\x00" in cleaned
    ):
        raise WorkspaceError(f"Invalid git {label}: {ref!r}")
    return cleaned


def provision_git_worktree(
    repo_root: Path,
    run_id: str,
    worker_id: str,
    *,
    base_ref: str = "HEAD",
    owned_paths: Sequence[str] = (),
    read_only_paths: Sequence[str] = (),
) -> WorkspaceLease:
    """Create an isolated Git worktree under .swarm/worktrees/<run_id>/<worker_id>."""
    safe_base_ref = _validate_git_ref(base_ref, label="base_ref")
    resolved_repo = repo_root.resolve()
    safe_run = _slug(run_id, "run")
    safe_worker = _slug(worker_id, "worker")
    worktrees_root = resolved_repo / ".swarm" / "worktrees" / safe_run
    wt_path = worktrees_root / safe_worker
    branch = f"swarm/{safe_run}/{safe_worker}"

    with _get_repo_lock(resolved_repo):
        worktrees_root.mkdir(parents=True, exist_ok=True)
        if wt_path.exists():
            cleanup_git_worktree(resolved_repo, wt_path, branch_name=branch)
            worktrees_root.mkdir(parents=True, exist_ok=True)

        proc = _run_git(
            ["worktree", "add", "-b", branch, str(wt_path), safe_base_ref],
            cwd=resolved_repo,
        )
        if proc.returncode != 0:
            # Handle leftover branch from a previously crashed run without paying an extra
            # git subprocess on clean runs.
            ref_check = _run_git(
                ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
                cwd=resolved_repo,
            )
            if ref_check.returncode == 0:
                _run_git(["worktree", "prune"], cwd=resolved_repo)
                _run_git(["branch", "-D", branch], cwd=resolved_repo)
                proc = _run_git(
                    ["worktree", "add", "-b", branch, str(wt_path), safe_base_ref],
                    cwd=resolved_repo,
                )
        if proc.returncode != 0:
            raise WorkspaceError(
                f"Failed to provision git worktree at {wt_path}: {proc.stderr.strip() or proc.stdout.strip()}"
            )

    base_sha = get_git_head_sha(wt_path)
    pre = {"__git_base_sha__": base_sha} if base_sha else capture_manifest(wt_path)
    return WorkspaceLease(
        mode="git_worktree",
        run_id=safe_run,
        worker_id=safe_worker,
        workspace_path=wt_path,
        branch_name=branch,
        owned_paths=tuple(canonicalize_rel_path(p, resolved_repo) for p in owned_paths if p),
        read_only_paths=tuple(canonicalize_rel_path(p, resolved_repo) for p in read_only_paths if p),
        pre_manifest=pre,
    )


def _resolve_lock_root_for_worktree(resolved_wt: Path) -> Path:
    """Resolve the owning repository root for a .swarm/worktrees/<run_id>/<worker_id> path."""
    parents = resolved_wt.parents
    if (
        len(parents) >= 4
        and parents[1].name == "worktrees"
        and parents[2].name == ".swarm"
    ):
        return parents[3]
    return resolved_wt


def ensure_worktree_committed(
    worktree_path: Path,
    *,
    worker_id: str = "worker",
) -> tuple[bool, bool, str]:
    """Auto-commit uncommitted worker edits onto the isolated branch before merge-tree/merge.

    Returns (ok, auto_committed, message).
    """
    resolved_wt = worktree_path.resolve()
    if not resolved_wt.is_dir():
        return True, False, "worktree directory absent"

    lock_root = _resolve_lock_root_for_worktree(resolved_wt)
    with _get_repo_lock(lock_root):
        status_proc = _run_git(
            ["-c", "core.quotepath=false", "status", "--porcelain", "--", ".", ":(exclude).swarm"],
            cwd=resolved_wt,
        )
        if status_proc.returncode != 0:
            status_proc = _run_git(
                ["-c", "core.quotepath=false", "status", "--porcelain"], cwd=resolved_wt
            )
            if status_proc.returncode != 0:
                return False, False, status_proc.stderr.strip() or "git status failed"

        dirty_lines = [
            line
            for line in status_proc.stdout.splitlines()
            if line.strip()
            and not line[3:].strip().startswith(".swarm/")
            and line[3:].strip() != ".swarm"
        ]
        if not dirty_lines:
            return True, False, "worktree clean"

        add_proc = _run_git(["add", "-A", "--", ".", ":(exclude).swarm"], cwd=resolved_wt)
        if add_proc.returncode != 0:
            add_proc = _run_git(["add", "-A"], cwd=resolved_wt)
            if add_proc.returncode != 0:
                return False, False, add_proc.stderr.strip() or "git add failed"
            _run_git(["reset", "-q", "HEAD", "--", ".swarm"], cwd=resolved_wt)

        safe_worker = _slug(worker_id, "worker")
        commit_msg = f"swarm({safe_worker}): auto-commit worker edits"
        commit_proc = _run_git(["commit", "-m", commit_msg], cwd=resolved_wt)
        if commit_proc.returncode == 0:
            return True, True, "auto-committed uncommitted worktree edits"

        combined_out = f"{commit_proc.stdout}\n{commit_proc.stderr}".lower()
        if "nothing to commit" in combined_out or "no changes added to commit" in combined_out:
            return True, False, "no staged changes to commit"

        if (
            "please tell me who you are" in combined_out
            or "author identity unknown" in combined_out
            or "unable to auto-detect email" in combined_out
            or "empty ident name" in combined_out
        ):
            retry_proc = _run_git(
                [
                    "-c",
                    "user.name=hermes-swarm",
                    "-c",
                    "user.email=hermes-swarm@local",
                    "commit",
                    "-m",
                    commit_msg,
                ],
                cwd=resolved_wt,
            )
            if retry_proc.returncode == 0:
                return True, True, "auto-committed uncommitted worktree edits"
            return (
                False,
                False,
                retry_proc.stderr.strip() or retry_proc.stdout.strip() or "git commit failed",
            )

        return (
            False,
            False,
            commit_proc.stderr.strip() or commit_proc.stdout.strip() or "git commit failed",
        )


def check_git_branch_scope(
    repo_root: Path,
    base_ref: str,
    branch_ref: str,
    *,
    owned_paths: Sequence[str] = (),
    read_only_paths: Sequence[str] = (),
) -> tuple[bool, list[str], str]:
    """Verify every path changed on branch_ref stays inside owned_paths and outside read_only_paths."""
    clean_owned = [_normalize_rel_rule(p) for p in owned_paths if p]
    clean_ro = [_normalize_rel_rule(p) for p in read_only_paths if p]
    if not clean_owned and not clean_ro:
        return True, [], "no path scope restrictions configured"

    safe_base = _validate_git_ref(base_ref, label="base_ref")
    safe_branch = _validate_git_ref(branch_ref, label="branch_ref")
    proc = _run_git(
        [
            "-c",
            "core.quotepath=false",
            "diff",
            "--no-renames",
            "--name-only",
            f"{safe_base}...{safe_branch}",
        ],
        cwd=repo_root.resolve(),
    )
    if proc.returncode != 0:
        return False, [], proc.stderr.strip() or proc.stdout.strip() or "git diff scope check failed"

    out_of_scope: list[str] = []
    for raw_line in proc.stdout.splitlines():
        rel = raw_line.strip()
        if not rel or rel.startswith(".swarm/"):
            continue
        try:
            norm = _normalize_rel_rule(rel)
        except WorkspaceError:
            out_of_scope.append(rel)
            continue
        if any(_path_matches_rule(norm, ro) for ro in clean_ro):
            out_of_scope.append(norm)
            continue
        if clean_owned and not any(_path_matches_rule(norm, owned) for owned in clean_owned):
            out_of_scope.append(norm)

    deduped = list(dict.fromkeys(out_of_scope))
    if deduped:
        return False, deduped, f"scope violation on branch {safe_branch}: {', '.join(deduped)}"
    return True, [], "branch edits within declared scope"


@dataclass(frozen=True, slots=True)
class MergeCheckResult:
    """Dry-run git merge-tree conflict check result."""

    clean: bool
    base_ref: str
    branch_ref: str
    conflicting_files: tuple[str, ...] = ()
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "clean": self.clean,
            "base_ref": self.base_ref,
            "branch_ref": self.branch_ref,
            "conflicting_files": list(self.conflicting_files),
            "summary": self.summary,
        }


def check_merge_conflicts_dry_run(
    repo_root: Path,
    base_ref: str,
    branch_ref: str,
) -> MergeCheckResult:
    """Run non-destructive git merge-tree --write-tree to detect conflicts without touching index."""
    safe_base = _validate_git_ref(base_ref, label="base_ref")
    safe_branch = _validate_git_ref(branch_ref, label="branch_ref")
    resolved_repo = repo_root.resolve()
    proc = _run_git(
        ["-c", "core.quotepath=false", "merge-tree", "--write-tree", "--name-only", safe_base, safe_branch],
        cwd=resolved_repo,
    )
    if proc.returncode == 0:
        return MergeCheckResult(
            clean=True,
            base_ref=safe_base,
            branch_ref=safe_branch,
            conflicting_files=(),
            summary="merge-tree clean (no conflicts)",
        )
    if proc.returncode == 1:
        raw_lines = proc.stdout.splitlines()
        # Format of `git merge-tree --write-tree --name-only`:
        #   line 0: <tree-oid>
        #   lines 1..k (until first blank line): conflicted file paths (may contain spaces)
        #   after blank line: informational messages ("Auto-merging ...", "CONFLICT (...): ... in <path>")
        conflicts: list[str] = []
        in_file_section = True
        for line in raw_lines[1:]:
            stripped = line.strip()
            if not stripped:
                in_file_section = False
                continue
            if in_file_section:
                if stripped.startswith("CONFLICT") or stripped.startswith("Auto-merging"):
                    in_file_section = False
                else:
                    conflicts.append(stripped)
                    continue
            if stripped.startswith("CONFLICT"):
                match = re.search(r"\bin\s+(.+)$", stripped)
                if match:
                    conflicts.append(match.group(1).strip())
        deduped = tuple(dict.fromkeys(conflicts))
        return MergeCheckResult(
            clean=False,
            base_ref=safe_base,
            branch_ref=safe_branch,
            conflicting_files=deduped,
            summary=f"merge conflict detected in {len(deduped) or 1} file(s)",
        )

    # Fallback for older Git lacking --write-tree
    mb = _run_git(["merge-base", safe_base, safe_branch], cwd=resolved_repo)
    if mb.returncode != 0:
        return MergeCheckResult(
            clean=False,
            base_ref=safe_base,
            branch_ref=safe_branch,
            summary=f"merge-tree failed: {proc.stderr.strip() or mb.stderr.strip()}",
        )
    legacy = _run_git(["merge-tree", mb.stdout.strip(), safe_base, safe_branch], cwd=resolved_repo)
    has_conflict = "<<<<<<<" in legacy.stdout or "changed in both" in legacy.stdout
    return MergeCheckResult(
        clean=not has_conflict,
        base_ref=safe_base,
        branch_ref=safe_branch,
        conflicting_files=(),
        summary="merge conflict detected (legacy merge-tree)" if has_conflict else "merge-tree clean",
    )


def merge_worktree_branch(repo_root: Path, branch_name: str) -> tuple[bool, str]:
    """Merge a verified clean worktree branch into the current HEAD without editing commit msg."""
    safe_branch = _validate_git_ref(branch_name, label="branch_name")
    resolved_repo = repo_root.resolve()
    with _get_repo_lock(resolved_repo):
        proc = _run_git(["merge", "--no-ff", "--no-edit", safe_branch], cwd=resolved_repo)
    if proc.returncode == 0:
        return True, proc.stdout.strip() or "merged cleanly"
    return False, proc.stderr.strip() or proc.stdout.strip() or "git merge failed"


def cleanup_git_worktree(
    repo_root: Path,
    worktree_path: Path,
    *,
    branch_name: str = "",
) -> bool:
    """Windows-safe Git worktree removal, pruning, empty parent cleanup, and branch removal."""
    resolved_repo = repo_root.resolve()
    boundary = resolved_repo / ".swarm" / "worktrees"
    with _get_repo_lock(resolved_repo):
        removed = False
        try:
            wt_exists = worktree_path.exists()
        except OSError:
            wt_exists = False
        if wt_exists:
            try:
                proc = _run_git(
                    ["worktree", "remove", "--force", str(worktree_path)], cwd=resolved_repo
                )
                removed = proc.returncode == 0
            except (OSError, subprocess.SubprocessError):
                removed = False
            try:
                still_exists = worktree_path.exists()
            except OSError:
                still_exists = False
            if still_exists:
                try:
                    removed = (
                        swarm_resilience.safe_remove_tree(worktree_path, boundary=boundary)
                        or removed
                    )
                except (OSError, ValueError):
                    pass
        try:
            _run_git(["worktree", "prune"], cwd=resolved_repo)
        except (OSError, subprocess.SubprocessError):
            pass
        if branch_name:
            try:
                safe_branch = _validate_git_ref(branch_name, label="branch_name")
                _run_git(["branch", "-D", safe_branch], cwd=resolved_repo)
            except (WorkspaceError, OSError, subprocess.SubprocessError):
                pass
        # Prune empty .swarm/worktrees/<run_id> parent directory when last worker is removed.
        parent_dir = worktree_path.parent
        attempts = 4 if os.name == "nt" else 1
        for attempt in range(attempts):
            try:
                if boundary.exists() and parent_dir.exists():
                    resolved_boundary = boundary.resolve()
                    resolved_parent = parent_dir.resolve()
                    if (
                        resolved_parent != resolved_boundary
                        and resolved_parent.is_relative_to(resolved_boundary)
                        and resolved_parent.is_dir()
                        and not any(resolved_parent.iterdir())
                    ):
                        resolved_parent.rmdir()
                break
            except OSError:
                if attempt + 1 < attempts:
                    time.sleep(0.05 * (attempt + 1))
        return removed


def provision_non_git_workspace(
    project_root: Path,
    run_id: str,
    worker_id: str,
    *,
    mode: Literal["shared_scoped", "isolated_copy"] = "shared_scoped",
    owned_paths: Sequence[str] = (),
    read_only_paths: Sequence[str] = (),
) -> WorkspaceLease:
    """Provision a Non-Git workspace with zero git init and full SHA-256 pre-manifest snapshot."""
    resolved_root = project_root.resolve()
    safe_run = _slug(run_id, "run")
    safe_worker = _slug(worker_id, "worker")
    clean_owned = tuple(canonicalize_rel_path(p, resolved_root) for p in owned_paths if p)
    clean_ro = tuple(canonicalize_rel_path(p, resolved_root) for p in read_only_paths if p)

    if mode == "isolated_copy":
        workspaces_boundary = resolved_root / ".swarm" / "workspaces"
        worker_dir = workspaces_boundary / safe_run / safe_worker
        if worker_dir.exists():
            swarm_resilience.safe_remove_tree(worker_dir, boundary=workspaces_boundary)
        worker_dir.mkdir(parents=True, exist_ok=True)
        # Copy project files (excluding .swarm / .git / caches / venvs) into worker_dir
        for current, dirnames, filenames in os.walk(resolved_root):
            cur_path = Path(current)
            dirnames[:] = sorted(
                d
                for d in dirnames
                if d not in _IGNORED_DIRS and not _is_symlink_or_junction(cur_path / d)
            )
            rel_dir = cur_path.relative_to(resolved_root)
            for filename in sorted(filenames):
                src = cur_path / filename
                if _is_symlink_or_junction(src):
                    continue
                rel_file = (rel_dir / filename).as_posix() if str(rel_dir) != "." else filename
                dst = worker_dir / rel_file
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        pre = capture_manifest(worker_dir)
        return WorkspaceLease(
            mode="isolated_copy",
            run_id=safe_run,
            worker_id=safe_worker,
            workspace_path=worker_dir,
            branch_name="",
            owned_paths=clean_owned,
            read_only_paths=clean_ro,
            pre_manifest=pre,
        )

    pre = capture_manifest(resolved_root)
    return WorkspaceLease(
        mode="shared_scoped",
        run_id=safe_run,
        worker_id=safe_worker,
        workspace_path=resolved_root,
        branch_name="",
        owned_paths=clean_owned,
        read_only_paths=clean_ro,
        pre_manifest=pre,
    )


def _record_backup_post_hashes(
    project_root: Path,
    run_id: str,
    updates: Mapping[str, str | None],
) -> None:
    """Atomically record post-integrate SHA-256 hashes in _backup_manifest.json if it exists."""
    if not updates:
        return
    resolved_root = project_root.resolve()
    safe_run = _slug(run_id, "run")
    try:
        manifest_path = _validate_contained_path(
            resolved_root, f".swarm/backups/{safe_run}/_backup_manifest.json"
        )
    except WorkspaceError:
        return
    if not manifest_path.is_file() or _is_symlink_or_junction(manifest_path):
        return
    try:
        data = json.loads(_read_text_bounded(manifest_path))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError, WorkspaceError):
        return
    if not isinstance(data, dict):
        return
    raw_post = data.get("post_hashes")
    post_hashes: dict[str, str | None] = dict(raw_post) if isinstance(raw_post, dict) else {}
    for rel, digest in updates.items():
        post_hashes[rel] = digest
    data["post_hashes"] = post_hashes
    _atomic_write_text(manifest_path, json.dumps(data, indent=2))


def integrate_non_git_copy(
    project_root: Path,
    lease: WorkspaceLease,
    *,
    apply: bool = False,
    sibling_owned_paths: Sequence[str] = (),
) -> dict[str, Any]:
    """Verify full SHA-256 provenance, check isolated_copy base drift, and optionally apply edits."""
    resolved_root = project_root.resolve()
    resolved_ws = lease.workspace_path.resolve()
    is_shared = resolved_ws == resolved_root
    post = capture_manifest(resolved_ws)
    diff = diff_manifests(
        lease.pre_manifest,
        post,
        owned_paths=lease.owned_paths,
        read_only_paths=lease.read_only_paths,
        sibling_owned_paths=sibling_owned_paths if is_shared else (),
    )
    drift_conflicts: list[str] = []
    if not is_shared:
        current_base = capture_manifest(resolved_root)
        for rel in diff.changed_files:
            pre_hash = lease.pre_manifest.get(rel)
            base_hash = current_base.get(rel)
            if pre_hash != base_hash:
                drift_conflicts.append(rel)

    clean = not diff.out_of_scope and not drift_conflicts
    applied: list[str] = []
    if apply and clean and lease.mode == "isolated_copy" and not is_shared:
        # Validate ALL source and destination paths strictly before mutating any file.
        copy_ops: list[tuple[str, Path, Path]] = []
        for rel in (*diff.added, *diff.modified):
            src = _validate_contained_path(resolved_ws, rel)
            dst = _validate_contained_path(resolved_root, rel)
            if not src.is_file() or _is_symlink_or_junction(src):
                raise WorkspaceError(f"Refusing non-regular source file: {rel!r}")
            copy_ops.append((rel, src, dst))
        delete_ops: list[tuple[str, Path]] = []
        for rel in diff.deleted:
            dst = _validate_contained_path(resolved_root, rel)
            delete_ops.append((rel, dst))

        post_updates: dict[str, str | None] = {}
        for rel, src, dst in copy_ops:
            _atomic_copy_file(src, dst)
            post_updates[rel] = _sha256_file(dst)
            applied.append(rel)
        for rel, dst in delete_ops:
            if dst.is_file() and not _is_symlink_or_junction(dst):
                dst.unlink()
            post_updates[rel] = None
            applied.append(rel)
        _record_backup_post_hashes(resolved_root, lease.run_id, post_updates)
    elif apply and clean and is_shared and diff.changed_files:
        post_updates = {
            rel: post.get(rel) if rel not in diff.deleted else None for rel in diff.changed_files
        }
        _record_backup_post_hashes(resolved_root, lease.run_id, post_updates)

    return {
        "clean": clean,
        "applied": applied,
        "drift_conflicts": drift_conflicts,
        "out_of_scope": list(diff.out_of_scope),
        "diff": diff.to_dict(),
        "post_manifest": post,
    }


def get_git_head_sha(repo_root: Path) -> str:
    """Return the current HEAD commit SHA, or empty string if unavailable."""
    try:
        proc = _run_git(["rev-parse", "HEAD"], cwd=repo_root.resolve())
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def get_git_branch_diff_summary(
    repo_root: Path,
    base_ref: str,
    branch_name: str,
) -> str:
    """Return compact --stat summary of a worker branch relative to base_ref."""
    try:
        safe_base = _validate_git_ref(base_ref, label="base_ref")
        safe_branch = _validate_git_ref(branch_name, label="branch_name")
        proc = _run_git(["diff", "--stat", f"{safe_base}...{safe_branch}"], cwd=repo_root.resolve())
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except (WorkspaceError, OSError, subprocess.SubprocessError):
        return ""


def reset_git_to_ref(
    repo_root: Path,
    pre_ref: str,
    *,
    expected_head: str = "",
) -> tuple[bool, str]:
    """Safely undo a wave integration via ``git reset --keep <pre_ref>``.

    Refuses if working tree is dirty or if HEAD moved past ``expected_head``.
    """
    resolved_repo = repo_root.resolve()
    safe_pre = _validate_git_ref(pre_ref, label="pre_integrate_ref")
    with _get_repo_lock(resolved_repo):
        status = _run_git(["status", "--porcelain", "--", ".", ":(exclude).swarm"], cwd=resolved_repo)
        if status.returncode != 0:
            return False, status.stderr.strip() or "git status failed"
        if status.stdout.strip():
            return False, "Working tree has uncommitted edits; refusing to undo integration."
        cur_head = get_git_head_sha(resolved_repo)
        if expected_head and cur_head != expected_head:
            return (
                False,
                f"HEAD ({cur_head[:10]}) has moved past post_integrate_ref ({expected_head[:10]}); refusing to reset.",
            )
        proc = _run_git(["reset", "--keep", safe_pre], cwd=resolved_repo)
        if proc.returncode == 0:
            return True, f"reset --keep {safe_pre[:10]}"
        return False, proc.stderr.strip() or proc.stdout.strip() or "git reset --keep failed"


def write_conflict_patch(
    repo_root: Path,
    run_id: str,
    worker_id: str,
    base_ref: str,
    branch_name: str,
    conflicting_files: Sequence[str],
    *,
    services: Any = None,
) -> str:
    """Spill a bounded, redacted, atomically written 3-way conflict patch for Conflict Refinery."""
    safe_base = _validate_git_ref(base_ref, label="base_ref")
    safe_branch = _validate_git_ref(branch_name, label="branch_name")
    safe_run = _slug(run_id, "run")
    safe_worker = _slug(worker_id, "worker")
    rel_out = f".swarm/artifacts/{safe_run}/conflict-{safe_worker}.patch"
    resolved_repo = repo_root.resolve()
    abs_out = _validate_contained_path(resolved_repo, rel_out)
    sections = [
        f"# Conflict Refinery Patch: {worker_id}",
        f"base={safe_base} branch={safe_branch}",
        f"files={', '.join(conflicting_files)}",
        "",
    ]
    for label in ("BASE", "BRANCH"):
        try:
            diff_spec = (
                f"{safe_base}...{safe_branch}"
                if label == "BRANCH"
                else f"{safe_branch}...{safe_base}"
            )
            proc = _run_git(
                ["-c", "core.quotepath=false", "diff", diff_spec, "--", *conflicting_files],
                cwd=resolved_repo,
            )
            if proc.stdout.strip():
                sections.append(f"## {label}")
                sections.append(proc.stdout.strip()[:12000])
                sections.append("")
        except (OSError, subprocess.SubprocessError):
            pass
    redacted = swarm_resilience.redact_secrets("\n".join(sections), services=services)
    _atomic_write_text(abs_out, redacted)
    return rel_out


def inspect_git_worktree_changes(
    worktree_path: Path,
    base_sha: str,
    *,
    owned_paths: Sequence[str] = (),
    read_only_paths: Sequence[str] = (),
) -> tuple[list[str], list[str], list[str]]:
    """Return ``(changed_files, deleted_files, out_of_scope)`` using Git ground truth.

    Raises ``WorkspaceError`` if git subprocess calls fail or return non-zero.
    """
    resolved_wt = worktree_path.resolve()
    if not resolved_wt.is_dir():
        return [], [], []
    changed_set: set[str] = set()
    deleted_set: set[str] = set()
    if base_sha:
        safe_base = _validate_git_ref(base_sha, label="base_sha")
        try:
            proc = _run_git(
                [
                    "-c",
                    "core.quotepath=false",
                    "diff",
                    "--no-renames",
                    "--name-status",
                    safe_base,
                    "--",
                    ".",
                    ":(exclude).swarm",
                ],
                cwd=resolved_wt,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorkspaceError(f"git diff failed in {resolved_wt}: {exc}") from exc
        if proc.returncode != 0:
            raise WorkspaceError(
                f"git diff failed in {resolved_wt}: {proc.stderr.strip() or proc.stdout.strip() or proc.returncode}"
            )
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            code = parts[0].strip().upper()
            rel = parts[-1].strip().replace("\\", "/")
            if not rel or rel == ".swarm" or rel.startswith(".swarm/"):
                continue
            changed_set.add(rel)
            if code.startswith("D"):
                deleted_set.add(rel)
    try:
        untracked = _run_git(
            [
                "-c",
                "core.quotepath=false",
                "ls-files",
                "--others",
                "--exclude-standard",
                "--",
                ".",
                ":(exclude).swarm",
            ],
            cwd=resolved_wt,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise WorkspaceError(f"git ls-files failed in {resolved_wt}: {exc}") from exc
    if untracked.returncode != 0:
        raise WorkspaceError(
            f"git ls-files failed in {resolved_wt}: {untracked.stderr.strip() or untracked.stdout.strip() or untracked.returncode}"
        )
    for line in untracked.stdout.splitlines():
        rel = line.strip().replace("\\", "/")
        if rel and rel != ".swarm" and not rel.startswith(".swarm/"):
            changed_set.add(rel)

    changed_files = sorted(changed_set)
    deleted_files = sorted(deleted_set)
    out_of_scope: list[str] = []
    for rel in changed_files:
        if any(_path_matches_rule(rel, ro) for ro in read_only_paths):
            out_of_scope.append(rel)
        elif owned_paths and not any(_path_matches_rule(rel, ow) for ow in owned_paths):
            out_of_scope.append(rel)
    return changed_files, deleted_files, out_of_scope


def _expand_scope_files(project_root: Path, rules: Sequence[str]) -> list[str]:
    """Expand file/directory/glob scope rules to concrete existing file paths."""
    resolved_root = project_root.resolve()
    if not rules:
        return []
    matched: list[str] = []
    for current, dirnames, filenames in os.walk(resolved_root):
        dirnames[:] = sorted(d for d in dirnames if d not in _IGNORED_DIRS)
        cur_path = Path(current)
        rel_dir = cur_path.relative_to(resolved_root)
        for filename in sorted(filenames):
            rel = (rel_dir / filename).as_posix() if str(rel_dir) != "." else filename
            if any(_path_matches_rule(rel, rule) for rule in rules):
                matched.append(rel)
    return matched


def backup_non_git_files(
    project_root: Path,
    run_id: str,
    rel_paths: Sequence[str] = (),
    *,
    added_paths: Sequence[str] = (),
    reset: bool = False,
) -> list[str]:
    """Incrementally snapshot existing files under .swarm/backups/<run_id>/ without clobbering Wave 0 baselines."""
    resolved_root = project_root.resolve()
    safe_run = _slug(run_id, "run")
    backup_root = _validate_contained_path(resolved_root, f".swarm/backups/{safe_run}")
    backup_root.mkdir(parents=True, exist_ok=True)
    manifest_path = _validate_contained_path(
        resolved_root, f".swarm/backups/{safe_run}/_backup_manifest.json"
    )

    saved_set: set[str] = set()
    created_set: set[str] = set()
    post_hashes: dict[str, str | None] = {}
    if not reset and manifest_path.is_file() and not _is_symlink_or_junction(manifest_path):
        try:
            existing = json.loads(_read_text_bounded(manifest_path))
            if isinstance(existing, dict):
                saved_set = set(existing.get("saved") or [])
                created_set = set(existing.get("created") or [])
                raw_post = existing.get("post_hashes")
                if isinstance(raw_post, dict):
                    post_hashes = dict(raw_post)
        except (json.JSONDecodeError, OSError, UnicodeDecodeError, WorkspaceError):
            pass

    expanded: list[str] = []
    for rel in rel_paths:
        norm = _normalize_rel_rule(rel)
        if _has_glob(norm):
            expanded.extend(_expand_scope_files(resolved_root, [norm]))
            continue
        if norm == ".":
            expanded.extend(_expand_scope_files(resolved_root, ["."]))
            continue
        cand = _validate_contained_path(resolved_root, norm)
        if cand.is_file():
            expanded.append(norm)
        elif cand.is_dir():
            expanded.extend(_expand_scope_files(resolved_root, [norm]))
        elif norm not in saved_set:
            created_set.add(norm)

    newly_saved: list[str] = []
    for norm in dict.fromkeys(expanded):
        if norm in saved_set or norm in created_set:
            continue
        src = _validate_contained_path(resolved_root, norm)
        if src.is_file() and not _is_symlink_or_junction(src):
            dst = _validate_contained_path(backup_root, norm)
            _atomic_copy_file(src, dst)
            saved_set.add(norm)
            newly_saved.append(norm)

    for rel in added_paths:
        norm = _normalize_rel_rule(rel)
        if norm not in saved_set:
            created_set.add(norm)

    payload: dict[str, Any] = {
        "saved": sorted(saved_set),
        "created": sorted(created_set),
    }
    if post_hashes:
        payload["post_hashes"] = post_hashes
    _atomic_write_text(manifest_path, json.dumps(payload, indent=2))
    return newly_saved


def restore_non_git_backup(project_root: Path, run_id: str) -> tuple[bool, str]:
    """Restore Non-Git files from .swarm/backups/<run_id>/ with containment & SHA-256 drift checks."""
    resolved_root = project_root.resolve()
    safe_run = _slug(run_id, "run")
    try:
        backup_root = _validate_contained_path(resolved_root, f".swarm/backups/{safe_run}")
        manifest_path = _validate_contained_path(
            resolved_root, f".swarm/backups/{safe_run}/_backup_manifest.json"
        )
    except WorkspaceError as exc:
        return False, f"Invalid backup directory for run {run_id}: {exc}"

    if not manifest_path.is_file() or _is_symlink_or_junction(manifest_path):
        return False, f"No Non-Git backup found for run {run_id}"

    try:
        data = json.loads(_read_text_bounded(manifest_path))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError, WorkspaceError) as exc:
        return False, f"Invalid backup manifest for run {run_id}: {exc}"

    if not isinstance(data, dict):
        return False, f"Invalid backup manifest format for run {run_id}"

    raw_saved = data.get("saved") or []
    raw_created = data.get("created") or []
    raw_post_hashes = data.get("post_hashes")
    if not isinstance(raw_saved, list) or not isinstance(raw_created, list):
        return False, f"Invalid backup manifest entries for run {run_id}"
    post_hashes: dict[str, Any] | None = (
        raw_post_hashes if isinstance(raw_post_hashes, dict) else None
    )

    # Phase 1: Validate ALL manifest paths & symlinks BEFORE mutating any file.
    saved_ops: list[tuple[str, Path, Path]] = []
    created_ops: list[tuple[str, Path]] = []
    try:
        for rel in raw_saved:
            if not isinstance(rel, str):
                raise WorkspaceError(f"Non-string saved manifest entry: {rel!r}")
            norm = _normalize_rel_rule(rel)
            src = _validate_contained_path(backup_root, norm)
            dst = _validate_contained_path(resolved_root, norm)
            saved_ops.append((norm, src, dst))
        for rel in raw_created:
            if not isinstance(rel, str):
                raise WorkspaceError(f"Non-string created manifest entry: {rel!r}")
            norm = _normalize_rel_rule(rel)
            dst = _validate_contained_path(resolved_root, norm)
            created_ops.append((norm, dst))
    except WorkspaceError as exc:
        return False, f"Refusing unsafe backup manifest: {exc}"

    # Phase 2: Post-integrate SHA-256 drift check to prevent clobbering user edits after integration.
    if post_hashes is not None:
        drifted: list[str] = []
        for norm, _src, dst in saved_ops:
            if norm not in post_hashes:
                continue
            expected = post_hashes[norm]
            if expected is None:
                if dst.exists():
                    drifted.append(norm)
            elif isinstance(expected, str):
                if not dst.is_file() or _is_symlink_or_junction(dst):
                    drifted.append(norm)
                else:
                    try:
                        if _sha256_file(dst) != expected:
                            drifted.append(norm)
                    except OSError:
                        drifted.append(norm)
        for norm, dst in created_ops:
            if norm not in post_hashes:
                continue
            expected = post_hashes[norm]
            if isinstance(expected, str) and dst.is_file() and not _is_symlink_or_junction(dst):
                try:
                    if _sha256_file(dst) != expected:
                        drifted.append(norm)
                except OSError:
                    drifted.append(norm)
        if drifted:
            return (
                False,
                f"Refusing destructive undo: post-integrate drift detected in {', '.join(sorted(dict.fromkeys(drifted)))}",
            )

    # Phase 3: Apply validated atomic restore and removal.
    restored = 0
    for _norm, src, dst in saved_ops:
        if src.is_file() and not _is_symlink_or_junction(src):
            _atomic_copy_file(src, dst)
            restored += 1
    for _norm, dst in created_ops:
        if dst.is_file() and not _is_symlink_or_junction(dst):
            dst.unlink()
            restored += 1
    return True, f"Restored {restored} file(s) from Non-Git backup"


def normalize_remote_path(raw_path: str, *, remote_root: str = "") -> str:
    """Normalize a remote POSIX path strictly via PurePosixPath (never calling local Path.resolve())."""
    text = unicodedata.normalize("NFC", (raw_path or "").strip())
    if not text or "\x00" in text:
        raise WorkspaceError("Empty remote path is not permitted")
    if _has_device_or_extended_prefix(text):
        raise WorkspaceError(f"Extended/device path prefix is forbidden: {raw_path}")
    posix = text.replace("\\", "/")
    raw_parts = posix.split("/")
    for part in raw_parts:
        if part == "..":
            raise WorkspaceError(f"Path traversal '..' is forbidden in remote path: {raw_path}")
        if ":" in part:
            raise WorkspaceError(f"Colon/NTFS ADS stream is forbidden in remote path: {raw_path}")
    pp = PurePosixPath(posix)
    if remote_root:
        root_text = unicodedata.normalize("NFC", remote_root.strip()).replace("\\", "/")
        if _has_device_or_extended_prefix(root_text) or "\x00" in root_text:
            raise WorkspaceError(f"Invalid remote_root: {remote_root}")
        root_pp = PurePosixPath(root_text)
        if pp.is_absolute() and root_pp.is_absolute() and not pp.is_relative_to(root_pp):
            raise WorkspaceError(f"Remote path escapes remote_root {root_pp.as_posix()}: {raw_path}")
    return pp.as_posix()


def provision_remote_scoped_workspace(
    project_root: Path,
    run_id: str,
    worker_id: str,
    *,
    owned_paths: Sequence[str] = (),
    read_only_paths: Sequence[str] = (),
) -> WorkspaceLease:
    """Create a logical scope lease for remote (SSH/Docker) backends without local git or Path.resolve()."""
    safe_run = _slug(run_id, "run")
    safe_worker = _slug(worker_id, "worker")
    root_posix = project_root.as_posix() if isinstance(project_root, PurePosixPath) else str(project_root).replace("\\", "/")
    clean_owned = tuple(
        normalize_remote_path(str(p), remote_root=root_posix if root_posix.startswith("/") else "")
        for p in owned_paths
        if str(p).strip()
    )
    clean_ro = tuple(
        normalize_remote_path(str(p), remote_root=root_posix if root_posix.startswith("/") else "")
        for p in read_only_paths
        if str(p).strip()
    )
    return WorkspaceLease(
        mode="remote_scoped",  # type: ignore[arg-type]
        run_id=safe_run,
        worker_id=safe_worker,
        workspace_path=project_root,
        branch_name="",
        owned_paths=clean_owned,
        read_only_paths=clean_ro,
        pre_manifest={},
    )
