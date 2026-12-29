"""Byte-identical static prefix verification, user-tail context, and structured yields."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from . import swarm_resilience

TARGET_PARENT_YIELD_MAX_TOKENS = 600
_CHARS_PER_TOKEN = 4
VALID_PACKET_STATUSES: frozenset[str] = frozenset({"completed", "partial", "blocked", "failed"})
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")

# Immutable Stratum-0 system section: zero timestamps, zero run IDs, zero counters.
# Registered once via plugin.system_prompt_section() so Hermes native KV prompt caching
# remains 100% byte-identical across turns and sibling workers.
STATIC_SWARM_SYSTEM_SECTION = (
    "Hermes Swarm Protocol:\n"
    "1. Use swarm_plan to decompose multi-part work into disjoint packets with explicit owned_paths.\n"
    "2. Use swarm_dispatch to validate budgets, provision isolated workspaces, and obtain "
    "delegate_task payloads compatible with the active delegation backend.\n"
    "3. Invoke Hermes native delegate_task for parallel execution; never exceed "
    "delegation.max_concurrent_children or max_swarm_depth.\n"
    "4. Workers report concise WorkPacketResult payloads via swarm_submit (<=600 tokens in parent "
    "context; verbose logs spill to .swarm/artifacts/<run_id>/<worker_id>.md).\n"
    "5. Use swarm_integrate to run conflict checks and integrate verified changes cleanly, "
    "and swarm_control to pause, resume, or stop a run."
)


def estimate_tokens(text: str) -> int:
    """Deterministic approximate token count (4 chars/token)."""
    if not text:
        return 0
    return max(1, (len(text) + _CHARS_PER_TOKEN - 1) // _CHARS_PER_TOKEN)


@dataclass(frozen=True, slots=True)
class StaticPrefixAssembly:
    """Canonical [tools + system] prefix bytes and SHA-256 hash."""

    tools_canonical_json: str
    system_text: str
    combined_bytes: bytes
    sha256: str


def assemble_static_prefix(
    system_text: str,
    tool_schemas: Sequence[Mapping[str, Any]],
) -> StaticPrefixAssembly:
    """Build a canonical, deterministic [tools + system] byte prefix for KV-cache checks."""
    ordered_tools = sorted(
        (dict(item) for item in tool_schemas),
        key=lambda item: str(item.get("name") or item.get("function", {}).get("name") or ""),
    )
    tools_json = json.dumps(
        ordered_tools,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    normalized_system = system_text.replace("\r\n", "\n")
    combined = (tools_json + "\n\n" + normalized_system).encode("utf-8")
    digest = hashlib.sha256(combined).hexdigest()
    return StaticPrefixAssembly(
        tools_canonical_json=tools_json,
        system_text=normalized_system,
        combined_bytes=combined,
        sha256=digest,
    )


def verify_prefix_invariance(
    baseline_sha256: str,
    current: StaticPrefixAssembly,
) -> tuple[bool, str]:
    """Verify byte-level invariance between a baseline prefix SHA-256 and the current assembly."""
    if not baseline_sha256:
        return True, "baseline initialized"
    if current.sha256 == baseline_sha256:
        return True, f"prefix invariant ({current.sha256[:12]})"
    return (
        False,
        f"static prefix drift detected: expected {baseline_sha256[:12]}, got {current.sha256[:12]}",
    )


def assert_reasoning_untouched(
    before_messages: Sequence[Mapping[str, Any]],
    after_messages: Sequence[Mapping[str, Any]],
) -> bool:
    """Confirm reasoning_content and <think> tags in message history remain byte-identical."""
    if len(before_messages) > len(after_messages):
        return False
    for before, after in zip(before_messages, after_messages):
        if before.get("reasoning_content") != after.get("reasoning_content"):
            return False
        b_content = before.get("content")
        a_content = after.get("content")
        if isinstance(b_content, str) and "<think>" in b_content:
            if b_content != a_content:
                return False
    return True


def build_user_tail_context(
    *,
    run_id: str,
    status: str,
    goal: str,
    scaling_mode: str,
    active_workers: int,
    max_concurrent_children: int,
    workspace_mode: str,
    completed_packets: int,
    total_packets: int,
    max_total_packets: int,
    budget_directive: str = "",
    circuit_breaker_tripped: bool = False,
    circuit_breaker_reason: str = "",
    ready_next_wave: int = 0,
    blocked_dag: int = 0,
    dead_end_count: int = 0,
    outbox_pending_count: int = 0,
    outbox_approved_count: int = 0,
) -> str:
    """Build compact dynamic state injected ONLY at user-message tail via AddContext."""
    lines = [
        "[Swarm Runtime State]",
        f"run_id={run_id} status={status} topology={scaling_mode} "
        f"workers={active_workers}/{max_concurrent_children} workspace={workspace_mode} "
        f"packets={completed_packets}/{total_packets} (cap={max_total_packets})",
    ]
    if ready_next_wave or blocked_dag or dead_end_count:
        lines.append(
            f"dag: ready_next_wave={ready_next_wave} blocked_dag={blocked_dag} dead_ends={dead_end_count}"
        )
    if outbox_pending_count or outbox_approved_count:
        lines.append(
            f"outbox: pending={outbox_pending_count} approved={outbox_approved_count}"
        )
    clean_goal = " ".join(goal.split())[:240]
    if clean_goal:
        lines.append(f"goal={clean_goal}")
    if budget_directive:
        lines.append(budget_directive)
    if circuit_breaker_tripped:
        reason = " ".join(circuit_breaker_reason.split())[:200] or "provider circuit breaker open"
        lines.append(f"ALERT circuit_breaker=OPEN reason={reason}")
    return "\n".join(lines)


def build_child_spin_nudge(
    *,
    worker_id: str,
    owned_paths: Sequence[str],
    repeat_count: int,
    loop_kind: str = "exact_repeat",
) -> str:
    """Build a compact user-tail pivot nudge when a worker enters a loop or stagnates."""
    scope = ", ".join(str(p) for p in owned_paths) or "(project scoped)"
    labels = {
        "exact_repeat": f"Identical Failure x{repeat_count}",
        "near_repeat": f"Near-Duplicate Failure x{repeat_count}",
        "cycle": f"Cyclic Error Loop ({repeat_count}x)",
        "stagnation": f"No File Progress ({repeat_count} turns)",
    }
    header = labels.get(str(loop_kind or "exact_repeat"), f"Loop Guard ({loop_kind} x{repeat_count})")
    return (
        f"[Swarm Spin Guard — {header}]\n"
        f"worker={worker_id} triggered '{loop_kind}' without forward progress. "
        "Do NOT repeat the same strategy unchanged.\n"
        f"Owned Paths: {scope}\n"
        "Pivot approach now, or call swarm_submit(status='blocked', risks_or_blockers=[...])."
    )


def build_child_goal_recitation(
    *,
    worker_id: str,
    goal: str,
    owned_paths: Sequence[str],
    distinct_steps: int,
) -> str:
    """Build a compact user-tail goal recitation to prevent drift on long-running workers."""
    scope = ", ".join(str(p) for p in owned_paths) or "(project scoped)"
    clean_goal = " ".join(str(goal or "").split())[:220]
    return (
        f"[Swarm Goal Recitation — step {distinct_steps}]\n"
        f"worker={worker_id} owned_paths={scope}\n"
        f"goal={clean_goal}\n"
        "Stay within owned_paths and call swarm_submit when complete or blocked."
    )


def _safe_slug(raw: str, fallback: str) -> str:
    cleaned = _SAFE_ID_RE.sub("-", (raw or "").strip()).strip(".-")
    return cleaned[:64] or fallback


def _sanitize_rel_path_list(items: Any, field_name: str) -> list[str]:
    if items is None:
        return []
    if not isinstance(items, (list, tuple)):
        raise ValueError(f"{field_name} must be a list of strings")
    result: list[str] = []
    for entry in items:
        if not isinstance(entry, str):
            raise ValueError(f"{field_name} entries must be strings")
        normalized = entry.strip().replace("\\", "/")
        if normalized:
            result.append(normalized)
    return result


@dataclass(frozen=True, slots=True)
class WorkPacketResult:
    """Schema-validated structured yield returned by a swarm worker."""

    status: Literal["completed", "partial", "blocked", "failed"]
    summary: str
    changed_files: list[str] = field(default_factory=list)
    produced_artifacts: list[str] = field(default_factory=list)
    verification: dict[str, Any] = field(default_factory=dict)
    risks_or_blockers: list[str] = field(default_factory=list)
    artifact_report_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "summary": self.summary,
            "changed_files": list(self.changed_files),
            "produced_artifacts": list(self.produced_artifacts),
            "verification": dict(self.verification),
            "risks_or_blockers": list(self.risks_or_blockers),
            "artifact_report_path": self.artifact_report_path,
        }

    def serialized_tokens(self) -> int:
        return estimate_tokens(json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":")))


def validate_work_packet_result(raw: Mapping[str, Any]) -> WorkPacketResult:
    """Strictly validate a raw mapping into a WorkPacketResult."""
    if not isinstance(raw, Mapping):
        raise ValueError("WorkPacketResult payload must be a mapping")
    status = str(raw.get("status") or "").strip().lower()
    if status not in VALID_PACKET_STATUSES:
        raise ValueError(
            f"status must be one of {sorted(VALID_PACKET_STATUSES)}, got {status!r}"
        )
    summary_raw = raw.get("summary")
    if not isinstance(summary_raw, str) or not summary_raw.strip():
        raise ValueError("summary must be a non-empty string")
    changed_files = _sanitize_rel_path_list(raw.get("changed_files", []), "changed_files")
    produced_artifacts = _sanitize_rel_path_list(
        raw.get("produced_artifacts", []), "produced_artifacts"
    )
    risks_or_blockers = _sanitize_rel_path_list(
        raw.get("risks_or_blockers", []), "risks_or_blockers"
    )

    ver_raw = raw.get("verification", {})
    if ver_raw is None:
        verification: dict[str, Any] = {"passed": status == "completed", "commands": [], "notes": ""}
    elif isinstance(ver_raw, Mapping):
        commands = _sanitize_rel_path_list(ver_raw.get("commands", []), "verification.commands")
        verification = {
            "passed": bool(ver_raw.get("passed", status == "completed")),
            "commands": commands,
            "notes": str(ver_raw.get("notes") or "").strip(),
        }
    else:
        raise ValueError("verification must be a mapping")

    report_path = str(raw.get("artifact_report_path") or "").strip().replace("\\", "/")
    if report_path:
        parts = Path(report_path).parts
        if ".." in parts or report_path.startswith("/") or (len(report_path) >= 2 and report_path[1] == ":"):
            raise ValueError("artifact_report_path must be a workspace-relative path without '..'")

    return WorkPacketResult(
        status=status,  # type: ignore[arg-type]
        summary=summary_raw.strip(),
        changed_files=changed_files,
        produced_artifacts=produced_artifacts,
        verification=verification,
        risks_or_blockers=risks_or_blockers,
        artifact_report_path=report_path,
    )


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(
        f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    )
    try:
        with open(tmp_path, "w", encoding="utf-8", errors="replace", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _format_spill_markdown(
    result: WorkPacketResult,
    *,
    run_id: str,
    worker_id: str,
    detailed_report: str = "",
    services: Any = None,
) -> str:
    sections = [
        f"# Work Packet Report: {worker_id}",
        f"Run: `{run_id}`",
        f"Status: `{result.status}`",
        "",
        "## Summary",
        result.summary,
        "",
        "## Changed Files",
        *(f"- `{p}`" for p in (result.changed_files or ["(none)"])),
        "",
        "## Produced Artifacts",
        *(f"- `{p}`" for p in (result.produced_artifacts or ["(none)"])),
        "",
        "## Verification",
        f"- Passed: `{result.verification.get('passed')}`",
        *(f"- Command: `{c}`" for c in result.verification.get("commands", [])),
        f"- Notes: {result.verification.get('notes') or '(none)'}",
        "",
        "## Risks or Blockers",
        *(f"- {item}" for item in (result.risks_or_blockers or ["(none)"])),
    ]
    if detailed_report.strip():
        sections.extend(["", "## Detailed Output", detailed_report.strip()])
    return swarm_resilience.redact_secrets("\n".join(sections) + "\n", services=services)


def gc_stored_run_artifacts(
    workspace_root: Path,
    *,
    max_stored_runs: int = 25,
    keep_run_ids: Sequence[str] = (),
) -> list[str]:
    """Delete oldest .swarm/artifacts/<run_id> directories beyond max_stored_runs."""
    artifacts_root = workspace_root / ".swarm" / "artifacts"
    if not artifacts_root.is_dir():
        return []
    keep = {_safe_slug(rid, "") for rid in keep_run_ids if rid}
    cap = max(1, int(max_stored_runs))
    entries = [p for p in artifacts_root.iterdir() if p.is_dir()]
    if len(entries) <= cap:
        return []
    entries.sort(key=lambda p: p.stat().st_mtime)
    removed: list[str] = []
    remaining = len(entries)
    for directory in entries:
        if remaining <= cap:
            break
        if directory.name in keep:
            continue
        if swarm_resilience.safe_remove_tree(directory, boundary=artifacts_root):
            removed.append(directory.name)
            remaining -= 1
    return removed


def _clamp_str(text: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]
    return text[: max_chars - 3].rstrip() + "..."


def _clamp_list(items: Sequence[str], max_items: int, max_item_chars: int, *, show_more: bool = True) -> list[str]:
    out = [_clamp_str(str(item), max_item_chars) for item in items[:max_items]]
    if show_more and len(items) > max_items:
        out.append(f"...+{len(items) - max_items} more")
    return out


def _fit_summary_to_budget(
    *,
    status: Literal["completed", "partial", "blocked", "failed"],
    summary: str,
    changed_files: list[str],
    produced_artifacts: list[str],
    verification: dict[str, Any],
    risks_or_blockers: list[str],
    artifact_report_path: str,
    max_parent_tokens: int,
) -> WorkPacketResult:
    budget_chars = max(1, int(max_parent_tokens) * _CHARS_PER_TOKEN)
    empty_candidate = WorkPacketResult(
        status=status,
        summary="",
        changed_files=changed_files,
        produced_artifacts=produced_artifacts,
        verification=verification,
        risks_or_blockers=risks_or_blockers,
        artifact_report_path=artifact_report_path,
    )
    overhead = len(
        json.dumps(empty_candidate.to_dict(), ensure_ascii=False, separators=(",", ":"))
    )
    avail = max(16, budget_chars - overhead - 8)
    fitted = _clamp_str(summary, avail) if summary else "See artifact report"
    candidate = WorkPacketResult(
        status=status,
        summary=fitted,
        changed_files=changed_files,
        produced_artifacts=produced_artifacts,
        verification=verification,
        risks_or_blockers=risks_or_blockers,
        artifact_report_path=artifact_report_path,
    )
    # Account for JSON escaping expansion (quotes, backslashes, newlines)
    while candidate.serialized_tokens() > max_parent_tokens and len(candidate.summary) > 16:
        next_len = max(16, (len(candidate.summary) * 3) // 4)
        if next_len >= len(candidate.summary):
            next_len = len(candidate.summary) - 1
        candidate = WorkPacketResult(
            status=status,
            summary=_clamp_str(summary, next_len),
            changed_files=changed_files,
            produced_artifacts=produced_artifacts,
            verification=verification,
            risks_or_blockers=risks_or_blockers,
            artifact_report_path=artifact_report_path,
        )
    return candidate


def compact_and_spill_yield(
    result: WorkPacketResult,
    *,
    workspace_root: Path,
    run_id: str,
    worker_id: str,
    detailed_report: str = "",
    max_parent_tokens: int = TARGET_PARENT_YIELD_MAX_TOKENS,
    max_stored_runs: int = 25,
    keep_run_ids: Sequence[str] = (),
    services: Any = None,
) -> tuple[WorkPacketResult, int]:
    """Persist full worker report to .swarm/artifacts and compact parent yield to <= max_parent_tokens."""
    safe_run = _safe_slug(run_id, "run")
    safe_worker = _safe_slug(worker_id, "worker")
    rel_report = f".swarm/artifacts/{safe_run}/{safe_worker}.md"
    abs_report = workspace_root / ".swarm" / "artifacts" / safe_run / f"{safe_worker}.md"

    safe_summary = swarm_resilience.redact_secrets(result.summary, services=services)
    safe_ver = swarm_resilience.redact_value(dict(result.verification), services=services)
    safe_risks = [
        swarm_resilience.redact_secrets(item, services=services) for item in result.risks_or_blockers
    ]
    safe_report = swarm_resilience.redact_secrets(detailed_report, services=services)
    safe_changed = list(result.changed_files)
    safe_artifacts = list(result.produced_artifacts)
    safe_status = result.status
    safe_report_path = result.artifact_report_path

    raw_tokens = result.serialized_tokens() + estimate_tokens(safe_report)
    must_spill = bool(safe_report.strip()) or raw_tokens > max_parent_tokens

    # Discard raw reference immediately so no compaction or shrink loop can ever re-read raw text.
    del result

    redacted_result = WorkPacketResult(
        status=safe_status,
        summary=safe_summary,
        changed_files=safe_changed,
        produced_artifacts=safe_artifacts,
        verification=safe_ver if isinstance(safe_ver, dict) else {},
        risks_or_blockers=safe_risks,
        artifact_report_path=safe_report_path,
    )

    report_path = redacted_result.artifact_report_path
    if must_spill:
        markdown = _format_spill_markdown(
            redacted_result,
            run_id=safe_run,
            worker_id=safe_worker,
            detailed_report=safe_report,
            services=services,
        )
        _atomic_write_text(abs_report, markdown)
        report_path = rel_report
        gc_stored_run_artifacts(
            workspace_root,
            max_stored_runs=max_stored_runs,
            keep_run_ids=(*keep_run_ids, safe_run),
        )

    compact = WorkPacketResult(
        status=redacted_result.status,
        summary=redacted_result.summary,
        changed_files=list(redacted_result.changed_files),
        produced_artifacts=list(redacted_result.produced_artifacts),
        verification=dict(redacted_result.verification),
        risks_or_blockers=list(redacted_result.risks_or_blockers),
        artifact_report_path=report_path,
    )

    if compact.serialized_tokens() > max_parent_tokens:
        # Progressive bounded compaction clamping both list lengths AND per-entry string lengths,
        # enforcing a hard <= max_parent_tokens post-condition while preserving artifact_report_path.
        stages: tuple[tuple[int, int, int, int, int, int, int, int, int], ...] = (
            # (chg_n, chg_ch, art_n, art_ch, risk_n, risk_ch, cmd_n, cmd_ch, notes_ch)
            (12, 120, 8, 120, 5, 120, 4, 100, 180),
            (3, 80, 2, 80, 2, 80, 2, 64, 80),
            (1, 64, 1, 64, 1, 64, 1, 48, 0),
            (0, 0, 0, 0, 0, 0, 0, 0, 0),
        )
        ver_passed = bool(redacted_result.verification.get("passed", False))
        ver_cmds_raw = list(redacted_result.verification.get("commands", []))
        ver_notes_raw = str(redacted_result.verification.get("notes") or "")

        for chg_n, chg_ch, art_n, art_ch, risk_n, risk_ch, cmd_n, cmd_ch, notes_ch in stages:
            changed = _clamp_list(redacted_result.changed_files, chg_n, chg_ch, show_more=chg_n > 0) if chg_n > 0 else []
            artifacts = _clamp_list(redacted_result.produced_artifacts, art_n, art_ch, show_more=art_n > 0) if art_n > 0 else []
            risks = _clamp_list(redacted_result.risks_or_blockers, risk_n, risk_ch, show_more=False) if risk_n > 0 else []
            cmds = _clamp_list(ver_cmds_raw, cmd_n, cmd_ch, show_more=False) if cmd_n > 0 else []
            notes = _clamp_str(ver_notes_raw, notes_ch) if notes_ch > 0 else ""
            compact = _fit_summary_to_budget(
                status=redacted_result.status,
                summary=redacted_result.summary,
                changed_files=changed,
                produced_artifacts=artifacts,
                verification={"passed": ver_passed, "commands": cmds, "notes": notes},
                risks_or_blockers=risks,
                artifact_report_path=report_path,
                max_parent_tokens=max_parent_tokens,
            )
            if compact.serialized_tokens() <= max_parent_tokens:
                break

        # Final guard if max_parent_tokens is tiny: shrink redacted summary down to minimal non-empty
        # string while always preserving artifact_report_path (never re-reading raw input).
        while compact.serialized_tokens() > max_parent_tokens and len(compact.summary) > 1:
            next_len = max(1, len(compact.summary) // 2)
            compact = WorkPacketResult(
                status=compact.status,
                summary=_clamp_str(redacted_result.summary, next_len),
                changed_files=[],
                produced_artifacts=[],
                verification={"passed": ver_passed, "commands": [], "notes": ""},
                risks_or_blockers=[],
                artifact_report_path=report_path,
            )

    tokens_saved = max(0, raw_tokens - compact.serialized_tokens())
    return compact, tokens_saved
