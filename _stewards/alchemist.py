"""Wave 28.16 — ``@alchemist``: workflow & tool-wise candidate staging.

Every 5 closed runs (or on an explicit idle sweep) ``@alchemist`` scans the
recorded tool-call sequences for repeated n-grams. A pattern repeated across
runs becomes a staged, one-click workflow candidate
(``.swarm/staging/alchemist/workflows/<name>.yaml``); a single tool repeated
across runs becomes a staged tool candidate
(``.swarm/staging/alchemist/tools/<name>.py``). Candidates carry a
``promote_to`` target (``.swarm/workflows/*.yaml`` or ``.swarm/tools/*.py``)
and are **never auto-activated or executed** — ``@warden`` gates every write
and ``.swarm/tools/**`` remains ASI04-quarantined until a person promotes it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

try:
    from . import canary_ledger
except ImportError:  # pragma: no cover - flat fallback
    import canary_ledger  # type: ignore

SWEEP_INTERVAL = 5
DEFAULT_MIN_OCCURRENCES = 2
DEFAULT_MIN_RUNS = 2
MIN_PATTERN_LEN = 2
MAX_PATTERN_LEN = 4

_NameRE = re.compile(r"[^a-z0-9]+")


def _slug(text: Any, default: str = "candidate", limit: int = 48) -> str:
    raw = _NameRE.sub("-", str(text or "").lower()).strip("-")
    if not raw:
        return default
    return raw[:limit].strip("-") or default


def _hash6(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()[:6]


def should_sweep(closed_runs: Any, *, idle_sweep: bool = False, interval: int = SWEEP_INTERVAL) -> bool:
    """True every *interval* closed runs (default 5) or on an explicit idle sweep."""
    if idle_sweep:
        return True
    try:
        count = int(closed_runs or 0)
        step = max(1, int(interval or SWEEP_INTERVAL))
    except (TypeError, ValueError):
        return False
    return count > 0 and count % step == 0


def _call_name(item: Any) -> str:
    if isinstance(item, Mapping):
        for key in ("name", "tool", "tool_name", "call"):
            if item.get(key):
                return str(item[key]).strip().lower()
        return ""
    return str(item or "").strip().lower()


def normalize_run_calls(run: Any) -> list[str]:
    """Extract the ordered tool-name sequence from one closed run."""
    if isinstance(run, Mapping):
        raw = None
        for key in ("tool_calls", "tools", "calls", "sequence", "tool_sequence"):
            if key in run and run[key] is not None:
                raw = run[key]
                break
        if raw is None:
            return []
    elif isinstance(run, (list, tuple)):
        raw = list(run)
    elif isinstance(run, str):
        raw = [part.strip() for part in re.split(r"[,\s>→]+", run) if part.strip()]
    else:
        return []
    if not isinstance(raw, (list, tuple)):
        return []
    names = [_call_name(item) for item in raw]
    return [n for n in names if n]


def _as_runs(source: Any) -> list[list[str]]:
    if isinstance(source, Mapping):
        for key in ("closed_runs", "runs", "tool_runs", "history"):
            if key in source:
                return _as_runs(source[key])
        if "tool_calls" in source:
            calls = normalize_run_calls(source)
            return [calls] if calls else []
        return []
    if isinstance(source, str):
        try:
            parsed = json.loads(source)
            return _as_runs(parsed)
        except (TypeError, ValueError):
            return []
    if isinstance(source, (list, tuple)):
        out: list[list[str]] = []
        for item in source:
            calls = normalize_run_calls(item)
            if calls:
                out.append(calls)
        return out
    return []


def detect_tool_patterns(
    runs: Any,
    *,
    min_occurrences: int = DEFAULT_MIN_OCCURRENCES,
    min_runs: int = DEFAULT_MIN_RUNS,
    min_len: int = MIN_PATTERN_LEN,
    max_len: int = MAX_PATTERN_LEN,
) -> list[dict[str, Any]]:
    """Return repeated contiguous tool n-grams ordered deterministically."""
    call_runs = _as_runs(runs)
    counts: dict[tuple[str, ...], dict[str, Any]] = {}
    for run_idx, calls in enumerate(call_runs):
        n = len(calls)
        for size in range(max(2, int(min_len)), min(int(max_len), n) + 1):
            for start in range(0, n - size + 1):
                gram = tuple(calls[start : start + size])
                if len(set(gram)) == 1 and size > 1:
                    # Collapse runs of the same repeated single tool; keep the unigram signal.
                    continue
                entry = counts.setdefault(gram, {"pattern": list(gram), "occurrences": 0, "runs": set()})
                entry["occurrences"] += 1
                entry["runs"].add(run_idx)
    patterns: list[dict[str, Any]] = []
    for entry in counts.values():
        if entry["occurrences"] >= min_occurrences and len(entry["runs"]) >= min_runs:
            patterns.append(
                {
                    "pattern": list(entry["pattern"]),
                    "occurrences": int(entry["occurrences"]),
                    "runs": len(entry["runs"]),
                }
            )
    patterns.sort(key=lambda p: (-p["occurrences"], -len(p["pattern"]), p["pattern"]))
    return _maximal_patterns(patterns)


def _contains_subsequence(container: list[str], inner: list[str]) -> bool:
    if len(inner) >= len(container):
        return False
    size = len(inner)
    return any(container[i : i + size] == inner for i in range(len(container) - size + 1))


def _maximal_patterns(patterns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop shorter n-grams already covered by a longer pattern with equal coverage."""
    kept: list[dict[str, Any]] = []
    for pat in patterns:
        covered = False
        for other in patterns:
            if other is pat:
                continue
            if other["occurrences"] < pat["occurrences"] or other["runs"] < pat["runs"]:
                continue
            if _contains_subsequence(other["pattern"], pat["pattern"]):
                covered = True
                break
        if not covered:
            kept.append(pat)
    return kept


