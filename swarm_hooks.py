"""Typed hermes_sdk lifecycle hooks for user-tail context, delegation telemetry, and resilience."""

from __future__ import annotations

import hashlib
import json
import ntpath
import re
import shlex
import time
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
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
    r"^\*{3}\s+(?:(?:Update|Add|Delete)\s+File|Move\s+to(?:\s+File)?)\s*:\s*([^\r\n]+?)\s*$",
    re.MULTILINE,
)
_UNIFIED_DIFF_LINE_RE = re.compile(r"^(?:\+\+\+|---)\s+([^\r\n]+)", re.MULTILINE)
_DIFF_GIT_LINE_RE = re.compile(r"^diff --git\s+([^\r\n]+)", re.MULTILINE)
_GIT_RENAME_COPY_RE = re.compile(r"^(?:rename|copy)\s+(?:from|to)\s+([^\r\n]+?)\s*$", re.MULTILINE)
_PACKET_TAG_RE = re.compile(r"\[pkt:([A-Za-z0-9._-]+)\]")
_HEX_NOISE_RE = re.compile(r"0x[0-9a-fA-F]+")
_DIGIT_NOISE_RE = re.compile(r"\b\d+\b")
_EXIT_CODE_TEXT_RE = re.compile(r"(?:exited with code|exit[_ ]code[:=\s])\s*([1-9]\d*)", re.IGNORECASE)
# Block even a single parent-directory escape (../, ..\, or bare ..) in isolated worktrees.
_PARENT_ESCAPE_RE = re.compile(r"(?:^|[\s'\"=;/\\])(?:\.\.[/\\]|\.\.(?:$|[\s'\";|&]))")
_C_OCTAL_ESCAPE_RE = re.compile(rb"\\([0-7]{1,3}|[\\abfnrtv\"])")
_C_SIMPLE_ESCAPES: Mapping[bytes, bytes] = {
    b"\\": b"\\",
    b'"': b'"',
    b"a": b"\a",
    b"b": b"\b",
    b"f": b"\f",
    b"n": b"\n",
    b"r": b"\r",
    b"t": b"\t",
    b"v": b"\v",
}
_SHELL_SEP_RE = re.compile(r"(?:&&|\|\||[;\r\n|&])")
_GIT_VALUE_FLAGS: frozenset[str] = frozenset(
    {"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env", "--exec-path"}
)
_FORBIDDEN_GIT_SUBCOMMANDS: frozenset[str] = frozenset(
    {"push", "worktree", "config", "update-ref", "remote"}
)
_FORBIDDEN_BRANCH_FLAGS: frozenset[str] = frozenset({"-f", "--force", "-D", "-M", "-C"})


def _unescape_git_c_path(raw: str) -> str:
    """Strip surrounding quotes and decode Git C-quoted octal/backslash escapes."""
    text = raw.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        inner = text[1:-1].encode("utf-8", errors="surrogateescape")

        def _repl(match: re.Match[bytes]) -> bytes:
            tok = match.group(1)
            if tok in _C_SIMPLE_ESCAPES:
                return _C_SIMPLE_ESCAPES[tok]
            return bytes([int(tok, 8) & 0xFF])

        decoded = _C_OCTAL_ESCAPE_RE.sub(_repl, inner)
        return decoded.decode("utf-8", errors="replace")
    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        return text[1:-1]
    return text


def _strip_single_ab_prefix(path: str) -> str:
    """Strip a leading 'a/' or 'b/' diff prefix at most once."""
    if path.startswith(("a/", "b/")):
        return path[2:]
    return path


def _parse_unified_header_path(rest: str) -> str:
    """Extract a single target path from a '+++ ' or '--- ' header line, ignoring timestamps."""
    s = rest.strip()
    if not s:
        return ""
    if s[0] == '"':
        # Scan until matching unescaped closing quote.
        idx = 1
        while idx < len(s):
            if s[idx] == "\\" and idx + 1 < len(s):
                idx += 2
                continue
            if s[idx] == '"':
                quoted = s[: idx + 1]
                return _strip_single_ab_prefix(_unescape_git_c_path(quoted))
            idx += 1
        return _strip_single_ab_prefix(_unescape_git_c_path(s))
    # Split off tab-delimited or multi-space trailing diff timestamp.
    path_part = s.split("\t", 1)[0]
    path_part = re.split(r"\s{2,}\d{4}-\d{2}-\d{2}", path_part, maxsplit=1)[0].strip()
    return _strip_single_ab_prefix(_unescape_git_c_path(path_part))


