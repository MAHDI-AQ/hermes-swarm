#!/usr/bin/env python3
"""Cross-platform repository tree hygiene gate for hermes-swarm.

Pure-stdlib Python 3.11+ script that runs BOTH inside a full git checkout
(including linked worktrees where ``.git`` is a file) AND inside a ``.git``-free
``git archive`` clean export.

Always checked on disk (skipping ``.git``, ``__pycache__``, ``.pytest_cache``,
``node_modules``, ``.venv*``, ``.swarm``, ``.worktrees``):
  1. Case-insensitive relative path collisions (fatal on Windows/macOS).
  2. CRLF, mixed, or bare-CR line endings in text files (binary files skipped).
  3. Forbidden artifacts (``.hermes-package.json``, root ``package.json``,
     ``.plugin-under-test.mjs``).
  4. Python 3.11 AST syntax check across all runtime, script, and test ``.py`` files.
  5. Cross-OS test hazard check (global ``os.name`` / ``sys.platform`` mutation
     inside ``tests/*.py``).

Additionally checked when ``<root>/.git`` exists:
  6. Tracked forbidden directories/files (``.venv*``, ``.swarm``, ``.worktrees``,
     ``.hermes-package.json``, root ``package.json``, ``.plugin-under-test.mjs``).
  7. Git index blob EOL check (flags ``i/crlf`` and ``i/mixed`` on non-binary blobs).
  8. Stray ``100755`` executable bits on non-shebang source/config/doc files.

Exit codes: 0 clean, 1 violations found, 2 missing/invalid input.
"""

from __future__ import annotations

import argparse
import ast
import os
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Iterable, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]

_SKIP_DIR_NAMES = frozenset(
    {
        ".git",
        "__pycache__",
        ".pytest_cache",
        "node_modules",
        ".swarm",
        ".worktrees",
    }
)

_FORBIDDEN_BASENAMES = frozenset(
    {
        ".hermes-package.json",
        ".plugin-under-test.mjs",
    }
)

_FORBIDDEN_ROOT_FILES = frozenset({"package.json"})

_FORBIDDEN_TRACKED_DIR_NAMES = frozenset({".swarm", ".worktrees"})

_BINARY_EXTENSIONS = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".ico",
        ".zip",
        ".whl",
        ".pdf",
        ".tar",
        ".gz",
        ".gif",
        ".bmp",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".pyc",
        ".pyo",
        ".so",
        ".dll",
        ".pyd",
        ".exe",
        ".db",
        ".sqlite",
        ".sqlite3",
        ".bin",
    }
)

_EXEC_BIT_CHECK_EXTENSIONS = frozenset(
    {
        ".py",
        ".md",
        ".json",
        ".yml",
        ".yaml",
        ".toml",
        ".js",
        ".mjs",
    }
)

_HAZARD_TARGETS: tuple[tuple[str, str], ...] = (
    ("os", "name"),
    ("sys", "platform"),
)


def _should_skip_dir(dirname: str) -> bool:
    return dirname in _SKIP_DIR_NAMES or dirname.startswith(".venv")


def _is_forbidden_tracked_path(rel_posix: str) -> str | None:
    parts = rel_posix.split("/")
    if rel_posix in _FORBIDDEN_ROOT_FILES:
        return "forbidden root file"
    if parts[-1] in _FORBIDDEN_BASENAMES:
        return "forbidden artifact"
    for seg in parts[:-1]:
        if seg in _FORBIDDEN_TRACKED_DIR_NAMES or seg.startswith(".venv"):
            return f"forbidden tracked directory '{seg}'"
    if parts[-1] in _FORBIDDEN_TRACKED_DIR_NAMES or parts[-1].startswith(".venv"):
        return f"forbidden tracked path '{parts[-1]}'"
    return None


def find_case_collisions(rel_paths: Iterable[str]) -> list[str]:
    """Return case-insensitive collisions among relative POSIX file and dir paths."""
    by_lower: dict[str, set[str]] = defaultdict(set)
    for raw in rel_paths:
        norm = raw.replace("\\", "/").strip("/")
        if not norm:
            continue
        by_lower[norm.lower()].add(norm)
        # Also detect colliding parent directory segments (e.g. Docs/a.md vs docs/b.md).
        parts = norm.split("/")
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            by_lower[parent.lower()].add(parent)

    collisions: list[str] = []
    for key in sorted(by_lower):
        variants = sorted(by_lower[key])
        if len(variants) > 1:
            collisions.append(f"case-insensitive path collision: {', '.join(variants)}")
    return collisions


def _detect_eol_issue(raw: bytes) -> str | None:
    if b"\x00" in raw:
        return None
    crlf = raw.count(b"\r\n")
    bare_lf = raw.count(b"\n") - crlf
    bare_cr = raw.count(b"\r") - crlf
    if crlf > 0 and (bare_lf > 0 or bare_cr > 0):
        return f"mixed line endings (crlf={crlf}, lf={bare_lf}, cr={bare_cr})"
    if crlf > 0:
        return f"CRLF line endings (crlf={crlf})"
    if bare_cr > 0:
        return f"bare CR line endings (cr={bare_cr})"
    return None


