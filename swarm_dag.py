"""Pure-stdlib multi-wave Step DAG validation, anti-chain scope checks, and Ready Frontier selection."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from . import swarm_workspace

VALID_DAG_PATTERNS: frozenset[str] = frozenset({"custom", "pipeline", "generator_critic"})
SATISFIED_STATUSES: frozenset[str] = frozenset({"completed", "integrated"})
MAX_DIGEST_CHARS_PER_DEP = 900
MAX_DIGEST_TOTAL_CHARS = 2400


class DagError(ValueError):
    """Raised when a packet dependency graph is malformed, unknown, or cyclic."""


def _normalize_deps(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise DagError("depends_on must be a list of worker_id or packet_id strings")
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise DagError("depends_on entries must be strings")
        dep = item.strip()
        if dep and dep not in seen:
            seen.add(dep)
            out.append(dep)
    return out


def expand_pattern(
    packets: Sequence[Mapping[str, Any]],
    pattern: str = "custom",
) -> list[dict[str, Any]]:
    """Expand high-level DAG patterns ('custom', 'pipeline', 'generator_critic') into packet dicts."""
    mode = (pattern or "custom").strip().lower()
    if mode not in VALID_DAG_PATTERNS:
        raise DagError(
            f"Unsupported DAG pattern {pattern!r}; expected one of {sorted(VALID_DAG_PATTERNS)}"
        )

    copied = [dict(pkt) for pkt in packets]
    # Pre-assign deterministic unique worker_ids so pipeline/generator_critic always resolve cleanly.
    used_ids: set[str] = {
        str(pkt.get("worker_id") or "").strip()
        for pkt in copied
        if str(pkt.get("worker_id") or "").strip()
    }
    auto_idx = 1
    for pkt in copied:
        wid = str(pkt.get("worker_id") or "").strip()
        if not wid:
            while f"w{auto_idx}" in used_ids:
                auto_idx += 1
            wid = f"w{auto_idx}"
            auto_idx += 1
            pkt["worker_id"] = wid
            used_ids.add(wid)
        role_low = str(pkt.get("role") or "worker").strip().lower()
        if not pkt.get("packet_kind") and role_low in {"verifier", "critic"}:
            pkt["packet_kind"] = "verifier"
    if mode == "custom":
        for pkt in copied:
            pkt["depends_on"] = _normalize_deps(pkt.get("depends_on"))
        return copied

    if mode == "pipeline":
        prev_wid = ""
        for pkt in copied:
            deps = _normalize_deps(pkt.get("depends_on"))
            if not deps and prev_wid:
                deps = [prev_wid]
            pkt["depends_on"] = deps
            prev_wid = str(pkt.get("worker_id") or "").strip()
        return copied

    # mode == "generator_critic"
    expanded: list[dict[str, Any]] = []
    existing_ids = {
        str(pkt.get("worker_id") or "").strip()
        for pkt in copied
        if str(pkt.get("worker_id") or "").strip()
    }
    for idx, pkt in enumerate(copied, start=1):
        pkt["depends_on"] = _normalize_deps(pkt.get("depends_on"))
        expanded.append(pkt)
        kind = str(pkt.get("packet_kind") or "work").strip().lower()
        role = str(pkt.get("role") or "worker").strip().lower()
        if kind == "verifier" or role == "verifier":
            continue
        wid = str(pkt.get("worker_id") or f"w{idx}").strip()
        critic_id = f"verify-{wid}"
        suffix = 2
        while critic_id in existing_ids:
            critic_id = f"verify-{wid}-{suffix}"
            suffix += 1
        existing_ids.add(critic_id)
        expanded.append(
            {
                "worker_id": critic_id,
                "role": "verifier",
                "packet_kind": "verifier",
                "goal": f"Verify changes and acceptance criteria produced by {wid}: {pkt.get('goal') or ''}".strip(),
                "owned_paths": [],
                "read_only_paths": list(pkt.get("owned_paths") or []),
                "depends_on": [wid],
            }
        )
    return expanded


def validate_and_compute_waves(
    packets: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, int], dict[str, set[str]]]:
    """Validate DAG references and acyclicity via Kahn's algorithm.

    Returns ``(waves_by_worker_id, ancestors_by_worker_id)`` where ``wave[w]`` is the
    topological depth (0 for roots, 1 + max(dep wave) for dependents) and ``ancestors[w]``
    is the transitive closure of upstream ``worker_id`` dependencies.
    """
    ordered_wids: list[str] = []
    alias_to_wid: dict[str, str] = {}
    for idx, pkt in enumerate(packets, start=1):
        wid = str(pkt.get("worker_id") or f"w{idx}").strip()
        if not wid:
            raise DagError(f"Packet #{idx} is missing a non-empty worker_id")
        if wid in alias_to_wid and alias_to_wid[wid] == wid:
            raise DagError(f"Duplicate worker_id '{wid}' in swarm plan")
        ordered_wids.append(wid)
        alias_to_wid[wid] = wid
        pid = str(pkt.get("packet_id") or "").strip()
        if pid:
            alias_to_wid[pid] = wid

    deps_by_wid: dict[str, list[str]] = {}
    indegree: dict[str, int] = {wid: 0 for wid in ordered_wids}
    children: dict[str, list[str]] = {wid: [] for wid in ordered_wids}

    for wid, pkt in zip(ordered_wids, packets):
        raw_deps = _normalize_deps(pkt.get("depends_on"))
        resolved: list[str] = []
        seen_resolved: set[str] = set()
        for dep in raw_deps:
            target_wid = alias_to_wid.get(dep)
            if target_wid is None:
                raise DagError(
                    f"Packet '{wid}' depends on unknown packet/worker '{dep}'"
                )
            if target_wid == wid:
                raise DagError(f"Packet '{wid}' cannot depend on itself")
            if target_wid not in seen_resolved:
                seen_resolved.add(target_wid)
                resolved.append(target_wid)
                children[target_wid].append(wid)
                indegree[wid] += 1
        deps_by_wid[wid] = resolved

    queue: deque[str] = deque(wid for wid in ordered_wids if indegree[wid] == 0)
    topo_order: list[str] = []
    while queue:
        current = queue.popleft()
        topo_order.append(current)
        for nxt in children[current]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)

    if len(topo_order) != len(ordered_wids):
        cyclic = [wid for wid in ordered_wids if indegree[wid] > 0]
        raise DagError(
            f"Dependency cycle detected among packets: {', '.join(cyclic)}"
        )

    waves: dict[str, int] = {}
    ancestors: dict[str, set[str]] = {}
    for wid in topo_order:
        upstream = deps_by_wid[wid]
        if not upstream:
            waves[wid] = 0
            ancestors[wid] = set()
        else:
            waves[wid] = 1 + max(waves[dep] for dep in upstream)
            merged: set[str] = set()
            for dep in upstream:
                merged.add(dep)
                merged.update(ancestors[dep])
            ancestors[wid] = merged

    return waves, ancestors


def detect_concurrent_scope_conflicts(
    packets: Sequence[Mapping[str, Any]],
    ancestors: Mapping[str, set[str]],
    *,
    project_root: Path,
) -> list[swarm_workspace.ScopeConflict]:
    """Detect owned_paths overlaps ONLY between concurrently reachable packet pairs.

    Sequential packets where one transitively depends on the other are legally allowed
    to touch the same files in distinct waves.
    """
    all_assignments = {
        str(pkt.get("worker_id") or ""): list(pkt.get("owned_paths") or ())
        for pkt in packets
        if pkt.get("worker_id") and pkt.get("owned_paths")
    }
    if len(all_assignments) <= 1:
        # Still validate path safety via detect_scope_conflicts.
        return swarm_workspace.detect_scope_conflicts(all_assignments, project_root=project_root)

    raw_conflicts = swarm_workspace.detect_scope_conflicts(
        all_assignments, project_root=project_root
    )
    concurrent: list[swarm_workspace.ScopeConflict] = []
    for conflict in raw_conflicts:
        wa = conflict.worker_a
        wb = conflict.worker_b
        if wa in ancestors.get(wb, set()) or wb in ancestors.get(wa, set()):
            continue
        concurrent.append(conflict)
    return concurrent


def select_ready_frontier(
    all_packets: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Partition queued packets into ``(ready, blocked_dag)`` based on satisfied dependencies.

    For non-verifier downstream packets, upstream dependencies must also NOT have a failed
    ``verify_verdict`` (``ok is False``). Verifier packets remain allowed to inspect
    ``completed`` builders even when the builder's automated gate flagged issues.
    """
    by_key: dict[str, Mapping[str, Any]] = {}
    for pkt in all_packets:
        pid = str(pkt.get("packet_id") or "").strip()
        wid = str(pkt.get("worker_id") or "").strip()
        if pid:
            by_key[pid] = pkt
        if wid:
            by_key[wid] = pkt

    ready: list[dict[str, Any]] = []
    blocked_dag: list[dict[str, Any]] = []
    for pkt in all_packets:
        if str(pkt.get("status") or "") != "queued":
            continue
        deps = pkt.get("depends_on") or ()
        is_verifier = str(pkt.get("packet_kind") or "work").strip().lower() == "verifier"
        all_ok = True
        for dep in deps:
            upstream = by_key.get(str(dep))
            if upstream is None or str(upstream.get("status") or "") not in SATISFIED_STATUSES:
                all_ok = False
                break
            if not is_verifier:
                verdict = upstream.get("verify_verdict")
                if isinstance(verdict, Mapping) and verdict.get("ok") is False:
                    all_ok = False
                    break
        if all_ok:
            ready.append(dict(pkt))
        else:
            blocked_dag.append(dict(pkt))

    ready.sort(
        key=lambda p: (
            int(p.get("wave") or 0),
            float(p.get("created_at") or 0.0),
            str(p.get("packet_id") or ""),
        )
    )
    return ready, blocked_dag


