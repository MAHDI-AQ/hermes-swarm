"""Wave 29.3 — fast (<20 ms), zero-LLM Workspace Fact Snapshot.

``Primary`` is the reasoning seat that chooses topology, ``needs_coordinator`` and
``pin_sources``. This module only supplies *facts*: bounded file/dir counts, top-level
subpackages, git branch/dirty state, detected spec/schema/doc candidates with byte sizes,
and any user-pinned preferences declared in ``.swarm/project.yaml`` or CLI flags. It never
calls a model, never spawns agents and never runs ``git`` (a subprocess fork alone would
blow the 20 ms budget on Windows); git state is read straight from ``.git`` metadata.
"""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

PROBE_BUDGET_MS = 20.0
PROBE_SCHEMA_VERSION = 1
_MAX_CANDIDATES = 32

_IGNORED_DIRS = frozenset(
    {
        ".git", ".hg", ".svn", "node_modules", "vendor", ".venv", "venv", "env",
        "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "dist", "build",
        "target", ".next", ".tox", "coverage", "site-packages",
    }
)
_DOC_EXTS = frozenset({".md", ".mdx", ".rst", ".txt"})
_SCHEMA_EXTS = frozenset({".sql", ".proto", ".graphql", ".gql"})
_DATA_EXTS = frozenset({".json", ".yaml", ".yml"})

_SPEC_RE = re.compile(r"(?:^|[-_.])(spec|specification|prd|rfc|requirements|contract)(?:[-_.]|$)", re.I)
_SCHEMA_NAME_RE = re.compile(r"(?:^|[-_.])(schema|openapi|swagger|contract|migration|ddl)(?:[-_.]|$)", re.I)
_DOC_NAME_RE = re.compile(r"^(readme|architecture|design|overview|guide|docs?)(?:[-_.].*)?$", re.I)

#: Files explicitly named in a goal (``SPEC.md``, ``docs/schema.sql`` …).
_FILE_TOKEN_RE = re.compile(r"`([^`\n]{1,200})`|([\w./\\-]+\.(?:md|mdx|rst|txt|json|ya?ml|sql|proto|graphql))", re.I)


def _resolve_mod(dotted: str) -> Any:
    """Import a plugin sibling in package or bare load mode (never raises)."""
    root = (__package__ or "").rpartition(".")[0]
    candidates = [f"{root}.{dotted}"] if root else []
    candidates.append(dotted)
    for name in candidates:
        with contextlib.suppress(Exception):
            return __import__(name, fromlist=["*"])
    return None


def _yaml_load(text: str) -> Any:
    """Parse the simple YAML subset used by ``.swarm/project.yaml`` without heavy imports."""
    with contextlib.suppress(Exception):
        return json.loads(text)
    out: dict[str, Any] = {}
    current_list = ""
    for raw in str(text or "").splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if line[:1] in (" ", "\t") and stripped.startswith("-") and current_list:
            out.setdefault(current_list, [])
            if isinstance(out[current_list], list):
                out[current_list].append(stripped[1:].strip().strip("'\""))
            continue
        if ":" not in stripped:
            continue
        key, _, val = stripped.partition(":")
        key = key.strip()
        val = val.strip()
        if not val:
            out[key] = []
            current_list = key
            continue
        current_list = ""
        if val in ("true", "True", "TRUE"):
            out[key] = True
        elif val in ("false", "False", "FALSE"):
            out[key] = False
        elif val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            out[key] = [x.strip().strip("'\"") for x in inner.split(",") if x.strip()] if inner else []
        else:
            out[key] = val.strip("'\"")
    return out


def _safe_rel(root: str, value: Any) -> str:
    raw = str(value or "").strip().replace("\\", "/")
    if not raw:
        return ""
    raw = raw.lstrip("./")
    if os.path.isabs(raw):
        try:
            rel = os.path.relpath(raw, root).replace("\\", "/")
            if not rel.startswith(".."):
                raw = rel
        except Exception:
            return ""
    if raw.startswith(".."):
        return ""
    return raw


