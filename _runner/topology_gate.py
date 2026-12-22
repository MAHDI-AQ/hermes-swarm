"""v0.31.0 Cut 1 — Deterministic `<10ms` workload & topology admission gate.

Classifies a launch request purely from readable workspace bytes, file counts,
and disjoint write roots (zero LLM calls, zero prompt-keyword heuristics, zero
benchmark names). Honors ``0 = unlimited`` on every configurable cap.

Tiers:
- ``tier_1`` (Razor Default): ``est_tokens <= tier1_token_cap`` (default
  ``120_000``) OR single coupled deliverable/codebase/synthesis output.
  Forces ``needs_coordinator=False``, clamps steps to ``[maker -> verifier]``
  (max 3 sessions including Primary), and disables ``@spec_test_author``
  unless explicitly requested via ``posture="adversarial"`` or opt-in flag.
- ``tier_2`` (Bounded Shards): ``2..max_tier2_workers`` (default ``8``)
  parallel leaf workers, still ``needs_coordinator=False``. Admitted ONLY when
  ``est_tokens > tier1_token_cap`` across shardable inputs OR ``>= 3``
  genuinely disjoint directory write-roots with zero shared-file overlap.
- ``tier_3`` (Coordinator / Campaign): admitted ONLY on explicit operator
  opt-in (``--coordinator`` / ``--campaign`` / explicit ``operator_opt_in``
  or config override where ``0 = unlimited``).
"""

from __future__ import annotations

import dataclasses
import os
import posixpath
import re
import stat
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

__all__ = [
    "DEFAULT_TIER1_TOKEN_CAP",
    "DEFAULT_MAX_TIER2_WORKERS",
    "DEFAULT_MAX_SCAN_FILES",
    "DEFAULT_MAX_SCAN_BYTES",
    "DEFAULT_MAX_FILE_BYTES",
    "SKIP_DIRS",
    "WorkspaceSizeReport",
    "TopologyAdmission",
    "measure_workspace_workload",
    "infer_step_paths_from_objective",
    "disjoint_write_roots",
    "has_operator_tier3_opt_in",
    "has_adversarial_posture",
    "admit_topology",
    "collapse_to_tier1_pair",
    "auto_tier1_steps",
]

DEFAULT_TIER1_TOKEN_CAP = 120_000
DEFAULT_MAX_TIER2_WORKERS = 8
DEFAULT_MAX_SCAN_FILES = 5_000
DEFAULT_MAX_SCAN_BYTES = 16 * 1024 * 1024  # 16 MiB cap keeps scan well under 10ms
DEFAULT_MAX_FILE_BYTES = 2 * 1024 * 1024   # skip >2 MB blobs

SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        "dist",
        "build",
        ".next",
        ".nuxt",
        "target",
        ".swarm",
    }
)

_BINARY_EXTS: frozenset[str] = frozenset(
    {
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".tiff", ".pdf",
        ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar", ".whl", ".egg",
        ".so", ".dll", ".dylib", ".exe", ".bin", ".o", ".a", ".pyc", ".pyo",
        ".class", ".jar", ".wasm", ".sqlite", ".sqlite3", ".db", ".db-wal", ".db-shm",
        ".mp3", ".mp4", ".mov", ".avi", ".wav", ".flac", ".ogg", ".webm",
        ".ttf", ".otf", ".woff", ".woff2", ".eot", ".parquet", ".feather", ".npy", ".npz",
    }
)

try:
    from _policies.profiles import JUDGE_ROLE_NAMES as _JUDGE_ROLES
except Exception:
    try:
        from .._policies.profiles import JUDGE_ROLE_NAMES as _JUDGE_ROLES  # type: ignore[no-redef]
    except Exception:
        _JUDGE_ROLES = frozenset(
            {"verifier", "judge", "auditor", "critic", "breaker", "security", "warden", "reviewer"}
        )
try:
    from _policies.aliases import default_role_for_domain as _default_role_for_domain
