"""Wave 28.12 — Symbol-coupling workstream partitioner.

Scans Python (AST) and JS/TS (regex) sources into a symbol/import graph and clusters
coupled files into disjoint workstreams so parallel lanes never edit two halves of one
coupled unit at the same time. Pure stdlib; deterministic output.
"""

from __future__ import annotations

import ast
import os
import posixpath
import re
from pathlib import Path
from typing import Any, Iterable

_PY_EXT = {".py"}
_JS_EXT = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
_SOURCE_EXT = _PY_EXT | _JS_EXT
_SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "env", "__pycache__", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".tox", "dist", "build", "out", "target", "vendor", ".swarm", ".idea", ".vscode",
    "coverage", "htmlcov", ".next", ".nuxt",
}
_JS_IMPORT_RES = (
    re.compile(r"""(?:import|export)\s+(?:[^'"]*?\s+from\s+)?['"]([^'"]+)['"]"""),
    re.compile(r"""require\s*\(\s*['"]([^'"]+)['"]\s*\)"""),
    re.compile(r"""import\s*\(\s*['"]([^'"]+)['"]\s*\)"""),
)
_JS_DEF_RE = re.compile(
    r"""(?m)^\s*(?:export\s+(?:default\s+)?)?(?:declare\s+)?(?:async\s+)?(?:function|class|const|let|var)\s+([A-Za-z_$][\w$]*)"""
)
_JS_WINDOW = 2


def _rel_posix(path: Path, root: Path) -> str:
    try:
        rel = path.resolve().relative_to(root.resolve())
    except Exception:  # noqa: BLE001
        rel = Path(os.path.relpath(path, root))
    return rel.as_posix()