def detect_repeated_tools(runs: Any, *, min_runs: int = 3) -> list[dict[str, Any]]:
    """Single tools invoked in at least *min_runs* distinct closed runs."""
    call_runs = _as_runs(runs)
    counts: dict[str, dict[str, Any]] = {}
    for run_idx, calls in enumerate(call_runs):
        for tool in calls:
            entry = counts.setdefault(tool, {"tool": tool, "occurrences": 0, "runs": set()})
            entry["occurrences"] += 1
            entry["runs"].add(run_idx)
    out = [
        {"tool": tool, "occurrences": e["occurrences"], "runs": len(e["runs"])}
        for tool, e in counts.items()
        if len(e["runs"]) >= max(1, int(min_runs))
    ]
    out.sort(key=lambda r: (-r["runs"], -r["occurrences"], r["tool"]))
    return out


def workflow_name(pattern: list[str]) -> str:
    joined = "-".join(pattern)
    return f"{_slug(joined, 'workflow', limit=36)}-{_hash6(joined)}"


def tool_name(tool: str) -> str:
    return f"{_slug(tool, 'tool', limit=36)}-pattern-{_hash6(tool)}"


def build_workflow_yaml(pattern: list[str], *, name: str | None = None) -> str:
    """Render a staged workflow candidate YAML (not active until promoted)."""
    wf_name = name or workflow_name(pattern)
    lines = [
        "# Staged by @alchemist — 1-click candidate. Requires @warden approval before promotion.",
        f"name: {wf_name}",
        "requires_approval: true",
        "rsi_candidate: true",
        "pattern:",
    ]
    lines.extend(f"  - {json.dumps(tool)}" for tool in pattern)
    lines.append("steps:")
    for tool in pattern:
        lines.append(f"  - tool: {json.dumps(tool)}")
        lines.append("    args: {}")
    return "\n".join(lines) + "\n"


def build_tool_candidate(pattern: list[str] | str, *, name: str | None = None) -> str:
    """Render a staged Python tool candidate stub (never executed)."""
    tools = [pattern] if isinstance(pattern, str) else list(pattern)
    cand_name = name or tool_name(tools[0] if tools else "tool")
    payload = json.dumps({"name": cand_name, "pattern": tools}, ensure_ascii=False)
    return (
        f'"""Staged tool candidate ``{cand_name}`` by @alchemist — NOT executed, NOT imported.\n\n'
        "Promote via /swarm evolution after @warden review; .swarm/tools/** is ASI04-quarantined.\n\"\"\"\n"
        "from __future__ import annotations\n\n"
        f"CANDIDATE = {payload}\n\n\n"
        "def run(**kwargs):\n"
        '    """Placeholder: implement and verify before promotion."""\n'
        '    raise NotImplementedError("staged @alchemist candidate; review before promotion")\n'
    )