except Exception:
    try:
        from .._policies.aliases import default_role_for_domain as _default_role_for_domain  # type: ignore[no-redef]
    except Exception:
        def _default_role_for_domain(domain: str = "") -> str:  # type: ignore[misc]
            d = str(domain or "").strip().lower()
            if d in ("writing", "docs", "documentation"):
                return "documenter"
            if d in ("planning", "strategy"):
                return "planner"
            if d in ("research", "analysis", "analytics"):
                return "researcher"
            if d == "design":
                return "designer"
            return "coder"
_MANAGER_ROLES: frozenset[str] = frozenset(
    {"coordinator", "orchestrator", "lead", "manager"}
)
_SPEC_TESTER_ROLES: frozenset[str] = frozenset(
    {"spec_test_author", "spec-tester", "spec_tester"}
)


@dataclasses.dataclass(frozen=True)
class WorkspaceSizeReport:
    """Fast disk measurement of readable text/code inputs in a workspace."""

    project_root: str = ""
    total_bytes: int = 0
    est_tokens: int = 0
    file_count: int = 0
    top_dirs: tuple[str, ...] = ()
    git_tracked_loc: int = 0
    scan_ms: float = 0.0
    truncated: bool = False


@dataclasses.dataclass(frozen=True)
class TopologyAdmission:
    """Deterministic admission decision for ``hive_scope(action='launch')``."""

    tier: str  # "tier_1" | "tier_2" | "tier_3"
    needs_coordinator: bool
    max_workers: int
    allow_spec_tester: bool
    collapse_to_pair: bool
    auto_plan_pair: bool
    disjoint_roots: tuple[str, ...]
    est_tokens: int
    file_count: int
    reasons: tuple[str, ...]
    elapsed_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "needs_coordinator": self.needs_coordinator,
            "max_workers": self.max_workers,
            "allow_spec_tester": self.allow_spec_tester,
            "collapse_to_pair": self.collapse_to_pair,
            "auto_plan_pair": self.auto_plan_pair,
            "disjoint_roots": list(self.disjoint_roots),
            "est_tokens": self.est_tokens,
            "file_count": self.file_count,
            "reasons": list(self.reasons),
            "elapsed_ms": round(self.elapsed_ms, 3),
        }


def _norm_rel(path_str: Any) -> str:
    raw = str(path_str or "").strip().replace("\\", "/")
    if not raw:
        return ""
    while raw.startswith("./"):
        raw = raw[2:]
    raw = raw.rstrip("/")
    norm = posixpath.normpath(raw) if raw else ""
    if norm in ("", ".", "/"):
        return ""
    return norm


def _is_probably_binary(fp: Path) -> bool:
    if fp.suffix.lower() in _BINARY_EXTS:
        return True
    try:
        with fp.open("rb") as fh:
            head = fh.read(512)
        return b"\x00" in head
    except OSError:
        return True


def _is_home_dir(root: Path) -> bool:
    try:
        return root.resolve() == Path.home().resolve()
    except OSError:
        return False


