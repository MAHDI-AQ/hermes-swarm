"""Typed hermes_sdk lifecycle hooks for user-tail context, delegation telemetry, and resilience."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from hermes_sdk import HookContext, Plugin
from hermes_sdk.hooks import (
    AddContext,
    ApiFailed,
    ApiReceived,
    ChildFinished,
    ChildRequested,
    LoopStopped,
    SessionReset,
    SessionsDeleted,
    ToolBlock,
    ToolFinished,
    ToolProposed,
    TurnInput,
    model,
    session,
    subagent,
    tool,
    turn,
)

from . import (
    swarm_config,
    swarm_dag,
    swarm_delegation,
    swarm_prefix,
    swarm_resilience,
    swarm_store,
    swarm_verify,
    swarm_workspace,
)

hooks_group = Plugin()

_FILE_WRITE_TOOLS: frozenset[str] = frozenset(
    {"write_file", "patch", "edit_file", "delete_file", "create_file", "apply_patch"}
)
_SHELL_TOOLS: frozenset[str] = frozenset(
    {"terminal", "bash", "execute_command", "run_command", "shell"}
)
_SPIN_NUDGE_THRESHOLD = 3
_SPIN_BLOCK_THRESHOLD = 5
_CYCLE_NUDGE_THRESHOLD = 2
_CYCLE_BLOCK_THRESHOLD = 3
_STAGNATION_NUDGE_THRESHOLD = 12
_NEAR_REPEAT_JACCARD = 0.85
_SPIN_RING_LIMIT = 12
_RECITATION_INTERVAL_STEPS = 4

_V4A_TARGET_RE = re.compile(
    r"^\*{3}\s+(?:(?:Update|Add|Delete)\s+File|Move\s+to(?:\s+File)?)\s*:\s*(.+?)\s*$",
    re.MULTILINE,
)
_UNIFIED_DIFF_TARGET_RE = re.compile(
    r"^(?:\+\+\+|---)\s+(?:[ab]/)?([^\t\r\n]+)",
    re.MULTILINE,
)
_GIT_RENAME_RE = re.compile(r"^rename\s+(?:from|to)\s+(.+?)\s*$", re.MULTILINE)
_PACKET_TAG_RE = re.compile(r"\[pkt:([A-Za-z0-9._-]+)\]")
_HEX_NOISE_RE = re.compile(r"0x[0-9a-fA-F]+")
_DIGIT_NOISE_RE = re.compile(r"\b\d+\b")
_FORBIDDEN_CHILD_GIT_RE = re.compile(
    r"\bgit(?:\s+(?:-[A-Za-z]|--[A-Za-z0-9-]+)(?:=[^\s]+|\s+[^\s-]+)?)*\s+(?:push|worktree)\b",
    re.IGNORECASE,
)
_EXIT_CODE_TEXT_RE = re.compile(r"(?:exited with code|exit[_ ]code[:=\s])\s*([1-9]\d*)", re.IGNORECASE)
_PARENT_ESCAPE_RE = re.compile(r"(?:^|[\s'\"=/])(?:\.\.[/\\]){2,}")


def _emit_safe(ctx: HookContext, event_name: str, payload: dict[str, Any]) -> None:
    try:
        ctx.services.events.emit(event_name, payload)
    except (RuntimeError, ValueError, AttributeError):
        pass


def _extract_target_paths(args: Mapping[str, Any]) -> list[str]:
    targets: list[str] = []
    seen: set[str] = set()
    for key in ("path", "file_path", "target_path", "filename", "old_path", "new_path", "destination"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            cleaned = val.strip()
            if cleaned not in seen:
                seen.add(cleaned)
                targets.append(cleaned)
    for patch_key in ("patch", "patch_text", "diff", "input"):
        patch_val = args.get(patch_key)
        if isinstance(patch_val, str) and patch_val.strip():
            for match in _V4A_TARGET_RE.finditer(patch_val):
                target = match.group(1).strip()
                if target and target not in seen:
                    seen.add(target)
                    targets.append(target)
            for match in _UNIFIED_DIFF_TARGET_RE.finditer(patch_val):
                target = match.group(1).strip().strip('"').strip("'")
                if target.startswith(("a/", "b/")):
                    target = target[2:]
                if target and target != "/dev/null" and target not in seen:
                    seen.add(target)
                    targets.append(target)
            for match in _GIT_RENAME_RE.finditer(patch_val):
                target = match.group(1).strip().strip('"').strip("'")
                if target and target not in seen:
                    seen.add(target)
                    targets.append(target)
    return targets


def _extract_error_snippet(result: Any) -> str | None:
    if isinstance(result, Mapping):
        if result.get("ok") is False:
            return str(result.get("error") or result.get("message") or "tool_error")
        err = result.get("error")
        if err:
            return str(err)
        for code_key in ("returncode", "exit_code"):
            code = result.get(code_key)
            if isinstance(code, int) and code != 0:
                tail = str(result.get("stderr") or result.get("output") or f"exit_{code}")
                return f"exit={code} {tail}"
        return None
    if isinstance(result, str):
        stripped = result.strip()
        if stripped.startswith("{"):
            try:
                parsed = json.loads(stripped)
            except (json.JSONDecodeError, TypeError):
                parsed = None
            if isinstance(parsed, Mapping):
                return _extract_error_snippet(parsed)
        if stripped.startswith(("Error:", "ToolError:", "Traceback ")):
            return stripped
        exit_match = _EXIT_CODE_TEXT_RE.search(stripped)
        if exit_match:
            return f"exit={exit_match.group(1)} {stripped[:180]}"
    return None


def _tokenize_error_signature(tool_name: str, args: Any, error_text: str) -> list[str]:
    primary = ""
    if isinstance(args, Mapping):
        for key in ("command", "cmd", "path", "file_path", "target_path", "query"):
            val = args.get(key)
            if isinstance(val, str) and val.strip():
                primary = " ".join(val.split())[:120]
                break
    norm_err = _HEX_NOISE_RE.sub("0xH", " ".join(error_text.split()))
    norm_err = _DIGIT_NOISE_RE.sub("N", norm_err)[:180]
    raw = f"{tool_name} {primary} {norm_err}".lower()
    tokens = sorted({tok for tok in re.findall(r"[a-z0-9_./:-]+", raw) if len(tok) >= 2})
    return tokens[:24]


def _jaccard_similarity(tokens_a: list[str], tokens_b: list[str]) -> float:
    if not tokens_a or not tokens_b:
        return 0.0
    set_a = set(tokens_a)
    set_b = set(tokens_b)
    union = len(set_a | set_b)
    return (len(set_a & set_b) / union) if union else 0.0


def _detect_error_cycle(fps: list[str]) -> int:
    """Return trailing repetition count (>= 2) for period-2 or period-3 error cycles."""
    best = 0
    for period in (2, 3):
        if len(fps) < period * 2:
            continue
        pattern = fps[-period:]
        if len(set(pattern)) < 2:
            continue
        cycles = 0
        idx = len(fps)
        while idx >= period and fps[idx - period : idx] == pattern:
            cycles += 1
            idx -= period
        if cycles >= 2 and cycles > best:
            best = cycles
    return best


def _load_recent_fps(raw_json: Any) -> list[dict[str, Any]]:
    if isinstance(raw_json, list):
        items = raw_json
    elif isinstance(raw_json, str) and raw_json.strip():
        try:
            parsed = json.loads(raw_json)
        except (json.JSONDecodeError, TypeError):
            return []
        items = parsed if isinstance(parsed, list) else []
    else:
        return []
    out: list[dict[str, Any]] = []
    for entry in items[-_SPIN_RING_LIMIT:]:
        if isinstance(entry, Mapping) and entry.get("fp"):
            toks = entry.get("tokens")
            out.append(
                {
                    "fp": str(entry["fp"]),
                    "tokens": [str(t) for t in toks[:24]] if isinstance(toks, list) else [],
                }
            )
    return out


def _classify_spin_loop(
    recent_fps: list[dict[str, Any]],
    *,
    current_fp: str,
    current_tokens: list[str],
    prev_repeat_count: int,
    stagnation_steps: int,
) -> tuple[int, str, bool]:
    """Classify (repeat_count, spin_kind, should_block) across exact, near, cycle, and stagnation."""
    prev_entry = recent_fps[-1] if recent_fps else None
    updated_fps = [*recent_fps, {"fp": current_fp, "tokens": current_tokens}][-_SPIN_RING_LIMIT:]
    fp_list = [str(item["fp"]) for item in updated_fps]

    cycle_count = _detect_error_cycle(fp_list)
    if cycle_count >= _CYCLE_NUDGE_THRESHOLD:
        return cycle_count, "cycle", cycle_count >= _CYCLE_BLOCK_THRESHOLD

    if prev_entry is not None and str(prev_entry["fp"]) == current_fp:
        rep = max(1, int(prev_repeat_count)) + 1
        return rep, "exact_repeat", rep >= _SPIN_BLOCK_THRESHOLD

    if prev_entry is not None:
        sim = _jaccard_similarity(current_tokens, list(prev_entry.get("tokens") or ()))
        if sim >= _NEAR_REPEAT_JACCARD:
            rep = max(1, int(prev_repeat_count)) + 1
            return rep, "near_repeat", rep >= _SPIN_BLOCK_THRESHOLD

    if stagnation_steps >= _STAGNATION_NUDGE_THRESHOLD:
        return stagnation_steps, "stagnation", False

    return 1, "exact_repeat", False


def _tool_failure_fingerprint(tool_name: str, args: Any, error_text: str) -> str:
    primary = ""
    if isinstance(args, Mapping):
        for key in ("command", "cmd", "path", "file_path", "target_path", "query"):
            val = args.get(key)
            if isinstance(val, str) and val.strip():
                primary = " ".join(val.split())[:120]
                break
    norm_err = _HEX_NOISE_RE.sub("0xH", " ".join(error_text.split()))
    norm_err = _DIGIT_NOISE_RE.sub("N", norm_err)[:160]
    raw = f"{tool_name}|{primary}|{norm_err}".encode("utf-8", errors="replace")
    return hashlib.sha256(raw).hexdigest()[:16]


@hooks_group.on(turn.before_start)
def on_turn_before_start(ctx: HookContext, event: TurnInput) -> AddContext | None:
    """Inject compact dynamic swarm state ONLY at user-message tail, never mutating system prompt."""
    store = swarm_store.get_store(ctx.services)
    sid = str(event.session_id or ctx.session.session_id or "")

    # 0. Delegated child worker: zero-token tax unless spinning or due for periodic goal recitation.
    child = store.get_child_session(sid) if sid else None
    if child is not None and child.get("run_id"):
        if str(child.get("status") or "") != "running":
            return None
        pkt = (
            store.get_packet(
                str(child["run_id"]),
                str(child.get("packet_id") or child.get("worker_id") or ""),
                include_manifests=False,
            )
            if (child.get("packet_id") or child.get("worker_id"))
            else None
        )
        wid = str(child.get("worker_id") or (pkt["worker_id"] if pkt else "worker"))
        owned = list(pkt["owned_paths"]) if pkt else []
        repeats = int(child.get("repeat_fp_count") or 0)
        steps = int(child.get("distinct_steps") or 0)
        spin_kind = str(child.get("spin_kind") or "exact_repeat")
        stagnation = int(child.get("stagnation_steps") or 0)
        should_nudge = (
            (spin_kind == "cycle" and repeats >= _CYCLE_NUDGE_THRESHOLD)
            or (spin_kind == "stagnation" and stagnation >= _STAGNATION_NUDGE_THRESHOLD)
            or (spin_kind in {"", "exact_repeat", "near_repeat"} and repeats >= _SPIN_NUDGE_THRESHOLD)
        )
        if should_nudge:
            nudge_count = stagnation if spin_kind == "stagnation" else repeats
            return AddContext(
                text=swarm_prefix.build_child_spin_nudge(
                    worker_id=wid,
                    owned_paths=owned,
                    repeat_count=nudge_count,
                    loop_kind=spin_kind or "exact_repeat",
                )
            )
        if steps > 0 and steps % _RECITATION_INTERVAL_STEPS == 0 and pkt is not None:
            return AddContext(
                text=swarm_prefix.build_child_goal_recitation(
                    worker_id=wid,
                    goal=str(pkt.get("goal") or ""),
                    owned_paths=owned,
                    distinct_steps=steps,
                )
            )
        return None

    # 1. Check armed /swarm session goal
    armed_goal = store.get_armed_goal(sid)
    if armed_goal:
        cfg = swarm_config.load_config(ctx.services)
        backend = swarm_delegation.inspect_delegation_backend(ctx.services)
        note = (
            "[Swarm Mode Armed]\n"
            f"goal={armed_goal}\n"
            f"concurrency_ceiling_M={cfg.max_concurrent_children} "
            f"max_swarm_depth={cfg.max_swarm_depth} "
            f"max_total_packets={cfg.max_total_packets_per_run} "
            f"delegation_backend={backend.selected}\n"
            "Call swarm_plan first to size the topology and isolate workspaces, "
            "then swarm_dispatch and delegate_task."
        )
        return AddContext(text=note)

    # 2. Check active run for this session
    run = store.get_latest_run(sid) if sid else None
    if run is None or run["status"] not in {"planned", "running", "paused"}:
        return None

    rid = str(run["run_id"])
    packets = store.list_packets(rid, include_manifests=False)
    active = sum(1 for p in packets if p["status"] in {"running", "dispatched"})
    completed = sum(1 for p in packets if p["status"] in {"completed", "integrated"})
    ready_frontier, blocked_dag = swarm_dag.select_ready_frontier(packets)
    ledger = store.get_run_ledger(rid)
    outbox_all = store.list_outbox_items(rid)
    outbox_pending_n = sum(1 for x in outbox_all if x.get("status") == "pending")
    outbox_approved_n = sum(1 for x in outbox_all if x.get("status") == "approved")
    cb = store.get_circuit_breaker(rid)

    tail = swarm_prefix.build_user_tail_context(
        run_id=rid,
        status=str(run["status"]),
        goal=str(run["goal"]),
        scaling_mode=str(run["scaling_mode"]),
        active_workers=active,
        max_concurrent_children=int(run["max_concurrent_children"]),
        workspace_mode=str(run["workspace_mode"]),
        completed_packets=completed,
        total_packets=len(packets),
        max_total_packets=int(run["max_total_packets"]),
        budget_directive=str(run.get("budget_directive") or ""),
        circuit_breaker_tripped=bool(cb["tripped"]),
        circuit_breaker_reason=str(cb["reason"]),
        ready_next_wave=len(ready_frontier),
        blocked_dag=len(blocked_dag),
        dead_end_count=len(ledger["dead_ends"]),
        outbox_pending_count=outbox_pending_n,
        outbox_approved_count=outbox_approved_n,
    )
    refusal = store.get_refusal_resolution(rid)
    if refusal.get("action") in {"retry_default_route", "error"}:
        msg = " ".join(str(refusal.get("message") or "").split())[:260]
        tail = f"{tail}\nDELEGATION_REFUSAL action={refusal['action']} {msg}".rstrip()
    return AddContext(text=tail)


@hooks_group.on(tool.before_call)
def on_tool_before_call(ctx: HookContext, event: ToolProposed) -> ToolBlock | None:
    """Guard delegate_task against open circuit breakers and guard worker file writes against scope escape."""
    store = swarm_store.get_store(ctx.services)
    sid = str(event.session_id or ctx.session.session_id or "")

    # Guard 1: Prevent launching more children when terminal circuit breaker is open.
    if event.tool_name == "delegate_task":
        run = store.get_latest_run(sid) if sid else None
        if run is not None and run["status"] in {"planned", "running", "paused"}:
            cb = store.get_circuit_breaker(str(run["run_id"]))
            if cb["tripped"] and cb["category"] == "billing_or_auth":
                return ToolBlock(
                    message=(
                        f"Swarm circuit breaker is OPEN ({cb['category']}): {cb['reason']}. "
                        "Partial completed packets are preserved; resolve credentials/billing "
                        "and reset via swarm_control(action='reset_breaker') before delegating again."
                    )
                )

    # Guard 2a: Multi-class spin circuit breaker inside delegated child workers.
    child = store.get_child_session(sid) if sid else None
    if child is not None and child.get("run_id") and event.tool_name != "swarm_submit":
        rep = int(child.get("repeat_fp_count") or 0)
        spin_kind = str(child.get("spin_kind") or "exact_repeat")
        tripped_cycle = spin_kind == "cycle" and rep >= _CYCLE_BLOCK_THRESHOLD
        tripped_repeat = spin_kind in {"", "exact_repeat", "near_repeat"} and rep >= _SPIN_BLOCK_THRESHOLD
        if tripped_cycle or tripped_repeat:
            return ToolBlock(
                message=(
                    f"Zero-progress spin circuit breaker tripped ({spin_kind or 'exact_repeat'} "
                    f"{rep}x). Submit partial or blocked WorkPacketResult via swarm_submit now."
                )
            )

    # Guard 2b: Enforce owned_paths / read_only_paths confinement inside delegated child workers.
    if event.tool_name in _FILE_WRITE_TOOLS and child is not None and child.get("run_id"):
        run = store.get_run(str(child["run_id"]))
        pkt_key = str(child.get("packet_id") or child.get("worker_id") or "")
        pkt = (
            store.get_packet(str(child["run_id"]), pkt_key, include_manifests=False)
            if pkt_key
            else None
        )
        if run is not None and pkt is not None:
            targets = _extract_target_paths(
                event.args if isinstance(event.args, Mapping) else {}
            )
            base_root = Path(pkt["workspace_path"] or run["project_root"])
            for target in targets:
                allowed, reason = swarm_workspace.check_write_scope(
                    target,
                    project_root=base_root,
                    owned_paths=pkt["owned_paths"],
                    read_only_paths=pkt["read_only_paths"],
                )
                if not allowed:
                    return ToolBlock(message=reason)
                try:
                    rel_target = swarm_workspace.canonicalize_rel_path(target, base_root)
                except ValueError:
                    rel_target = target
                tamper_reason = swarm_verify.is_protected_test_tamper(
                    rel_target,
                    pkt["owned_paths"],
                    str(run.get("posture") or "standard"),
                    str(pkt.get("packet_kind") or "work"),
                )
                if tamper_reason:
                    return ToolBlock(message=tamper_reason)
                policy = getattr(ctx.services, "policy", None)
                check_write = getattr(policy, "check_write", None)
                if callable(check_write):
                    try:
                        refusal = check_write((base_root / rel_target).resolve())
                    except (OSError, ValueError, AttributeError, RuntimeError):
                        refusal = None
                    if isinstance(refusal, str) and refusal.strip():
                        return ToolBlock(
                            message=f"Host write policy denied '{rel_target}': {refusal}"
                        )

    # Guard 2c: Terminal workdir confinement & high-signal sandbox escape guard inside child workers.
    if event.tool_name in _SHELL_TOOLS and child is not None and child.get("run_id"):
        run = store.get_run(str(child["run_id"]))
        pkt_key = str(child.get("packet_id") or child.get("worker_id") or "")
        pkt = (
            store.get_packet(str(child["run_id"]), pkt_key, include_manifests=False)
            if pkt_key
            else None
        )
        if run is not None and pkt is not None and isinstance(event.args, Mapping):
            base_root = Path(pkt["workspace_path"] or run["project_root"]).resolve()
            project_root = Path(run["project_root"]).resolve()
            isolated = base_root != project_root
            for wd_key in ("workdir", "cwd", "directory"):
                raw_wd = event.args.get(wd_key)
                if isinstance(raw_wd, str) and raw_wd.strip():
                    resolved_wd = Path(raw_wd.strip()).expanduser()
                    if not resolved_wd.is_absolute():
                        resolved_wd = base_root / resolved_wd
                    resolved_wd = resolved_wd.resolve()
                    if not resolved_wd.is_relative_to(base_root):
                        return ToolBlock(
                            message=(
                                f"Terminal {wd_key} '{raw_wd}' escapes assigned workspace '{base_root}'."
                            )
                        )
            cmd = str(event.args.get("command") or event.args.get("cmd") or "")
            if cmd and _FORBIDDEN_CHILD_GIT_RE.search(cmd):
                return ToolBlock(
                    message=(
                        "Child workers may not run 'git push' or 'git worktree'; "
                        "commit locally and let swarm_integrate handle integration."
                    )
                )
            if cmd and isolated and _PARENT_ESCAPE_RE.search(cmd):
                return ToolBlock(
                    message=(
                        f"Command contains parent-directory escape ('../..') outside isolated workspace '{base_root}'."
                    )
                )

    return None


@hooks_group.on(tool.finished)
def on_tool_finished(ctx: HookContext, event: ToolFinished) -> None:
    """Capture spin/recitation counters for children and delegation telemetry for coordinators."""
    store = swarm_store.get_store(ctx.services)
    sid = str(event.session_id or ctx.session.session_id or "")

    # Update child worker spin detector on every tool completion.
    child = store.get_child_session(sid) if sid else None
    if child is not None and child.get("run_id") and event.tool_name != "delegate_task":
        err_text = _extract_error_snippet(event.result)
        prev_steps = int(child.get("distinct_steps") or 0)
        prev_rep = int(child.get("repeat_fp_count") or 0)
        prev_stag = int(child.get("stagnation_steps") or 0)
        recent_fps = _load_recent_fps(child.get("recent_fps_json"))
        if err_text is None:
            is_progress_write = event.tool_name in _FILE_WRITE_TOOLS or event.tool_name == "swarm_submit"
            if is_progress_write:
                store.update_child_spin(
                    sid,
                    distinct_steps=prev_steps + 1,
                    last_tool_fp="",
                    repeat_fp_count=0,
                    recent_fps_json="[]",
                    stagnation_steps=0,
                    spin_kind="",
                )
            else:
                next_stag = prev_stag + 1
                next_kind = "stagnation" if next_stag >= _STAGNATION_NUDGE_THRESHOLD else ""
                store.update_child_spin(
                    sid,
                    distinct_steps=prev_steps + 1,
                    last_tool_fp="",
                    repeat_fp_count=0,
                    recent_fps_json=json.dumps(recent_fps),
                    stagnation_steps=next_stag,
                    spin_kind=next_kind,
                )
        else:
            fp = _tool_failure_fingerprint(event.tool_name, event.args, err_text)
            tokens = _tokenize_error_signature(event.tool_name, event.args, err_text)
            next_stag = prev_stag + 1
            rep, spin_kind, _should_block = _classify_spin_loop(
                recent_fps,
                current_fp=fp,
                current_tokens=tokens,
                prev_repeat_count=prev_rep,
                stagnation_steps=next_stag,
            )
            updated_fps = [*recent_fps, {"fp": fp, "tokens": tokens}][-_SPIN_RING_LIMIT:]
            next_steps = prev_steps if spin_kind in {"exact_repeat", "near_repeat"} and rep > 1 else prev_steps + 1
            store.update_child_spin(
                sid,
                distinct_steps=next_steps,
                last_tool_fp=fp,
                repeat_fp_count=rep if spin_kind != "stagnation" else 0,
                recent_fps_json=json.dumps(updated_fps),
                stagnation_steps=next_stag,
                spin_kind=spin_kind,
            )
        return

    if event.tool_name != "delegate_task":
        return
    run = store.get_latest_run(sid) if sid else None
    if run is None:
        return

    rid = str(run["run_id"])
    outcome = swarm_delegation.parse_delegate_tool_result(event.result)
    packets = store.list_packets(rid, include_manifests=False)
    packets_by_id = {p["packet_id"]: p for p in packets}
    active_wave_packets = [p for p in packets if p["status"] in {"dispatched", "running"}]

    # Resolve refusal policy using cfg.fallback_to_default_route whenever refusals occur.
    resolution: swarm_delegation.RefusalResolution | None = None
    if outcome.has_refusals:
        cfg = swarm_config.load_config(ctx.services)
        raw_arg_tasks = (
            event.args.get("tasks")
            if isinstance(event.args, Mapping) and isinstance(event.args.get("tasks"), list)
            else None
        )
        if raw_arg_tasks and all(isinstance(t, Mapping) for t in raw_arg_tasks):
            original_tasks = list(raw_arg_tasks)
        else:
            original_tasks = [
                {"key": p["packet_id"], "goal": p["goal"], "role": p["role"]}
                for p in active_wave_packets
            ]
        resolution = swarm_delegation.handle_partial_batch_refusals(
            original_tasks,
            outcome,
            fallback_to_default_route=cfg.fallback_to_default_route,
        )
        store.save_refusal_resolution(rid, resolution.to_dict())
    else:
        store.save_refusal_resolution(rid, None)

    seen_entries: set[tuple[int, str, bool]] = set()
    ordered_entries: list[swarm_delegation.DelegatedEntryTelemetry] = []
    for entry in (*outcome.entries, *outcome.refused):
        sig = (entry.task_index, entry.key, entry.refused)
        if sig not in seen_entries:
            seen_entries.add(sig)
            ordered_entries.append(entry)

    refused_packets_updated = 0
    for entry in ordered_entries:
        pkt = packets_by_id.get(entry.key) if entry.key else None
        if pkt is None and 0 <= entry.task_index < len(active_wave_packets):
            pkt = active_wave_packets[entry.task_index]
        if pkt is None:
            continue
        updates: dict[str, Any] = {}
        if entry.route_backend:
            updates["route_backend"] = entry.route_backend
        if entry.route_label:
            updates["route_label"] = entry.route_label
        if entry.model:
            updates["model"] = entry.model
        if entry.provider:
            updates["provider"] = entry.provider
        if entry.fallback_activated:
            updates["fallback_activated"] = True
        if entry.refused:
            updates["refused"] = True
            updates["status"] = "refused"
            if resolution is not None and resolution.action == "retry_default_route":
                updates["fallback_activated"] = True
                updates["error"] = entry.error or resolution.message
            elif resolution is not None:
                updates["error"] = resolution.message
            else:
                updates["error"] = entry.error
            refused_packets_updated += 1
        elif entry.status in {"completed", "error", "failed"} and pkt["status"] not in {
            "completed",
            "partial",
            "blocked",
            "failed",
            "integrated",
            "refused",
        }:
            if entry.status == "completed":
                updates["status"] = "failed"
                updates["error"] = "Worker exited without calling swarm_submit"
            else:
                updates["status"] = "failed"
        if entry.duration_ms > 0 and int(pkt.get("duration_ms") or 0) <= 0:
            updates["duration_ms"] = entry.duration_ms
        if updates:
            store.update_packet(pkt["packet_id"], **updates)

    # Shape 4 (all_refused) has no per-entry list; mark all active-wave packets refused cleanly.
    if outcome.has_refusals and not ordered_entries and active_wave_packets:
        for pkt in active_wave_packets:
            store.update_packet(
                pkt["packet_id"],
                refused=True,
                status="refused",
                fallback_activated=bool(
                    resolution is not None and resolution.action == "retry_default_route"
                ),
                error=(
                    resolution.message
                    if resolution is not None and resolution.message
                    else outcome.error
                ),
            )
            refused_packets_updated += 1

    event_payload: dict[str, Any] = {
        "run_id": rid,
        "mode": outcome.mode,
        "refused_count": len(outcome.refused) or refused_packets_updated,
    }
    if resolution is not None:
        event_payload["refusal_action"] = resolution.action
        event_payload["retry_task_count"] = len(resolution.retry_tasks)
        event_payload["refusal_message"] = resolution.message
    _emit_safe(ctx, "delegation.observed", event_payload)


@hooks_group.on(subagent.started)
def on_subagent_started(ctx: HookContext, event: ChildRequested) -> None:
    """Track delegated child session start in swarm.db."""
    store = swarm_store.get_store(ctx.services)
    parent_sid = str(event.parent_session_id or ctx.session.session_id or "")
    child_sid = str(event.child_session_id or "")
    if not child_sid:
        return
    run = store.get_latest_run(parent_sid) if parent_sid else None
    rid = str(run["run_id"]) if run is not None else ""
    worker_id = ""
    packet_id = ""
    if rid:
        packets = store.list_packets(rid, include_manifests=False)
        child_goal = str(event.child_goal or "").strip()
        tag_match = _PACKET_TAG_RE.search(child_goal)
        chosen = None
        if tag_match:
            tagged_id = tag_match.group(1)
            chosen = next(
                (p for p in packets if p["packet_id"] == tagged_id or p["worker_id"] == tagged_id),
                None,
            )
        if chosen is None:
            chosen = next(
                (p for p in packets if p["status"] == "dispatched" and child_goal and p["goal"].strip() == child_goal),
                None,
            ) or next((p for p in packets if p["status"] == "dispatched"), None)
        if chosen is not None:
            worker_id = str(chosen["worker_id"])
            packet_id = str(chosen["packet_id"])
            store.update_packet(
                packet_id,
                status="running",
                started_at=float(chosen.get("started_at") or 0.0) or time.time(),
            )
    store.record_child_started(
        child_session_id=child_sid,
        parent_session_id=parent_sid,
        child_subagent_id=str(event.child_subagent_id or ""),
        role=str(event.child_role or "worker"),
        run_id=rid,
        worker_id=worker_id,
        packet_id=packet_id,
    )
    _emit_safe(ctx, "worker.started", {"run_id": rid, "child_session_id": child_sid})


@hooks_group.on(subagent.stopped)
def on_subagent_stopped(ctx: HookContext, event: ChildFinished) -> None:
    """Track delegated child completion and duration in swarm.db."""
    store = swarm_store.get_store(ctx.services)
    child_sid = str(event.child_session_id or "")
    if not child_sid:
        return
    duration_ms = int(round(float(event.duration_ms or 0)))
    child_status = str(event.child_status or "completed")
    store.record_child_stopped(
        child_session_id=child_sid,
        status=child_status,
        duration_ms=duration_ms,
    )
    child = store.get_child_session(child_sid)
    if child and child.get("run_id") and (child.get("packet_id") or child.get("worker_id")):
        pkt_key = str(child.get("packet_id") or child.get("worker_id"))
        pkt = store.get_packet(
            str(child["run_id"]), pkt_key, include_manifests=False
        )
        if pkt is not None:
            updates: dict[str, Any] = {}
            if duration_ms > 0 and int(pkt.get("duration_ms") or 0) <= 0:
                updates["duration_ms"] = duration_ms
            if float(pkt.get("finished_at") or 0.0) <= 0.0:
                updates["finished_at"] = time.time()
            if pkt["status"] in {"running", "dispatched"}:
                updates["status"] = "failed"
                updates["error"] = (
                    "Worker exited without calling swarm_submit"
                    if child_status == "completed"
                    else f"Child exited with status={child_status}"
                )
            if updates:
                store.update_packet(pkt["packet_id"], **updates)
    _emit_safe(ctx, "worker.stopped", {"child_session_id": child_sid, "status": child_status})


@hooks_group.on(model.request.finished)
def on_model_request_finished(ctx: HookContext, event: ApiReceived) -> None:
    """Record prompt/cached/completion tokens, model, provider, and cost from ApiReceived."""
    store = swarm_store.get_store(ctx.services)
    sid = str(event.session_id or ctx.session.session_id or "")
    child = store.get_child_session(sid) if sid else None
    run = (
        store.get_run(str(child["run_id"]))
        if child is not None and child.get("run_id")
        else (store.get_latest_run(sid) if sid else None)
    )
    if run is None:
        return

    rid = str(run["run_id"])
    merged = swarm_delegation.merge_api_received_telemetry({}, event)
    store.record_api_telemetry(
        run_id=rid,
        session_id=sid,
        model=str(merged.get("model") or ""),
        provider=str(merged.get("provider") or ""),
        prompt_tokens=int(merged.get("prompt_tokens") or 0),
        cached_tokens=int(merged.get("cached_tokens") or 0),
        completion_tokens=int(merged.get("completion_tokens") or 0),
        cost_usd=float(merged.get("cost_usd") or 0.0),
    )

    if child is not None and (child.get("packet_id") or child.get("worker_id")):
        pkt = store.get_packet(
            rid, str(child.get("packet_id") or child.get("worker_id")), include_manifests=False
        )
        if pkt is not None:
            updates: dict[str, Any] = {}
            if merged.get("model"):
                updates["model"] = str(merged["model"])
            if merged.get("provider"):
                updates["provider"] = str(merged["provider"])
            if updates:
                store.update_packet(pkt["packet_id"], **updates)

    # Healthy API call feeds adaptive concurrency recovery.
    cb_row = store.get_circuit_breaker(rid)
    breaker = swarm_resilience.CircuitBreakerState(
        max_concurrency=int(run["max_concurrent_children"]),
        adaptive_concurrency=int(cb_row["adaptive_concurrency"]),
        tripped=bool(cb_row["tripped"]),
        category=cb_row["category"] or "none",  # type: ignore[arg-type]
        reason=str(cb_row["reason"]),
        retry_after_s=float(cb_row["retry_after_s"]),
        retry_after_until=float(cb_row.get("retry_after_until") or 0.0),
        consecutive_failures=int(cb_row["consecutive_failures"]),
        consecutive_successes=int(cb_row["consecutive_successes"]),
    )
    updated_cb = breaker.record_success()
    store.save_circuit_breaker(rid, updated_cb)


@hooks_group.on(model.request.failed)
def on_model_request_failed(ctx: HookContext, event: ApiFailed) -> None:
    """Classify provider failures and update per-run circuit breaker preserving completed packets."""
    store = swarm_store.get_store(ctx.services)
    sid = str(event.session_id or ctx.session.session_id or "")
    child = store.get_child_session(sid) if sid else None
    run = (
        store.get_run(str(child["run_id"]))
        if child is not None and child.get("run_id")
        else (store.get_latest_run(sid) if sid else None)
    )
    if run is None:
        return

    rid = str(run["run_id"])
    err_map = event.error if isinstance(event.error, Mapping) else {}
    headers = err_map.get("headers") if isinstance(err_map.get("headers"), Mapping) else None
    classification = swarm_resilience.classify_provider_error(
        status_code=event.status_code,
        error_code=str(err_map.get("code") or err_map.get("type") or ""),
        message=str(err_map.get("message") or ""),
        reason=str(event.reason or ""),
        headers=headers,
    )

    completed_count = sum(
        1
        for p in store.list_packets(rid, include_manifests=False)
        if p["status"] in {"completed", "integrated"}
    )
    cb_row = store.get_circuit_breaker(rid)
    breaker = swarm_resilience.CircuitBreakerState(
        max_concurrency=int(run["max_concurrent_children"]),
        adaptive_concurrency=int(cb_row["adaptive_concurrency"]),
        tripped=bool(cb_row["tripped"]),
        category=cb_row["category"] or "none",  # type: ignore[arg-type]
        reason=str(cb_row["reason"]),
        retry_after_s=float(cb_row["retry_after_s"]),
        retry_after_until=float(cb_row.get("retry_after_until") or 0.0),
        consecutive_failures=int(cb_row["consecutive_failures"]),
        consecutive_successes=int(cb_row["consecutive_successes"]),
    )
    updated_cb = breaker.record_failure(classification, completed_packets=completed_count)
    store.save_circuit_breaker(rid, updated_cb)

    if classification.terminal:
        store.update_run_status(rid, "paused")

    _emit_safe(
        ctx,
        "circuit_breaker.updated",
        {"run_id": rid, "tripped": updated_cb["tripped"], "category": updated_cb["category"]},
    )


@hooks_group.on(session.reset)
def on_session_reset(ctx: HookContext, event: SessionReset) -> None:
    """Clear armed state when a session resets via /new without destroying completed run history."""
    store = swarm_store.get_store(ctx.services)
    for sid in (event.old_session_id, event.session_id):
        if sid:
            store.clear_armed_session(str(sid))


@hooks_group.on(session.deleted)
def on_session_deleted(ctx: HookContext, event: SessionsDeleted) -> None:
    """Handle session deletion including deleted_ids to clean up orphaned active runs."""
    store = swarm_store.get_store(ctx.services)
    ids: list[str] = []
    if event.session_id:
        ids.append(str(event.session_id))
    if event.deleted_ids:
        ids.extend(str(item) for item in event.deleted_ids if item)
    store.mark_sessions_deleted(ids)


@hooks_group.on(turn.interrupted)
def on_turn_interrupted(ctx: HookContext, event: LoopStopped) -> None:
    """Pause running swarms cleanly on user interruption while preserving completed packets."""
    store = swarm_store.get_store(ctx.services)
    sid = str(ctx.session.session_id or event.session_key or "")
    if not sid:
        return
    run = store.get_latest_run(sid)
    if run is not None and run["status"] == "running":
        store.update_run_status(str(run["run_id"]), "paused")
        _emit_safe(ctx, "run.interrupted", {"run_id": str(run["run_id"]), "reason": event.reason})