def _parse_diff_git_paths(rest: str) -> list[str]:
    """Extract both lhs and rhs paths from a 'diff --git ...' header line."""
    try:
        tokens = shlex.split(rest, posix=False)
    except ValueError:
        tokens = rest.split()
    out: list[str] = []
    for tok in tokens[:2]:
        cleaned = _strip_single_ab_prefix(_unescape_git_c_path(tok))
        if cleaned and cleaned != "/dev/null":
            out.append(cleaned)
    return out


def _is_absolute_path_any_os(raw_path: str, *, remote_scoped: bool = False) -> bool:
    """Return True if raw_path is absolute (rejecting drive-relative Windows paths like C:foo)."""
    if remote_scoped:
        return raw_path.startswith("/")
    if raw_path.startswith(("/", "\\")):
        return True
    # ntpath.isabs returns True for C:\foo and \\server\share, False for C:foo.
    return ntpath.isabs(raw_path)


def _match_glob_exact(rel_posix: str, rule: str) -> bool:
    """Compile glob where single '*' matches [^/]* and only '**' crosses '/'."""
    norm_rule = rule.replace("\\", "/").lstrip("./")
    if norm_rule.startswith("/"):
        norm_rule = norm_rule.lstrip("/")
    norm_rule = norm_rule.rstrip("/")
    if not norm_rule:
        return False
    parts: list[str] = ["^"]
    idx = 0
    while idx < len(norm_rule):
        ch = norm_rule[idx]
        if ch == "*":
            if idx + 1 < len(norm_rule) and norm_rule[idx + 1] == "*":
                if idx + 2 < len(norm_rule) and norm_rule[idx + 2] == "/":
                    parts.append("(?:.*/)?")
                    idx += 3
                    continue
                parts.append(".*")
                idx += 2
                continue
            parts.append("[^/]*")
        elif ch == "?":
            parts.append("[^/]")
        else:
            parts.append(re.escape(ch))
        idx += 1
    parts.append("(?:/.*)?$")
    return re.match("".join(parts), rel_posix) is not None


def _check_remote_posix_scope(
    target: str,
    *,
    remote_root: str,
    owned_paths: list[str],
    read_only_paths: list[str],
) -> tuple[bool, str, str]:
    """Validate remote_scoped target strictly using PurePosixPath (never local Path.resolve())."""
    if "\x00" in target:
        return False, target, "Remote path contains NUL byte."
    norm_target = target.replace("\\", "/").strip()
    if not norm_target:
        return False, target, "Empty remote path."
    t_posix = PurePosixPath(norm_target)
    if ".." in t_posix.parts:
        return False, norm_target, f"Remote path '{norm_target}' contains traversal '..'."
    if t_posix.is_absolute():
        r_posix = PurePosixPath(remote_root.replace("\\", "/") or "/")
        try:
            rel_posix = t_posix.relative_to(r_posix).as_posix()
        except ValueError:
            return False, norm_target, f"Remote path '{norm_target}' escapes remote root '{r_posix}'."
    else:
        rel_posix = str(t_posix)
        if rel_posix.startswith("./"):
            rel_posix = rel_posix[2:]
    if not rel_posix or rel_posix == ".":
        return False, rel_posix, "Remote path resolves to workspace root."
    # Check read_only_paths FIRST and never allow raw writes to .swarm/artifacts/ or .swarm/workspaces/.
    for ro in read_only_paths:
        if ro and _match_glob_exact(rel_posix, ro):
            return False, rel_posix, f"Remote write to read-only path '{rel_posix}' blocked by '{ro}'."
    if rel_posix.startswith((".swarm/artifacts/", ".swarm/workspaces/")):
        return False, rel_posix, f"Worker raw writes to '{rel_posix}' are forbidden; use swarm_submit."
    if owned_paths:
        if not any(_match_glob_exact(rel_posix, ow) for ow in owned_paths if ow):
            return False, rel_posix, f"Remote write to '{rel_posix}' is outside owned_paths {owned_paths}."
    return True, rel_posix, ""