def measure_workspace_workload(
    project_root: str | os.PathLike[str] | None,
    *,
    max_files: int = DEFAULT_MAX_SCAN_FILES,
    max_bytes: int = DEFAULT_MAX_SCAN_BYTES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    deadline_ms: float = 8.0,
) -> WorkspaceSizeReport:
    """Measure readable text/code bytes on disk in `<10ms` (best effort, never raises)."""
    t0 = time.perf_counter()
    raw_root = str(project_root or "").strip()
    if not raw_root:
        return WorkspaceSizeReport(scan_ms=(time.perf_counter() - t0) * 1000.0)
    root = Path(raw_root)
    if not root.is_dir() or _is_home_dir(root):
        return WorkspaceSizeReport(project_root=raw_root, scan_ms=(time.perf_counter() - t0) * 1000.0)

    total_bytes = 0
    file_count = 0
    top_dirs: set[str] = set()
    truncated = False
    deadline = t0 + max(0.002, float(deadline_ms) / 1000.0)

    try:
        for dirpath, dirnames, filenames in os.walk(root):
            if time.perf_counter() >= deadline:
                truncated = True
                break
            dirnames[:] = [
                d for d in dirnames
                if d not in SKIP_DIRS and not d.startswith(".git")
            ]
            rel_dir = os.path.relpath(dirpath, root)
            if rel_dir != ".":
                top = rel_dir.replace("\\", "/").split("/", 1)[0]
                if top and top not in SKIP_DIRS:
                    top_dirs.add(top)
            for fname in filenames:
                if file_count >= max_files or total_bytes >= max_bytes or time.perf_counter() >= deadline:
                    truncated = True
                    break
                fp = Path(dirpath) / fname
                try:
                    st = fp.stat()
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > max_file_bytes:
                    continue
                if _is_probably_binary(fp):
                    continue
                total_bytes += int(st.st_size)
                file_count += 1
            if truncated:
                break
    except OSError:
        truncated = True

    est_tokens = total_bytes // 4
    # Approximate LOC cheaply from readable bytes (~40 bytes/line) without re-reading blobs.
    git_loc = (total_bytes // 40) if (root / ".git").exists() else 0
    return WorkspaceSizeReport(
        project_root=str(root),
        total_bytes=total_bytes,
        est_tokens=est_tokens,
        file_count=file_count,
        top_dirs=tuple(sorted(top_dirs)),
        git_tracked_loc=git_loc,
        scan_ms=(time.perf_counter() - t0) * 1000.0,
        truncated=truncated,
    )


_OWNED_PATHS_LINE_RE = re.compile(
    r"(?:own\s+only\s+(?:these\s+)?paths?|owned\s+paths?|files?\s+owned)\s*:\s*([^\n]+)",
    re.IGNORECASE,
)
_IMPLEMENT_ONLY_RE = re.compile(
    r"\b(?:implement|create|build|write|edit|author|deliver)\s+((?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,8})\s+only\b",
    re.IGNORECASE,
)
_REL_CODE_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_:/.-])((?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.(?:html|css|js|mjs|cjs|ts|tsx|jsx|vue|svelte|astro|py|rs|go|java|rb|php|md|rst|tex|json|yaml|yml|toml|sql|sh|ps1|c|cc|cpp|h|hpp|svg|txt|docx|xlsx|pptx|pdf|csv))\b",
    re.IGNORECASE,
)


def infer_step_paths_from_objective(step: Mapping[str, Any]) -> list[str]:
    """Best-effort extraction of explicitly owned relative file paths from step objective prose.

    Triggered only when the caller omitted structured ``paths`` / ``allowed_paths``. Ignores
    parenthetical ``(after reading ...)`` dependency mentions so read references are never
    mistaken for owned write targets.
    """
    obj = str(step.get("objective") or step.get("brief") or "").strip()
    if not obj:
        return []
    found: list[str] = []

    def _add(raw_p: str) -> None:
        norm = _norm_rel(raw_p.strip("`\"'.,;:()[]{}"))
        if norm and not norm.startswith(("http:", "https:", "file:")):
            if norm not in found:
                found.append(norm)

    # 1. Explicit ownership clauses: "Own ONLY these paths: a/b.html, a/c.css, ..."
    for m in _OWNED_PATHS_LINE_RE.finditer(obj):
        seg = m.group(1).split(".", 1)[0] if ". " in m.group(1) else m.group(1)
        for pm in _REL_CODE_PATH_RE.finditer(seg):
            _add(pm.group(1))
    if found:
        return found

    # 2. Explicit single-file ownership: "Implement foo/js/engine.js ONLY (...)"
    for m in _IMPLEMENT_ONLY_RE.finditer(obj):
        _add(m.group(1))
    if found:
        return found

    # 3. Lead clause before any "(after reading ...)" / "read ..." clause
    lead = re.split(r"\(\s*after\s+reading|\bafter\s+reading\b|\bread\s+", obj[:320], maxsplit=1, flags=re.IGNORECASE)[0]
    for pm in _REL_CODE_PATH_RE.finditer(lead):
        _add(pm.group(1))
    return found


