"""Pure-stdlib multi-language static import-coupling analyzer for advisory swarm_plan warnings."""

from __future__ import annotations

import ast
import os
import re
import stat
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

_MAX_SCAN_FILES = 400
_MAX_FILE_BYTES = 262_144
_HUB_INDEGREE_THRESHOLD = 3
_EXTENDED_PREFIXES: tuple[str, ...] = ("\\\\?\\", "\\\\.\\", "//?/", "//./")

_SKIP_DIRS: frozenset[str] = frozenset(
    {".git", ".swarm", ".worktrees", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}
)

_SUPPORTED_SUFFIXES: frozenset[str] = frozenset(
    {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".cs", ".gd", ".c", ".h", ".cpp", ".hpp", ".rs", ".go"}
)

_JS_IMPORT_RE = re.compile(
    r"""(?:\bimport[ \t]+(?:[^'"\r\n;]{1,256}[ \t]+from[ \t]+)?|\bexport[ \t]+[^'"\r\n;]{1,256}[ \t]+from[ \t]+|\brequire[ \t]*\([ \t]*)['"]([^'"\r\n]{1,512})['"]""",
)
_CS_USING_RE = re.compile(r"^\s*using\s+([A-Za-z_][A-Za-z0-9_.]{0,255})\s*;", re.MULTILINE)
_GD_PRELOAD_RE = re.compile(r"""(?:preload|load)\s*\(\s*['"]res://([^'"\r\n]{1,512})['"]\s*\)""")
_C_INCLUDE_RE = re.compile(r"""^\s*#include\s*"([^"\r\n]{1,512})"\s*$""", re.MULTILINE)
_RUST_MOD_RE = re.compile(r"^\s*(?:pub\s+)?mod\s+([A-Za-z_][A-Za-z0-9_]{0,127})\s*;", re.MULTILINE)
_GO_IMPORT_RE = re.compile(r"""^\s*(?:import\s+)?(?:[A-Za-z_][A-Za-z0-9_]*\s+)?["']([^"'\r\n]{1,512})["']""", re.MULTILINE)


def _is_junction(path: Path) -> bool:
    if os.name != "nt":
        return False
    isjunction_fn = getattr(os.path, "isjunction", None)
    if callable(isjunction_fn):
        return bool(isjunction_fn(path))
    try:
        st = os.lstat(path)
        attrs = getattr(st, "st_file_attributes", 0)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
        return bool(attrs & reparse) and not path.is_symlink()
    except OSError:
        return False


def _safe_resolve_under_root(project_root: Path, rel: str) -> tuple[str, Path] | None:
    """Validate *rel* against traversal, device prefixes, ADS, and symlinks before I/O."""
    raw = str(rel or "")
    if "\x00" in raw:
        return None
    stripped = raw.strip()
    if not stripped or stripped.startswith(_EXTENDED_PREFIXES):
        return None
    cleaned = stripped.replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned or cleaned.startswith("/") or (len(cleaned) >= 2 and cleaned[1] == ":"):
        return None
    parts = [seg for seg in cleaned.split("/") if seg and seg != "."]
    if not parts:
        return None
    for seg in parts:
        if seg == ".." or ":" in seg:
            return None
        if os.name == "nt" and seg.endswith((".", " ")):
            return None
    try:
        root_resolved = project_root.resolve()
        cur = root_resolved
        for seg in parts:
            cur = cur / seg
            if cur.is_symlink() or _is_junction(cur):
                return None
        candidate = cur.resolve()
        if not candidate.is_relative_to(root_resolved):
            return None
        return "/".join(parts), candidate
    except OSError:
        return None


def _read_bounded_text(path: Path, max_bytes: int = _MAX_FILE_BYTES) -> str | None:
    """Stream-read at most *max_bytes*; return None if oversized or unreadable."""
    try:
        with path.open("rb") as fh:
            raw = fh.read(max_bytes + 1)
    except OSError:
        return None
    if len(raw) > max_bytes:
        return None
    return raw.decode("utf-8", errors="ignore")