def _is_module_ref(node: ast.AST, mod_name: str) -> bool:
    return isinstance(node, ast.Name) and node.id == mod_name


def _is_const_str(node: ast.AST, value: str) -> bool:
    return isinstance(node, ast.Constant) and node.value == value


def find_global_platform_mutations(source: str, filename: str) -> list[str]:
    """Detect global ``os.name`` / ``sys.platform`` mutations in test ASTs."""
    tree = ast.parse(source, filename=filename, feature_version=(3, 11))
    hits: list[str] = []
    for node in ast.walk(tree):
        for mod_name, attr_name in _HAZARD_TARGETS:
            dotted = f"{mod_name}.{attr_name}"
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if (
                        isinstance(tgt, ast.Attribute)
                        and _is_module_ref(tgt.value, mod_name)
                        and tgt.attr == attr_name
                    ):
                        hits.append(f"{filename}:{node.lineno}: direct {dotted} assignment")
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
                tgt = node.target
                if (
                    isinstance(tgt, ast.Attribute)
                    and _is_module_ref(tgt.value, mod_name)
                    and tgt.attr == attr_name
                ):
                    hits.append(f"{filename}:{node.lineno}: direct {dotted} assignment")
            elif isinstance(node, ast.Call):
                func = node.func
                if (
                    (isinstance(func, ast.Attribute) and func.attr == "setattr")
                    or (isinstance(func, ast.Name) and func.id == "setattr")
                ):
                    if (
                        len(node.args) >= 2
                        and _is_module_ref(node.args[0], mod_name)
                        and _is_const_str(node.args[1], attr_name)
                    ):
                        hits.append(f"{filename}:{node.lineno}: setattr({mod_name}, '{attr_name}', ...)")
                    elif len(node.args) >= 1 and _is_const_str(node.args[0], dotted):
                        hits.append(f"{filename}:{node.lineno}: setattr('{dotted}', ...)")
                elif (
                    (isinstance(func, ast.Name) and func.id == "patch")
                    or (isinstance(func, ast.Attribute) and func.attr == "patch")
                ):
                    if node.args and _is_const_str(node.args[0], dotted):
                        hits.append(f"{filename}:{node.lineno}: patch('{dotted}', ...)")
                    elif any(kw.arg == "target" and _is_const_str(kw.value, dotted) for kw in node.keywords):
                        hits.append(f"{filename}:{node.lineno}: patch(target='{dotted}', ...)")
                elif isinstance(func, ast.Attribute) and func.attr == "object":
                    if (
                        len(node.args) >= 2
                        and _is_module_ref(node.args[0], mod_name)
                        and _is_const_str(node.args[1], attr_name)
                    ):
                        hits.append(f"{filename}:{node.lineno}: patch.object({mod_name}, '{attr_name}', ...)")
    return hits


def _win32_subprocess_kwargs() -> dict[str, int]:
    if os.name == "nt":
        cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if cf:
            return {"creationflags": cf}
    return {}


def _run_git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        check=False,
        timeout=60,
        **_win32_subprocess_kwargs(),
    )