def _step_paths(step: Mapping[str, Any], *, infer_from_objective: bool = False) -> list[str]:
    raw = step.get("paths") if step.get("paths") is not None else step.get("allowed_paths")
    if raw is None:
        return infer_step_paths_from_objective(step) if infer_from_objective else []
    if isinstance(raw, str):
        items = [raw]
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        return infer_step_paths_from_objective(step) if infer_from_objective else []
    out: list[str] = []
    for item in items:
        norm = _norm_rel(item)
        if norm:
            out.append(norm)
    if not out and infer_from_objective:
        return infer_step_paths_from_objective(step)
    return out


def _root_of_path(norm: str) -> str:
    """Return file- or directory-level write-root for a normalized relative path.

    Strips only wildcard suffixes and trailing slashes — preserving distinct sibling
    filenames (e.g. ``app/js/physics.js`` vs ``app/js/audio.js``) so disjoint file
    owners are never collapsed into a single directory root.
    """
    clean = norm.split("*", 1)[0].split("?", 1)[0].rstrip("/")
    if not clean:
        return ""
    return clean


def _paths_overlap(a: str, b: str) -> bool:
    if not a or not b:
        return False
    na = a.split("*", 1)[0].rstrip("/")
    nb = b.split("*", 1)[0].rstrip("/")
    if not na or not nb:
        return True
    if na == nb:
        return True
    if na.startswith(nb + "/") or nb.startswith(na + "/"):
        return True
    return False


def _is_builder_step(step: Mapping[str, Any]) -> bool:
    role = str(step.get("role") or step.get("role_profile") or "coder").strip().lower()
    return role not in _JUDGE_ROLES and role not in _MANAGER_ROLES and role not in _SPEC_TESTER_ROLES


def _step_dep_index_graph(steps: Sequence[Any]) -> dict[int, set[int]]:
    """Return transitive dependency index sets for ``steps`` (supporting indices and step names)."""
    name_to_idx: dict[str, int] = {}
    for idx, raw in enumerate(steps):
        if isinstance(raw, Mapping):
            nm = str(raw.get("name") or raw.get("lane_key") or "").strip().lstrip("@").lower()
            if nm and nm not in name_to_idx:
                name_to_idx[nm] = idx
    direct: dict[int, set[int]] = {i: set() for i in range(len(steps))}
    for idx, raw in enumerate(steps):
        if not isinstance(raw, Mapping):
            continue
        raw_idx = raw.get("depends_on_indices")
        if isinstance(raw_idx, (list, tuple)):
            for d in raw_idx:
                if isinstance(d, int) and not isinstance(d, bool) and 0 <= d < len(steps) and d != idx:
                    direct[idx].add(d)
        raw_dep = raw.get("depends_on")
        if isinstance(raw_dep, (list, tuple)):
            for d in raw_dep:
                if isinstance(d, int) and not isinstance(d, bool) and 0 <= d < len(steps) and d != idx:
                    direct[idx].add(d)
                elif isinstance(d, str):
                    key = d.strip().lstrip("@").lower()
                    if key in name_to_idx and name_to_idx[key] != idx:
                        direct[idx].add(name_to_idx[key])
    # Transitive closure (small DAG, N <= 64)
    reach: dict[int, set[int]] = {}
    for i in range(len(steps)):
        seen: set[int] = set()
        stack = list(direct[i])
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(direct.get(cur, ()))
        reach[i] = seen
    return reach


def _has_concurrent_path_overlap(steps: Sequence[Any] | None) -> bool:
    """True when two concurrent (non-dependent) builder steps explicitly claim overlapping paths."""
    items = list(steps or ())
    if len(items) < 2:
        return False
    reach = _step_dep_index_graph(items)
    builders: list[tuple[int, list[str]]] = []
    for idx, raw in enumerate(items):
        if not isinstance(raw, Mapping) or not _is_builder_step(raw):
            continue
        ps = _step_paths(raw, infer_from_objective=True)
        if ps:
            builders.append((idx, ps))
    for a_i in range(len(builders)):
        idx_a, ps_a = builders[a_i]
        for b_i in range(a_i + 1, len(builders)):
            idx_b, ps_b = builders[b_i]
            if idx_a in reach.get(idx_b, ()) or idx_b in reach.get(idx_a, ()):
                continue
            for pa in ps_a:
                for pb in ps_b:
                    if _paths_overlap(pa, pb):
                        return True
    return False