def _iter_files(root: Path, paths: Iterable[str] | None = None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    if paths is not None:
        for raw in paths:
            p = (root / str(raw)).resolve()
            if p.is_dir():
                for dirpath, dirnames, filenames in os.walk(p):
                    dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
                    for fn in sorted(filenames):
                        fp = Path(dirpath) / fn
                        if fp.suffix.lower() in _SOURCE_EXT:
                            rel = _rel_posix(fp, root)
                            if rel not in seen:
                                seen.add(rel)
                                out.append(rel)
            elif p.is_file() and p.suffix.lower() in _SOURCE_EXT:
                rel = _rel_posix(p, root)
                if rel not in seen:
                    seen.add(rel)
                    out.append(rel)
        return sorted(out)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for fn in sorted(filenames):
            fp = Path(dirpath) / fn
            if fp.suffix.lower() in _SOURCE_EXT:
                rel = _rel_posix(fp, root)
                if rel not in seen:
                    seen.add(rel)
                    out.append(rel)
    return sorted(out)


def _module_names_for(relpath: str) -> list[str]:
    """Candidate dotted module names a Python file can be imported as."""
    no_ext = relpath[:-3] if relpath.endswith(".py") else relpath
    parts = [p for p in no_ext.split("/") if p]
    names: list[str] = []
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
        if parts:
            names.append(".".join(parts))
    else:
        names.append(".".join(parts))
    if len(parts) > 1:
        names.append(".".join(parts[1:]))  # src-layout fallback (src/pkg/mod.py)
    return names


def _resolve_py_module(module: str, level: int, current_rel: str, module_index: dict[str, str], package_index: dict[str, str]) -> str | None:
    if level and level > 0:
        cur_parts = current_rel.split("/")
        cur_no_ext = cur_parts[:-1]
        base = cur_no_ext[: max(0, len(cur_no_ext) - (level - 1))]
        if module:
            target_parts = base + module.split(".")
        else:
            target_parts = base
        cand = "/".join(target_parts)
        for key in (cand + ".py", cand + "/__init__.py"):
            if key in module_index.values():
                return key
        dotted = ".".join(target_parts)
        return package_index.get(dotted)
    if not module:
        return None
    direct = module_index.get(module)
    if direct:
        return direct
    return package_index.get(module)


def _analyze_python(rel: str, text: str, module_index: dict[str, str], package_index: dict[str, str]) -> dict[str, Any]:
    info: dict[str, Any] = {
        "path": rel,
        "lang": "python",
        "symbols": [],
        "imports": [],
        "imported_symbols": {},
        "lines": len(text.splitlines()),
        "parse_error": "",
    }
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        info["parse_error"] = f"SyntaxError: {exc.msg}"
        return info
    symbols: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            symbols.append(node.name)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    symbols.append(tgt.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            symbols.append(node.target.id)
    info["symbols"] = sorted(set(symbols))
    edges: list[tuple[str, str, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                target_name = alias.name
                target = module_index.get(target_name) or package_index.get(target_name)
                if target is None and "." in target_name:
                    # `import pkg.mod` from a src-layout fallback index
                    target = package_index.get(target_name.split(".")[0])
                if target and target != rel:
                    edges.append((target, "import", []))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            target = _resolve_py_module(mod, int(node.level or 0), rel, module_index, package_index)
            if target and target != rel:
                names = [a.name for a in node.names if a.name and a.name != "*"]
                edges.append((target, "from-import", names))
                # `from pkg import mod` where `pkg` is a package
                for a in node.names:
                    sub = f"{mod}.{a.name}" if mod else a.name
                    sub_target = module_index.get(sub) or package_index.get(sub)
                    if sub_target and sub_target not in (rel, target):
                        edges.append((sub_target, "from-import", []))
    dedup: dict[tuple[str, str], set[str]] = {}
    for target, kind, names in edges:
        key = (target, kind)
        dedup.setdefault(key, set()).update(names)
    info["imports"] = sorted({t for t, _ in dedup})
    for (target, kind), names in sorted(dedup.items()):
        info["imported_symbols"].setdefault(target, [])
        info["imported_symbols"][target] = sorted(set(info["imported_symbols"][target]) | names)
    info["_edges"] = [{"to": t, "kind": k, "symbols": sorted(ns)} for (t, k), ns in sorted(dedup.items())]
    return info


def _resolve_js_import(spec: str, rel: str, files: set[str]) -> str | None:
    if not spec.startswith("."):
        return None
    base_dir = posixpath.dirname(rel)
    base = posixpath.normpath(posixpath.join(base_dir, spec))
    candidates = [base]
    if not Path(base).suffix:
        for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
            candidates.append(base + ext)
        for ext in (".ts", ".tsx", ".js", ".jsx"):
            candidates.append(f"{base}/index{ext}")
    for cand in candidates:
        if cand in files:
            return cand
    return None


def _analyze_js(rel: str, text: str, all_files: set[str]) -> dict[str, Any]:
    symbols = sorted({m.group(1) for m in _JS_DEF_RE.finditer(text)})
    targets: set[str] = set()
    for pattern in _JS_IMPORT_RES:
        for m in pattern.finditer(text):
            spec = m.group(1).strip()
            resolved = _resolve_js_import(spec, rel, all_files)
            if resolved and resolved != rel:
                targets.add(resolved)
    edges = [{"to": t, "kind": "import", "symbols": []} for t in sorted(targets)]
    return {
        "path": rel,
        "lang": "javascript",
        "symbols": symbols,
        "imports": sorted(targets),
        "imported_symbols": {t: [] for t in sorted(targets)},
        "lines": len(text.splitlines()),
        "parse_error": "",
        "_edges": edges,
    }


def build_symbol_graph(root: str | os.PathLike[str], *, paths: Iterable[str] | None = None) -> dict[str, Any]:
    """Parse *root* into files, edges, symbols and reverse symbol references."""
    root_path = Path(root).expanduser().resolve()
    rel_files = _iter_files(root_path, paths)
    py_files = [r for r in rel_files if Path(r).suffix.lower() in _PY_EXT]
    js_files = [r for r in rel_files if Path(r).suffix.lower() in _JS_EXT]
    module_index: dict[str, str] = {}
    package_index: dict[str, str] = {}
    for rel in py_files:
        for name in _module_names_for(rel):
            module_index.setdefault(name, rel)
            if rel.endswith("__init__.py") or name.count(".") >= 1:
                package_index.setdefault(name, rel)
    files: dict[str, dict[str, Any]] = {}
    for rel in py_files:
        try:
            text = (root_path / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        files[rel] = _analyze_python(rel, text, module_index, package_index)
    all_set = set(js_files) | set(py_files)
    for rel in js_files:
        try:
            text = (root_path / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        files[rel] = _analyze_js(rel, text, all_set)
    edges: list[dict[str, Any]] = []
    symbol_defs: dict[str, list[str]] = {}
    for rel in sorted(files):
        info = files[rel]
        for sym in info.get("symbols") or []:
            symbol_defs.setdefault(sym, []).append(rel)
        for e in info.pop("_edges", []) or []:
            edges.append({"from": rel, "to": e["to"], "kind": e.get("kind", "import"), "symbols": list(e.get("symbols") or [])})
    edges.sort(key=lambda e: (e["from"], e["to"], e["kind"]))
    return {
        "root": str(root_path),
        "files": files,
        "edges": edges,
        "symbols": {k: sorted(v) for k, v in sorted(symbol_defs.items())},
        "counts": {"files": len(files), "edges": len(edges), "symbols": len(symbol_defs)},
    }


def direct_coupling(graph: dict[str, Any], a: str, b: str) -> list[dict[str, Any]]:
    """Edges that directly couple *a* and *b* (either direction)."""
    out: list[dict[str, Any]] = []
    for e in graph.get("edges") or []:
        if (e["from"] == a and e["to"] == b) or (e["from"] == b and e["to"] == a):
            out.append(e)
    return out


def symbol_coupling(graph: dict[str, Any], a: str, b: str) -> float:
    """Coupling score in [0, 1]: direct edge = 1.0, transitive path <= 2 = 0.6, else 0."""
    if a == b:
        return 1.0
    if direct_coupling(graph, a, b):
        return 1.0
    adj = _adjacency(graph)
    # 2-hop check
    for mid in adj.get(a, set()):
        if b in adj.get(mid, set()):
            return 0.6
    return 0.0


def _adjacency(graph: dict[str, Any]) -> dict[str, set[str]]:
    files = set((graph.get("files") or {}).keys())
    adj: dict[str, set[str]] = {f: set() for f in files}
    for e in graph.get("edges") or []:
        a, b = e.get("from"), e.get("to")
        if a in adj and b in adj and a != b:
            adj[a].add(b)
            adj[b].add(a)
    return adj


class _UnionFind:
    def __init__(self, items: Iterable[str]) -> None:
        self.parent = {i: i for i in items}
        self.rank = {i: 0 for i in items}

    def find(self, x: str) -> str:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if self.rank[ra] < self.rank[rb]:
            ra, rb = rb, ra
        self.parent[rb] = ra
        if self.rank[ra] == self.rank[rb]:
            self.rank[ra] += 1


def _test_target_rel(test_rel: str, files: set[str]) -> str | None:
    """Map ``tests/test_foo.py`` (or foo.test.ts) to a plausible module path."""
    name = posixpath.basename(test_rel)
    stem = name
    for ext in (".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
        if stem.endswith(ext):
            stem = stem[: -len(ext)]
            break
    if stem.startswith("test_"):
        stem = stem[5:]
    elif stem.endswith("_test"):
        stem = stem[:-5]
    elif ".test" in stem:
        stem = stem.split(".test", 1)[0]
    elif ".spec" in stem:
        stem = stem.split(".spec", 1)[0]
    else:
        return None
    base_dir = posixpath.dirname(test_rel)
    trimmed_dir = re.sub(r"(^|/)(tests?|specs?|__tests__)(/|$)", r"\1", base_dir).strip("/")
    candidates: list[str] = []
    for ext in (".py", ".ts", ".tsx", ".js", ".jsx"):
        if trimmed_dir:
            candidates.append(f"{trimmed_dir}/{stem}{ext}")
            candidates.append(f"{trimmed_dir}/__init__{ext}")
        candidates.append(f"{stem}{ext}")
    for cand in candidates:
        if cand in files:
            return cand
    # basename suffix match
    for f in sorted(files):
        if posixpath.basename(f).rsplit(".", 1)[0] == stem:
            return f
    return None


def partition_workstreams(
    root: str | os.PathLike[str] | None = None,
    *,
    graph: dict[str, Any] | None = None,
    paths: Iterable[str] | None = None,
    max_workstreams: int | None = None,
    target_size: int | None = None,
    couple_tests: bool = True,
) -> dict[str, Any]:
    """Cluster import/symbol-coupled files into disjoint workstreams.

    ``root`` is scanned on demand unless a prebuilt ``graph`` is passed. ``paths`` restricts
    the considered files (their coupling edges are still read from the full graph).
    """
    if graph is None:
        if root is None:
            raise ValueError("root or graph is required")
        graph = build_symbol_graph(root, paths=None)
    files_map: dict[str, Any] = dict(graph.get("files") or {})
    if paths is not None:
        wanted = {str(p).replace("\\", "/").strip().lstrip("./") for p in paths if str(p or "").strip()}
        considered = {f for f in files_map if f in wanted}
        # allow directory prefixes / globs
        if not considered and wanted:
            for f in files_map:
                if any(f == w or f.startswith(w.rstrip("/") + "/") or Path(f).match(w) for w in wanted):
                    considered.add(f)
    else:
        considered = set(files_map.keys())
    if not considered:
        return {"workstreams": [], "count": 0, "files": [], "edges": [], "graph_counts": graph.get("counts", {})}
    uf = _UnionFind(sorted(considered))
    coupling_edges: list[dict[str, Any]] = []
    for e in graph.get("edges") or []:
        a, b = str(e.get("from") or ""), str(e.get("to") or "")
        if a in considered and b in considered and a != b:
            uf.union(a, b)
            coupling_edges.append({"a": a, "b": b, "kind": e.get("kind", "import"), "symbols": list(e.get("symbols") or [])})
    if couple_tests:
        for f in considered:
            if re.search(r"(^|/)(tests?|specs?|__tests__)(/|$)|test_|_test\.|\.test\.|\.spec\.", f):
                core = _test_target_rel(f, considered)
                if core and core != f:
                    uf.union(f, core)
                    coupling_edges.append({"a": f, "b": core, "kind": "test-coupling", "symbols": []})
    groups: dict[str, list[str]] = {}
    for f in sorted(considered):
        groups.setdefault(uf.find(f), []).append(f)
    clusters = sorted((sorted(v) for v in groups.values()), key=lambda files: (len(files), files[0]))

    # Optional cap: merge the smallest clusters until the cap is met.
    if max_workstreams is not None:
        cap = max(1, int(max_workstreams))
        while len(clusters) > cap:
            small = clusters.pop(0)
            # Prefer a cluster with an existing cross-edge; otherwise merge into the next smallest.
            target_idx = 0
            for idx, cand in enumerate(clusters):
                cand_set = set(cand)
                if any({e["a"], e["b"]} & set(small) and {e["a"], e["b"]} & cand_set for e in coupling_edges):
                    target_idx = idx
                    break
            clusters[target_idx] = sorted(set(clusters[target_idx]) | set(small))
    # Optional split: chunk oversized clusters deterministically.
    if target_size is not None and int(target_size) > 0:
        size = max(1, int(target_size))
        split_clusters: list[list[str]] = []
        for cluster in clusters:
            if len(cluster) <= size:
                split_clusters.append(cluster)
            else:
                for i in range(0, len(cluster), size):
                    split_clusters.append(cluster[i : i + size])
        clusters = split_clusters
    clusters = sorted((sorted(c) for c in clusters), key=lambda files: files[0])
    workstreams: list[dict[str, Any]] = []
    symbol_defs = graph.get("symbols") or {}
    for idx, files in enumerate(clusters, start=1):
        syms: set[str] = set()
        for f in files:
            for s in (files_map.get(f) or {}).get("symbols") or []:
                syms.add(s)
        workstreams.append(
            {
                "id": f"ws-{idx}",
                "name": f"ws-{idx}",
                "files": files,
                "symbols": sorted(syms),
                "size": len(files),
            }
        )
    # Internal coupling edges only.
    internal = [e for e in coupling_edges if e["a"] in considered and e["b"] in considered]
    file_to_ws = {f: ws["id"] for ws in workstreams for f in ws["files"]}
    return {
        "workstreams": workstreams,
        "count": len(workstreams),
        "files": sorted(considered),
        "file_to_workstream": file_to_ws,
        "edges": sorted(internal, key=lambda e: (e["a"], e["b"], e["kind"])),
        "symbols": {k: v for k, v in symbol_defs.items() if any(f in considered for f in v)},
        "graph_counts": graph.get("counts", {}),
    }


def partition_paths(root: str | os.PathLike[str], paths: Iterable[str], **kwargs: Any) -> dict[str, Any]:
    """Convenience wrapper for partitioning a known set of changed paths."""
    kwargs.pop("paths", None)
    return partition_workstreams(root, paths=paths, **kwargs)