def _check_git_metadata(root: Path, violations: list[str]) -> dict[str, str]:
    """Run git-index checks when ``<root>/.git`` exists. Returns ``{rel_posix: index_eol}``."""
    index_eols: dict[str, str] = {}

    # 1. Tracked paths: forbidden artifacts/dirs and case-insensitive collisions.
    ls_files = _run_git(root, "ls-files", "-z")
    if ls_files.returncode != 0:
        err = ls_files.stderr.decode("utf-8", errors="replace").strip()
        violations.append(f"git ls-files failed: {err}")
        return index_eols

    tracked_paths = [
        entry.decode("utf-8", errors="replace")
        for entry in ls_files.stdout.split(b"\x00")
        if entry
    ]
    for rel in tracked_paths:
        reason = _is_forbidden_tracked_path(rel)
        if reason is not None:
            violations.append(f"{rel}: {reason}")
    violations.extend(find_case_collisions(tracked_paths))

    # 2. Index blob EOL check (catches CRLF/mixed blobs even if worktree is LF).
    eol_proc = _run_git(root, "ls-files", "--eol", "-z")
    if eol_proc.returncode != 0:
        err = eol_proc.stderr.decode("utf-8", errors="replace").strip()
        violations.append(f"git ls-files --eol failed: {err}")
    else:
        for entry in eol_proc.stdout.split(b"\x00"):
            if not entry:
                continue
            decoded = entry.decode("utf-8", errors="replace")
            if "\t" not in decoded:
                continue
            meta, rel = decoded.split("\t", 1)
            tokens = meta.split()
            if not tokens:
                continue
            idx_eol = tokens[0]  # e.g. i/lf, i/crlf, i/mixed, i/-text, i/none
            index_eols[rel] = idx_eol
            if Path(rel).suffix.lower() in _BINARY_EXTENSIONS:
                continue
            if idx_eol in ("i/crlf", "i/mixed"):
                violations.append(f"{rel}: git index blob has {idx_eol}")

    # 3. Stray 100755 executable bits on non-shebang source/config/doc files.
    stage_proc = _run_git(root, "ls-files", "-s", "-z")
    if stage_proc.returncode != 0:
        err = stage_proc.stderr.decode("utf-8", errors="replace").strip()
        violations.append(f"git ls-files -s failed: {err}")
    else:
        for entry in stage_proc.stdout.split(b"\x00"):
            if not entry:
                continue
            decoded = entry.decode("utf-8", errors="replace")
            if "\t" not in decoded:
                continue
            meta, rel = decoded.split("\t", 1)
            parts = meta.split()
            if len(parts) < 2:
                continue
            mode, blob_sha = parts[0], parts[1]
            if mode != "100755":
                continue
            if Path(rel).suffix.lower() not in _EXEC_BIT_CHECK_EXTENSIONS:
                continue
            blob_proc = _run_git(root, "cat-file", "blob", blob_sha)
            if blob_proc.returncode != 0:
                violations.append(f"{rel}: failed to inspect 100755 blob {blob_sha}")
                continue
            if not blob_proc.stdout.startswith(b"#!"):
                violations.append(f"{rel}: stray 100755 executable bit on non-shebang file")

    return index_eols


def check_tree(root: Path) -> list[str]:
    """Check repository tree hygiene under ``root`` and return sorted violations."""
    violations: list[str] = []
    has_git = (root / ".git").exists()

    index_eols: dict[str, str] = {}
    if has_git:
        index_eols = _check_git_metadata(root, violations)

    rel_paths: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not _should_skip_dir(d))
        base = Path(dirpath)
        for fname in sorted(filenames):
            fpath = base / fname
            if fpath.is_symlink():
                continue
            rel = fpath.relative_to(root).as_posix()
            rel_paths.append(rel)

            # Forbidden artifacts on disk.
            if rel in _FORBIDDEN_ROOT_FILES:
                violations.append(f"{rel}: forbidden root file")
            elif fname in _FORBIDDEN_BASENAMES:
                violations.append(f"{rel}: forbidden artifact")

            suffix = fpath.suffix.lower()
            try:
                raw = fpath.read_bytes()
            except OSError as exc:
                violations.append(f"{rel}: unreadable file ({exc})")
                continue

            # Disk EOL check (always runs, skipping binary extensions and NUL-containing blobs).
            if suffix not in _BINARY_EXTENSIONS:
                eol_issue = _detect_eol_issue(raw)
                if eol_issue is not None:
                    hint = ""
                    if index_eols.get(rel) == "i/lf":
                        hint = " (index is i/lf; refresh checkout after adding .gitattributes)"
                    violations.append(f"{rel}: {eol_issue}{hint}")

            # Python 3.11 AST syntax check & cross-OS test hazard check.
            if suffix == ".py":
                try:
                    source = raw.decode("utf-8")
                except UnicodeDecodeError as exc:
                    violations.append(f"{rel}: invalid UTF-8 ({exc})")
                    continue
                try:
                    ast.parse(source, filename=rel, feature_version=(3, 11))
                except SyntaxError as exc:
                    violations.append(
                        f"{rel}:{exc.lineno or 1}: Python 3.11 AST syntax error: {exc.msg}"
                    )
                    continue
                if rel.startswith("tests/"):
                    violations.extend(find_global_platform_mutations(source, rel))

    if not has_git:
        violations.extend(find_case_collisions(rel_paths))
    else:
        # Also catch untracked on-disk case collisions against tracked or sibling files.
        disk_collisions = find_case_collisions(rel_paths)
        violations.extend(disk_collisions)

    # Deduplicate while preserving deterministic order.
    return sorted(dict.fromkeys(violations))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check cross-platform tree hygiene.")
    parser.add_argument(
        "--root",
        default=str(REPO_ROOT),
        help="Directory to check (works with .git or .git-free exports).",
    )
    args = parser.parse_args(argv)
    root = Path(args.root)
    if not root.exists() or not root.is_dir():
        print(f"check_tree_hygiene: ERROR: root directory does not exist: {root}", file=sys.stderr)
        return 2

    violations = check_tree(root.resolve())
    if violations:
        print(f"check_tree_hygiene: FAILED ({len(violations)} violation(s)):", file=sys.stderr)
        for item in violations:
            print(f"  - {item}", file=sys.stderr)
        return 1

    mode = "git+disk" if (root / ".git").exists() else "archive"
    print(f"check_tree_hygiene: OK (mode={mode})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