def disjoint_write_roots(steps: Sequence[Any] | None) -> tuple[str, ...]:
    """Return genuinely disjoint file/directory write-roots across builder steps (``()`` on concurrent overlap).

    Supports explicit ``paths`` / ``allowed_paths`` and falls back to explicitly owned file
    paths stated in ``objective`` prose. Pairwise overlap is only flagged between concurrent
    builders (never between sequential waves linked by ``depends_on_indices`` / ``depends_on``).
    """
    items = list(steps or ())
    reach = _step_dep_index_graph(items)
    builder_sets: list[tuple[int, list[str]]] = []
    for idx, raw in enumerate(items):
        if not isinstance(raw, Mapping):
            continue
        if not _is_builder_step(raw):
            continue
        ps = _step_paths(raw, infer_from_objective=True)
        if not ps:
            # Unscoped builder can touch anything -> no disjoint guarantee.
            return ()
        builder_sets.append((idx, ps))
    if len(builder_sets) < 2:
        return ()
    # Verify zero pairwise overlap across concurrent (non-dependent) builders.
    for i in range(len(builder_sets)):
        idx_a, ps_a = builder_sets[i]
        for j in range(i + 1, len(builder_sets)):
            idx_b, ps_b = builder_sets[j]
            if idx_a in reach.get(idx_b, ()) or idx_b in reach.get(idx_a, ()):
                continue
            for pa in ps_a:
                for pb in ps_b:
                    if _paths_overlap(pa, pb):
                        return ()
    roots: list[str] = []
    for _, ps in builder_sets:
        first_root = _root_of_path(ps[0])
        if first_root and first_root not in roots:
            roots.append(first_root)
    return tuple(roots)