def propose(event: Mapping[str, Any] | None, project_root: Any = None) -> list[dict[str, Any]]:
    """Build staged candidate proposals when the sweep trigger fires."""
    ev = event if isinstance(event, Mapping) else {}
    closed_runs_value = ev.get("closed_runs")
    idle_sweep = bool(ev.get("idle_sweep"))
    if not should_sweep(closed_runs_value, idle_sweep=idle_sweep):
        return []
    runs_source: Any = ev.get("closed_run_history") or ev.get("runs") or ev.get("tool_runs") or ev.get("history")
    if runs_source is None and isinstance(closed_runs_value, (list, tuple)):
        runs_source = closed_runs_value
    if runs_source is None and ev.get("tool_calls"):
        runs_source = [{"tool_calls": ev.get("tool_calls")}]
    patterns = detect_tool_patterns(runs_source or [])
    repeated_tools = detect_repeated_tools(runs_source or [], min_runs=int(ev.get("tool_min_runs") or 3))
    proposals: list[dict[str, Any]] = []
    for pat in patterns[: int(ev.get("max_candidates") or 5)]:
        wf_name = workflow_name(pat["pattern"])
        target = f".swarm/staging/alchemist/workflows/{wf_name}.yaml"
        content = build_workflow_yaml(pat["pattern"], name=wf_name)
        proposals.append(
            {
                "steward": "alchemist",
                "kind": "stage",
                "target_path": target,
                "content": content,
                "summary": f"stage workflow candidate from repeated pattern {' -> '.join(pat['pattern'])}",
                "trust_tier": "workspace",
                "source": "steward:alchemist",
                "tainted": False,
                "metadata": {
                    "candidate_type": "workflow",
                    "candidate_name": wf_name,
                    "pattern": pat["pattern"],
                    "occurrences": pat["occurrences"],
                    "runs": pat["runs"],
                    "promote_to": f".swarm/workflows/{wf_name}.yaml",
                    "one_click": "promote_candidate",
                    "requires_warden": True,
                    "scope_id": str(ev.get("scope_id") or ""),
                },
                "baseline_metrics": dict(ev.get("baseline_metrics") or {}),
            }
        )
    already = {tuple(p["metadata"]["pattern"]) for p in proposals}
    for tool in repeated_tools[: int(ev.get("max_tool_candidates") or 3)]:
        # Skip a single tool already fully represented by a staged workflow pattern.
        if any(tuple(pat) == (tool["tool"],) for pat in already):
            continue
        base = tool_name(tool["tool"])
        target = f".swarm/staging/alchemist/tools/{base}.py"
        content = build_tool_candidate([tool["tool"]], name=base)
        proposals.append(
            {
                "steward": "alchemist",
                "kind": "stage",
                "target_path": target,
                "content": content,
                "summary": f"stage tool candidate for repeated tool {tool['tool']}",
                "trust_tier": "workspace",
                "source": "steward:alchemist",
                "tainted": False,
                "metadata": {
                    "candidate_type": "tool",
                    "candidate_name": base,
                    "pattern": [tool["tool"]],
                    "occurrences": tool["occurrences"],
                    "runs": tool["runs"],
                    "promote_to": f".swarm/tools/{base}.py",
                    "one_click": "promote_candidate",
                    "quarantined": True,
                    "requires_warden": True,
                    "scope_id": str(ev.get("scope_id") or ""),
                },
                "baseline_metrics": dict(ev.get("baseline_metrics") or {}),
            }
        )
    return proposals


def run(event: Mapping[str, Any] | None = None, project_root: Any = None, *, ctx: Any = None, config: Mapping[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
    """Steward handler: every 5 closed runs (or idle sweep), stage candidates."""
    ev = event if isinstance(event, Mapping) else {}
    try:
        proposals = propose(ev, project_root)
        return {
            "ok": True,
            "steward": "alchemist",
            "swept": should_sweep(ev.get("closed_runs"), idle_sweep=bool(ev.get("idle_sweep"))),
            "proposal": proposals[0] if proposals else None,
            "proposals": proposals,
            "candidate_count": len(proposals),
        }
    except Exception as exc:  # pragma: no cover - fail-safe
        return {"ok": False, "steward": "alchemist", "proposal": None, "proposals": [], "error": str(exc)}


def list_staged_candidates(project_root: Any) -> list[dict[str, str]]:
    """List staged ``@alchemist`` candidates via the unified Steward path resolver."""
    if not project_root:
        return []
    out: list[dict[str, str]] = []
    for kind, rel_dir in (("workflow", ".swarm/staging/alchemist/workflows"), ("tool", ".swarm/staging/alchemist/tools")):
        directory = canary_ledger.resolve_steward_path(project_root, rel_dir)
        if directory is None or not directory.is_dir():
            continue
        try:
            for entry in sorted(directory.iterdir()):
                if entry.is_file():
                    out.append({"kind": kind, "name": entry.name, "target_path": f"{rel_dir}/{entry.name}", "path": str(entry)})
        except OSError:
            continue
    return out


stage_candidates = propose