def read_project_prefs(project_root: str) -> dict[str, Any]:
    """Read hard pinned launch preferences from ``.swarm/project.yaml`` (then ``local.yaml``)."""
    root = str(project_root or "").strip()
    if not root:
        return {"prefs": {}, "sources": []}
    prefs: dict[str, Any] = {}
    sources: list[str] = []
    for name in ("project.yaml", "project.yml", "local.yaml", "local.yml"):
        path = os.path.join(root, ".swarm", name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                data = _yaml_load(fh.read(65536))
        except Exception:
            continue
        if not isinstance(data, Mapping):
            continue
        changed = False
        for key in (
            "needs_coordinator", "topology", "orchestration_mode", "mode", "workflow",
            "pin_sources", "pin_budget_chars", "profile", "interaction_mode",
        ):
            if key not in data or data.get(key) is None:
                continue
            val = data.get(key)
            if key == "pin_sources":
                if isinstance(val, str):
                    val = [p.strip() for p in re.split(r"[,\s]+", val) if p.strip()]
                if not isinstance(val, (list, tuple)):
                    continue
            if key == "topology" and prefs.get("orchestration_mode") and not prefs.get("topology"):
                pass
            if key == "orchestration_mode" and prefs.get("topology"):
                # An explicit topology key wins; keep orchestration_mode as metadata.
                prefs[key] = val
                changed = True
                continue
            prefs[key] = val
            changed = True
        if changed:
            sources.append(f".swarm/{name}")
    # Accept a nested launch_contract block as well.
    return {"prefs": prefs, "sources": sources}


def _candidate_kind(name: str) -> str:
    low = name.lower()
    stem, ext = os.path.splitext(low)
    if _SPEC_RE.search(stem) and (ext in _DOC_EXTS or ext in _DATA_EXTS):
        return "spec"
    if ext in _SCHEMA_EXTS or (_SCHEMA_NAME_RE.search(stem) and ext in _DATA_EXTS):
        return "schema"
    if ext in _DOC_EXTS and _DOC_NAME_RE.match(stem):
        return "doc"
    return ""


def _git_state(root: str, newest_mtime_ns: int) -> dict[str, Any]:
    """Read git presence/branch/dirty estimate from ``.git`` without spawning git."""
    git_path = os.path.join(root, ".git")
    if not os.path.exists(git_path):
        return {"present": False, "branch": "", "dirty": None, "dirty_estimate": None, "head": ""}
    git_dir = git_path
    if os.path.isfile(git_path):
        with contextlib.suppress(Exception):
            text = open(git_path, "r", encoding="utf-8", errors="replace").read(4096).strip()
            if text.lower().startswith("gitdir:"):
                cand = text.split(":", 1)[1].strip()
                git_dir = cand if os.path.isabs(cand) else os.path.join(root, cand)
    head_raw = ""
    branch = ""
    with contextlib.suppress(Exception):
        head_raw = open(os.path.join(git_dir, "HEAD"), "r", encoding="utf-8", errors="replace").read(200).strip()
    if head_raw.startswith("ref:"):
        ref = head_raw.split(":", 1)[1].strip()
        if ref.startswith("refs/heads/"):
            branch = ref[len("refs/heads/"):]
        else:
            branch = ref.rsplit("/", 1)[-1]
    else:
        branch = head_raw[:12] if head_raw else ""
    index_path = os.path.join(git_dir, "index")
    index_mtime = 0
    with contextlib.suppress(Exception):
        index_mtime = int(os.stat(index_path).st_mtime_ns)
    markers = ("MERGE_HEAD", "REBASE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD")
    in_progress = [m for m in markers if os.path.exists(os.path.join(git_dir, m))]
    dirty = bool(in_progress)
    if index_mtime and newest_mtime_ns > index_mtime + 2_000_000:  # 2 ms filesystem slack
        dirty = True
    if index_mtime == 0 and newest_mtime_ns > 0:
        dirty = None
    return {
        "present": True,
        "branch": branch,
        "dirty": dirty,
        "dirty_estimate": dirty,
        "head": head_raw[:120],
        "in_progress": in_progress,
    }


def probe_workspace(
    project_root: str,
    goal: str = "",
    *,
    cli_mode: str = "",
    cli_workflow: str = "",
    cli_prefs: Mapping[str, Any] | None = None,
    max_entries: int = 1600,
    max_depth: int = 4,
) -> dict[str, Any]:
    """Return a fast deterministic Workspace Fact Snapshot (zero model calls, no subprocess)."""
    started = time.perf_counter()
    root = str(project_root or "").strip()
    exists = bool(root and os.path.isdir(root))
    files = 0
    dirs = 0
    top_level: list[str] = []
    candidates: list[dict[str, Any]] = []
    newest_mtime_ns = 0
    truncated = False
    if exists:
        stack: list[tuple[str, str, int]] = [(root, "", 0)]
        seen_entries = 0
        while stack and not truncated:
            abs_dir, rel_dir, depth = stack.pop()
            try:
                entries = sorted(os.scandir(abs_dir), key=lambda e: e.name.lower())
            except OSError:
                continue
            child_dirs: list[tuple[str, str, int]] = []
            for entry in entries:
                seen_entries += 1
                if seen_entries > max_entries:
                    truncated = True
                    break
                name = entry.name
                rel = f"{rel_dir}/{name}" if rel_dir else name
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    if name.lower() in _IGNORED_DIRS or name.startswith("."):
                        continue
                    dirs += 1
                    if depth == 0:
                        top_level.append(name)
                    if depth < max_depth:
                        child_dirs.append((entry.path, rel, depth + 1))
                    continue
                if name.startswith(".") and name not in (".env",):
                    continue
                files += 1
                try:
                    st = entry.stat(follow_symlinks=False)
                    size = int(st.st_size)
                    mtime = int(st.st_mtime_ns)
                except OSError:
                    size, mtime = 0, 0
                if mtime > newest_mtime_ns:
                    newest_mtime_ns = mtime
                kind = _candidate_kind(name)
                if kind and len(candidates) < _MAX_CANDIDATES:
                    candidates.append({"path": rel, "kind": kind, "bytes": size})
            for item in reversed(child_dirs):
                stack.append(item)

    candidates.sort(key=lambda c: (0 if c["kind"] == "spec" else 1 if c["kind"] == "schema" else 2, c["path"].lower()))
    prefs_info = read_project_prefs(root) if exists else {"prefs": {}, "sources": []}
    prefs = dict(prefs_info.get("prefs") or {})
    sources = list(prefs_info.get("sources") or [])
    if cli_mode:
        prefs["topology"] = str(cli_mode).strip()
        sources.append("cli:--mode")
    if cli_workflow:
        prefs["workflow"] = str(cli_workflow).strip()
        sources.append("cli:--workflow")
    if isinstance(cli_prefs, Mapping):
        for key, val in cli_prefs.items():
            if val not in (None, ""):
                prefs[str(key)] = val
                sources.append(f"cli:--{str(key).lstrip('-')}")
    pin_sources: list[str] = []
    raw_pins = prefs.get("pin_sources")
    if isinstance(raw_pins, str):
        raw_pins = [p.strip() for p in re.split(r"[,\s]+", raw_pins) if p.strip()]
    if isinstance(raw_pins, (list, tuple)):
        for p in raw_pins:
            rel = _safe_rel(root, p)
            if rel and rel not in pin_sources:
                pin_sources.append(rel)

    git = _git_state(root, newest_mtime_ns) if exists else {
        "present": False, "branch": "", "dirty": None, "dirty_estimate": None, "head": "",
    }
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
    return {
        "schema_version": PROBE_SCHEMA_VERSION,
        "ok": exists,
        "project_root": root,
        "goal": str(goal or "").strip()[:400],
        "file_count": files,
        "dir_count": dirs,
        "truncated": truncated,
        "top_level_subpackages": sorted(top_level)[:48],
        "git": git,
        "candidates": candidates,
        "pinned_prefs": prefs,
        "pin_sources": pin_sources,
        "pref_sources": list(dict.fromkeys(sources)),
        "budget_ms": PROBE_BUDGET_MS,
        "elapsed_ms": elapsed_ms,
        "within_budget": elapsed_ms < PROBE_BUDGET_MS,
        "deterministic": True,
    }


_FACTS_MARKER = "<workspace_facts>"
_FACTS_END = "</workspace_facts>"


def render_workspace_facts(snapshot: Mapping[str, Any]) -> str:
    """Render the factual snapshot as a compact deterministic prompt block."""
    snap = dict(snapshot or {})
    git = snap.get("git") if isinstance(snap.get("git"), Mapping) else {}
    if not git.get("present"):
        git_txt = "none"
    else:
        dirty = git.get("dirty")
        state = "dirty" if dirty else ("clean" if dirty is False else "unknown")
        git_txt = f"branch {git.get('branch') or '(detached)'} · {state}"
    cand_lines = []
    for item in list(snap.get("candidates") or [])[:16]:
        cand_lines.append(
            f"- {item.get('kind')}: {item.get('path')} ({int(item.get('bytes') or 0)} bytes)"
        )
    lines = [
        _FACTS_MARKER,
        f"workspace: {snap.get('file_count', 0)} files · {snap.get('dir_count', 0)} dirs"
        + (" · (scan truncated)" if snap.get("truncated") else ""),
        "top-level subpackages: " + (", ".join(snap.get("top_level_subpackages") or []) or "(none)"),
        f"git: {git_txt}",
        f"spec/schema/doc candidates ({len(snap.get('candidates') or [])}):"
        + ("" if cand_lines else " none"),
        *cand_lines,
        f"pinned prefs: {json.dumps(snap.get('pinned_prefs') or {}, sort_keys=True, ensure_ascii=False)}",
        "pinned pref sources: " + (", ".join(snap.get("pref_sources") or []) or "(none)"),
        f"pin_sources: {json.dumps(snap.get('pin_sources') or [], ensure_ascii=False)}",
        f"probe_elapsed_ms: {snap.get('elapsed_ms', 0)} (budget {snap.get('budget_ms', PROBE_BUDGET_MS)} ms)",
        _FACTS_END,
    ]
    return "\n".join(lines)


def _goal_file_tokens(goal: str) -> list[str]:
    out: list[str] = []
    for m in _FILE_TOKEN_RE.finditer(str(goal or "")):
        token = (m.group(1) or m.group(2) or "").strip().strip("'\"").replace("\\", "/")
        if token and token not in out:
            out.append(token.lstrip("./"))
    return out


def auto_detect_referenced_specs(
    goal: str,
    project_root: str,
    candidates: Iterable[Mapping[str, Any]] | None = None,
    *,
    max_auto: int = 3,
) -> list[str]:
    """Return spec/schema/doc files explicitly referenced by *goal* (or named as a spec)."""
    root = str(project_root or "").strip()
    if not root:
        return []
    text = str(goal or "")
    if not text.strip():
        return []
    cand_rows = [dict(c) for c in (candidates or [])]
    by_path = {str(c.get("path") or "").replace("\\", "/").lower(): c for c in cand_rows}
    out: list[str] = []

    def _add(rel: str) -> None:
        norm = _safe_rel(root, rel)
        if norm and norm not in out and os.path.isfile(os.path.join(root, norm)):
            out.append(norm)

    for token in _goal_file_tokens(text):
        token_low = token.lower()
        if token_low in by_path:
            _add(by_path[token_low].get("path", token))
            continue
        for path_low, row in by_path.items():
            if path_low.endswith("/" + token_low) or os.path.basename(path_low) == token_low:
                _add(row.get("path", token))
                break
        else:
            _add(token)
    if out:
        return out[:max_auto]
    # No explicit filename: only auto-pin when the goal explicitly names a spec/contract.
    if re.search(r"\b(spec|specification|contract|requirements|rfc|prd)\b", text, re.I):
        spec_rows = [c for c in cand_rows if str(c.get("kind") or "") in ("spec", "schema")]
        if not spec_rows and root:
            # Candidates may not have been passed (e.g. direct shared_context call).
            snap = probe_workspace(root, text, max_entries=400)
            spec_rows = [c for c in snap.get("candidates") or [] if c.get("kind") in ("spec", "schema")]
        words = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", text)}
        def _score(row: Mapping[str, Any]) -> tuple[int, str]:
            path_low = str(row.get("path") or "").lower()
            overlap = len([w for w in words if w in path_low])
            return (-overlap, path_low)
        for row in sorted(spec_rows, key=_score)[:max_auto]:
            _add(str(row.get("path") or ""))
    return out[:max_auto]


def pinned_source_digest(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()[:16]


__all__ = [
    "PROBE_BUDGET_MS",
    "PROBE_SCHEMA_VERSION",
    "auto_detect_referenced_specs",
    "pinned_source_digest",
    "probe_workspace",
    "read_project_prefs",
    "render_workspace_facts",
]