def _iter_source_files(project_root: Path, explicit_files: Sequence[str] | None) -> list[str]:
    try:
        root_resolved = project_root.resolve()
    except OSError:
        return []
    if explicit_files is not None:
        cleaned: list[str] = []
        for item in explicit_files[:_MAX_SCAN_FILES]:
            validated = _safe_resolve_under_root(root_resolved, str(item))
            if validated is None:
                continue
            rel, target = validated
            if not target.is_file():
                continue
            try:
                if target.stat().st_size > _MAX_FILE_BYTES:
                    continue
            except OSError:
                continue
            cleaned.append(rel)
        return cleaned

    out: list[str] = []
    stack = [root_resolved]
    while stack and len(out) < _MAX_SCAN_FILES:
        cur = stack.pop()
        try:
            entries = sorted(cur.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for entry in entries:
            if entry.is_symlink() or _is_junction(entry):
                continue
            try:
                resolved = entry.resolve()
                if not resolved.is_relative_to(root_resolved):
                    continue
            except OSError:
                continue
            if entry.is_dir():
                if entry.name in _SKIP_DIRS or entry.name.startswith(".venv"):
                    continue
                stack.append(entry)
            elif entry.is_file() and entry.suffix.lower() in _SUPPORTED_SUFFIXES:
                try:
                    if entry.stat().st_size > _MAX_FILE_BYTES:
                        continue
                except OSError:
                    continue
                rel = entry.relative_to(root_resolved).as_posix()
                out.append(rel)
                if len(out) >= _MAX_SCAN_FILES:
                    break
    return out


def _resolve_relative(source_rel: str, raw_target: str, known_set: set[str]) -> str | None:
    target = raw_target.strip().replace("\\", "/")
    if not target:
        return None
    if target in known_set:
        return target
    parent = Path(source_rel).parent
    if target.startswith("."):
        base = (parent / target).as_posix()
        candidates = [base]
        for ext in (".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".gd", ".h", ".hpp", ".rs"):
            candidates.append(base + ext)
            candidates.append(f"{base}/index{ext}")
            candidates.append(f"{base}/__init__{ext}")
        for cand in candidates:
            norm = _norm_posix(cand)
            if norm in known_set:
                return norm
    # Suffix / bare stem fallback for local imports (C#, Go, Rust, Python dotted)
    dotted_path = target.replace(".", "/")
    for ext in ("", ".py", ".ts", ".js", ".cs", ".gd", ".h", ".hpp", ".rs"):
        norm = _norm_posix(f"{parent.as_posix()}/{dotted_path}{ext}")
        if norm in known_set:
            return norm
        root_norm = _norm_posix(f"{dotted_path}{ext}")
        if root_norm in known_set:
            return root_norm
    return None


def _norm_posix(raw: str) -> str:
    parts: list[str] = []
    for part in raw.replace("\\", "/").split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            if parts:
                parts.pop()
        else:
            parts.append(part)
    return "/".join(parts)


def _extract_python_imports(source_rel: str, text: str) -> list[str]:
    try:
        tree = ast.parse(text, filename=source_rel)
    except SyntaxError:
        return []
    targets: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                targets.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * int(node.level or 0)
            mod = node.module or ""
            if prefix and not mod:
                for alias in node.names:
                    targets.append(f"{prefix}/{alias.name}")
            elif mod:
                base = f"{prefix}/{mod.replace('.', '/')}" if prefix else mod
                targets.append(base)
                for alias in node.names:
                    if alias.name and alias.name != "*":
                        targets.append(f"{base}/{alias.name}" if prefix else f"{mod}.{alias.name}")
    return targets


def _extract_raw_imports(source_rel: str, text: str) -> list[str]:
    suffix = Path(source_rel).suffix.lower()
    if suffix == ".py":
        return _extract_python_imports(source_rel, text)
    if suffix in {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}:
        return [m.group(1) for m in _JS_IMPORT_RE.finditer(text)]
    if suffix == ".cs":
        return [m.group(1) for m in _CS_USING_RE.finditer(text)]
    if suffix == ".gd":
        return [m.group(1) for m in _GD_PRELOAD_RE.finditer(text)]
    if suffix in {".c", ".h", ".cpp", ".hpp"}:
        return [m.group(1) for m in _C_INCLUDE_RE.finditer(text)]
    if suffix == ".rs":
        return [m.group(1) for m in _RUST_MOD_RE.finditer(text)]
    if suffix == ".go":
        return [m.group(1) for m in _GO_IMPORT_RE.finditer(text)]
    return []


def analyze_import_coupling(
    project_root: Path,
    files: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Build a static import-coupling graph across supported source languages.

    Returns ``{"files_scanned": int, "edges": list[tuple[str, str]], "hub_files": list[dict]}``.
    Gracefully no-ops on missing directories or unrecognized file types.
    """
    if not project_root.is_dir():
        return {"files_scanned": 0, "edges": [], "hub_files": []}
    rel_files = _iter_source_files(project_root, files)
    known = set(rel_files)
    edges_set: set[tuple[str, str]] = set()
    indegree: dict[str, int] = defaultdict(int)

    for rel in rel_files:
        validated = _safe_resolve_under_root(project_root, rel)
        if validated is None:
            continue
        _, abs_path = validated
        text = _read_bounded_text(abs_path, _MAX_FILE_BYTES)
        if text is None:
            continue
        for raw_target in _extract_raw_imports(rel, text):
            resolved = _resolve_relative(rel, raw_target, known)
            if resolved and resolved != rel and (rel, resolved) not in edges_set:
                edges_set.add((rel, resolved))
                indegree[resolved] += 1

    hub_files = [
        {"path": path, "importers": count}
        for path, count in sorted(indegree.items(), key=lambda kv: (-kv[1], kv[0]))
        if count >= _HUB_INDEGREE_THRESHOLD
    ]
    return {
        "files_scanned": len(rel_files),
        "edges": sorted(edges_set),
        "hub_files": hub_files,
    }


def _owner_matches(path_rel: str, owned_paths: Sequence[str]) -> bool:
    norm = _norm_posix(path_rel)
    for owned in owned_paths:
        o_norm = _norm_posix(owned)
        if not o_norm:
            continue
        if norm == o_norm or norm.startswith(o_norm.rstrip("/") + "/"):
            return True
    return False


def cross_worker_warnings(
    packets: Sequence[Mapping[str, Any]],
    edges: Sequence[tuple[str, str]],
    *,
    ancestors: Mapping[str, set[str]] | None = None,
) -> list[dict[str, Any]]:
    """Emit advisory warnings when concurrent workers own files linked by direct imports."""
    if not edges or len(packets) <= 1:
        return []
    anc = ancestors or {}
    warnings: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()

    for src, dst in edges:
        src_owners = [
            str(p["worker_id"])
            for p in packets
            if p.get("worker_id") and _owner_matches(src, p.get("owned_paths") or ())
        ]
        dst_owners = [
            str(p["worker_id"])
            for p in packets
            if p.get("worker_id") and _owner_matches(dst, p.get("owned_paths") or ())
        ]
        for wa in src_owners:
            for wb in dst_owners:
                if wa == wb:
                    continue
                if wa in anc.get(wb, set()) or wb in anc.get(wa, set()):
                    continue
                sig = (wa, wb, src, dst)
                if sig in seen:
                    continue
                seen.add(sig)
                warnings.append(
                    {
                        "worker_a": wa,
                        "worker_b": wb,
                        "source_file": src,
                        "imported_file": dst,
                        "message": (
                            f"Concurrent coupling: '{wa}' owns '{src}' which imports "
                            f"'{dst}' owned by '{wb}'. Consider sequencing via depends_on "
                            "or grouping into one packet."
                        ),
                    }
                )
                if len(warnings) >= 24:
                    return warnings
    return warnings