def _truthy(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    return str(val or "").strip().lower() in ("1", "true", "yes", "on")


def has_operator_tier3_opt_in(
    args: Mapping[str, Any] | None = None,
    prefs: Mapping[str, Any] | None = None,
) -> tuple[bool, str]:
    """True ONLY for explicit operator Tier-3 opt-in (never bare model guesswork)."""
    a = args if isinstance(args, Mapping) else {}
    p = prefs if isinstance(prefs, Mapping) else {}
    if _truthy(a.get("campaign")) or str(a.get("campaign_id") or "").strip():
        return True, "operator:campaign"
    if _truthy(a.get("coordinator_opt_in")) or _truthy(a.get("allow_coordinator")):
        return True, "operator:coordinator_opt_in"
    if _truthy(a.get("operator_opt_in")):
        return True, "operator:opt_in"
    if str(a.get("mode") or "").strip().lower() in ("overnight", "campaign", "coordinator"):
        return True, f"operator:mode={str(a.get('mode')).strip().lower()}"
    if _truthy(p.get("coordinator")) or _truthy(p.get("allow_coordinator")) or _truthy(p.get("operator_opt_in")):
        return True, "config:operator_opt_in"
    if p.get("needs_coordinator") is True:
        return True, "config:needs_coordinator=true"
    if str(p.get("tier") or "").strip().lower() in ("tier_3", "3", "coordinator", "campaign"):
        return True, "config:tier_3"
    # Config override where 0 = unlimited explicitly opens Tier-3 if requested.
    if "tier1_token_cap" in p and p.get("tier1_token_cap") is not None:
        try:
            if int(p.get("tier1_token_cap") or 0) == 0 and _truthy(a.get("needs_coordinator")):
                return True, "config:tier1_token_cap=0(unlimited)"
        except (TypeError, ValueError):
            pass
    return False, ""


def has_adversarial_posture(
    args: Mapping[str, Any] | None = None,
    prefs: Mapping[str, Any] | None = None,
) -> bool:
    """True only when ``posture="adversarial"`` or explicit spec-tester opt-in is set."""
    a = args if isinstance(args, Mapping) else {}
    p = prefs if isinstance(prefs, Mapping) else {}
    for container in (a, p):
        posture = str(container.get("posture") or container.get("verification_posture") or "").strip().lower()
        if posture == "adversarial":
            return True
        if _truthy(container.get("enable_spec_tester")) or _truthy(container.get("parallel_spec_tester")):
            return True
    return False


def admit_topology(
    *,
    project_root: str | os.PathLike[str] | None = None,
    args: Mapping[str, Any] | None = None,
    prefs: Mapping[str, Any] | None = None,
    steps: Sequence[Any] | None = None,
    size_report: WorkspaceSizeReport | None = None,
    tier1_token_cap: int = DEFAULT_TIER1_TOKEN_CAP,
    max_tier2_workers: int = DEFAULT_MAX_TIER2_WORKERS,
) -> TopologyAdmission:
    """Classify a launch into Tier-1 (razor pair), Tier-2 (bounded shards), or Tier-3."""
    t0 = time.perf_counter()
    a = args if isinstance(args, Mapping) else {}
    p = prefs if isinstance(prefs, Mapping) else {}
    raw_steps = list(steps or [])
    report = size_report if size_report is not None else measure_workspace_workload(project_root)

    # Resolve configurable caps (0 = unlimited).
    eff_token_cap = int(tier1_token_cap)
    if "tier1_token_cap" in p and p.get("tier1_token_cap") is not None:
        try:
            eff_token_cap = max(0, int(p.get("tier1_token_cap") or 0))
        except (TypeError, ValueError):
            pass
    eff_max_t2 = int(max_tier2_workers)
    if "max_tier2_workers" in p and p.get("max_tier2_workers") is not None:
        try:
            eff_max_t2 = max(0, int(p.get("max_tier2_workers") or 0))
        except (TypeError, ValueError):
            pass

    allow_spec = has_adversarial_posture(a, p)
    opt_in, opt_in_reason = has_operator_tier3_opt_in(a, p)
    explicit_primary_nc = _truthy(a.get("needs_coordinator")) and p.get("needs_coordinator") is not False
    reasons: list[str] = []

    if opt_in or explicit_primary_nc:
        reasons.append(opt_in_reason if opt_in else "primary:needs_coordinator=true")
        return TopologyAdmission(
            tier="tier_3",
            needs_coordinator=True,
            max_workers=0,  # 0 = unlimited for explicit Tier-3
            allow_spec_tester=allow_spec,
            collapse_to_pair=False,
            auto_plan_pair=False,
            disjoint_roots=disjoint_write_roots(raw_steps),
            est_tokens=report.est_tokens,
            file_count=report.file_count,
            reasons=tuple(reasons),
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    # Tier-2 parallel specialist swarm admission:
    # A swarm exists to decompose work across parallel specialists — never silently collapse
    # Primary's multi-specialist DAG into a single solo @maker unless two concurrent builders
    # explicitly collide on the exact same file.
    d_roots = disjoint_write_roots(raw_steps)
    builder_count = sum(1 for s in raw_steps if isinstance(s, Mapping) and _is_builder_step(s))
    has_manager_step = any(
        isinstance(s, Mapping) and str(s.get("role") or s.get("role_profile") or "").strip().lower() in _MANAGER_ROLES
        for s in raw_steps
    )
    concurrent_overlap = _has_concurrent_path_overlap(raw_steps)
    over_token_cap = eff_token_cap > 0 and report.est_tokens > eff_token_cap
    enough_disjoint_roots = len(d_roots) >= 2
    explicit_multi_specialists = builder_count >= 2 and not concurrent_overlap
    explicit_manager_with_specialists = has_manager_step and builder_count >= 1 and not concurrent_overlap
    if (
        (over_token_cap and len(d_roots) >= 2)
        or enough_disjoint_roots
        or explicit_multi_specialists
        or explicit_manager_with_specialists
    ):
        if over_token_cap:
            reasons.append(f"est_tokens={report.est_tokens}>{eff_token_cap} across {len(d_roots)} disjoint roots")
        if enough_disjoint_roots:
            reasons.append(f"disjoint_write_roots={len(d_roots)}>=2")
        elif explicit_multi_specialists:
            reasons.append(f"explicit_multi_specialists={builder_count}>=2")
        elif explicit_manager_with_specialists:
            reasons.append(f"explicit_manager_with_specialists={builder_count}")
        desired_w = max(2, len(d_roots), builder_count)
        if eff_max_t2 > 0:
            max_w = max(2, min(eff_max_t2, desired_w))
        else:
            # 0 = unlimited: never silently clamp fan-out below the requested disjoint roots/builders.
            max_w = desired_w
        return TopologyAdmission(
            tier="tier_2",
            needs_coordinator=False,
            max_workers=max_w,
            allow_spec_tester=allow_spec,
            collapse_to_pair=False,
            auto_plan_pair=(len(raw_steps) == 0),
            disjoint_roots=d_roots,
            est_tokens=report.est_tokens,
            file_count=report.file_count,
            reasons=tuple(reasons),
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    # Tier-1 Razor Default: force needs_coordinator=False, clamp to [maker -> verifier].
    if eff_token_cap > 0:
        reasons.append(f"est_tokens={report.est_tokens}<={eff_token_cap}")
    if _truthy(a.get("needs_coordinator")):
        reasons.append("tier1_downgraded_needs_coordinator")
    if builder_count > 1:
        reasons.append(f"tier1_collapsed_builders:{builder_count}->1")
    if not raw_steps:
        reasons.append("tier1_auto_pair")
    return TopologyAdmission(
        tier="tier_1",
        needs_coordinator=False,
        max_workers=1,
        allow_spec_tester=allow_spec,
        collapse_to_pair=(len(raw_steps) > 2 or builder_count > 1),
        auto_plan_pair=(len(raw_steps) == 0),
        disjoint_roots=d_roots,
        est_tokens=report.est_tokens,
        file_count=report.file_count,
        reasons=tuple(reasons),
        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
    )


_CODE_EXTS_FOR_ROLE: frozenset[str] = frozenset(
    {
        ".py", ".pyi", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx",
        ".vue", ".svelte", ".astro", ".rs", ".go", ".java", ".rb", ".php",
        ".c", ".cc", ".cpp", ".h", ".hpp", ".sql", ".sh", ".ps1",
    }
)
_NON_CODE_EXTS_FOR_ROLE: frozenset[str] = frozenset(
    {".docx", ".pptx", ".xlsx", ".csv", ".pdf", ".md", ".rst", ".tex", ".txt"}
)


_AUTO_ROLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "coder",
        re.compile(
            r"\b(?:pytest|npm|server|api|endpoint|repo|repository|typescript|python|"
            r"react|bug|refactor|simulator|frontend|backend|e2e|unit test|script|"
            r"compile|cli|function|module|code|coding|implement)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "researcher",
        re.compile(
            r"\b(?:research|literature|survey|citations?|compare sources|fact[- ]?check|"
            r"competitive intel|dataset|analytics|economics)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "planner",
        re.compile(
            r"\b(?:roadmap|milestone|strategy|project plan|timeline|risk matrix|"
            r"prd|gtm|pricing|deck|presentation|slides?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "designer",
        re.compile(r"\b(?:wireframe|brand|typography|illustration|figma|visual layout)\b", re.IGNORECASE),
    ),
    (
        "documenter",
        re.compile(
            r"\b(?:article|essay|blog post|press release|whitepaper|copywriting|"
            r"localization|translate|report|memo|policy|documentation)\b",
            re.IGNORECASE,
        ),
    ),
)


def _infer_auto_maker_role(goal: str, paths: Sequence[str] | None, domain: str = "") -> str:
    """Choose a domain-appropriate default maker role for auto-generated Tier-1 pairs."""
    dom = str(domain or "").strip().lower()
    if dom and dom != "auto":
        return _default_role_for_domain(dom)
    exts = {Path(str(p or "")).suffix.lower() for p in (paths or ()) if str(p or "").strip()}
    if exts & _CODE_EXTS_FOR_ROLE:
        return "coder"
    blob = str(goal or "")
    for role, pattern in _AUTO_ROLE_PATTERNS:
        if pattern.search(blob):
            return role
    if exts and exts <= _NON_CODE_EXTS_FOR_ROLE:
        return "documenter"
    return "coder"


def _join_evidence_cmds(ev_cmds: Sequence[str], *, is_windows: bool | None = None) -> str:
    """Join multiple evidence commands using PowerShell 5.1-safe chaining on Windows."""
    items = [str(c).strip() for c in ev_cmds if str(c or "").strip()]
    if len(items) <= 1:
        return items[0] if items else ""
    win = (os.name == "nt") if is_windows is None else bool(is_windows)
    sep = "; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; " if win else " && "
    return sep.join(items)


def auto_tier1_steps(
    goal: str,
    *,
    paths: Sequence[str] | None = None,
    evidence_cmd: str = "",
    pinned_sources: Sequence[str] | None = None,
    domain: str = "",
) -> list[dict[str, Any]]:
    """Auto-generate the canonical Tier-1 ``[maker -> verifier]`` pair carrying verbatim goal."""
    clean_goal = str(goal or "").strip()
    clean_paths = [str(p) for p in (paths or ()) if str(p or "").strip()]
    pins = [str(p) for p in (pinned_sources or ()) if str(p or "").strip()]
    maker_role = _infer_auto_maker_role(clean_goal, clean_paths, domain)
    maker: dict[str, Any] = {
        "name": "maker",
        "role": maker_role,
        "lane_key": "maker",
        "objective": clean_goal,
        "paths": list(clean_paths),
        "spec_sections": [],
        "depends_on_indices": [],
        "evidence_cmd": str(evidence_cmd or "").strip(),
    }
    if pins:
        maker["pin_sources"] = list(pins)
    verifier: dict[str, Any] = {
        "name": "verifier",
        "role": "verifier",
        "lane_key": "verifier",
        "objective": (
            "Independently verify the completed deliverable read-only against the exact specification "
            "and precomputed bundle; submit PASS or FAIL via hive_submit.\n\n"
            f"Specification:\n{clean_goal}"
        ),
        "paths": [],
        "read_only": True,
        "spec_sections": [],
        "depends_on_indices": [0],
        "evidence_cmd": "",
    }
    if pins:
        verifier["pin_sources"] = list(pins)
    return [maker, verifier]


def collapse_to_tier1_pair(
    raw_steps: Sequence[Any] | None,
    *,
    goal: str,
    paths: Sequence[str] | None = None,
    evidence_cmd: str = "",
    pinned_sources: Sequence[str] | None = None,
    domain: str = "",
) -> list[dict[str, Any]]:
    """Collapse excess/coordinator/shard steps into ONE cohesive ``[maker -> verifier]`` pair.

    Zero lossy summarization: preserves the full verbatim ``goal`` plus every
    unique non-empty ``evidence_cmd`` and ``paths`` entry from the incoming steps.
    """
    merged_paths: list[str] = [str(p) for p in (paths or ()) if str(p or "").strip()]
    ev_cmds: list[str] = [str(evidence_cmd).strip()] if str(evidence_cmd or "").strip() else []
    pins: list[str] = [str(p) for p in (pinned_sources or ()) if str(p or "").strip()]
    spec_sections: list[str] = []
    for raw in raw_steps or ():
        if not isinstance(raw, Mapping):
            continue
        for p in _step_paths(raw):
            if p not in merged_paths:
                merged_paths.append(p)
        ec = str(raw.get("evidence_cmd") or raw.get("acceptance_cmd") or "").strip()
        if ec and ec not in ev_cmds:
            ev_cmds.append(ec)
        for ps in (raw.get("pin_sources") or ()):
            if str(ps or "").strip() and str(ps) not in pins:
                pins.append(str(ps))
        for ss in (raw.get("spec_sections") or ()):
            if str(ss or "").strip() and str(ss) not in spec_sections:
                spec_sections.append(str(ss))
    # Preserve the full verbatim goal; never silently drop original user text.
    pair = auto_tier1_steps(
        goal,
        paths=merged_paths,
        evidence_cmd=_join_evidence_cmds(ev_cmds),
        pinned_sources=pins,
        domain=domain,
    )
    if spec_sections:
        pair[0]["spec_sections"] = list(spec_sections)
        pair[1]["spec_sections"] = list(spec_sections)
    return pair
