"""Wave 28.15 — Close-Time Repo Litter Janitor.

Sweeps stray throwaway scratch (``tmp_*``, ``probe_*``, ``debug_*``, stray
``notes.md``, ``*.bak``) out of a project tree into
``<plugin-data>/sessions/<owner>/archived_scratch/<scope_id>/`` with a
restorable ``manifest.json``. Git-tracked files and protected dirs are never
moved.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

try:
    from . import _common
except ImportError:  # pragma: no cover - flat fallback
    import _common  # type: ignore

SCRATCH_PREFIXES: tuple[str, ...] = ("tmp_", "probe_", "debug_")
SCRATCH_EXACT_NAMES: frozenset[str] = frozenset({"notes.md"})
SCRATCH_SUFFIXES: tuple[str, ...] = (".bak", ".tmp")
# Random temp dirs such as tmp8jfzgc33 observed in real repos.
_TMP_RANDOM_RE = re.compile(r"^tmp(?=[0-9a-z]*\d)[0-9a-z]{6,}$", re.IGNORECASE)

PROTECTED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".swarm",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
    }
)


def is_scratch_name(name: Any) -> bool:
    """True for the canonical throwaway scratch naming patterns."""
    raw = str(name or "").strip()
    if not raw:
        return False
    low = raw.lower()
    if low in SCRATCH_EXACT_NAMES:
        return True
    if low.startswith(SCRATCH_PREFIXES):
        return True
    if low.endswith(SCRATCH_SUFFIXES):
        return True
    return bool(_TMP_RANDOM_RE.match(low))


def archive_root(
    owner: str,
    scope_id: str,
    *,
    data_dir: str | os.PathLike[str] | None = None,
    create: bool = False,
) -> Path:
    """``<plugin-data>/sessions/<owner>/archived_scratch/<scope_id>/``."""
    base = Path(data_dir).expanduser() if data_dir is not None else _common.plugin_data_root()
    root = (
        base
        / "sessions"
        / _common.safe_segment(owner, default="primary")
        / "archived_scratch"
        / _common.safe_segment(scope_id, default="scope")
    )
    if create:
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return root


def _is_git_worktree(root: Path) -> bool:
    """Return True when *root* is inside a git worktree (``.git`` present or ``git rev-parse``)."""
    try:
        if (root / ".git").exists():
            return True
    except OSError:
        pass
    git_env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_PREFIX", "GIT_ALTERNATE_OBJECT_DIRECTORIES")}
    git_env["GIT_TERMINAL_PROMPT"] = "0"
    cflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            timeout=5,
            check=False,
            env=git_env,
            creationflags=cflags,
        )
        if proc.returncode == 0 and proc.stdout.decode("utf-8", errors="replace").strip().lower() == "true":
            return True
    except Exception:
        pass
    return False


def _git_tracked(root: Path) -> set[str]:
    """Return repo-relative POSIX paths tracked by git, or empty on failure."""
    git_env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_PREFIX", "GIT_ALTERNATE_OBJECT_DIRECTORIES")}
    git_env["GIT_TERMINAL_PROMPT"] = "0"
    cflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True,
            timeout=5,
            check=False,
            env=git_env,
            creationflags=cflags,
        )
        if proc.returncode != 0 or not proc.stdout:
            return set()
        raw = proc.stdout.decode("utf-8", errors="replace")
        return {part.replace("\\", "/").lstrip("./") for part in raw.split("\0") if part}
    except Exception:
        return set()


def find_litter(
    project_root: str | os.PathLike[str],
    *,
    max_depth: int = 2,
    respect_git: bool = True,
    include_dirs: bool = True,
) -> dict[str, Any]:
    """Scan for scratch entries without changing anything."""
    root = Path(project_root).expanduser()
    result: dict[str, Any] = {
        "ok": True,
        "project_root": str(root),
        "candidates": [],
        "skipped_tracked": [],
        "errors": [],
    }
    if not root.exists() or not root.is_dir():
        result["ok"] = False
        result["errors"].append("project root missing")
        return result
    tracked = _git_tracked(root) if respect_git else set()
    try:
        root_resolved = root.resolve()
    except OSError:
        root_resolved = root

    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        current = Path(dirpath)
        try:
            depth = len(current.resolve().relative_to(root_resolved).parts)
        except (OSError, ValueError):
            depth = 0
        # Prune protected dirs and directories beyond max_depth.
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            if dname in PROTECTED_DIRS:
                continue
            child = current / dname
            if child.is_symlink():
                continue
            rel_parts = len(child.resolve().relative_to(root_resolved).parts) if child.exists() else depth + 1
            if rel_parts > max_depth:
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        if depth >= max_depth:
            # Files at max_depth are still inspected; deeper dirs are pruned.
            pass

        entries: list[tuple[str, str]] = [("file", f) for f in sorted(filenames)]
        if include_dirs:
            entries.extend(("dir", d) for d in sorted(dirnames))
        for kind, name in entries:
            child = current / name
            if child.is_symlink():
                continue
            if kind == "dir" and name in PROTECTED_DIRS:
                continue
            if not is_scratch_name(name):
                continue
            try:
                rel = child.resolve().relative_to(root_resolved).as_posix()
            except (OSError, ValueError):
                rel = child.name
            if rel in tracked or rel.rstrip("/") in tracked:
                result["skipped_tracked"].append(rel)
                continue
            result["candidates"].append(
                {
                    "name": name,
                    "kind": kind,
                    "path": str(child),
                    "relative": rel,
                }
            )
            if kind == "dir" and name in dirnames:
                # Do not descend into a scratch directory we are archiving whole.
                dirnames.remove(name)
    result["count"] = len(result["candidates"])
    return result


def _unique_dest(dest: Path) -> Path:
    if not dest.exists():
        return dest
    if dest.is_dir():
        base, suffix = dest, ""
    else:
        base, suffix = dest.with_suffix(""), "".join(dest.suffixes)
    counter = 1
    while True:
        candidate = Path(f"{base}.dup{counter}{suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def sweep_scratch(
    project_root: str | os.PathLike[str],
    *,
    owner: str = "primary",
    scope_id: str = "scope",
    data_dir: str | os.PathLike[str] | None = None,
    dry_run: bool = False,
    max_depth: int = 2,
    respect_git: bool = True,
    include_dirs: bool = True,
    allow_non_git: bool = False,
    now: Any = None,
) -> dict[str, Any]:
    """Move stray scratch into the archive directory and write a manifest.

    Safety guard: when *project_root* is NOT inside a git worktree and
    *allow_non_git* is False (the default), refuses to sweep/move user files
    (returns ``non_git_skipped=True`` with an empty ``moved`` list) because
    there is no git index to distinguish tracked user files such as
    ``notes.md`` or ``debug_*.py`` from throwaway scratch.
    """
    root = Path(project_root).expanduser()
    if not root.exists() or not root.is_dir():
        archive_dir = archive_root(owner, scope_id, data_dir=data_dir, create=False)
        return {
            "ok": False,
            "error": "project root missing",
            "project_root": str(root),
            "archived_dir": str(archive_dir),
            "moved": [],
            "swept_count": 0,
            "non_git_skipped": False,
        }
    if not allow_non_git and not _is_git_worktree(root):
        archive_dir = archive_root(owner, scope_id, data_dir=data_dir, create=False)
        try:
            root_resolved = root.resolve()
        except OSError:
            root_resolved = root
        return {
            "ok": True,
            "dry_run": bool(dry_run),
            "non_git_skipped": True,
            "skipped": "not_a_git_worktree",
            "project_root": str(root_resolved),
            "owner": str(owner),
            "scope_id": str(scope_id),
            "swept_at": _common.utc_iso(now),
            "archived_dir": str(archive_dir),
            "items": [],
            "moved": [],
            "skipped_tracked": [],
            "errors": [],
            "swept_count": 0,
            "manifest_path": "",
        }
    archive_dir = archive_root(owner, scope_id, data_dir=data_dir, create=not dry_run)
    scan = find_litter(root, max_depth=max_depth, respect_git=respect_git, include_dirs=include_dirs)
    if not scan.get("ok"):
        return {
            "ok": False,
            "error": "; ".join(scan.get("errors") or ["scan failed"]),
            "project_root": str(root),
            "archived_dir": str(archive_dir),
            "moved": [],
            "swept_count": 0,
        }
    moved: list[dict[str, Any]] = []
    errors: list[str] = []
    try:
        root_resolved = root.resolve()
    except OSError:
        root_resolved = root
    for item in scan["candidates"]:
        src = Path(item["path"])
        relative = item["relative"]
        dest = archive_dir / Path(relative)
        # Defensive containment: destination must stay inside archive_dir.
        if not _common.is_within(dest.parent, archive_dir):
            errors.append(f"unsafe archive path: {relative}")
            continue
        if dry_run:
            moved.append(
                {
                    "name": item["name"],
                    "kind": item["kind"],
                    "relative": relative,
                    "original_path": str(src),
                    "archived_to": str(dest),
                    "dry_run": True,
                }
            )
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest = _unique_dest(dest)
            shutil.move(str(src), str(dest))
            row = {
                "name": item["name"],
                "kind": item["kind"],
                "relative": relative,
                "original_path": str(src),
                "archived_to": str(dest),
            }
            moved.append(row)
        except Exception as exc:
            errors.append(f"{relative}: {exc}")

    manifest: dict[str, Any] = {
        "ok": not errors,
        "dry_run": bool(dry_run),
        "project_root": str(root_resolved),
        "owner": str(owner),
        "scope_id": str(scope_id),
        "swept_at": _common.utc_iso(now),
        "archived_dir": str(archive_dir),
        "items": moved,
        "moved": moved,
        "skipped_tracked": scan.get("skipped_tracked", []),
        "errors": errors,
        "swept_count": len(moved),
    }
    manifest_path = ""
    if moved and not dry_run:
        try:
            archive_dir.mkdir(parents=True, exist_ok=True)
            mpath = archive_dir / "manifest.json"
            _common.atomic_write_text(
                mpath, json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
            )
            manifest_path = str(mpath)
        except Exception as exc:
            errors.append(f"manifest: {exc}")
    manifest["manifest_path"] = manifest_path
    return manifest


def restore_sweep(
    manifest_path: str | os.PathLike[str],
    *,
    delete_manifest: bool = False,
) -> dict[str, Any]:
    """Best-effort inverse of :func:`sweep_scratch` using its manifest."""
    target = Path(manifest_path)
    try:
        data = json.loads(_common.read_text(target, "{}"))
    except Exception as exc:
        return {"ok": False, "error": f"invalid manifest: {exc}", "restored": [], "restored_count": 0}
    restored: list[dict[str, str]] = []
    errors: list[str] = []
    for item in data.get("items") or []:
        src = Path(str(item.get("archived_to") or ""))
        dest = Path(str(item.get("original_path") or ""))
        if not src.exists():
            errors.append(f"missing archived item: {src}")
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                errors.append(f"restore target exists: {dest}")
                continue
            shutil.move(str(src), str(dest))
            restored.append({"from": str(src), "to": str(dest)})
        except Exception as exc:
            errors.append(f"{src}: {exc}")
    if delete_manifest and not errors:
        try:
            target.unlink()
        except OSError:
            pass
    return {
        "ok": not errors,
        "manifest": str(target),
        "restored": restored,
        "restored_count": len(restored),
        "errors": errors,
    }


sweep_repo = sweep_scratch
sweep_close = sweep_scratch


__all__ = [
    "PROTECTED_DIRS",
    "sweep_close",
    "sweep_repo",
    "SCRATCH_EXACT_NAMES",
    "SCRATCH_PREFIXES",
    "SCRATCH_SUFFIXES",
    "archive_root",
    "find_litter",
    "is_scratch_name",
    "restore_sweep",
    "sweep_scratch",
]
