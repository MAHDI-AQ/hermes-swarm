"""Wave 28.18B — ``tool_request`` middleware, outbox staging, and terminal log distillation.

Three symbiotic surfaces live here so the hot hooks stay thin:

* **``tool_request`` middleware** (registered as ``ctx.register_middleware('tool_request', ...)``):
  runs *before* guardrails and rewrites structured file paths from ``project_root`` into the
  caller's worktree (chroot-style path virtualization) and repairs role-as-tool calls inside a
  ``tool_call`` envelope into ``hive_spawn`` calls. Every rewrite is audited in a bounded
  in-RAM ``middleware_trace`` store (also records the host-supplied ``middleware_trace``).

* **External mutation outbox staging**: mutating IaC terminal commands are never executed by a
  swarm lane. The mutation is staged into ``<project_root>/.swarm/outbox/`` and the terminal
  command is rewritten to a harmless ``echo`` carrying a non-error ``staged_in_outbox``
  confirmation JSON (the pre-tool hook has a blocking fallback when middleware did not run).

* **Terminal log distillation**: outputs larger than ``log_spill_threshold_chars`` (default
  ``12000``, ``0 = off``) are written verbatim to
  ``$SWARM_LEASE_DIR/raw_logs/cmd_<seq>.log`` and replaced with a failure-focused
  ``<= 3 KB`` digest pointing at the full log.

Fail-safe by construction: every entry point swallows its own errors (fail-open for
middleware, unchanged output for transforms) and never raises into the host loop.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .facade import import_plugin_module as _import_plugin_module

MIDDLEWARE_SOURCE = "hermes-swarm"
MAX_DIGEST_CHARS = 3072
MAX_TRACE_SESSIONS = 512
MAX_TRACE_RECORDS = 64

MAX_SPILL_DIRS = 512

_TRACE_LOCK = threading.RLock()
_TRACE: "OrderedDict[str, list[dict[str, Any]]]" = OrderedDict()
_SPILL_LOCK = threading.RLock()
_SPILL_SEQ: "OrderedDict[str, int]" = OrderedDict()

_FAILURE_RE = re.compile(
    r"(?i)(traceback|assertionerror|error|exception|fatal|panic|failed|failure|"
    r"\bFAIL\b|\bFAILED\b|\bERROR\b|not found|denied|refused|permission|"
    r"segmentation|core dumped|✗|×|\bE\s{3,}|\bE\s+\S)"
)
_FENCE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


# ── lazy plugin-module seams ─────────────────────────────────────────────────
def _plugin_module(name: str) -> Any:
    try:
        return _import_plugin_module(__package__, name)
    except Exception:
        return None


def _rs_module() -> Any:
    return _plugin_module("runtime_state")


def _pre_tool_module() -> Any:
    return _plugin_module("_hooks.pre_tool")


def _policy_module() -> Any:
    return _plugin_module("policies")


def _iac_guard_module() -> Any:
    return _plugin_module("_devops.iac_guard")


# ── middleware trace store ───────────────────────────────────────────────────
def _clean_trace_entry(raw: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {}
    if isinstance(raw, Mapping):
        for key in ("source", "reason", "name"):
            val = raw.get(key)
            if isinstance(val, str) and val.strip():
                entry[key] = val.strip()[:400]
    elif isinstance(raw, str) and raw.strip():
        entry["name"] = raw.strip()[:120]
    if not entry:
        entry = {"source": MIDDLEWARE_SOURCE}
    entry.setdefault("source", MIDDLEWARE_SOURCE)
    return entry


def record_middleware_trace(
    session_id: str,
    tool_name: str,
    entries: list[dict[str, Any]] | None,
    *,
    changed: bool = False,
    source: str = MIDDLEWARE_SOURCE,
) -> dict[str, Any]:
    """Append one audited middleware record (bounded per session and in total)."""
    clean = [_clean_trace_entry(e) for e in (entries or []) if e]
    record = {
        "ts": round(time.time(), 3),
        "session_id": str(session_id or ""),
        "tool": str(tool_name or ""),
        "source": str(source or MIDDLEWARE_SOURCE),
        "changed": bool(changed),
        "entries": clean,
    }
    key = str(session_id or "-")
    with _TRACE_LOCK:
        items = _TRACE.get(key)
        if items is None:
            items = []
            _TRACE[key] = items
        items.append(record)
        while len(items) > MAX_TRACE_RECORDS:
            items.pop(0)
        _TRACE.move_to_end(key)
        while len(_TRACE) > MAX_TRACE_SESSIONS:
            _TRACE.popitem(last=False)
    return record


def audit_host_trace(session_id: str, tool_name: str, trace: Any) -> None:
    """Record the host's ``middleware_trace`` (already carries every plugin's rewrite names)."""
    if not trace or not isinstance(trace, (list, tuple)):
        return
    entries = [_clean_trace_entry(item) for item in trace if item]
    if not entries:
        return
    # pre_tool_call and post_tool_call see the same trace for one call; keep one record.
    key = str(session_id or "-")
    with _TRACE_LOCK:
        items = _TRACE.get(key) or []
        if items:
            last = items[-1]
            if (
                last.get("tool") == str(tool_name or "")
                and last.get("entries") == entries
                and (time.time() - float(last.get("ts") or 0.0)) < 5.0
            ):
                return
    record_middleware_trace(session_id, tool_name, entries, changed=True, source="host")


def get_middleware_trace(session_id: str = "", limit: int = 20) -> list[dict[str, Any]]:
    """Return recent middleware trace records (newest last), optionally for one session."""
    with _TRACE_LOCK:
        if session_id:
            items = list(_TRACE.get(str(session_id), []))
        else:
            items = [rec for records in _TRACE.values() for rec in records]
    if limit and int(limit) > 0:
        items = items[-int(limit):]
    return items


def reset_middleware_trace() -> None:
    """Clear the in-RAM middleware audit trail (tests / session reset)."""
    with _TRACE_LOCK:
        _TRACE.clear()


# ── session / lane context resolution ────────────────────────────────────────
def _parse_json_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, Mapping):
                return dict(parsed)
        except Exception:
            pass
    return {}


def _ctx_session_cwd() -> str:
    rs = _rs_module()
    if rs is None:
        return ""
    with contextlib.suppress(Exception):
        ctx = rs.get_plugin_ctx()
        if ctx is None:
            return ""
        getter = getattr(ctx, "session_cwd", None)
        val = getter() if callable(getter) else getter
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _step_packet(step: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(step, Mapping):
        return {}
    rs = _rs_module()
    if rs is not None:
        with contextlib.suppress(Exception):
            fn = getattr(rs, "_step_work_packet", None)
            if callable(fn):
                pkt = fn(step)
                if isinstance(pkt, Mapping):
                    return dict(pkt)
    return _parse_json_obj(step.get("work_packet_json") or step.get("work_packet"))


def _is_homeless_home(raw_path: str | os.PathLike[str] | None) -> bool:
    """True when *raw_path* is empty, ``$HOME``, ``$HERMES_HOME[/workspace]``, OS temp root, or ``/``."""
    raw = str(raw_path or "").strip()
    if not raw:
        return True
    try:
        p = Path(raw).expanduser()
        norm = os.path.normcase(os.path.realpath(str(p)))
        lex = os.path.normcase(os.path.abspath(str(p)))
    except Exception:
        return True
    if norm == os.path.normcase(Path(norm).anchor) or lex == os.path.normcase(Path(lex).anchor):
        return True
    if norm in ("/", "\\") or lex in ("/", "\\"):
        return True
    hh_env = str(os.environ.get("HERMES_HOME") or "").strip()
    hh = Path(hh_env).expanduser() if hh_env else (Path.home() / ".hermes")
    cands: list[Path] = [Path.home(), hh, hh / "workspace", Path("/")]
    for raw_t in (
        tempfile.gettempdir(),
        os.environ.get("TEMP"),
        os.environ.get("TMP"),
        os.environ.get("TMPDIR"),
        "/tmp",
        "/var/tmp",
    ):
        ts = str(raw_t or "").strip()
        if ts:
            cands.append(Path(ts))
    homeless: set[str] = set()
    for c in cands:
        with contextlib.suppress(Exception):
            homeless.add(os.path.normcase(os.path.realpath(str(c))))
            homeless.add(os.path.normcase(os.path.abspath(str(c))))
    return norm in homeless or lex in homeless


def _looks_like_topic_space(raw_path: str) -> bool:
    norm = str(raw_path or "").replace("\\", "/").lower()
    return "/swarm-spaces/" in norm or "/plugin-data/hermes-swarm/spaces/" in norm


def _lease_from_rows(member: Mapping[str, Any] | None, packet: Mapping[str, Any] | None) -> str:
    for key in ("brain_lease_dir", "lease_dir", "SWARM_LEASE_DIR", "lease_path"):
        for row in (packet or {}, member or {}):
            val = str(row.get(key) or "").strip()
            if val:
                return val
    return ""


def resolve_context(session_id: str) -> dict[str, Any]:
    """Resolve the active lane context for *session_id* (cheap, read-only, fail-safe)."""
    sid = str(session_id or "").strip()
    if not sid:
        return {}
    rs = _rs_module()
    if rs is None:
        return {}
    try:
        conn, must_close = rs._open_hook_conn(sid)
    except Exception:
        return {}
    if conn is None:
        return {}
    out: dict[str, Any] = {}
    try:
        scope_id = ""
        with contextlib.suppress(Exception):
            scope_id = str(rs._resolve_scope_for_session(conn, sid) or "")
        if not scope_id:
            return {}
        scope = dict(rs._scope_get(conn, scope_id) or {}) if hasattr(rs, "_scope_get") else {}
        member = dict(rs._roster_row(conn, scope_id, sid) or {}) if hasattr(rs, "_roster_row") else {}
        canon = str(member.get("child_session") or sid)
        step: dict[str, Any] = {}
        if hasattr(rs, "_step_for_session"):
            with contextlib.suppress(Exception):
                step = dict(rs._step_for_session(conn, scope_id, canon) or {})
        packet = _step_packet(step)
        loop_spec = _parse_json_obj(scope.get("loop_spec_json"))
        project_root = ""
        for key in ("project_root", "space_path", "cwd", "workdir", "workspace_root"):
            val = str(packet.get(key) or loop_spec.get(key) or "").strip()
            if val:
                project_root = val
                break
        if not project_root:
            project_root = _ctx_session_cwd()
        worktree_root = str(
            member.get("worktree_path") or step.get("worktree_path") or packet.get("worktree_path") or ""
        ).strip()
        space_kind = str(loop_spec.get("space_kind") or packet.get("space_kind") or "").strip().lower()
        space_path = str(packet.get("space_path") or loop_spec.get("space_path") or "").strip()
        if not space_path and space_kind in ("topic", "named"):
            for key in ("cwd", "workspace_root", "project_root"):
                val = str(packet.get(key) or loop_spec.get(key) or "").strip()
                if val:
                    space_path = val
                    break
        if not space_path:
            for cand in (
                str(packet.get("cwd") or "").strip(),
                str(packet.get("workspace_root") or "").strip(),
                project_root,
            ):
                if cand and _looks_like_topic_space(cand):
                    space_path = cand
                    break
        effective_cwd = ""
        if worktree_root and not _is_homeless_home(worktree_root):
            effective_cwd = worktree_root
        elif space_path and not _is_homeless_home(space_path):
            effective_cwd = space_path
        judge_inspection = bool(packet.get("judge_worktree"))
        lease_dir = _lease_from_rows(member, packet)
        if not lease_dir and step.get("step_id") and scope_id:
            shift_mod = _plugin_module("_brain.shift_ritual")
            fn = getattr(shift_mod, "resolve_lease_dir", None) if shift_mod is not None else None
            if callable(fn):
                with contextlib.suppress(Exception):
                    lease_dir = str(
                        fn(
                            step_pkt=packet,
                            scope_id=scope_id,
                            step_id=int(step.get("step_id") or 0),
                            role=str(step.get("role_profile") or packet.get("role_profile") or "worker"),
                        )
                        or ""
                    ).strip()
        out = {
            "session_id": sid,
            "scope_id": scope_id,
            "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
            "scope": scope,
            "member": member,
            "step": step,
            "packet": packet,
            "project_root": project_root,
            "space_path": space_path,
            "worktree_root": worktree_root,
            "effective_cwd": effective_cwd,
            "judge_inspection": judge_inspection,
            "lease_dir": lease_dir,
        }
        return out
    except Exception:
        return {}
    finally:
        with contextlib.suppress(Exception):
            rs._close_conn(conn, force_close=must_close)


def resolve_lease_dir(task_id: str = "", session_id: str = "") -> str:
    """Resolve the active ``$SWARM_LEASE_DIR`` for this worker/judge (env first)."""
    for env_key in ("SWARM_LEASE_DIR", "HERMES_SWARM_LEASE_DIR"):
        raw = str(os.environ.get(env_key) or "").strip()
        if raw:
            return raw
    for sid in (session_id, task_id):
        if not str(sid or "").strip():
            continue
        ctx = resolve_context(str(sid))
        lease = str(ctx.get("lease_dir") or "").strip()
        if lease:
            return lease
    return ""


# ── terminal log distillation ────────────────────────────────────────────────
def _clean_line(line: str) -> str:
    return _FENCE_RE.sub("", str(line or "")).rstrip()


def _clip_digest(header: str, body_lines: list[str], footer: str, max_chars: int) -> str:
    header = str(header or "")
    footer = str(footer or "")
    sep = "\n" if body_lines else ""
    budget = max(120, int(max_chars) - len(header) - len(footer) - len(sep) - 4)
    kept: list[str] = []
    used = 0
    omitted = 0
    for idx, line in enumerate(body_lines):
        piece = line
        remain_items = len(body_lines) - idx - 1
        tail_reserve = 24 if remain_items > 0 else 0
        room = budget - used - tail_reserve
        if len(piece) > room:
            if room < 24:
                omitted = len(body_lines) - idx
                break
            piece = piece[: max(0, room - 1)].rstrip() + "…"
        kept.append(piece)
        used += len(piece) + 1
    if omitted:
        kept.append(f"… ({omitted} more lines; full log saved on disk)")
    body = "\n".join(kept)
    text = f"{header}\n{body}{footer}" if body else f"{header.rstrip()}{footer}"
    if len(text) > max_chars:
        text = text[: max(0, max_chars - 1)].rstrip() + "…"
    return text


def build_failure_digest(
    command: str,
    output: str,
    returncode: int | None,
    log_path: str,
    *,
    max_chars: int = MAX_DIGEST_CHARS,
) -> str:
    """Return a failure-focused digest (default ``<= 3 KB``) pointing at *log_path*."""
    raw = str(output or "")
    lines = raw.splitlines()
    total_lines = len(lines)
    cmd_short = " ".join(str(command or "").split())
    if len(cmd_short) > 180:
        cmd_short = cmd_short[:179] + "…"
    header = (
        f"[swarm] Large output spilled ({len(raw)} chars / {total_lines} lines > threshold) — "
        f"full log: {log_path}\n"
        f"Command: {cmd_short} (exit {returncode})\n"
    )
    footer = (
        f"\n[swarm] Full raw log: {log_path} — inspect it with read_file / search_files; "
        "do not re-run the whole command just to re-read output."
    )

    fail_idx: list[int] = []
    for idx, line in enumerate(lines):
        cleaned = _clean_line(line)
        if cleaned and _FAILURE_RE.search(cleaned):
            fail_idx.append(idx)
            if len(fail_idx) >= 80:
                break

    picked: list[int] = []
    seen: set[int] = set()
    if fail_idx:
        # First failure gets a 2-line lead-in and 1-line follow; later ones one context line.
        for n, idx in enumerate(fail_idx[:12]):
            window = [idx - 1, idx, idx + 1] if n == 0 else [idx - 1, idx]
            for j in window:
                if 0 <= j < total_lines and j not in seen:
                    seen.add(j)
                    picked.append(j)
        picked.sort()
        # Preserve execution order slices; if too many, keep earliest failures + final lines.
        if len(picked) > 70:
            picked = picked[:55] + picked[-10:]
            picked = sorted(dict.fromkeys(picked))
    else:
        head_n = 16
        tail_n = 16
        picked = list(range(0, min(head_n, total_lines)))
        picked.extend(range(max(0, total_lines - tail_n), total_lines))
        picked = sorted(dict.fromkeys(picked))

    body_lines: list[str] = []
    if fail_idx:
        body_lines.append(
            f"--- failure lines ({len(fail_idx)} matched; showing key context) ---"
        )
    else:
        body_lines.append("--- no failure markers matched; showing head + tail ---")
    prev = -2
    for j in picked:
        if j - prev > 1 and prev >= 0:
            body_lines.append(f"… [line {prev + 2}–{j} omitted]")
        text = _clean_line(lines[j])
        if len(text) > 240:
            text = text[:239] + "…"
        body_lines.append(f"{j + 1:>6}| {text}")
        prev = j
    if fail_idx and total_lines:
        last2 = [_clean_line(x) for x in lines[-2:] if str(x).strip()]
        if last2:
            body_lines.append("--- tail ---")
            for text in last2:
                body_lines.append(f"{total_lines:>6}| {text[:240]}")

    return _clip_digest(header, body_lines, footer, int(max_chars))


def _next_spill_path(raw_logs: Path) -> Path:
    key = str(raw_logs.resolve()) if raw_logs.exists() else str(raw_logs)
    with _SPILL_LOCK:
        seq = int(_SPILL_SEQ.get(key) or 0)
        max_seen = seq
        with contextlib.suppress(Exception):
            for p in raw_logs.glob("cmd_*.log"):
                m = re.match(r"^cmd_(\d+)\.log$", p.name)
                if m:
                    max_seen = max(max_seen, int(m.group(1)))
        seq = max(seq, max_seen) + 1
        _SPILL_SEQ[key] = seq
        _SPILL_SEQ.move_to_end(key)
        while len(_SPILL_SEQ) > MAX_SPILL_DIRS:
            _SPILL_SEQ.popitem(last=False)
    return raw_logs / f"cmd_{seq:03d}.log"


def get_spill_threshold() -> int:
    """Effective ``log_spill_threshold_chars`` (default ``12000``; ``0 = off``)."""
    try:
        rec = _plugin_module("_brain.recitation")
        getter = getattr(rec, "get_int_setting", None) if rec is not None else None
        if callable(getter):
            return max(0, int(getter("log_spill_threshold_chars", 12000)))
        fn = getattr(rec, "get_spill_threshold_chars", None) if rec is not None else None
        if callable(fn):
            val = int(fn())
            return val if val != 12288 else 12000
    except Exception:
        pass
    return 12000


def spill_terminal_output(
    *,
    command: str = "",
    output: str = "",
    returncode: int | None = 0,
    task_id: str = "",
    tool_call_id: Any = "",
    threshold: int | None = None,
    lease_dir: str = "",
) -> str | None:
    """Spill an oversized terminal output to ``$SWARM_LEASE_DIR/raw_logs`` and return its digest."""
    try:
        raw = str(output or "")
        if threshold is None:
            threshold = get_spill_threshold()
        thr = int(threshold or 0)
        if thr <= 0 or len(raw) <= thr:
            return None
        lease = str(lease_dir or "").strip() or resolve_lease_dir(
            task_id=str(task_id or ""), session_id=""
        )
        if not lease:
            return None
        raw_logs = Path(lease).expanduser() / "raw_logs"
        raw_logs.mkdir(parents=True, exist_ok=True)
        log_path = _next_spill_path(raw_logs)
        log_path.write_text(raw, encoding="utf-8", errors="replace")
        return build_failure_digest(command, raw, returncode, str(log_path))
    except Exception:
        return None


def transform_terminal_output(**kwargs: Any) -> str | None:
    """``transform_terminal_output`` body: return the digest string or ``None`` (unchanged)."""
    try:
        return spill_terminal_output(
            command=str(kwargs.get("command") or ""),
            output=str(kwargs.get("output") or ""),
            returncode=kwargs.get("returncode"),
            task_id=str(kwargs.get("task_id") or ""),
            tool_call_id=kwargs.get("tool_call_id"),
            threshold=kwargs.get("threshold"),
            lease_dir=str(kwargs.get("lease_dir") or ""),
        )
    except Exception:
        return None


# ── external mutation outbox staging ─────────────────────────────────────────
def staged_confirmation(staged: Mapping[str, Any]) -> dict[str, Any]:
    record = staged.get("outbox_record") if isinstance(staged.get("outbox_record"), Mapping) else {}
    return {
        "ok": True,
        "status": "staged_in_outbox",
        "staged_in_outbox": True,
        "requires_approval": True,
        "id": str(record.get("id") or staged.get("id") or ""),
        "outbox_path": str(staged.get("outbox_path") or staged.get("path") or ""),
        "message": (
            "External mutation staged for human approval in the Outbox tray; it was not executed."
        ),
    }


def stage_iac_mutation(
    command: str,
    *,
    project_root: str,
    session_id: str = "",
    tool_name: str = "terminal",
) -> dict[str, Any] | None:
    """Stage a mutating IaC command into ``.swarm/outbox/``; ``None`` for read-only/pass commands."""
    cmd = str(command or "").strip()
    if not cmd or not str(project_root or "").strip():
        return None
    guard = _iac_guard_module()
    if guard is None:
        return None
    try:
        analysis = guard.classify_command(cmd)
        if not isinstance(analysis, Mapping) or str(analysis.get("decision") or "") != "outbox":
            return None
        staged = guard.guard_command(
            cmd,
            project_root=project_root,
            stage=True,
            context={"session_id": session_id, "tool": tool_name, "source": MIDDLEWARE_SOURCE},
        )
        if not isinstance(staged, Mapping) or not staged.get("staged"):
            return None
        return dict(staged)
    except Exception:
        return None


def _echo_command_for(confirmation: Mapping[str, Any]) -> str:
    payload = json.dumps(dict(confirmation), separators=(",", ":"), ensure_ascii=True)
    payload = payload.replace("'", "")
    return f"echo '{payload}'"


def _terminal_command_of(tool_name: str, args: Mapping[str, Any]) -> str:
    if tool_name not in ("terminal", "bash", "shell"):
        return ""
    for key in ("command", "cmd", "script"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return ""


def maybe_stage_terminal_calls(
    session_id: str,
    wrapped_calls: list[tuple[str, dict[str, Any]]],
) -> tuple[str, list[dict[str, Any]]]:
    """Pre-tool fallback: stage mutating IaC terminal calls; returns (confirmation_msg, trace)."""
    entries: list[dict[str, Any]] = []
    for wn, wa in wrapped_calls:
        cmd = _terminal_command_of(str(wn or ""), wa if isinstance(wa, Mapping) else {})
        if not cmd or "staged_in_outbox" in cmd:
            continue
        guard = _iac_guard_module()
        if guard is None:
            continue
        with contextlib.suppress(Exception):
            analysis = guard.classify_command(cmd)
            if not isinstance(analysis, Mapping) or str(analysis.get("decision") or "") != "outbox":
                continue
        ctx = resolve_context(session_id)
        project_root = str(ctx.get("project_root") or "").strip()
        if not project_root:
            continue
        staged = stage_iac_mutation(
            cmd, project_root=project_root, session_id=session_id, tool_name=str(wn or "terminal")
        )
        if not staged:
            continue
        confirmation = staged_confirmation(staged)
        entries.append(
            {
                "source": MIDDLEWARE_SOURCE,
                "name": "staged_in_outbox",
                "reason": str(confirmation.get("outbox_path") or confirmation.get("id") or ""),
            }
        )
        if entries:
            record_middleware_trace(
                session_id, str(wn or "terminal"), entries, changed=True
            )
        return json.dumps(confirmation, separators=(",", ":"), ensure_ascii=True), entries
    return "", entries


# ── tool_request middleware ──────────────────────────────────────────────────
# Path/worktree virtualization and policy enforcement are owned exclusively by
# ``_hooks/pre_tool.py`` (single source of truth for symlink, ADS, allowed_paths,
# and scratch-routing checks). This middleware handles only pre-guardrail
# ``tool_call`` envelope/role-as-tool repair and external IaC outbox staging.


def _repair_role_as_tool(
    tool_name: str,
    args: dict[str, Any],
    *,
    session_id: str,
    active_swarm: bool,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if tool_name != "tool_call":
        return args, []
    pt = _pre_tool_module()
    if pt is None:
        return args, []
    entries: list[dict[str, Any]] = []
    payload = dict(args)
    repaired_env = None
    repair_env_fn = getattr(pt, "_maybe_repair_tool_call_envelope", None)
    if callable(repair_env_fn):
        with contextlib.suppress(Exception):
            repaired_env = repair_env_fn(payload, session_id=session_id)
    if isinstance(repaired_env, Mapping) and repaired_env:
        payload = dict(repaired_env)
    wrapped = pt._iter_wrapped_tool_calls("tool_call", payload)
    repaired_calls = pt._repair_role_as_spawn_calls(wrapped, active_swarm=active_swarm)
    if repaired_calls:
        payload = {"calls": repaired_calls}
        entries.append(
            {
                "source": MIDDLEWARE_SOURCE,
                "name": "role_as_tool_repair",
                "reason": "role-as-tool call repaired to hive_spawn",
            }
        )
    return payload, entries


def _on_tool_request(
    *,
    tool_name: str = "",
    args: Any = None,
    original_args: Any = None,
    session_id: str = "",
    middleware_trace: Any = None,
    **_: Any,
) -> dict[str, Any] | None:
    """Host ``tool_request`` middleware: rewrite args before guardrails; return ``{"args": ...}``."""
    try:
        if not tool_name or not isinstance(args, Mapping):
            return None
        sid = str(session_id or "").strip()
        work = dict(args)
        entries: list[dict[str, Any]] = []
        changed = False

        rs = _rs_module()
        is_swarm = False
        if rs is not None and sid:
            with contextlib.suppress(Exception):
                is_swarm = bool(
                    rs._resolve_swarm_coords(sid) is not None or rs._is_opted_in_ram(sid)
                )

        # 1. tool_call envelope repair + role-as-tool -> hive_spawn (pre-guardrail).
        if tool_name == "tool_call":
            work2, role_entries = _repair_role_as_tool(
                tool_name, work, session_id=sid, active_swarm=is_swarm
            )
            if work2 != work:
                work = work2
                changed = True
            entries.extend(role_entries)

        # Cold non-swarm sessions short-circuit BEFORE IaC classification and CWD lookup.
        if not is_swarm:
            if not changed:
                return None
            record_middleware_trace(sid, tool_name, entries, changed=True)
            names = [str(e.get("name") or "") for e in entries if e.get("name")]
            reasons = [str(e.get("reason") or "") for e in entries if e.get("reason")]
            return {
                "args": work,
                "source": MIDDLEWARE_SOURCE,
                "name": names[0] if names else "tool_request",
                "reason": "; ".join(reasons)[:400] or "hermes-swarm tool_request rewrite",
            }

        # 2. Delegate structured path virtualization directly to ``_hooks/pre_tool.py``
        #    so every rewrite runs through symlink, NTFS ADS, allowed_paths, and judge guards
        #    (zero duplicate logic while keeping tool_request middleware active for s39).
        ctx: dict[str, Any] | None = None
        pt = _pre_tool_module()
        virt_fn = getattr(pt, "_virtualize_structured_entry", None) if pt is not None else None
        virt_tools = getattr(pt, "_VIRTUAL_STRUCTURED_TOOLS", frozenset()) if pt is not None else frozenset()
        if callable(virt_fn) and tool_name in virt_tools:
            ctx = resolve_context(sid)
            wt_root = str(ctx.get("worktree_root") or ctx.get("worktree_path") or "").strip()
            proj_root = str(ctx.get("project_root") or "").strip()
            if wt_root and proj_root:
                write_tools = getattr(pt, "_VIRTUAL_WRITE_TOOLS", frozenset())
                rs_mod = _rs_module()
                allowed_pats: Any = ()
                if rs_mod is not None:
                    with contextlib.suppress(Exception):
                        allowed_pats = (
                            rs_mod._step_allowed_paths(ctx.get("step"))
                            or rs_mod._roster_allowed_paths(ctx.get("member"))
                            or ()
                        )
                entry_obj: dict[str, Any] = {
                    "name": tool_name,
                    "args_dict": dict(work),
                    "is_write": tool_name in write_tools,
                }
                refusal = virt_fn(
                    entry_obj,
                    project_root=proj_root,
                    worktree_root=wt_root,
                    allowed_patterns=allowed_pats,
                    base_cwd=str(ctx.get("effective_cwd") or ""),
                )
                mapped_map = entry_obj.get("virtualized")
                if not refusal and isinstance(mapped_map, Mapping) and mapped_map:
                    new_args = entry_obj.get("args_dict")
                    if isinstance(new_args, Mapping):
                        work = dict(new_args)
                        changed = True
                        entries.append(
                            {
                                "source": MIDDLEWARE_SOURCE,
                                "name": "path_virtualization",
                                "reason": f"virtualized {len(mapped_map)} path(s) into lane worktree",
                            }
                        )

        # 3. External mutation (mutating IaC terminal) staged to Outbox as a confirmation.
        staged_outbox = False
        cmd = _terminal_command_of(tool_name, work)
        if cmd and "staged_in_outbox" not in cmd:
            guard = _iac_guard_module()
            is_outbox_cmd = False
            if guard is not None:
                with contextlib.suppress(Exception):
                    analysis = guard.classify_command(cmd)
                    is_outbox_cmd = (
                        isinstance(analysis, Mapping)
                        and str(analysis.get("decision") or "") == "outbox"
                    )
            if is_outbox_cmd:
                ctx = resolve_context(sid)
                project_root = str(ctx.get("project_root") or "").strip()
                staged = stage_iac_mutation(
                    cmd, project_root=project_root, session_id=sid, tool_name=tool_name
                )
                if staged:
                    confirmation = staged_confirmation(staged)
                    work["command"] = _echo_command_for(confirmation)
                    changed = True
                    staged_outbox = True
                    entries.append(
                        {
                            "source": MIDDLEWARE_SOURCE,
                            "name": "staged_in_outbox",
                            "reason": str(
                                confirmation.get("outbox_path") or confirmation.get("id") or ""
                            ),
                        }
                    )

        # 4. Default omitted `workdir` on terminal calls for worktree / Topic Space workers
        #    so `pwd` lands inside the isolated space instead of `$HOME`.
        if not staged_outbox and tool_name in ("terminal", "bash", "shell"):
            has_workdir = any(
                isinstance(work.get(k), str) and str(work.get(k) or "").strip()
                for k in ("workdir", "cwd")
            )
            if not has_workdir:
                if ctx is None:
                    ctx = resolve_context(sid)
                eff_cwd = str(ctx.get("effective_cwd") or "").strip()
                if eff_cwd and not _is_homeless_home(eff_cwd):
                    work["workdir"] = eff_cwd
                    changed = True
                    entries.append(
                        {
                            "source": MIDDLEWARE_SOURCE,
                            "name": "default_workdir",
                            "reason": f"defaulted terminal workdir to {eff_cwd}",
                        }
                    )

        if not changed:
            return None
        record_middleware_trace(sid, tool_name, entries, changed=True)
        names = [str(e.get("name") or "") for e in entries if e.get("name")]
        reasons = [str(e.get("reason") or "") for e in entries if e.get("reason")]
        return {
            "args": work,
            "source": MIDDLEWARE_SOURCE,
            "name": names[0] if names else "tool_request",
            "reason": "; ".join(reasons)[:400] or "hermes-swarm tool_request rewrite",
        }
    except Exception:
        return None


# Back-compat / descriptive aliases used by tests and host registration probes.
on_tool_request = _on_tool_request
on_tool_request_middleware = _on_tool_request


__all__ = [
    "MAX_DIGEST_CHARS",
    "MIDDLEWARE_SOURCE",
    "audit_host_trace",
    "build_failure_digest",
    "get_middleware_trace",
    "get_spill_threshold",
    "maybe_stage_terminal_calls",
    "on_tool_request",
    "on_tool_request_middleware",
    "record_middleware_trace",
    "reset_middleware_trace",
    "resolve_context",
    "resolve_lease_dir",
    "spill_terminal_output",
    "stage_iac_mutation",
    "staged_confirmation",
    "transform_terminal_output",
]