def _tokenize_shell_segment(segment: str) -> list[str]:
    """Tokenize a shell command segment respecting quotes without failing on Windows backslashes."""
    try:
        return shlex.split(segment, posix=True)
    except ValueError:
        try:
            return shlex.split(segment, posix=False)
        except ValueError:
            return segment.split()


def _is_git_executable(token: str) -> bool:
    unquoted = token.strip().strip('"').strip("'").lower()
    base = unquoted.replace("\\", "/").rsplit("/", 1)[-1]
    return base in {"git", "git.exe"}


def _is_forbidden_child_git_command(cmd: str) -> str | None:
    """Return block reason if cmd invokes forbidden git subcommands or shared-.git mutations."""
    for seg in _SHELL_SEP_RE.split(cmd):
        tokens = _tokenize_shell_segment(seg)
        if not tokens:
            continue
        # Scan tokens in case command is prefixed with env vars like GIT_DIR=... git push.
        start_idx = 0
        while start_idx < len(tokens) and "=" in tokens[start_idx] and not tokens[start_idx].startswith("-"):
            start_idx += 1
        if start_idx >= len(tokens) or not _is_git_executable(tokens[start_idx]):
            continue
        idx = start_idx + 1
        subcmd = ""
        while idx < len(tokens):
            tok = tokens[idx].strip('"').strip("'")
            if tok == "--":
                idx += 1
                break
            if tok in _GIT_VALUE_FLAGS:
                idx += 2
                continue
            if any(tok.startswith(f"{flag}=") for flag in _GIT_VALUE_FLAGS):
                idx += 1
                continue
            if tok.startswith("-"):
                idx += 1
                continue
            subcmd = tok.lower()
            idx += 1
            break
        if subcmd in _FORBIDDEN_GIT_SUBCOMMANDS:
            return (
                f"Child workers may not run 'git {subcmd}'; "
                "commit locally and let swarm_integrate handle integration."
            )
        if subcmd == "branch":
            rest_flags = [t.strip('"').strip("'") for t in tokens[idx:]]
            for fl in rest_flags:
                if fl == "--":
                    break
                if fl in _FORBIDDEN_BRANCH_FLAGS:
                    return (
                        f"Child workers may not run 'git branch {fl}' (shared .git mutation); "
                        "let swarm_integrate manage branches."
                    )
    return None


def _breaker_from_row(max_concurrency: int, cb_row: Mapping[str, Any]) -> swarm_resilience.CircuitBreakerState:
    raw_adaptive = cb_row.get("adaptive_concurrency")
    return swarm_resilience.CircuitBreakerState(
        max_concurrency=max_concurrency,
        adaptive_concurrency=int(max_concurrency if raw_adaptive is None else raw_adaptive),
        tripped=bool(cb_row.get("tripped")),
        category=cb_row.get("category") or "none",  # type: ignore[arg-type]
        reason=str(cb_row.get("reason") or ""),
        retry_after_s=float(cb_row.get("retry_after_s") or 0.0),
        retry_after_until=float(cb_row.get("retry_after_until") or 0.0),
        consecutive_failures=int(cb_row.get("consecutive_failures") or 0),
        consecutive_successes=int(cb_row.get("consecutive_successes") or 0),
        preserved_completed_packets=int(cb_row.get("preserved_completed_packets") or 0),
        updated_at=float(cb_row.get("updated_at") or 0.0),
    )


def _extract_pkt_tag(text: str) -> str:
    match = _PACKET_TAG_RE.search(text or "")
    return match.group(1) if match else ""