def _clamp(text: str, max_chars: int) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= max_chars:
        return clean
    if max_chars <= 3:
        return clean[:max_chars]
    return clean[: max_chars - 3].rstrip() + "..."


def build_upstream_digests(
    pkt: Mapping[str, Any],
    all_packets: Sequence[Mapping[str, Any]],
    *,
    max_chars_per_dep: int = MAX_DIGEST_CHARS_PER_DEP,
    max_total_chars: int = MAX_DIGEST_TOTAL_CHARS,
) -> str:
    """Format compact, bounded digests of satisfied upstream dependencies for a child task."""
    deps = list(pkt.get("depends_on") or ())
    if not deps:
        return ""
    by_key: dict[str, Mapping[str, Any]] = {}
    for item in all_packets:
        pid = str(item.get("packet_id") or "").strip()
        wid = str(item.get("worker_id") or "").strip()
        if pid:
            by_key[pid] = item
        if wid:
            by_key[wid] = item

    blocks: list[str] = []
    used = 0
    for dep in deps:
        upstream = by_key.get(str(dep))
        if upstream is None:
            continue
        result = upstream.get("result") if isinstance(upstream.get("result"), Mapping) else {}
        wid = str(upstream.get("worker_id") or dep)
        status = str(upstream.get("status") or "")
        summary = _clamp(str(result.get("summary") or upstream.get("goal") or ""), 280)
        changed = list(result.get("changed_files") or ())
        artifacts = list(result.get("produced_artifacts") or ())
        report = str(result.get("artifact_report_path") or "").strip()

        parts = [f"- {wid} [{status}]: {summary}"]
        if changed:
            parts.append(f"  changed: {', '.join(str(x) for x in changed[:8])}")
        if artifacts:
            parts.append(f"  artifacts: {', '.join(str(x) for x in artifacts[:6])}")
        if report:
            parts.append(f"  report: {report}")
        block = _clamp("\n".join(parts), max_chars_per_dep) if len("\n".join(parts)) > max_chars_per_dep else "\n".join(parts)
        if used + len(block) > max_total_chars and blocks:
            blocks.append(f"- ... ({len(deps) - len(blocks)} more upstream dependencies omitted)")
            break
        blocks.append(block)
        used += len(block) + 1

    if not blocks:
        return ""
    return "Upstream Dependencies:\n" + "\n".join(blocks)