def _emit_safe(
    ctx: HookContext,
    event_name: str,
    payload: dict[str, Any],
    *,
    session_id: str | None = None,
) -> None:
    try:
        out = dict(payload)
        if not out.get("session_id"):
            sid = str(session_id or "").strip()
            if not sid:
                try:
                    sid = str(getattr(ctx.session, "session_id", "") or "").strip()
                except (RuntimeError, AttributeError):
                    sid = ""
            if sid:
                out["session_id"] = sid
        ctx.services.events.emit(event_name, out)
    except (RuntimeError, ValueError, AttributeError, TypeError):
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
                target = _unescape_git_c_path(match.group(1).strip())
                if target and target not in seen:
                    seen.add(target)
                    targets.append(target)
            for match in _DIFF_GIT_LINE_RE.finditer(patch_val):
                for target in _parse_diff_git_paths(match.group(1)):
                    if target not in seen:
                        seen.add(target)
                        targets.append(target)
            for match in _UNIFIED_DIFF_LINE_RE.finditer(patch_val):
                target = _parse_unified_header_path(match.group(1))
                if target and target != "/dev/null" and target not in seen:
                    seen.add(target)
                    targets.append(target)
            for match in _GIT_RENAME_COPY_RE.finditer(patch_val):
                target = _unescape_git_c_path(match.group(1).strip())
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
        notes = store.list_board_messages(str(child["run_id"]), limit=5)
        board_lines = []
        for note in notes:
            if str(note.get("to_member") or "") not in ("", wid):
                continue
            body = swarm_resilience.redact_secrets(
                str(note.get("body") or ""), services=ctx.services
            )
            body = " ".join(body.split())[:240]
            if body:
                sender = str(note.get("sender") or "user")
                board_lines.append(f"[board/{sender}] {body}")
        if board_lines:
            return AddContext(text="[Swarm board messages]\n" + "\n".join(board_lines))
        return None

    # 1. Check armed /swarm session goal (fall back to session.key for cold sessions).
    armed_goal = store.get_armed_goal(sid)
    if not armed_goal:
        try:
            sess_key = str(getattr(ctx.session, "key", "") or "").strip()
        except RuntimeError:
            sess_key = ""
        if sess_key and sess_key != sid:
            armed_goal = store.get_armed_goal(sess_key)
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
            "then swarm_dispatch and delegate_task. "
            "If swarm_* tools are deferred by tool_search, load their schemas with "
            "tool_describe and invoke them via tool_call."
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

    # Guard 1: Prevent launching more children during terminal trip OR active transient cooldown.
    if event.tool_name == "delegate_task":
        run = store.get_latest_run(sid) if sid else None
        if run is not None and run["status"] in {"planned", "running", "paused"}:
            cb = store.get_circuit_breaker(str(run["run_id"]))
            breaker = _breaker_from_row(int(run["max_concurrent_children"]), cb)
            blocked, remaining_s = breaker.is_blocking()
            if blocked:
                if breaker.category == "billing_or_auth":
                    return ToolBlock(
                        message=(
                            f"Swarm circuit breaker is OPEN ({breaker.category}): {breaker.reason}. "
                            "Partial completed packets are preserved; resolve credentials/billing "
                            "and reset via swarm_control(action='reset_breaker') before delegating again."
                        )
                    )
                return ToolBlock(
                    message=(
                        f"Swarm circuit breaker is OPEN ({breaker.category}): {breaker.reason}. "
                        f"Cooldown remaining: {remaining_s}s; wait for recovery or reset via "
                        "swarm_control(action='reset_breaker')."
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
        if run is not None and pkt is None:
            # Untagged child correlated to a swarm run but not to a work packet: fail closed
            # rather than letting writes escape the scope guard entirely.
            return ToolBlock(
                message=(
                    f"Blocked {event.tool_name}: child session belongs to swarm run "
                    f"'{child['run_id']}' but is not correlated to a work packet (no [pkt:<id>] "
                    "tag and no unique goal match). Tag delegated children with "
                    "[pkt:<packet_id>] in the delegate_task goal so write-scope can be enforced."
                )
            )
        if run is not None and pkt is not None:
            targets = _extract_target_paths(
                event.args if isinstance(event.args, Mapping) else {}
            )
            if not targets:
                return ToolBlock(
                    message=(
                        f"Blocked {event.tool_name}: could not extract any target file path "
                        "from tool arguments (fail-closed scope guard)."
                    )
                )
            effective_ws = str(run.get("effective_workspace_mode") or "")
            is_remote = effective_ws == "remote_scoped"
            if is_remote:
                remote_root = str(pkt["workspace_path"] or run["project_root"] or "/")
                for target in targets:
                    allowed, rel_target, reason = _check_remote_posix_scope(
                        target,
                        remote_root=remote_root,
                        owned_paths=list(pkt["owned_paths"]),
                        read_only_paths=list(pkt["read_only_paths"]),
                    )
                    if not allowed:
                        return ToolBlock(message=reason)
                    tamper_reason = swarm_verify.is_protected_test_tamper(
                        rel_target,
                        pkt["owned_paths"],
                        str(run.get("posture") or "standard"),
                        str(pkt.get("packet_kind") or "work"),
                    )
                    if tamper_reason:
                        return ToolBlock(message=tamper_reason)
                # NEVER call local Path.resolve() or local policy.check_write() in remote_scoped.
            else:
                try:
                    base_root = Path(pkt["workspace_path"] or run["project_root"]).resolve()
                    project_root = Path(run["project_root"]).resolve()
                except (OSError, ValueError, RuntimeError) as exc:
                    return ToolBlock(
                        message=f"Failed to resolve workspace root (fail-closed): {exc}"
                    )
                isolated = base_root != project_root
                for target in targets:
                    if isolated and not _is_absolute_path_any_os(target, remote_scoped=False):
                        return ToolBlock(
                            message=(
                                f"Relative write path '{target}' is blocked in isolated workspace mode: "
                                f"child CWD is '{project_root}', not '{base_root}'. "
                                f"Use an absolute path anchored at '{base_root / target}'."
                            )
                        )
                    allowed, reason = swarm_workspace.check_write_scope(
                        target,
                        project_root=base_root,
                        owned_paths=pkt["owned_paths"],
                        read_only_paths=pkt["read_only_paths"],
                        allow_swarm_artifacts=False,
                    )
                    if not allowed:
                        return ToolBlock(message=reason)
                    try:
                        rel_target = swarm_workspace.canonicalize_rel_path(target, base_root)
                    except (swarm_workspace.WorkspaceError, ValueError, OSError) as exc:
                        return ToolBlock(
                            message=f"Failed to canonicalize write target '{target}' (fail-closed): {exc}"
                        )
                    if rel_target.startswith((".swarm/artifacts/", ".swarm/workspaces/")):
                        return ToolBlock(
                            message=(
                                f"Worker raw writes to '{rel_target}' are forbidden; "
                                "spill reports strictly via swarm_submit."
                            )
                        )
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
                        except Exception as exc:
                            return ToolBlock(
                                message=(
                                    f"Host write policy check failed (fail-closed) "
                                    f"for '{rel_target}': {exc}"
                                )
                            )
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
            effective_ws = str(run.get("effective_workspace_mode") or "")
            if effective_ws == "remote_scoped":
                remote_root = PurePosixPath(str(pkt["workspace_path"] or run["project_root"] or "/").replace("\\", "/"))
                isolated = False
                for wd_key in ("workdir", "cwd", "directory"):
                    raw_wd = event.args.get(wd_key)
                    if isinstance(raw_wd, str) and raw_wd.strip():
                        wd_posix = PurePosixPath(raw_wd.strip().replace("\\", "/"))
                        if ".." in wd_posix.parts or (wd_posix.is_absolute() and not wd_posix.is_relative_to(remote_root)):
                            return ToolBlock(
                                message=(
                                    f"Terminal {wd_key} '{raw_wd}' escapes remote workspace '{remote_root}'."
                                )
                            )
            else:
                try:
                    base_root = Path(pkt["workspace_path"] or run["project_root"]).resolve()
                    project_root = Path(run["project_root"]).resolve()
                except (OSError, ValueError, RuntimeError) as exc:
                    return ToolBlock(
                        message=f"Failed to resolve terminal workspace root (fail-closed): {exc}"
                    )
                isolated = base_root != project_root
                for wd_key in ("workdir", "cwd", "directory"):
                    raw_wd = event.args.get(wd_key)
                    if isinstance(raw_wd, str) and raw_wd.strip():
                        try:
                            resolved_wd = Path(raw_wd.strip()).expanduser()
                            if not resolved_wd.is_absolute():
                                resolved_wd = base_root / resolved_wd
                            resolved_wd = resolved_wd.resolve()
                        except (OSError, ValueError, RuntimeError) as exc:
                            return ToolBlock(
                                message=f"Failed to resolve terminal {wd_key} '{raw_wd}' (fail-closed): {exc}"
                            )
                        if not resolved_wd.is_relative_to(base_root):
                            return ToolBlock(
                                message=(
                                    f"Terminal {wd_key} '{raw_wd}' escapes assigned workspace '{base_root}'."
                                )
                            )
            cmd = str(event.args.get("command") or event.args.get("cmd") or "")
            if cmd:
                git_block = _is_forbidden_child_git_command(cmd)
                if git_block:
                    return ToolBlock(message=git_block)
            if cmd and isolated and _PARENT_ESCAPE_RE.search(cmd):
                return ToolBlock(
                    message=(
                        f"Command contains parent-directory escape ('../') outside isolated workspace '{base_root}'."
                    )
                )

    _rid = ""
    _wid = ""
    if child is not None and child.get("run_id"):
        _rid = str(child["run_id"])
        _wid = str(child.get("worker_id") or "")
    else:
        _run = store.get_latest_run(sid) if sid else None
        if _run is not None:
            _rid = str(_run["run_id"])
    _tool_payload = {
        "tool_name": str(event.tool_name),
        "run_id": _rid,
        "worker_id": _wid,
    }
    _emit_safe(ctx, "tool.generating", _tool_payload)
    _emit_safe(ctx, "tool.start", dict(_tool_payload))
    return None


@hooks_group.on(tool.finished)
def on_tool_finished(ctx: HookContext, event: ToolFinished) -> None:
    """Capture spin/recitation counters for children and delegation telemetry for coordinators."""
    store = swarm_store.get_store(ctx.services)
    sid = str(event.session_id or ctx.session.session_id or "")
    _child = store.get_child_session(sid) if sid else None
    _rid = ""
    _wid = ""
    if _child is not None and _child.get("run_id"):
        _rid = str(_child["run_id"])
        _wid = str(_child.get("worker_id") or "")
    else:
        _run = store.get_latest_run(sid) if sid else None
        if _run is not None:
            _rid = str(_run["run_id"])
    _emit_safe(
        ctx,
        "tool.complete",
        {
            "tool_name": str(event.tool_name),
            "ok": _extract_error_snippet(event.result) is None,
            "run_id": _rid,
            "worker_id": _wid,
        },
    )

    # Update child worker spin detector atomically in a single BEGIN IMMEDIATE tx.
    if sid and event.tool_name != "delegate_task":
        err_text = _extract_error_snippet(event.result)
        is_progress_write = event.tool_name in _FILE_WRITE_TOOLS or event.tool_name == "swarm_submit"

        def _mutate_spin(child_row: dict[str, Any]) -> dict[str, Any] | None:
            if not child_row.get("run_id"):
                return None
            prev_steps = int(child_row.get("distinct_steps") or 0)
            prev_rep = int(child_row.get("repeat_fp_count") or 0)
            prev_stag = int(child_row.get("stagnation_steps") or 0)
            recent_fps = _load_recent_fps(child_row.get("recent_fps_json"))
            if err_text is None:
                if is_progress_write:
                    return {
                        "distinct_steps": prev_steps + 1,
                        "last_tool_fp": "",
                        "repeat_fp_count": 0,
                        "recent_fps_json": "[]",
                        "stagnation_steps": 0,
                        "spin_kind": "",
                    }
                next_stag = prev_stag + 1
                next_kind = "stagnation" if next_stag >= _STAGNATION_NUDGE_THRESHOLD else ""
                return {
                    "distinct_steps": prev_steps + 1,
                    "last_tool_fp": "",
                    "repeat_fp_count": 0,
                    "recent_fps_json": json.dumps(recent_fps),
                    "stagnation_steps": next_stag,
                    "spin_kind": next_kind,
                }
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
            return {
                "distinct_steps": next_steps,
                "last_tool_fp": fp,
                "repeat_fp_count": rep if spin_kind != "stagnation" else 0,
                "recent_fps_json": json.dumps(updated_fps),
                "stagnation_steps": next_stag,
                "spin_kind": spin_kind,
            }

        if store.mutate_child_spin(sid, _mutate_spin):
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
    raw_arg_tasks = (
        event.args.get("tasks")
        if isinstance(event.args, Mapping) and isinstance(event.args.get("tasks"), list)
        else None
    )
    resolution: swarm_delegation.RefusalResolution | None = None
    if outcome.has_refusals:
        cfg = swarm_config.load_config(ctx.services)
        if raw_arg_tasks and all(isinstance(t, Mapping) for t in raw_arg_tasks):
            original_tasks = list(raw_arg_tasks)
        else:
            original_tasks = [
                {"goal": f"[pkt:{p['packet_id']}] {p['goal']}", "role": p["role"]}
                for p in active_wave_packets
            ]
        resolution = swarm_delegation.handle_partial_batch_refusals(
            original_tasks,
            outcome,
            fallback_to_default_route=cfg.fallback_to_default_route,
        )
        store.save_refusal_resolution(rid, resolution.to_dict(), services=ctx.services)
    else:
        store.save_refusal_resolution(rid, None)

    seen_entries: set[tuple[int, str, bool]] = set()
    ordered_entries: list[swarm_delegation.DelegatedEntryTelemetry] = []
    for entry in (*outcome.entries, *outcome.refused):
        sig = (entry.task_index, entry.key, entry.refused)
        if sig not in seen_entries:
            seen_entries.add(sig)
            ordered_entries.append(entry)

    # Correlate strictly via [pkt:<id>] in args["tasks"][task_index].goal or explicit entry.key.
    # Never fall back to positional active_wave_packets[task_index].
    packets_by_wid = {p["worker_id"]: p for p in packets}

    def _resolve_packet_for_entry(entry: swarm_delegation.DelegatedEntryTelemetry) -> dict[str, Any] | None:
        if entry.key and entry.key in packets_by_id:
            return packets_by_id[entry.key]
        if raw_arg_tasks and 0 <= entry.task_index < len(raw_arg_tasks):
            arg_task = raw_arg_tasks[entry.task_index]
            if isinstance(arg_task, Mapping):
                tagged = _extract_pkt_tag(str(arg_task.get("goal") or ""))
                if tagged:
                    return packets_by_id.get(tagged) or packets_by_wid.get(tagged)
        return None

    refused_packets_updated = 0
    for entry in ordered_entries:
        pkt = _resolve_packet_for_entry(entry)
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
                raw_err = entry.error or resolution.message
            elif resolution is not None:
                raw_err = resolution.message
            else:
                raw_err = entry.error
            updates["error"] = swarm_resilience.redact_secrets(raw_err, services=ctx.services)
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
            store.update_packet(pkt["packet_id"], services=ctx.services, **updates)

    # Shape 4 (all_refused) has no per-entry list; mark tagged packets (or active-wave packets if untagged) refused.
    if outcome.has_refusals and not ordered_entries:
        tagged_targets: list[dict[str, Any]] = []
        if raw_arg_tasks:
            for arg_task in raw_arg_tasks:
                if isinstance(arg_task, Mapping):
                    tagged = _extract_pkt_tag(str(arg_task.get("goal") or ""))
                    if tagged:
                        hit = packets_by_id.get(tagged) or packets_by_wid.get(tagged)
                        if hit is not None:
                            tagged_targets.append(hit)
        refusal_targets = tagged_targets or active_wave_packets
        raw_all_err = (
            resolution.message
            if resolution is not None and resolution.message
            else outcome.error
        )
        redacted_all_err = swarm_resilience.redact_secrets(raw_all_err, services=ctx.services)
        for pkt in refusal_targets:
            store.update_packet(
                pkt["packet_id"],
                services=ctx.services,
                refused=True,
                status="refused",
                fallback_activated=bool(
                    resolution is not None and resolution.action == "retry_default_route"
                ),
                error=redacted_all_err,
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
        event_payload["refusal_message"] = swarm_resilience.redact_secrets(
            resolution.message, services=ctx.services
        )
    _emit_safe(
        ctx,
        "delegation.observed",
        event_payload,
        session_id=str(run.get("session_id") or sid or ""),
    )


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
            # When [pkt:<id>] is present, match strictly by tag; never bind to an unrelated packet.
            tagged_id = tag_match.group(1)
            chosen = next(
                (p for p in packets if p["packet_id"] == tagged_id or p["worker_id"] == tagged_id),
                None,
            )
        elif child_goal:
            # Without [pkt:<id>], bind only on a unique exact-goal match among dispatched packets.
            matches = [
                p for p in packets if p["status"] == "dispatched" and p["goal"].strip() == child_goal
            ]
            if len(matches) == 1:
                chosen = matches[0]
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
    _emit_safe(
        ctx,
        "worker.started",
        {"run_id": rid, "child_session_id": child_sid},
        session_id=str((run.get("session_id") if run is not None else "") or parent_sid or ""),
    )
    _emit_safe(
        ctx,
        "scope.opened",
        {
            "run_id": rid,
            "worker_id": worker_id,
            "scope_id": child_sid,
            "root_swarm_id": rid,
        },
        session_id=str((run.get("session_id") if run is not None else "") or parent_sid or ""),
    )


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
                store.update_packet(pkt["packet_id"], services=ctx.services, **updates)
    parent_sid = ""
    if child and child.get("run_id"):
        parent_run = store.get_run(str(child["run_id"]))
        if parent_run is not None:
            parent_sid = str(parent_run.get("session_id") or "")
    if not parent_sid and child and child.get("parent_session_id"):
        parent_sid = str(child["parent_session_id"])
    _emit_safe(
        ctx,
        "worker.stopped",
        {"child_session_id": child_sid, "status": child_status},
        session_id=parent_sid,
    )
    _emit_safe(
        ctx,
        "scope.closed",
        {
            "run_id": str(child.get("run_id") or "") if child else "",
            "worker_id": str(child.get("worker_id") or "") if child else "",
            "scope_id": child_sid,
            "status": child_status,
        },
        session_id=parent_sid,
    )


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

    # Healthy API call feeds adaptive concurrency recovery via single BEGIN IMMEDIATE RMW.
    max_conc = int(run["max_concurrent_children"])

    def _on_success(cb_row: Mapping[str, Any]) -> dict[str, Any]:
        return _breaker_from_row(max_conc, cb_row).record_success()

    store.mutate_circuit_breaker(rid, _on_success, services=ctx.services)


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
    redacted_msg = swarm_resilience.redact_secrets(
        str(err_map.get("message") or ""), services=ctx.services
    )
    redacted_reason = swarm_resilience.redact_secrets(
        str(event.reason or ""), services=ctx.services
    )
    classification = swarm_resilience.classify_provider_error(
        status_code=event.status_code,
        error_code=str(err_map.get("code") or err_map.get("type") or ""),
        message=redacted_msg,
        reason=redacted_reason,
        headers=headers,
    )

    completed_count = sum(
        1
        for p in store.list_packets(rid, include_manifests=False)
        if p["status"] in {"completed", "integrated"}
    )
    max_conc = int(run["max_concurrent_children"])

    def _on_failure(cb_row: Mapping[str, Any]) -> dict[str, Any]:
        return _breaker_from_row(max_conc, cb_row).record_failure(
            classification, completed_packets=completed_count
        )

    updated_cb = store.mutate_circuit_breaker(rid, _on_failure, services=ctx.services)

    if classification.terminal:
        store.update_run_status(rid, "paused")

    _emit_safe(
        ctx,
        "circuit_breaker.updated",
        {"run_id": rid, "tripped": updated_cb["tripped"], "category": updated_cb["category"]},
        session_id=str(run.get("session_id") or ""),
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
        _emit_safe(
            ctx,
            "run.interrupted",
            {"run_id": str(run["run_id"]), "reason": event.reason},
            session_id=str(run.get("session_id") or sid or ""),
        )
        _emit_safe(
            ctx,
            "activity.update",
            {
                "run_id": str(run["run_id"]),
                "state": "paused",
                "activity_kind": "run_state",
                "activity_detail": "Swarm paused on user interruption",
            },
            session_id=str(run.get("session_id") or sid or ""),
        )
